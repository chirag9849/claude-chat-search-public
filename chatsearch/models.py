"""Plain data classes shared by the ingesters, the index and the search layer."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class FileRef:
    """A file that a chat touched: uploaded, created, edited, read or mentioned."""

    name: str  # base name, e.g. "deck.pptx"
    path: str = ""  # full path when known
    kind: str = "mentioned"  # uploaded | created | edited | read | artifact | mentioned | project_doc
    msg_idx: int = -1  # message the file appears in (-1 = whole chat)


@dataclass
class Message:
    idx: int
    role: str  # user | assistant | tool
    text: str
    ts: str = ""  # ISO 8601


@dataclass
class Conversation:
    id: str
    source: str  # "claude.ai" | "claude-code" | "claude.ai-project"
    title: str
    created_at: str = ""
    updated_at: str = ""
    project: str = ""  # Claude Code: project folder name. claude.ai: project name if known
    cwd: str = ""  # Claude Code working directory
    url: str = ""  # link to open the chat in a browser
    resume_cmd: str = ""  # command to reopen a Claude Code session
    sig: str = ""  # change signature, used to skip unchanged chats on re-index
    messages: List[Message] = field(default_factory=list)
    files: List[FileRef] = field(default_factory=list)
    origin: Optional[str] = None  # file this chat was read from
