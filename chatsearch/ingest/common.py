"""Helpers shared by the ingesters."""

from __future__ import annotations

import os
import re
import shlex
from pathlib import PurePath
from typing import List, Tuple

# File types people tend to search for. Kept explicit so that "e.g.", "v1.2" or
# code like "console.log" / "threading.Lock" are not mistaken for files.
_EXTS = (
    "pdf docx doc xlsx xlsm xls csv tsv pptx ppt txt md markdown rtf odt "
    "png jpg jpeg gif webp svg heic bmp ico mp3 wav m4a mp4 mov webm "
    "py ipynb js jsx ts tsx mjs cjs html htm css scss json jsonl yaml yml toml ini cfg "
    "sql sh bash ps1 bat cmd java kt go rs rb php c h cpp hpp cs swift dart lua vue svelte "
    "xml zip tar gz 7z rar gradle tex bib epub"
).split()
_EXT_RE = "|".join(sorted(_EXTS, key=len, reverse=True))
# Every repetition is bounded. Unbounded ones made matching quadratic on long texts
# with many path-like starts (" /x /x /x ...", "(1) (2) (3) ..."): a 60 KB message took 18 s.
_NAME = r"[\w()&+@-](?:[\w.()&+@-]| \(\d+\)){0,160}"  # allows "prep (1).pdf"
_NAME_SPACED = r"[\w()&+@'-][\w .()&+@',-]{0,160}?"  # inside absolute paths names may contain spaces
_END = r"\.(?:" + _EXT_RE + r")(?![\w(-])"
# 1) Absolute paths (C:\..., ~/..., /...): folder names may contain spaces.
_ABS_RE = re.compile(
    r"(?<![\w/\\.:-])((?:[A-Za-z]:[\\/]|~[\\/]|/)(?:[\w .()&+@'-]{1,160}[\\/]){0,40}?" + _NAME_SPACED + _END + r")", re.I)
# 2) Relative paths and bare names (src/app.py, deck.pptx): no spaces allowed.
_REL_RE = re.compile(r"(?<![\w/\\.:-])((?:\.{1,2}[\\/])?(?:" + _NAME + r"[\\/]){0,40}" + _NAME + _END + r")", re.I)


def short(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + " …"


def extract_file_mentions(text: str, limit: int = 50) -> List[Tuple[str, str]]:
    """Return (name, path_as_written) for file names mentioned in free text."""
    out, seen = [], set()
    if not text:
        return out
    text = text[:200_000]
    spans = []
    for rx in (_ABS_RE, _REL_RE):
        for m in rx.finditer(text):
            s, e = m.span(1)
            if any(s < pe and e > ps for ps, pe in spans):
                continue  # already covered by an absolute path
            before = text[max(0, s - 12):s].lower()
            if "://" in before or before.endswith(("www.", "@")):
                continue  # URLs and e-mail addresses
            spans.append((s, e))
            full = m.group(1).strip()
            name = PurePath(full.replace("\\", "/")).name
            if not name or "." not in name.strip("."):
                continue
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append((name, full))
            if len(out) >= limit:
                return out
    return out


def file_kind_for_tool(tool_name: str) -> str:
    n = tool_name.lower()
    if n in ("write", "create_file", "create"):
        return "created"
    if n in ("edit", "multiedit", "notebookedit", "str_replace", "str_replace_based_edit_tool", "str_replace_editor"):
        return "edited"
    if n in ("read", "view"):
        return "read"
    return "mentioned"


# Sessions that tools run in the background for their own use, not chats you had. They crowd real
# chats out of the results, so they are left out of the index:
# - the claude-mem plugin's "observer" sessions, which summarise your other sessions (~/.claude-mem);
# - anything run in the system temp folder, where tools that call `claude -p` make throwaway folders
#   (for example a script that runs a fresh session per task). Only the standard temp locations count, by
#   full folder name, so a folder of your own such as "D:\My Temp" is never matched.
_MACHINE_DIR_PARTS = (".claude-mem",)
_TEMP_PREFIXES = ("/tmp", "/var/tmp", "/private/tmp", "/var/folders", "/private/var/folders")


def is_machine_cwd(cwd: str) -> bool:
    """True if a session ran in a background tool's own folder or in the system temp folder."""
    if not isinstance(cwd, str) or not cwd.strip():
        return False
    norm = re.sub(r"[\\/]+", "/", cwd.strip()).rstrip("/").lower()
    parts = norm.split("/")
    if any(m in parts for m in _MACHINE_DIR_PARTS):
        return True
    if any(parts[i:i + 3] == ["appdata", "local", "temp"] for i in range(len(parts) - 2)):
        return True  # Windows: C:\Users\<you>\AppData\Local\Temp
    return any(norm == p or norm.startswith(p + "/") for p in _TEMP_PREFIXES)


# ---- shell commands shown to the user (resume / open folder) ------------------------------
# The folder and the session id come from files on disk, so they may hold shell characters. A command
# is only built from values that cannot run anything when it is pasted into a shell.
# A session id must not start with "-": "claude --resume --some-flag" would pass a flag, not an id.
SAFE_SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# Inside double quotes, cmd.exe still expands %VAR%, and PowerShell
# expands $var and backtick escapes; a '"' would end the quotes, and so would the curly quotes
# \u201c \u201d \u201e, which PowerShell reads as '"'. Such folders get no "cd" part.
_WIN_UNSAFE = set('"%$`\u201c\u201d\u201e')


# PowerShell reads these four as single quotes; inside '...' each one is doubled to stand for itself.
_PS_QUOTES = "'\u2018\u2019\u201a\u201b"
CMD_LABEL = "cmd: "
PS_LABEL = "PowerShell: "


def _is_windows_path(path: str) -> bool:
    return os.name == "nt" or bool(re.match(r"[A-Za-z]:[\\/]|\\\\", path))


def _ps_quote(path: str) -> str:
    return "'" + "".join(ch * 2 if ch in _PS_QUOTES else ch for ch in path) + "'"


def _win_cd(path: str) -> tuple:
    """(cmd part, PowerShell part) that go into the folder, or None when it cannot be quoted safely.
    cmd needs "/d" to change drive (plain "cd" exits 0 and stays on C:) and cannot cd into a UNC folder
    (pushd maps it to a drive letter); Windows PowerShell 5.1 has no "&&", so its line uses ";"."""
    if any(ch in _WIN_UNSAFE for ch in path):
        return None
    cmd_cd = f'pushd "{path}"' if path.startswith("\\\\") else f'cd /d "{path}"'
    return cmd_cd, f"Set-Location -LiteralPath {_ps_quote(path)}"


def shell_cd(path: str, windows: bool = None) -> str:
    """The command that goes into the folder, quoted for the user's shell, or "" when the path cannot be
    quoted safely. A Windows folder gives two labelled lines (cmd and PowerShell); a POSIX folder one."""
    # Control characters, and the Unicode line and paragraph separators (U+0085, U+2028, U+2029), would
    # split the command into several lines where it is shown.
    if not path or any(ord(ch) < 32 or 127 <= ord(ch) <= 159 or ch in "\u2028\u2029" for ch in path):
        return ""
    if windows is None:  # a Windows path (an index of Windows sessions) keeps Windows quoting
        windows = _is_windows_path(path)
    if windows:
        w = _win_cd(path)
        return f"{CMD_LABEL}{w[0]}\n{PS_LABEL}{w[1]}" if w else ""
    if "\\" in path:
        return ""  # fish reads \\ and \' inside single quotes, so shlex quoting is not safe there
    # "cd -P" would read a folder named "-P" as an option; "--" ends the options (only needed then).
    return ("cd -- " if path.startswith("-") else "cd ") + shlex.quote(path)


def resume_command(cwd: str, session_id: str, windows: bool = None) -> str:
    """'cd <folder> && claude --resume <id>', or less when a part is not safe to paste. For a Windows
    folder: a cmd line and a PowerShell line, one under the other."""
    if not SAFE_SESSION_ID.fullmatch(session_id or ""):
        return shell_cd(cwd, windows)
    cmd = f"claude --resume {session_id}"
    if not cwd or any(ord(ch) < 32 or 127 <= ord(ch) <= 159 or ch in "\u2028\u2029" for ch in cwd):
        return cmd
    if windows is None:
        windows = _is_windows_path(cwd)
    if windows:
        w = _win_cd(cwd)
        return f"{CMD_LABEL}{w[0]} && {cmd}\n{PS_LABEL}{w[1]}; {cmd}" if w else cmd
    cd = shell_cd(cwd, False)
    return f"{cd} && {cmd}" if cd else cmd


def command_lines(cmd: str) -> list:
    """[(label, command)] of a stored resume / folder command: one entry, or cmd and PowerShell."""
    out = []
    for line in str(cmd or "").split("\n"):
        for lab in (CMD_LABEL, PS_LABEL):
            if line.startswith(lab):
                out.append((lab.rstrip(": "), line[len(lab):]))
                break
        else:
            out.append(("", line))
    return out


def checked_resume(cmd: str, cwd: str, conv_id: str, windows: bool = None) -> str:
    """The stored command, rebuilt with today's quoting (an index made by an older version kept it raw)."""
    if not cmd:
        return cmd or ""
    if "--resume" in cmd and (conv_id or "").startswith("cc:"):
        return resume_command(cwd or "", conv_id[3:], windows)
    return shell_cd(cwd or "", windows)
