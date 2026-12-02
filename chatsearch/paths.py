"""Default locations for the index and for chat data on Windows, macOS and Linux."""

from __future__ import annotations

import os
from pathlib import Path


def data_dir() -> Path:
    """Where the index and settings live. Override with CHATSEARCH_HOME."""
    env = os.environ.get("CHATSEARCH_HOME")
    d = Path(env).expanduser() if env else Path.home() / ".chatsearch"
    d.mkdir(parents=True, exist_ok=True)
    return d


def db_path() -> Path:
    return data_dir() / "index.db"


def config_path() -> Path:
    return data_dir() / "config.json"


def claude_code_dirs() -> list[Path]:
    """Folders that hold Claude Code session transcripts (*.jsonl).

    Claude Code (terminal, VS Code, and the Code tab of the desktop app) writes
    every session to <config dir>/projects/<encoded project path>/<session id>.jsonl.
    The config dir is ~/.claude unless CLAUDE_CONFIG_DIR is set.
    """
    candidates = []
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    if env:
        candidates.append(Path(env).expanduser() / "projects")
    candidates.append(Path.home() / ".claude" / "projects")
    candidates.append(Path.home() / ".config" / "claude" / "projects")
    candidates += desktop_agent_session_dirs()
    seen, out = set(), []
    for c in candidates:
        try:
            key = c.resolve()
        except OSError:
            key = c
        if key not in seen and c.is_dir():
            seen.add(key)
            out.append(c)
    return out


def _desktop_app_dirs() -> list[Path]:
    """Data folders of the Claude desktop app (standard and third-party builds)."""
    home = Path.home()
    out = []
    for env in ("APPDATA", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            out += [Path(base) / "Claude", Path(base) / "Claude-3p"]
    out += [home / "Library" / "Application Support" / "Claude",
            home / "Library" / "Application Support" / "Claude-3p",
            home / ".config" / "Claude", home / ".config" / "Claude-3p"]
    return out


def desktop_agent_session_dirs() -> list[Path]:
    """Transcript folders of the desktop app's agent (Cowork) sessions.

    Each session lives under <app data>/local-agent-mode-sessions/... and keeps a
    Claude Code style transcript in a nested .claude/projects folder. Only those
    nested folders are returned, so other files in the session folders
    (audit logs, uploads) are never read as chats.
    """
    found = []
    for app in _desktop_app_dirs():
        root = app / "local-agent-mode-sessions"
        if not root.is_dir():
            continue
        try:
            for dirpath, dirnames, _ in os.walk(root):
                if Path(dirpath).name == "projects" and Path(dirpath).parent.name == ".claude":
                    found.append(Path(dirpath))
                    dirnames[:] = []  # the reader walks inside it
                if len(found) > 5000:
                    break
        except OSError:
            continue
    return found


def downloads_dir() -> Path:
    """The Downloads folder, also when it was moved (Windows folder properties, OneDrive,
    a non-English Linux desktop where it may be ~/Téléchargements)."""
    default = Path.home() / "Downloads"
    try:
        found = _windows_downloads() if os.name == "nt" else _xdg_downloads()
    except Exception:  # registry or config unreadable: fall back to the usual place
        found = None
    return found if found and found.is_dir() else default


def _windows_downloads():
    import winreg  # type: ignore

    key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
        value, _ = winreg.QueryValueEx(k, "{374DE290-123F-4565-9164-39C4925E467B}")
    return Path(os.path.expandvars(value)) if value else None


def _xdg_downloads():
    """XDG_DOWNLOAD_DIR from ~/.config/user-dirs.dirs (Linux desktops)."""
    home = Path.home()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    # Only trust XDG_CONFIG_HOME inside this home, so a changed HOME (tests, sudo) is respected.
    base = Path(xdg) if xdg and str(Path(xdg)).startswith(str(home)) else home / ".config"
    cfg = base / "user-dirs.dirs"
    if not cfg.is_file():
        return None
    for line in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line.startswith("XDG_DOWNLOAD_DIR="):
            value = line.split("=", 1)[1].strip().strip('"')
            value = value.replace("$HOME", str(home))
            return Path(value) if value and value != str(home) else None
    return None
