"""Command line: `chatsearch <command>`. Run `chatsearch --help` for the list."""

from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
import textwrap
from pathlib import Path

from chatsearch import indexer, paths, semantic
from chatsearch.ingest.common import command_lines
from chatsearch.search import HL_END, HL_START, find_files, search
from chatsearch.store import Store


def _hl(text: str, color: bool) -> str:
    if color:
        return text.replace(HL_START, "\033[1;33m").replace(HL_END, "\033[0m")
    return text.replace(HL_START, "[").replace(HL_END, "]")


# Chat text can hold terminal escape sequences (clear screen, set title, write the clipboard).
# Every chat-derived value is printed through _t, which drops control characters; the
# HL_START / HL_END highlight markers survive until _hl turns them into colour.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


# A one-line field (title, project, path, id, date) with a line break in it would print a line that looks
# like the tool's own ("open: ...", "id: ..."). Only message text (lines=True) keeps its line breaks.
_BREAKS = re.compile(r"[\n\r\t\u2028\u2029]")


def _open_text(url, cmd, pad: str) -> str:
    """The 'open:' text: the chat's link, or the command (a Windows folder: a cmd line and a PowerShell line)."""
    if url:
        return _t(url)
    lines = command_lines(cmd)
    if len(lines) == 1 and not lines[0][0]:
        return _t(cmd)
    return ("\n" + pad).join(f"{lab or 'shell'}: {_t(c)}" for lab, c in lines)


def _t(value, keep_marks: bool = False, lines: bool = False) -> str:
    text = "" if value is None else str(value)
    if not lines:
        text = _BREAKS.sub(" ", text)
    if keep_marks:
        return _CONTROL.sub(lambda m: m.group(0) if m.group(0) in (HL_START, HL_END) else "", text)
    return _CONTROL.sub("", text)


def _use_color() -> bool:
    if os.environ.get("NO_COLOR") or not sys.stdout.isatty():
        return False
    if os.name == "nt":
        os.system("")  # enables ANSI colours in Windows 10+ consoles
    return True


def _prompts_only(c: dict) -> bool:
    """A Claude Code session rebuilt from prompt history: it cannot be resumed."""
    return c.get("source") == "claude-code" and "--resume" not in (c.get("resume_cmd") or "")


def _date(s: str) -> str:
    return _t((s or "")[:10])  # dates come from the chat files too


def cmd_index(args) -> None:
    store = Store()
    exports = [Path(p) for p in (args.export or [])]
    for e in exports:
        indexer.add_export(e)
    # The log names export files and chat ids from disk: printed without control characters.
    indexer.run(store, exports=exports, scan_downloads=not args.no_downloads, log=lambda line: print(_t(line)))
    if args.no_semantic:
        pass
    elif semantic.setting() == "off":
        print("Meaning search is switched off (chatsearch meaning on turns it back on).")
    elif semantic.available():
        semantic.update(store, model_name=args.model or semantic.DEFAULT_MODEL)
    else:
        print('Meaning search is off. Turn it on with:  pip install -e ".[semantic]" in the folder you cloned, then run index again.')
    s = store.stats()
    print(f"Index ready: {s['conversations']} chats, {s['messages']} messages, {s['files']} file names. ({s['db_path']})")
    if s["conversations"] == 0:
        print(_NO_CHATS_HELP.format(dirs=", ".join(str(d) for d in paths.claude_code_dirs()) or "none found"))


_NO_CHATS_HELP = (
    "No chats were found, so there is nothing to search yet.\n"
    "  Claude Code: sessions are read from ~/.claude/projects (folders found here: {dirs}).\n"
    "    If Claude Code keeps them elsewhere, set CLAUDE_CONFIG_DIR, or list the folder under\n"
    "    \"claude_code_dirs\" in config.json in the data folder.\n"
    "  claude.ai: export your data (Settings > Privacy > Export data), then run\n"
    "    chatsearch add-export <the zip>")


def cmd_add_export(args) -> None:
    p = Path(args.path).expanduser()
    if not p.exists():
        sys.exit(f"Not found: {p}")
    from chatsearch.ingest import claude_web

    try:
        found = claude_web._load_json_members(p)
    except Exception as exc:
        sys.exit(f"{p.name} is not a Claude export: {exc}")
    if not found.get("conversations") and not found.get("projects"):
        sys.exit(f"{p.name} is not a Claude export: it has no conversations.json. "
                 "Get one from claude.ai > Settings > Privacy > Export data.")
    indexer.add_export(p)
    store = Store()
    indexer.index_export(store, p)
    if semantic.enabled() and not args.no_semantic:
        semantic.update(store)
    print("Saved. This export will be re-read on every `chatsearch index`.")


def cmd_search(args) -> None:
    store = Store()
    color = _use_color()
    res = search(store, " ".join(args.query), mode=args.mode, sources=args.source, after=args.after or "",
                 before=args.before or "", project=args.project or "", limit=args.n)
    for n in res.get("notices", []):
        print(n)
    if not res["results"]:
        if store.stats()["conversations"] == 0:
            print("Nothing is indexed yet. Run `chatsearch index` first.")
        else:
            print("No matches.")
        return
    print(f"{res['total']} matching chats (using: {', '.join(res['modes_used'])})")
    if res.get("corrections"):
        print("also searched: " + ", ".join(f"{a} -> {b}" for a, b in res["corrections"].items()))
    print()
    for i, r in enumerate(res["results"], 1):
        src = {"claude-code": "Code", "claude.ai": "Web", "claude.ai-project": "Project"}.get(r["source"], r["source"])
        head = f"{i:>2}. {_t(r['title'])}"
        print(("\033[1m" + head + "\033[0m") if color else head)
        meta = f"    {src} | {_date(r.get('updated_at') or r.get('created_at'))}"
        if _prompts_only(r):
            meta += " | prompts only"
        if r.get("project"):
            meta += f" | {_t(r['project'])}"
        if r.get("why"):
            meta += f" | matched: {', '.join(r['why'])}"
        print(meta)
        if r.get("why_text"):
            print(f"    why: {_t(r['why_text'])}")
        for f in r.get("matched_files", [])[:4]:
            print(f"    file ({_t(f['kind'])}): {_t(f['path'] or f['name'])}")
        for s in r.get("snippets", [])[:2]:
            line = " ".join(_t(s["text"], keep_marks=True).split())
            print("    " + _hl(textwrap.shorten(line, 220, placeholder=" ...") if HL_START not in line else line[:260], color))
        print(f"    open: {_open_text(r.get('url'), r.get('resume_cmd'), '          ')}")
        print(f"    id:   {_t(r['id'])}\n")


def cmd_files(args) -> None:
    store = Store()
    rows = find_files(store, args.name, limit=args.n)
    if not rows:
        print("No files with that name.")
        return
    for r in rows:
        print(f"{_t(r['name'])}  [{_t(r['kind'])}]  {_date(r['updated_at'])}")
        print(f"    in: {_t(r['title'])}  ({r['source']})")
        if r["path"] and r["path"] != r["name"]:
            print(f"    path: {_t(r['path'])}")
        print(f"    open: {_open_text(r['url'], r['resume_cmd'], '          ')}\n")


def cmd_show(args) -> None:
    store = Store()
    cid = args.id
    c = store.conversation(cid)
    if not c:
        for prefix in ("cc:", "web:", "proj:"):
            c = store.conversation(prefix + cid)
            if c:
                break
    if not c:
        sys.exit("No chat with that id. Use the id printed by `chatsearch search`.")
    print(f"# {_t(c['title'])}\n{c['source']} | {_date(c['created_at'])} -> {_date(c['updated_at'])}")
    print(f"open: {_open_text(c['url'], c['resume_cmd'], '      ')}\n")
    if _prompts_only(c):
        print("Claude Code deleted this session's full transcript. Only the prompts you typed were kept,\n"
              "recovered from your prompt history.\n")
    for m in c["messages"]:
        if m["role"] == "tool" and not args.tools:
            continue
        who = {"user": "You", "assistant": "Claude", "tool": "Tool"}.get(m["role"], m["role"])
        text = m["text"] if args.full else textwrap.shorten(" ".join(m["text"].split()), 600, placeholder=" ...")
        print(f"[{who}] {_t(text, lines=True)}\n")


def cmd_stats(args) -> None:
    s = Store().stats()
    names = {"claude-code": "Claude Code", "claude.ai": "Claude.ai", "claude.ai-project": "Claude.ai projects"}
    for k, v in s.items():
        if isinstance(v, dict):
            v = ", ".join(f"{names.get(a, a)} {b}" for a, b in v.items()) or "none"
        print(f"{k:>16}: {_t(v)}")
    state = "installed" if semantic.available() else "not installed"
    print(f"{'meaning search':>16}: {state}, setting {semantic.setting()}")


def cmd_meaning(args) -> None:
    """Show or change the one switch for meaning search (config.json "meaning")."""
    if args.value:
        cfg = indexer.load_config()
        cfg["meaning"] = args.value
        indexer.save_config(cfg)
    env = (os.environ.get("CHATSEARCH_MEANING") or "").strip().lower()
    print(f"Meaning search setting: {semantic.setting()}" + (" (from CHATSEARCH_MEANING)" if env in semantic.SETTINGS else ""))
    if semantic.enabled():
        print("Meaning search is on. It is used from the next search; `chatsearch index` embeds any chats not done yet.")
    elif semantic.setting() == "off":
        print("Meaning search is off: words, titles, projects and file names only. Stored vectors are kept.")
    else:
        print('Meaning search is not installed. To add it: pip install -e ".[semantic]" in the folder you cloned.')


# The search page's port: the same as chatsearch.web.server.DEFAULT_PORT (kept here so the CLI starts without
# loading the web server). Not 8765: that is Relay's server port.
DEFAULT_PORT = 8740


def _already_running(host: str, port: int) -> bool:
    """True if a Chat Search page is already being served at host:port."""
    import json
    import urllib.request

    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/stats", timeout=1.5) as r:
            return "conversations" in json.loads(r.read().decode("utf-8"))
    except Exception:
        return False


def cmd_serve(args) -> None:
    from chatsearch.web.server import serve

    if _already_running(args.host, args.port):
        url = f"http://{args.host}:{args.port}/"
        print(f"Chat search is already running at {url}")
        if not args.no_browser:
            import webbrowser

            webbrowser.open(url)
        return
    serve(host=args.host, port=args.port, open_browser=not args.no_browser, refresh_minutes=args.refresh_minutes)


def cmd_shortcut(args) -> None:
    """Put a "Chat Search" icon on the desktop that starts the search page."""
    import shlex
    import subprocess

    py = sys.executable
    if os.name == "nt":
        ps_py = py.replace("'", "''")  # a quote in the path (C:\Users\o'neil\...) would end the string
        # pythonw.exe would hide the window, but then there is no way to stop it; keep the console.
        ps = (
            "$d=[Environment]::GetFolderPath('Desktop');"
            "$s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'Chat Search.lnk'));"
            f"$s.TargetPath='{ps_py}';$s.Arguments='-m chatsearch';"
            "$s.WorkingDirectory=$env:USERPROFILE;$s.Description='Search my Claude chats';"
            "$s.WindowStyle=7;$s.Save();Write-Output (Join-Path $d 'Chat Search.lnk')"
        )
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True)
        if out.returncode != 0:
            sys.exit("Could not create the shortcut: " + (out.stderr or out.stdout).strip())
        print("Created " + out.stdout.strip() + ". Double-click it to open Chat Search.")
        return
    desktop = Path.home() / "Desktop"
    desktop.mkdir(exist_ok=True)
    if sys.platform == "darwin":
        f = desktop / "Chat Search.command"
        f.write_text(f"#!/bin/bash\n{shlex.quote(py)} -m chatsearch\n", encoding="utf-8")
    else:
        f = desktop / "chat-search.desktop"
        f.write_text(
            "[Desktop Entry]\nType=Application\nName=Chat Search\n"
            f"Exec={shlex.quote(py)} -m chatsearch\nTerminal=true\n", encoding="utf-8")
    f.chmod(0o755)
    print(f"Created {f}. Double-click it to open Chat Search.")


def cmd_mcp(args) -> None:
    from chatsearch.mcp_server import main as mcp_main

    mcp_main()


def cmd_keep_history(args) -> None:
    """Stop Claude Code from deleting old session transcripts: set cleanupPeriodDays in its user settings."""
    import json
    import re
    import shutil

    want = args.days
    if want < 1:
        sys.exit("--days must be 1 or more (Claude Code rejects 0).")
    cfg_dir = Path(os.environ["CLAUDE_CONFIG_DIR"]).expanduser() if os.environ.get("CLAUDE_CONFIG_DIR") else Path.home() / ".claude"
    f = cfg_dir / "settings.json"
    raw = None
    if f.exists():
        try:
            raw = f.read_text(encoding="utf-8-sig")
            data = json.loads(raw) if raw.strip() else {}
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            sys.exit(f"Could not read {f} ({exc}). Nothing was changed. Fix the file, or add "
                     f'"cleanupPeriodDays": {want} to it by hand.')
        if not isinstance(data, dict):
            sys.exit(f"{f} does not hold a JSON object. Nothing was changed.")
    else:
        data = {}
    cur = data.get("cleanupPeriodDays")
    ok = isinstance(cur, (int, float)) and not isinstance(cur, bool) and cur >= want
    if ok:
        print(f"Nothing to do: {f} already keeps sessions for {cur} days.")
        return
    data["cleanupPeriodDays"] = want  # replaces in place (key order kept) or adds at the end
    indent = 2
    if raw:
        m = re.search(r"^[{\[][ \t]*\r?\n([ \t]+)\S", raw, re.M)
        if m:
            indent = "\t" if "\t" in m.group(1) else len(m.group(1))
        elif raw.strip() and "\n" not in raw.strip():
            indent = None  # the file was written on one line
    text = json.dumps(data, indent=indent, ensure_ascii=False)
    if raw is None or raw.endswith("\n"):
        text += "\n"
    if raw and "\r\n" in raw:
        text = text.replace("\n", "\r\n")
    cfg_dir.mkdir(parents=True, exist_ok=True)
    if raw is not None:
        backup = f.with_name(f.name + ".bak")
        shutil.copy2(f, backup)
        print(f"Backed up the original to {backup}")
    tmp = f.with_name(f.name + ".chatsearch-tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    os.replace(tmp, f)
    if raw is None:
        print(f"Created {f} with \"cleanupPeriodDays\": {want}.")
    elif cur is None:
        print(f"Added \"cleanupPeriodDays\": {want} to {f} (it was not set, so Claude Code deleted sessions after 30 days).")
    else:
        print(f"Changed \"cleanupPeriodDays\" from {json.dumps(cur)} to {want} in {f}.")
    print("Claude Code now keeps session transcripts for about %d years. Sessions it already deleted cannot come back, "
          "but `chatsearch index` recovers your prompts from them out of ~/.claude/history.jsonl." % (want // 365))
    print("A cleanupPeriodDays in a project's .claude/settings.json or in managed settings still takes precedence.")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="chatsearch", description="Search your past Claude.ai and Claude Code chats. Run with no command to open the search page.")
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("index", help="Read all chats and build or refresh the index")
    s.add_argument("--export", action="append", help="claude.ai export .zip / folder / conversations.json (repeatable)")
    s.add_argument("--no-downloads", action="store_true", help="Do not look for export zips in ~/Downloads")
    s.add_argument("--no-semantic", action="store_true", help="Skip the meaning (embedding) index")
    s.add_argument("--model", help=f"Embedding model (default {semantic.DEFAULT_MODEL})")
    s.set_defaults(func=cmd_index)

    s = sub.add_parser("add-export", help="Add a claude.ai export zip and index it")
    s.add_argument("path")
    s.add_argument("--no-semantic", action="store_true")
    s.set_defaults(func=cmd_add_export)

    s = sub.add_parser("search", aliases=["s"], help="Search chats")
    s.add_argument("query", nargs="*")
    s.add_argument("--mode", choices=["auto", "keyword", "files", "meaning"], default="auto")
    s.add_argument("--source", action="append", help="code | web | project (repeatable)")
    s.add_argument("--after", help="YYYY-MM-DD")
    s.add_argument("--before", help="YYYY-MM-DD")
    s.add_argument("--project", help="Project / folder name contains this")
    s.add_argument("-n", type=int, default=10, help="Number of results")
    s.set_defaults(func=cmd_search)

    s = sub.add_parser("files", help="Find chats by a file name")
    s.add_argument("name")
    s.add_argument("-n", type=int, default=30)
    s.set_defaults(func=cmd_files)

    s = sub.add_parser("show", help="Print one chat")
    s.add_argument("id")
    s.add_argument("--full", action="store_true", help="Do not shorten long messages")
    s.add_argument("--tools", action="store_true", help="Include tool calls and outputs")
    s.set_defaults(func=cmd_show)

    s = sub.add_parser("serve", help="Open the search page in your browser")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=DEFAULT_PORT)
    s.add_argument("--no-browser", action="store_true")
    s.add_argument("--refresh-minutes", type=float, default=10, help="Re-index this often while running (0 = never)")
    s.set_defaults(func=cmd_serve)

    s = sub.add_parser("mcp", help="Run as an MCP server so Claude can search your history")
    s.set_defaults(func=cmd_mcp)

    s = sub.add_parser("shortcut", help="Put a Chat Search icon on the desktop")
    s.set_defaults(func=cmd_shortcut)

    s = sub.add_parser("meaning", help="Show or set meaning search: on, off, or auto (on when installed)")
    s.add_argument("value", nargs="?", choices=list(semantic.SETTINGS))
    s.set_defaults(func=cmd_meaning)

    s = sub.add_parser("stats", help="Show what is indexed")
    s.set_defaults(func=cmd_stats)

    s = sub.add_parser("keep-history", help="Stop Claude Code deleting sessions older than 30 days (sets cleanupPeriodDays)")
    s.add_argument("--days", type=int, default=3650, help="Days Claude Code should keep sessions (default 3650)")
    s.set_defaults(func=cmd_keep_history)
    return p


def main(argv=None) -> None:
    if hasattr(sys.stdout, "reconfigure") and not os.environ.get("PYTHONIOENCODING"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        # Plain `chatsearch` (or the desktop icon): refresh the index and open the search page.
        argv = ["serve"]
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except BrokenPipeError:  # output piped into `head` or similar, which stopped reading
        try:
            sys.stdout = open(os.devnull, "w")
        except OSError:
            pass
    except KeyboardInterrupt:
        print()
    except sqlite3.OperationalError as exc:
        if "full" in str(exc).lower():
            sys.exit(f"The disk that holds the index ({paths.db_path()}) is full. What was saved before this "
                     "point is kept. Free some space (or set CHATSEARCH_HOME to a folder on another disk) and "
                     "run the command again; it continues where it stopped.")
        sys.exit(f"The index database reported an error: {exc} ({paths.db_path()})")


if __name__ == "__main__":
    main()
