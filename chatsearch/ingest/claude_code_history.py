"""Recover old Claude Code sessions from the prompt history file.

Claude Code deletes session transcripts (~/.claude/projects/<proj>/<session>.jsonl)
once they are older than the `cleanupPeriodDays` setting (30 days by default).
It keeps ~/.claude/history.jsonl, though: one line per prompt you typed, used for
up-arrow recall and Ctrl+R search. The retention sweep does not touch it, so it
often reaches back much further than the transcripts.

Format (read from the Claude Code 2.1.x source, where the writer builds
`{...entry, pastedContents, timestamp: Date.now(), project: cwd, sessionId}`):

    {"display": "fix the login bug [Pasted text #1 +42 lines]",
     "pastedContents": {"1": {"id": 1, "type": "text", "content": "..."}},
     "timestamp": 1762531200000,          # ms since the epoch
     "project": "/home/me/code/app",       # working directory
     "sessionId": "0f6c...-uuid"}          # only in newer versions

- Older versions (2.0.x and earlier) write the same line without `sessionId`.
- Pasted text over 1024 characters is not stored inline: the entry holds
  `"contentHash": "<16 hex>"` and the text sits in <config dir>/paste-cache/<hash>.txt
  (that folder *is* swept after cleanupPeriodDays). Pasted images are not kept.
- `display` starts with "!" for shell commands typed in bash mode and "&" for
  background tasks; slash commands ("/compact") are recorded as typed.

How this becomes searchable items, without duplicating transcripts that still exist:
- a prompt whose sessionId still has a transcript on disk is skipped;
- prompts of a session whose transcript is gone become one Conversation
  "cc:<sessionId>" (same id the transcript had, so a restored transcript replaces it);
- prompts without a sessionId are grouped per project, starting a new group after
  more than two hours without a prompt: "cchist:<hash of project + first timestamp>".
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Set

from chatsearch.ingest.common import extract_file_mentions, is_machine_cwd, shell_cd, short
from chatsearch.models import Conversation, FileRef, Message

HISTORY_NAME = "history.jsonl"
PASTE_DIR = "paste-cache"
TOOL_TEXT_LIMIT = 2000  # same budget as tool output in claude_code.py
PROMPT_TEXT_LIMIT = 100_000  # a single typed prompt larger than this is cut
MAX_LINE_BYTES = 8 * 1024 * 1024  # lines longer than this are skipped (corrupt or absurd pastes)
SESSION_GAP_MS = 2 * 60 * 60 * 1000  # prompts more than 2 hours apart start a new pseudo-session

DELETED_NOTE = "Transcript deleted by Claude Code; only your prompts were kept (from ~/.claude/history.jsonl)."
NO_ID_NOTE = ("Recovered from Claude Code's prompt history (~/.claude/history.jsonl). This older entry has no session id, "
              "so prompts typed in the same folder less than two hours apart are grouped together; only your prompts were kept.")


# ---- locating the files ------------------------------------------------
def history_files(projects_roots: Iterable[Path] = ()) -> List[Path]:
    """Every history.jsonl next to a known projects folder or in a standard config dir."""
    candidates: List[Path] = []
    for r in projects_roots:
        candidates.append(Path(r).parent / HISTORY_NAME)
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    if env:
        candidates.append(Path(env).expanduser() / HISTORY_NAME)
    candidates.append(Path.home() / ".claude" / HISTORY_NAME)
    candidates.append(Path.home() / ".config" / "claude" / HISTORY_NAME)
    seen, out = set(), []
    for c in candidates:
        try:
            if not c.is_file():
                continue
            key = c.resolve()
        except OSError:
            continue
        if key not in seen:
            seen.add(key)
            out.append(c)
    return out


def is_history_origin(origin: Optional[str]) -> bool:
    """True for index rows that were built from a prompt history file, not from a transcript."""
    if not origin:
        return False
    return origin.replace("\\", "/").rsplit("/", 1)[-1] == HISTORY_NAME


def file_signature(path: Path) -> str:
    try:
        st = path.stat()
    except OSError:
        return ""
    return f"{st.st_size}:{int(st.st_mtime)}"


# ---- reading -------------------------------------------------------------
def _to_ms(ts) -> Optional[int]:
    if isinstance(ts, bool):
        return None
    if isinstance(ts, (int, float)):
        v = float(ts)
        if v <= 0:
            return None
        return int(v if v > 1e11 else v * 1000)  # seconds in some hand-made files
    if isinstance(ts, str) and ts.strip():
        s = ts.strip()
        if s.isdigit():
            return _to_ms(int(s))
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    return None


def _iso(ms: Optional[int]) -> str:
    if ms is None:
        return ""
    try:
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError):
        return ""


def iter_entries(path: Path) -> Iterator[dict]:
    """Valid prompt entries, in file order. Bad lines and unknown shapes are skipped."""
    try:
        fh = open(path, "rb")
    except OSError:
        return
    with fh:
        while True:
            try:
                raw = fh.readline(MAX_LINE_BYTES + 1)
            except OSError:
                return
            if not raw:
                return
            if len(raw) > MAX_LINE_BYTES and not raw.endswith(b"\n"):
                # Skip the rest of an oversized line.
                while raw and not raw.endswith(b"\n"):
                    raw = fh.readline(MAX_LINE_BYTES)
                continue
            line = raw.strip()
            if not line:
                continue
            try:
                ev = json.loads(line.decode("utf-8", errors="replace"))
            except (json.JSONDecodeError, RecursionError):
                continue
            if not isinstance(ev, dict):
                continue
            display = ev.get("display")
            if not isinstance(display, str) or not display.strip():
                continue
            ms = _to_ms(ev.get("timestamp"))
            project = ev.get("project")
            sid = ev.get("sessionId")
            yield {
                "display": display,
                "pasted": ev.get("pastedContents"),
                "ms": ms,
                "project": project if isinstance(project, str) else "",
                "sid": sid.strip() if isinstance(sid, str) and sid.strip() else "",
            }


def _paste_items(pasted) -> List[dict]:
    if isinstance(pasted, dict):
        items = []
        for k, v in pasted.items():
            if isinstance(v, dict):
                items.append(v if "id" in v else {**v, "id": k})
        return items
    if isinstance(pasted, list):  # not seen in the wild, accepted anyway
        return [v for v in pasted if isinstance(v, dict)]
    return []


def _read_paste(paste_dir: Optional[Path], content_hash) -> str:
    if not paste_dir or not isinstance(content_hash, str):
        return ""
    if not content_hash or any(c not in "0123456789abcdefABCDEF" for c in content_hash):
        return ""  # only plain hex names: never follow odd paths
    try:
        with open(paste_dir / f"{content_hash}.txt", "r", encoding="utf-8", errors="replace") as fh:
            return fh.read(TOOL_TEXT_LIMIT + 1)
    except OSError:
        return ""


# ---- building conversations ---------------------------------------------
_SLASH = re.compile(r"^/[A-Za-z][\w:.-]*(?:\s|$)")


def _kind(display: str) -> str:
    s = display.lstrip()
    if s.startswith("!"):
        return "shell"  # typed in bash mode
    if _SLASH.match(s):
        return "command"  # "/compact", "/review 12"; a path like "/home/me/x.py" has a second slash
    return "prompt"


def _build(conv_id: str, entries: List[dict], note: str, origin: str, paste_dir: Optional[Path]) -> Optional[Conversation]:
    entries = sorted(entries, key=lambda e: e["ms"] if e["ms"] is not None else 0)
    messages: List[Message] = []
    files: List[FileRef] = []
    seen_files: Set[str] = set()

    def add(role: str, text: str, ts: str) -> int:
        text = text.strip()
        if not text:
            return -1
        messages.append(Message(idx=len(messages), role=role, text=text, ts=ts))
        return len(messages) - 1

    def add_file(name: str, path: str, kind: str, idx: int) -> None:
        key = (name or path).lower()
        if not key or key in seen_files or len(path) > 500:
            return
        seen_files.add(key)
        files.append(FileRef(name=name or Path(path.replace("\\", "/")).name, path=path, kind=kind, msg_idx=idx))

    first_ts = _iso(entries[0]["ms"]) if entries else ""
    add("tool", note, first_ts)
    title_prompt = first_any = ""
    project = ""
    for e in entries:
        ts = _iso(e["ms"])
        if e["project"] and not project:
            project = e["project"]
        text = short(e["display"], PROMPT_TEXT_LIMIT)
        kind = _kind(text)
        if kind == "shell":
            idx = add("tool", "Shell command: " + text.lstrip()[1:].strip(), ts)
        elif kind == "command":
            idx = add("tool", "Command: " + text.strip(), ts)
        else:
            idx = add("user", text, ts)
            if idx >= 0 and not title_prompt:
                title_prompt = text
        if idx >= 0 and not first_any:
            first_any = text
        if idx >= 0 and kind == "prompt":
            for name, full in extract_file_mentions(text):
                add_file(name, full, "mentioned", idx)
        for item in _paste_items(e["pasted"]):
            ptype = item.get("type") if isinstance(item.get("type"), str) else "text"
            fname = item.get("filename") if isinstance(item.get("filename"), str) else ""
            if ptype == "image":
                if fname:
                    add_file(Path(fname.replace("\\", "/")).name, fname, "uploaded", idx)
                continue
            content = item.get("content")
            if not isinstance(content, str) or not content:
                content = _read_paste(paste_dir, item.get("contentHash"))
            pid = item.get("id", "")
            if content:
                add("tool", f"Pasted text #{pid}:\n" + short(content, TOOL_TEXT_LIMIT), ts)
            elif item.get("contentHash"):
                add("tool", f"Pasted text #{pid} (no longer stored; Claude Code clears its paste cache with old sessions)", ts)
            if fname:
                add_file(Path(fname.replace("\\", "/")).name, fname, "uploaded", idx)

    if len(messages) <= 1:  # nothing but the note
        return None
    title = short((title_prompt or first_any).replace("\n", " ").strip(), 90) or "(prompts only)"
    last_ms = max((e["ms"] for e in entries if e["ms"] is not None), default=None)
    folder = Path(project.replace("\\", "/")).name if project else ""
    sig = hashlib.sha1(json.dumps([(m.role, m.ts, m.text) for m in messages] + [(f.name, f.path, f.kind) for f in files],
                                  ensure_ascii=False).encode("utf-8")).hexdigest()
    return Conversation(
        id=conv_id,
        source="claude-code",
        title=title,
        created_at=first_ts,
        updated_at=_iso(last_ms),
        project=folder,
        cwd=project,
        resume_cmd=shell_cd(project) if project else "",
        sig="hist:" + sig,
        messages=messages,
        files=files,
        origin=origin,
    )


def pseudo_session_id(project: str, first_ms: Optional[int]) -> str:
    h = hashlib.sha1(f"{project}\n{first_ms if first_ms is not None else ''}".encode("utf-8")).hexdigest()[:16]
    return f"cchist:{h}"


def parse_history(path: Path, live_session_ids: Set[str], stats: Optional[dict] = None) -> List[Conversation]:
    """Conversations recovered from one history.jsonl. `live_session_ids` are sessions whose transcript exists."""
    path = Path(path)
    paste_dir = path.parent / PASTE_DIR
    if not paste_dir.is_dir():
        paste_dir = None
    by_session: Dict[str, List[dict]] = defaultdict(list)
    by_project: Dict[str, List[dict]] = defaultdict(list)
    skipped = 0
    for e in iter_entries(path):
        if is_machine_cwd(e["project"]):
            continue  # a background tool's own session, not something you typed
        if e["sid"]:
            if e["sid"] in live_session_ids:
                skipped += 1
                continue
            by_session[e["sid"]].append(e)
        else:
            by_project[e["project"]].append(e)
    origin = str(path)
    out: List[Conversation] = []
    for sid, entries in by_session.items():
        c = _build(f"cc:{sid}", entries, DELETED_NOTE, origin, paste_dir)
        if c:
            out.append(c)
    n_with_id = len(out)
    for project, entries in by_project.items():
        timed = sorted((e for e in entries if e["ms"] is not None), key=lambda e: e["ms"])
        groups: List[List[dict]] = []
        for e in timed:
            if groups and e["ms"] - groups[-1][-1]["ms"] <= SESSION_GAP_MS:
                groups[-1].append(e)
            else:
                groups.append([e])
        untimed = [e for e in entries if e["ms"] is None]
        if untimed:
            groups.append(untimed)  # one bucket per project for lines without a usable timestamp
        for group in groups:
            c = _build(pseudo_session_id(project, group[0]["ms"]), group, NO_ID_NOTE, origin, paste_dir)
            if c:
                out.append(c)
    if stats is not None:
        stats.update(skipped_prompts=skipped, with_session_id=n_with_id, grouped=len(out) - n_with_id)
    return out
