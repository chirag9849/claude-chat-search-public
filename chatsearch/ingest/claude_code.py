"""Read Claude Code session transcripts.

Claude Code stores each session as JSON Lines at
    ~/.claude/projects/<encoded project path>/<session id>.jsonl
Sub-agent transcripts of that session sit in
    ~/.claude/projects/<encoded project path>/<session id>/subagents/*.jsonl

Each line is one event. The ones that matter here:
    {"type": "user", "message": {"role": "user", "content": str | [blocks]}, "timestamp", "cwd", ...}
    {"type": "assistant", "message": {"content": [text | tool_use | thinking blocks]}, ...}
    {"type": "summary", "summary": "<auto title>"}
    {"type": "custom-title", "customTitle": "<title set with /rename>"}
Tool calls (tool_use blocks) carry file paths in their input, which is how we
learn which files a session created, edited or read.
"""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional

from chatsearch.ingest.common import extract_file_mentions, resume_command, file_kind_for_tool, is_machine_cwd, short
from chatsearch.models import Conversation, FileRef, Message

TOOL_TEXT_LIMIT = 2000  # characters of tool output kept for keyword search
WRITE_TEXT_LIMIT = 4000  # characters of written file content kept for keyword search
WRITE_TAIL_WORDS = 2000  # past the limit, up to this many new words of the file are kept (no repeats)
WRITE_TAIL_LABEL = "[further down: "
WRITE_SCAN_CHARS = 1_000_000  # how far into a written file the words past the cut are looked for
WRITE_WORD_MAX = 40  # a "word" longer than this is not kept (a 50 MB run of one letter is not a word)
_WORD = re.compile(r"[^\W_]{3,}", re.UNICODE)

_NOISE_TAG_NAMES = ("command-name", "command-message", "command-args", "local-command-stdout",
                    "local-command-stderr", "system-reminder", "bash-stdout", "bash-stderr")
_NOISE_OPEN = re.compile("<(" + "|".join(_NOISE_TAG_NAMES) + ")>")


# A transcript folder name encodes the working directory with every non-alphanumeric character
# turned into "-": ".../.claude-mem/..." becomes "...--claude-mem-...", and
# "C:\\Users\\<you>\\AppData\\Local\\Temp\\x" becomes "C--Users-<you>-AppData-Local-Temp-x".
# Skipping these folders saves reading them; is_machine_cwd checks each session's real folder too.
_MACHINE_FOLDER_MARKS = ("--claude-mem-", "-appdata-local-temp-")
_MACHINE_FOLDER_STARTS = tuple(p.replace("/", "-") + "-" for p in
                               ("/tmp", "/var/tmp", "/private/tmp", "/var/folders", "/private/var/folders"))


def _is_machine_folder(name: str) -> bool:
    low = name.lower() + "-"
    return any(m in low for m in _MACHINE_FOLDER_MARKS) or low.startswith(_MACHINE_FOLDER_STARTS)


def session_key(path: Path) -> str:
    """Session id for a transcript file, without opening it."""
    if path.parent.name == "subagents":
        return path.parent.parent.name
    return path.stem


def discover(roots: Iterable[Path]) -> Dict[str, List[Path]]:
    """Group every transcript file under the roots by session id.

    Walks with os.walk instead of Path.rglob: rglob follows directory symlinks on
    Python < 3.13 (a symlink loop then lists the same files over and over, which
    duplicated every message), and stops at none of them on 3.13+. Here a symlinked
    folder is followed once, loops are cut, unreadable folders are skipped, and a
    file reached by two routes is counted once.
    """
    groups: Dict[str, List[Path]] = defaultdict(list)
    seen_dirs, seen_files = set(), set()
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(str(root), followlinks=True):
            try:
                st = os.stat(dirpath)
                key = (st.st_dev, st.st_ino) if st.st_ino else os.path.realpath(dirpath)
            except OSError:
                dirnames[:] = []
                continue
            if key in seen_dirs:
                dirnames[:] = []  # symlink loop or a folder already walked via another route
                continue
            seen_dirs.add(key)
            dirnames[:] = [d for d in dirnames if not _is_machine_folder(d)]
            for fn in filenames:
                if not fn.endswith(".jsonl"):
                    continue
                p = Path(dirpath) / fn
                try:
                    if not p.is_file():
                        continue  # dangling symlink, socket, ...
                    real = os.path.realpath(p)
                except OSError:
                    continue
                if real in seen_files:
                    continue
                seen_files.add(real)
                groups[session_key(p)].append(p)
    for files in groups.values():
        # Main transcript first, sub-agents after.
        files.sort(key=lambda p: (p.parent.name == "subagents", str(p)))
    return groups


def written_text(content: str) -> str:
    """A file Claude wrote, as kept for keyword search: the first WRITE_TEXT_LIMIT characters, then
    the words further down that the head does not already have, once each, in order. A word from the
    end of a long file still finds the chat; the snippet stays the head, which is what he saw first."""
    if len(content) <= WRITE_TEXT_LIMIT:
        return content
    head = short(content, WRITE_TEXT_LIMIT)
    seen = {w.lower() for w in _WORD.findall(content[:WRITE_TEXT_LIMIT])}
    tail: List[str] = []
    for mt in _WORD.finditer(content, WRITE_TEXT_LIMIT, WRITE_SCAN_CHARS):  # one word at a time: bounded memory
        w = mt.group()
        k = w.lower()
        if len(w) <= WRITE_WORD_MAX and k not in seen and not (k.isdigit() and len(k) < 4):  # small counts and line numbers say little
            seen.add(k)
            tail.append(w)
            if len(tail) >= WRITE_TAIL_WORDS:
                break
    return head + ("\n" + WRITE_TAIL_LABEL + " ".join(tail) + "]" if tail else "")


def signature(files: List[Path]) -> str:
    parts = []
    for p in files:
        try:
            st = p.stat()
            parts.append(f"{p.name}:{st.st_size}:{int(st.st_mtime)}")
        except OSError:
            continue
    return "|".join(parts)


def _str(value) -> str:
    """The value if it is a string, else "". Transcript fields are not always the type we expect."""
    return value if isinstance(value, str) else ""


def _strip_noise_tags(text: str) -> str:
    """Keep the slash-command name and args, drop terminal noise and system reminders.

    Same result as re.sub(r"<(tag)>(.*?)</\\1>", ...) but linear: the regex rescanned to
    the end of the text for every unclosed tag, which took 30+ s on a 300 KB message.
    """
    out, pos, unclosed = [], 0, set()
    while True:
        m = _NOISE_OPEN.search(text, pos)
        while m and m.group(1) in unclosed:
            m = _NOISE_OPEN.search(text, m.end())
        if not m:
            break
        tag = m.group(1)
        end = text.find(f"</{tag}>", m.end())
        if end < 0:
            unclosed.add(tag)  # no closing tag after here, so none after any later opening either
            out.append(text[pos:m.end()])
            pos = m.end()
            continue
        out.append(text[pos:m.start()])
        if tag in ("command-name", "command-args"):
            out.append(text[m.end():end].strip() + " ")
        pos = end + len(tag) + 3
    out.append(text[pos:])
    return "".join(out)


# A first message that starts with a tag, e.g. <wake reason="..."> or <task-notification>, was written by a
# tool, not typed by you, so it makes a poor title. The next real prompt is used instead.
_MACHINE_PROMPT = re.compile(r"<[A-Za-z][\w-]*(?:\s[^>]*)?>")


def _title_worthy(text: str) -> bool:
    return bool(text) and text != "[image]" and not _MACHINE_PROMPT.match(text)


def _clean_user_text(text: str) -> str:
    if not isinstance(text, str):
        return ""
    text = _strip_noise_tags(text)
    if text.startswith("Caveat: The messages below were generated by the user"):
        return ""
    return text.strip()


def _tool_result_text(content, depth: int = 0) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list) and depth < 5:
        out = []
        for b in content:
            if isinstance(b, dict) and b.get("type") == "text":
                out.append(_str(b.get("text")))
            elif isinstance(b, list):
                out.append(_tool_result_text(b, depth + 1))
        return "\n".join(t for t in out if t)
    return ""


def _describe_tool_use(name: str, inp: dict) -> str:
    """A short searchable line for a tool call, e.g. 'Write C:/x/deck.py' or 'Bash: git push'."""
    if not isinstance(inp, dict):
        return name
    for key in ("file_path", "notebook_path", "path"):
        if inp.get(key):
            return f"{name} {short(str(inp[key]), 500)}"
    if inp.get("command"):
        return f"{name}: {short(str(inp['command']), 300)}"
    if inp.get("pattern"):
        return f"{name}: {inp['pattern']}"
    if inp.get("url"):
        return f"{name}: {inp['url']}"
    if inp.get("query"):
        return f"{name}: {inp['query']}"
    if inp.get("description"):
        return f"{name}: {short(str(inp['description']), 300)}"
    return name


def _decode_line(raw: bytes) -> str:
    """One transcript line as text. Claude Code writes UTF-8; a line that is not valid UTF-8
    (a file saved again by a Windows editor in the old ANSI code page) is read as Windows-1252,
    so accented letters stay letters instead of turning into replacement characters."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    # A line with real UTF-8 letters and one stray byte is UTF-8: only that byte is lost.
    text = raw.decode("utf-8", errors="replace")
    if any(ord(ch) > 127 and ch != "\ufffd" for ch in text):
        return text
    return raw.decode("cp1252", errors="replace")


def _iter_lines(path: Path) -> Iterator[str]:
    with open(path, "rb") as fh:
        head = fh.read(4)
        if head.startswith((b"\xff\xfe", b"\xfe\xff")):
            # UTF-16 with a byte-order mark (PowerShell's Out-File and some editors write this).
            fh.seek(0)
            with open(path, "r", encoding="utf-16", errors="replace") as th:
                yield from th
            return
        # utf-8 byte-order mark: some editors and Windows tools add one; it would make the
        # first line invalid JSON and lose it.
        fh.seek(3 if head.startswith(b"\xef\xbb\xbf") else 0)
        for raw in fh:
            yield _decode_line(raw)


def _iter_events(path: Path) -> Iterator[dict]:
    try:
        for line in _iter_lines(path):
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(ev, dict):
                yield ev
    except (OSError, UnicodeError):
        return


_FILE_ATTACHMENTS = {
    "file": "uploaded", "image": "uploaded", "pdf": "uploaded", "directory": "mentioned",
    "compact_file_reference": "mentioned", "opened_file_in_ide": "read", "selected_lines_in_ide": "read",
    "edited_text_file": "edited", "edited_image_file": "edited", "new_file": "created",
}


def _handle_attachment(ev: dict, add, add_file, sidechain: bool) -> None:
    """Attachments carry @-mentioned files and prompts typed while Claude was busy."""
    a = ev.get("attachment")
    if not isinstance(a, dict):
        return
    atype = _str(a.get("type"))
    ts = _str(ev.get("timestamp"))
    if atype == "queued_command":
        prompt = a.get("prompt")
        if isinstance(prompt, list):
            prompt = "\n".join(_str(b.get("text")) for b in prompt if isinstance(b, dict))
        if isinstance(prompt, str) and prompt.strip():
            text = _clean_user_text(prompt)
            # Notifications from background agents/tasks start with a tag; real typing does not.
            machine = text.startswith("<") or prompt.lstrip().startswith(("<agent-message", "<task-notification"))
            idx = add("tool" if (machine or sidechain) else "user", text, ts)
            if idx >= 0 and not machine:
                for name, full in extract_file_mentions(text):
                    add_file(full, "mentioned", idx)
        return
    path = a.get("filename") or a.get("file_path") or a.get("path")
    if isinstance(path, str) and path and (atype in _FILE_ATTACHMENTS or "file" in atype):
        add_file(path, _FILE_ATTACHMENTS.get(atype, "mentioned"), -1)


def parse_session(session_id: str, files: List[Path]) -> Optional[Conversation]:
    messages: List[Message] = []
    file_refs: List[FileRef] = []
    seen_files = set()
    summary = custom_title = first_prompt = ""
    cwd = branch = ""
    first_ts = last_ts = ""

    names_seen = set()
    seen_uuids = set()  # the same event can sit in two copies of a transcript (moved or copied files)

    def add_file(path_str: str, kind: str, idx: int) -> None:
        if not isinstance(path_str, str) or not path_str or len(path_str) > 500:
            return
        name = Path(path_str.replace("\\", "/")).name or path_str
        key = (path_str, kind)
        if key in seen_files or (kind == "mentioned" and name.lower() in names_seen):
            return
        seen_files.add(key)
        names_seen.add(name.lower())
        file_refs.append(FileRef(name=name, path=path_str, kind=kind, msg_idx=idx))

    def add(role: str, text: str, ts: str) -> int:
        text = text.strip()
        if not text:
            return -1
        messages.append(Message(idx=len(messages), role=role, text=text, ts=ts))
        return len(messages) - 1

    for fpath in files:
        is_subagent = fpath.parent.name == "subagents"
        for ev in _iter_events(fpath):
            uid = ev.get("uuid")
            if isinstance(uid, str) and uid:
                if uid in seen_uuids:
                    continue
                seen_uuids.add(uid)
            etype = ev.get("type")
            if etype == "summary" and _str(ev.get("summary")):
                summary = ev["summary"]  # last summary wins (newest)
                continue
            if etype in ("custom-title", "ai-title", "title"):
                t = ev.get("customTitle") or ev.get("aiTitle") or ev.get("title")
                if isinstance(t, str) and t.strip():
                    custom_title = t.strip()
                continue
            if etype == "attachment":
                _handle_attachment(ev, add, add_file, sidechain=is_subagent or bool(ev.get("isSidechain")))
                continue
            if etype not in ("user", "assistant"):
                continue
            ts = _str(ev.get("timestamp"))
            if ts:
                first_ts = min(first_ts, ts) if first_ts else ts
                last_ts = max(last_ts, ts)
            if not cwd and _str(ev.get("cwd")):
                cwd = ev["cwd"]
            if not branch and _str(ev.get("gitBranch")):
                branch = ev["gitBranch"]
            msg = ev.get("message")
            content = msg.get("content") if isinstance(msg, dict) else None
            sidechain = is_subagent or bool(ev.get("isSidechain"))

            if etype == "user":
                if isinstance(content, str):
                    text = _clean_user_text(content)
                    if ev.get("isMeta") or not text:
                        continue
                    role = "tool" if sidechain else "user"
                    idx = add(role, text, ts)
                    if idx >= 0:
                        if not first_prompt and role == "user" and _title_worthy(text):
                            first_prompt = text
                        for name, full in extract_file_mentions(text):
                            add_file(full, "mentioned", idx)
                    continue
                if isinstance(content, list):
                    user_bits, tool_bits = [], []
                    for b in content:
                        if not isinstance(b, dict):
                            continue
                        if b.get("type") == "text":
                            t = _clean_user_text(b.get("text"))
                            if t:
                                user_bits.append(t)
                        elif b.get("type") == "tool_result":
                            t = _tool_result_text(b.get("content"))
                            if t:
                                tool_bits.append(short(t, TOOL_TEXT_LIMIT))
                        elif b.get("type") == "image":
                            user_bits.append("[image]")
                    if user_bits and not ev.get("isMeta"):
                        text = "\n".join(user_bits)
                        role = "tool" if sidechain else "user"
                        idx = add(role, text, ts)
                        if idx >= 0:
                            if not first_prompt and role == "user" and _title_worthy(text):
                                first_prompt = text
                            for name, full in extract_file_mentions(text):
                                add_file(full, "mentioned", idx)
                    if tool_bits:
                        add("tool", "\n".join(tool_bits), ts)
                continue

            # assistant
            if isinstance(content, str):
                content = [{"type": "text", "text": content}]
            if not isinstance(content, list):
                continue
            texts, tool_lines, written = [], [], []
            pending_files = []
            for b in content:
                if not isinstance(b, dict):
                    continue
                bt = b.get("type")
                if bt == "text":
                    texts.append(_str(b.get("text")))
                elif bt == "tool_use":
                    name = _str(b.get("name")) or "tool"
                    inp = b.get("input") or {}
                    tool_lines.append(_describe_tool_use(name, inp))
                    if isinstance(inp, dict):
                        fp = _str(inp.get("file_path")) or _str(inp.get("notebook_path"))
                        if fp:
                            pending_files.append((fp, file_kind_for_tool(name)))
                        if name == "Write" and inp.get("content"):
                            written.append(f"[{fp}]\n" + written_text(str(inp["content"])))
            role = "tool" if sidechain else "assistant"
            idx = add(role, "\n".join(t for t in texts if t), ts) if texts else -1
            tool_text = "\n".join(tool_lines + written)
            tidx = add("tool", tool_text, ts) if tool_text else -1
            for fp, kind in pending_files:
                add_file(fp, kind, tidx if tidx >= 0 else idx)
            if idx >= 0:
                for name, full in extract_file_mentions("\n".join(t for t in texts if t)):
                    add_file(full, "mentioned", idx)

    if not messages or is_machine_cwd(cwd):
        return None
    title = custom_title or summary or short(first_prompt.replace("\n", " "), 90) or "(untitled session)"
    project = Path(cwd.replace("\\", "/")).name if cwd else ""
    if not project and files:
        project = files[0].parent.name if files[0].parent.name != "subagents" else files[0].parent.parent.parent.name
    resume = resume_command(cwd, session_id)
    if branch == "HEAD":
        branch = ""
    if branch:
        project_label = f"{project} ({branch})" if project else branch
    else:
        project_label = project
    return Conversation(
        id=f"cc:{session_id}",
        source="claude-code",
        title=title,
        created_at=first_ts,
        updated_at=last_ts,
        project=project_label,
        cwd=cwd,
        resume_cmd=resume,
        sig=signature(files),
        messages=messages,
        files=file_refs,
        origin=str(files[0]) if files else None,
    )
