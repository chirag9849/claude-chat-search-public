"""Read a claude.ai data export.

Claude.ai (web, desktop app and mobile share the same account history) can
export everything from Settings > Privacy > Export data. You get an email with
a .zip that contains:
    conversations.json  - list of chats with every message
    projects.json       - projects and their uploaded knowledge files
    users.json

A conversation looks like:
    {"uuid", "name", "summary", "created_at", "updated_at",
     "chat_messages": [{"uuid", "sender": "human"|"assistant", "text", "created_at",
                        "content": [{"type": "text", "text"} | {"type": "tool_use", "name", "input"} | ...],
                        "attachments": [{"file_name", "file_type", "extracted_content"}],
                        "files": [{"file_name"}]}]}
Artifacts and created files show up as tool_use blocks (e.g. name "artifacts"
with input.title, or "create_file" with input.path).
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
import zlib
from pathlib import Path, PurePath
from typing import Iterator, List, Optional, Union

from chatsearch.ingest.common import extract_file_mentions, file_kind_for_tool, short
from chatsearch.models import Conversation, FileRef, Message

ATTACHMENT_TEXT_LIMIT = 6000
TOOL_TEXT_LIMIT = 2000
ARTIFACT_TEXT_LIMIT = 6000
PROJECT_DOC_LIMIT = 20000


def _as_list(data, key: str) -> list:
    """conversations.json / projects.json should hold a list; accept {"<key>": [...]} or one object too."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        inner = data.get(key)
        if isinstance(inner, list):
            return inner
        if data.get("uuid"):
            return [data]
    return []


# The export's JSON is read whole, so a zip member that unpacks to gigabytes (a zip bomb left in
# Downloads, which is scanned on every refresh) would use that much memory. Real exports compress
# about 5-15 times; refuse a member far bigger than any real export or packed far tighter than JSON.
MAX_JSON_BYTES = 2 * 1024 ** 3
MAX_RATIO = 200


def _check_member(info: "zipfile.ZipInfo") -> None:
    if info.file_size > MAX_JSON_BYTES or (
            info.file_size > 50 * 1024 ** 2 and info.file_size > MAX_RATIO * max(1, info.compress_size)):
        raise ValueError(f"{info.filename} would unpack to {info.file_size // 1024 ** 2} MB, which is not a "
                         "real Claude export; skipped")


def _load_json_members(path: Path) -> dict:
    """Return {"conversations": [...], "projects": [...]} from a zip, a folder or a json file.

    Raises ValueError with a plain message when the file is not a readable export.
    """
    out = {"conversations": [], "projects": []}
    path = Path(path)
    try:
        if path.is_dir():
            for name in ("conversations", "projects"):
                f = path / f"{name}.json"
                if f.exists():
                    out[name] = _as_list(json.loads(f.read_text(encoding="utf-8-sig")), name)
            return out
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as zf:
                found = {}
                for member in zf.namelist():
                    base = PurePath(member).name
                    if base in ("conversations.json", "projects.json"):
                        # The copy nearest the top of the zip wins (an export re-zipped inside a folder).
                        depth = member.count("/")
                        if base not in found or depth < found[base][0]:
                            found[base] = (depth, member)
                for base, (_, member) in found.items():
                    _check_member(zf.getinfo(member))
                    with zf.open(member) as fh:
                        out[base[:-5]] = _as_list(json.load(io.TextIOWrapper(fh, encoding="utf-8-sig")), base[:-5])
            return out
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, UnicodeDecodeError, zipfile.BadZipFile, EOFError, zlib.error, NotImplementedError,
            RuntimeError) as exc:  # RuntimeError: password-protected zip
        raise ValueError(f"not a readable Claude export (.zip, folder or conversations.json): {exc}") from exc
    if isinstance(data, list) and data and isinstance(data[0], dict) and "docs" in data[0]:
        out["projects"] = data
    else:
        out["conversations"] = _as_list(data, "conversations")
    return out


def _text(value) -> str:
    """The value if it is a string, else "". Export fields are not always the type we expect."""
    return value if isinstance(value, str) else ""


def _block_text(b: dict, files: list, idx_holder: list) -> str:
    bt = b.get("type")
    if bt == "text":
        return _text(b.get("text"))
    if bt == "tool_use":
        name = _text(b.get("name")) or "tool"
        inp = b.get("input") or {}
        if not isinstance(inp, dict):
            return name
        lines = []
        if name == "artifacts" or "artifact" in name:
            title = _text(inp.get("title")) or _text(inp.get("id"))
            if title:
                files.append(("artifact", title, _text(inp.get("id")) or title))
                lines.append(f"[artifact] {title}")
            if inp.get("content"):
                lines.append(short(str(inp["content"]), ARTIFACT_TEXT_LIMIT))
            return "\n".join(lines)
        for key in ("path", "file_path", "filename", "file_name"):
            if isinstance(inp.get(key), str) and inp[key]:
                p = inp[key]
                files.append((file_kind_for_tool(name), PurePath(p.replace("\\", "/")).name, p))
                lines.append(f"{name} {p}")
                break
        else:
            if inp.get("command"):
                lines.append(f"{name}: {short(str(inp['command']), 300)}")
            elif inp.get("query"):
                lines.append(f"{name}: {inp['query']}")
            elif inp.get("url"):
                lines.append(f"{name}: {inp['url']}")
            else:
                lines.append(name)
        for key in ("file_text", "content", "new_str"):
            if inp.get(key) and isinstance(inp[key], str):
                lines.append(short(inp[key], ARTIFACT_TEXT_LIMIT))
                break
        return "\n".join(lines)
    if bt == "tool_result":
        c = b.get("content")
        if isinstance(c, list):
            c = "\n".join(_text(x.get("text")) for x in c if isinstance(x, dict) and x.get("type") == "text")
        return short(c, TOOL_TEXT_LIMIT) if isinstance(c, str) else ""
    return ""  # thinking blocks and anything unknown are skipped


def parse_conversation(c: dict) -> Optional[Conversation]:
    cid = c.get("uuid")
    if not isinstance(cid, (str, int)) or isinstance(cid, bool) or not str(cid).strip():
        return None
    msgs: List[Message] = []
    refs: List[FileRef] = []
    seen = set()

    def add_file(kind: str, name: str, path: str, idx: int) -> None:
        name = (name or "").strip()
        if not name:
            return
        key = (name.lower(), kind)
        if key in seen:
            return
        seen.add(key)
        refs.append(FileRef(name=name, path=path or name, kind=kind, msg_idx=idx))

    chat_messages = c.get("chat_messages")
    for m in chat_messages if isinstance(chat_messages, list) else []:
        if not isinstance(m, dict):
            continue
        role = "user" if m.get("sender") in ("human", "user") else "assistant"
        ts = _text(m.get("created_at"))
        content = m.get("content")
        tool_files: list = []
        if isinstance(content, list) and content:
            parts, tool_parts = [], []
            for b in content:
                if not isinstance(b, dict):
                    continue
                t = _block_text(b, tool_files, [])
                if not t:
                    continue
                (parts if b.get("type") == "text" else tool_parts).append(t)
            text = "\n".join(parts)
            tool_text = "\n".join(tool_parts)
            if not text.strip():
                # Only block types we do not read (new or unknown): the plain "text" field
                # still holds what was said.
                text = _text(m.get("text"))
        else:
            text = _text(m.get("text"))
            tool_text = ""
        # Uploaded files: names plus the text Claude extracted from them.
        att_texts = []
        uploads = []
        attachments, files = m.get("attachments"), m.get("files")
        for a in attachments if isinstance(attachments, list) else []:
            if isinstance(a, dict) and _text(a.get("file_name")):
                uploads.append(a["file_name"])
                if _text(a.get("extracted_content")):
                    att_texts.append(f"[{a['file_name']}]\n" + short(a["extracted_content"], ATTACHMENT_TEXT_LIMIT))
        for f in files if isinstance(files, list) else []:
            if isinstance(f, dict) and _text(f.get("file_name")):
                uploads.append(f["file_name"])
        if uploads:
            text = (text + "\n" if text else "") + "Attached: " + ", ".join(dict.fromkeys(uploads))
        idx = -1
        if text.strip():
            msgs.append(Message(idx=len(msgs), role=role, text=text.strip(), ts=ts))
            idx = len(msgs) - 1
            kind = "uploaded" if role == "user" else "created"
            for u in uploads:
                add_file(kind, u, u, idx)
            for name, full in extract_file_mentions(text):
                add_file("mentioned", name, full, idx)
        extra = "\n".join(x for x in (tool_text, "\n".join(att_texts)) if x)
        if extra.strip():
            msgs.append(Message(idx=len(msgs), role="tool", text=extra.strip(), ts=ts))
            tidx = len(msgs) - 1
            for kind, name, path in tool_files:
                add_file(kind, name, path, tidx)

    if not msgs:
        return None
    title = _text(c.get("name")).strip()
    if not title:
        first = next((m.text for m in msgs if m.role == "user"), "")
        title = short(first.replace("\n", " "), 90) or "(untitled chat)"
    if _text(c.get("summary")).strip():
        msgs.insert(0, Message(idx=0, role="tool", text="Summary: " + c["summary"], ts=_text(c.get("created_at"))))
        for i, m in enumerate(msgs):
            m.idx = i
        for r in refs:
            if r.msg_idx >= 0:
                r.msg_idx += 1
    sig = _text(c.get("updated_at")) or hashlib.sha1(json.dumps(c, sort_keys=True, default=str).encode()).hexdigest()
    return Conversation(
        id=f"web:{cid}",
        source="claude.ai",
        title=title,
        created_at=_text(c.get("created_at")),
        updated_at=_text(c.get("updated_at")) or _text(c.get("created_at")),
        project=_text(c["project"].get("name")) if isinstance(c.get("project"), dict) else "",
        url=f"https://claude.ai/chat/{cid}",
        sig=f"{sig}:{len(msgs)}",
        messages=msgs,
        files=refs,
    )


def parse_project(p: dict) -> Optional[Conversation]:
    """Index a claude.ai project's description and knowledge files as one searchable item."""
    pid = p.get("uuid")
    if not isinstance(pid, (str, int)) or isinstance(pid, bool) or not str(pid).strip():
        return None
    msgs: List[Message] = []
    refs: List[FileRef] = []
    head = "\n".join(x for x in (_text(p.get("description")), _text(p.get("prompt_template"))) if x)
    if head.strip():
        msgs.append(Message(idx=0, role="user", text=head.strip(), ts=_text(p.get("created_at"))))
    docs = p.get("docs")
    for d in docs if isinstance(docs, list) else []:
        if not isinstance(d, dict):
            continue
        name = _text(d.get("filename")) or "document"
        msgs.append(Message(idx=len(msgs), role="tool", text=f"[{name}]\n" + short(_text(d.get("content")), PROJECT_DOC_LIMIT), ts=_text(d.get("created_at"))))
        refs.append(FileRef(name=name, path=name, kind="project_doc", msg_idx=len(msgs) - 1))
    if not msgs:
        return None
    return Conversation(
        id=f"proj:{pid}",
        source="claude.ai-project",
        title="Project: " + (_text(p.get("name")) or "(unnamed)"),
        created_at=_text(p.get("created_at")),
        updated_at=_text(p.get("updated_at")) or _text(p.get("created_at")),
        project=_text(p.get("name")),
        url=f"https://claude.ai/project/{pid}",
        sig=f"{_text(p.get('updated_at'))}:{len(msgs)}",
        messages=msgs,
        files=refs,
    )


def iter_export(path: Union[str, Path]) -> Iterator[Conversation]:
    data = _load_json_members(Path(path))
    for c in data["conversations"]:
        if isinstance(c, dict):
            conv = parse_conversation(c)
            if conv:
                conv.origin = str(path)
                yield conv
    for p in data["projects"]:
        if isinstance(p, dict):
            conv = parse_project(p)
            if conv:
                conv.origin = str(path)
                yield conv


def find_exports(folder: Path) -> List[Path]:
    """Claude export zips in a folder (e.g. Downloads), newest first."""
    if not folder.is_dir():
        return []
    found = []
    for p in folder.glob("*.zip"):
        try:
            with zipfile.ZipFile(p) as zf:
                if any(PurePath(n).name == "conversations.json" for n in zf.namelist()):
                    found.append(p)
        except (zipfile.BadZipFile, OSError):
            continue
    return sorted(found, key=_mtime, reverse=True)


def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0
