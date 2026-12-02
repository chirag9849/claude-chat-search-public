"""Build and refresh the index from every known chat source."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional

from chatsearch import paths
from chatsearch.ingest import claude_code, claude_code_history, claude_web
from chatsearch.ingest.common import is_machine_cwd
from chatsearch.store import Store, _clean

Log = Callable[[str], None]

COMMIT_EVERY_SECONDS = 2.0  # keep write transactions short so other processes are not locked out
PROGRESS_SECONDS = 5.0  # a long run says how far it got this often, so it never looks stuck
HISTORY_RULES = "3"  # bump when parse_history's rules change, so every history file is read again


def load_config() -> dict:
    p = paths.config_path()
    cfg = None
    if p.exists():
        try:
            cfg = json.loads(p.read_text(encoding="utf-8-sig"))
        except (ValueError, OSError):  # broken JSON, bad bytes, unreadable file
            cfg = None
    if not isinstance(cfg, dict):
        cfg = {}
    for key in ("exports", "claude_code_dirs"):
        val = cfg.get(key)
        cfg[key] = [v for v in val if isinstance(v, str) and v] if isinstance(val, list) else []
    return cfg


def disk_full(exc: BaseException) -> bool:
    return isinstance(exc, sqlite3.OperationalError) and "full" in str(exc).lower()


def _inside(path: str, root: str) -> bool:
    """True if path is root or inside it (a plain prefix test would also match root + "-old")."""
    try:
        return os.path.commonpath([os.path.normcase(path), os.path.normcase(root)]) == os.path.normcase(root)
    except ValueError:  # different drives on Windows, or relative vs absolute
        return False


class _Batcher:
    """Commits every few seconds, so a long first run does not hold the write lock for minutes."""

    def __init__(self, store: Store):
        self.store, self.last = store, time.monotonic()

    def tick(self) -> None:
        if time.monotonic() - self.last >= COMMIT_EVERY_SECONDS:
            self.store.commit()
            self.last = time.monotonic()


def _ts_key(ts: str) -> str:
    """Sortable form of an ISO timestamp, to the second ("2025-01-02T03:04:05")."""
    return (ts or "")[:19].replace(" ", "T")


def save_config(cfg: dict) -> None:
    paths.config_path().write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def add_export(path: Path) -> None:
    cfg = load_config()
    p = str(Path(path).expanduser().resolve())
    if p not in cfg.setdefault("exports", []):
        cfg["exports"].append(p)
    save_config(cfg)


def index_claude_code(store: Store, roots: List[Path], log: Log = print) -> dict:
    groups = claude_code.discover(roots)
    added = updated = skipped = failed = 0
    batch = _Batcher(store)
    # Background tools' own sessions (see is_machine_cwd) indexed by an older version are dropped.
    left_out = 0
    for row in store.db.execute("SELECT id, cwd FROM conversations WHERE source='claude-code'").fetchall():
        if is_machine_cwd(row["cwd"]):
            store.delete(row["id"])
            left_out += 1
    first_run = store.db.execute("SELECT 1 FROM conversations WHERE source='claude-code' LIMIT 1").fetchone() is None
    if first_run and len(groups) >= 200:
        log(f"Claude Code: first index, reading {len(groups)} sessions once. Later runs read only what changed.")
    last_note = time.monotonic()
    for n, (sid, files) in enumerate(groups.items(), 1):
        if time.monotonic() - last_note >= PROGRESS_SECONDS:
            log(f"  ...{n - 1} of {len(groups)} sessions read")
            last_note = time.monotonic()
        cid = f"cc:{sid}"
        sig = claude_code.signature(files)
        old = store.get_sig(cid)
        if old == sig:
            skipped += 1
            continue
        try:
            conv = claude_code.parse_session(sid, files)
            if conv is None:
                if old is not None:
                    store.delete(cid)  # the file no longer holds any messages
                continue
            store.upsert(conv)
        except Exception as exc:  # one unreadable session must not stop the rest
            if disk_full(exc):
                raise  # every later session would fail the same way
            failed += 1
            log(f"Skipped session {sid}: {type(exc).__name__}: {exc}")
            continue
        if old is None:
            added += 1
        else:
            updated += 1
        batch.tick()
    _fix_tool_written_titles(store, groups)
    _refresh_long_writes(store, groups)
    # Sessions whose files were deleted from disk are dropped from the index too.
    # Only sessions that came from one of the scanned folders are candidates.
    live = {f"cc:{sid}" for sid in groups}
    removed = 0
    root_strs = []
    for r in roots:
        try:
            root_strs.append(str(Path(r).resolve()))
        except OSError:
            root_strs.append(str(r))
    for row in store.db.execute("SELECT id, origin FROM conversations WHERE source='claude-code'").fetchall():
        cid, origin = row["id"], row["origin"] or ""
        if cid in live:
            continue
        if claude_code_history.is_history_origin(origin):
            continue  # recovered from prompt history: index_claude_code_history manages these
        try:
            origin_res = str(Path(origin).resolve()) if origin else ""
        except OSError:
            origin_res = origin
        if origin_res and any(_inside(origin_res, r) for r in root_strs):
            store.delete(cid)
            removed += 1
    store.commit()
    extra = f", {failed} could not be read" if failed else ""
    if left_out:
        extra += f", {left_out} background-tool sessions (claude-mem, temp folders) taken out of the index"
    log(f"Claude Code: {len(groups)} sessions found, {added} new, {updated} updated, {skipped} unchanged, {removed} removed because their files were deleted{extra}.")
    return {"found": len(groups), "added": added, "updated": updated, "removed": removed, "failed": failed,
            "left_out": left_out}


WRITE_RULES = "1"  # bump when claude_code.written_text changes, so chats with long written files are re-read
TITLE_RULES = "2"  # bump when the title rules in claude_code.parse_session change


def _fix_tool_written_titles(store: Store, groups: Dict[str, List[Path]]) -> None:
    """Once per TITLE_RULES: re-title chats an older version named after a tool-written first message
    (e.g. <wake reason=...>). Only the title changes, so the meaning index is not rebuilt."""
    if store.get_meta("cc_title_rules") == TITLE_RULES:
        return
    rows = store.db.execute(
        "SELECT id, sig FROM conversations WHERE source='claude-code' AND title LIKE '<%'").fetchall()
    for row in rows:
        sid = row["id"][3:]
        files = groups.get(sid)
        if not files or claude_code.signature(files) != row["sig"]:
            continue  # changed or gone: the normal refresh re-reads it anyway
        try:
            conv = claude_code.parse_session(sid, files)
        except Exception:
            continue
        if conv is not None:
            store.begin()
            store.db.execute("UPDATE conversations SET title=? WHERE id=?", (conv.title, row["id"]))
    store.set_meta("cc_title_rules", TITLE_RULES)
    store.commit()


def _refresh_long_writes(store: Store, groups: Dict[str, List[Path]]) -> None:
    """Once per WRITE_RULES: re-read chats an older version stored with a cut written file, and swap
    only the message texts that changed, in place. The chat row, its file list and its meaning
    vectors stay, so nothing is re-embedded. A chat whose transcript is gone, changed, or now reads
    as a different list of messages is left exactly as it was (the normal refresh handles changes)."""
    if store.get_meta("cc_write_rules") == WRITE_RULES:
        return
    rows = store.db.execute(
        "SELECT DISTINCT c.id, c.sig FROM conversations c JOIN messages m ON m.conv_id = c.id "
        "WHERE c.source='claude-code' AND m.role='tool' AND length(m.text) > ? AND instr(m.text, ?) > 0",
        (claude_code.WRITE_TEXT_LIMIT, " \u2026")).fetchall()
    for row in rows:
        sid = row["id"][3:]
        files = groups.get(sid)
        if not files or claude_code.signature(files) != row["sig"]:
            continue
        try:
            conv = claude_code.parse_session(sid, files)
        except Exception:
            continue
        if conv is None:
            continue
        old = store.db.execute("SELECT rowid, idx, role, ts, text FROM messages WHERE conv_id=? ORDER BY idx",
                               (row["id"],)).fetchall()
        new = sorted(conv.messages, key=lambda m: m.idx)
        if [(r["idx"], r["role"]) for r in old] != [(m.idx, m.role) for m in new]:
            continue
        changed = [(r, m) for r, m in zip(old, new) if (_clean(m.text) or "") != r["text"]]
        if not changed:
            continue
        store.begin()
        store.db.execute("SAVEPOINT writes")
        try:
            for r, m in changed:  # delete + insert, so the keyword index triggers see the change
                store.db.execute("DELETE FROM messages WHERE rowid=?", (r["rowid"],))
                store.db.execute("INSERT INTO messages(rowid, conv_id, idx, role, ts, text) VALUES (?,?,?,?,?,?)",
                                 (r["rowid"], row["id"], r["idx"], r["role"], r["ts"], _clean(m.text) or ""))
        except Exception:
            store.db.execute("ROLLBACK TO writes")
            store.db.execute("RELEASE writes")
            continue
        store.db.execute("RELEASE writes")
    store.set_meta("cc_write_rules", WRITE_RULES)
    store.commit()


# ---- Claude Code prompt history (sessions whose transcript was deleted) ----
def index_claude_code_history(store: Store, roots: List[Path], log: Log = print,
                              history_paths: Optional[List[Path]] = None) -> dict:
    """Recover old sessions from ~/.claude/history.jsonl. Run after index_claude_code, so live transcripts win."""
    files = claude_code_history.history_files(roots) if history_paths is None else [Path(p) for p in history_paths]
    # A prompt is only "orphaned" if no projects folder we know of still has its transcript.
    scan, seen_roots = [], set()
    for r in list(roots) + paths.claude_code_dirs():
        key = str(Path(r).resolve())
        if key not in seen_roots and Path(r).is_dir():
            seen_roots.add(key)
            scan.append(Path(r))
    live_sids = set(claude_code.discover(scan)) if (files and scan) else set()
    live_hash = hashlib.sha1("\n".join(sorted(live_sids)).encode("utf-8")).hexdigest()[:16]
    added = updated = removed = unchanged = 0
    recovered = with_id = grouped = skipped_prompts = 0
    produced_ids: set = set()
    for hp in files:
        origin = str(hp)
        meta_key = f"cc_history_sig:{origin}"
        file_sig = f"{claude_code_history.file_signature(hp)}:{live_hash}:{HISTORY_RULES}"
        if store.get_meta(meta_key) == file_sig:
            n = store.db.execute("SELECT COUNT(*) FROM conversations WHERE origin=?", (origin,)).fetchone()[0]
            recovered += n
            unchanged += n
            continue
        info: dict = {}
        try:
            convs = claude_code_history.parse_history(hp, live_sids, info)
        except Exception as exc:  # a broken history file should not stop the rest
            if disk_full(exc):
                raise
            log(f"Could not read {hp}: {exc}")
            continue
        mine = {r["id"] for r in store.db.execute("SELECT id FROM conversations WHERE origin=?", (origin,))}
        keep = set()
        for conv in convs:
            if conv.id in produced_ids:
                continue  # the same session in two config folders: first one wins
            produced_ids.add(conv.id)
            old = store.get_sig(conv.id)
            if old is not None and conv.id not in mine:
                continue  # a real transcript (or another source) already holds this id
            keep.add(conv.id)
            if old == conv.sig:
                unchanged += 1
                continue
            store.upsert(conv)
            if old is None:
                added += 1
            else:
                updated += 1
        for cid in mine - keep:
            store.delete(cid)
            removed += 1
        recovered += len(keep)
        with_id += info.get("with_session_id", 0)
        grouped += info.get("grouped", 0)
        skipped_prompts += info.get("skipped_prompts", 0)
        store.set_meta(meta_key, file_sig)
        store.commit()
    # A history file that is gone (deleted by hand, or `claude purge --all`) takes its sessions with it.
    current = {str(hp) for hp in files}
    for row in store.db.execute("SELECT DISTINCT origin FROM conversations WHERE source='claude-code'").fetchall():
        origin = row["origin"] or ""
        if origin in current or not claude_code_history.is_history_origin(origin) or Path(origin).exists():
            continue
        for r in store.db.execute("SELECT id FROM conversations WHERE origin=?", (origin,)).fetchall():
            store.delete(r["id"])
            removed += 1
        store.db.execute("DELETE FROM meta WHERE key=?", (f"cc_history_sig:{origin}",))
    store.commit()
    if files or removed:
        detail = f" ({with_id} by session id, {grouped} grouped by folder and time)" if (with_id or grouped) else ""
        log(f"Claude Code prompt history: {recovered} old sessions recovered from prompt history{detail}; "
            f"{added} new, {updated} updated, {unchanged} unchanged, {removed} removed.")
    return {"files": len(files), "recovered": recovered, "added": added, "updated": updated, "removed": removed,
            "skipped_prompts": skipped_prompts}


def index_export(store: Store, export: Path, log: Log = print) -> dict:
    """Index one export. A chat already indexed from a newer export (later updated_at) is kept as is,
    whatever order the exports are read in. Errors are logged, not raised."""
    added = updated = skipped = kept_newer = failed = 0
    n = 0
    batch = _Batcher(store)
    seen: Dict[str, str] = {}  # id -> updated_at of the copy indexed from this export
    last_note = time.monotonic()
    try:
        for conv in claude_web.iter_export(export):
            n += 1
            if time.monotonic() - last_note >= PROGRESS_SECONDS:
                log(f"  ...{n - 1} chats read from {Path(export).name}")
                last_note = time.monotonic()
            new_key = _ts_key(conv.updated_at)
            if conv.id in seen and seen[conv.id] >= new_key:
                skipped += 1  # the same uuid twice in one export: keep the first (or newest) copy
                continue
            seen[conv.id] = new_key
            conv.id = _clean(conv.id)  # a lone surrogate in an id must not stop the whole export
            row = store.db.execute("SELECT sig, updated_at FROM conversations WHERE id=?", (conv.id,)).fetchone()
            old = row["sig"] if row else None
            if old == conv.sig:
                skipped += 1
                continue
            if row and new_key and _ts_key(row["updated_at"]) > new_key:
                kept_newer += 1  # an older export must not overwrite a newer copy
                continue
            try:
                store.upsert(conv)
            except Exception as exc:  # e.g. a value SQLite cannot store: skip this chat only
                if disk_full(exc):
                    raise
                failed += 1
                log(f"Skipped chat {conv.id}: {type(exc).__name__}: {exc}")
                continue
            if old is None:
                added += 1
            else:
                updated += 1
            batch.tick()
    except (ValueError, OSError) as exc:
        store.commit()
        log(f"Could not read {export}: {exc}")
        return {"found": n, "added": added, "updated": updated, "error": str(exc)}
    store.commit()
    extra = (f", {kept_newer} kept from a newer export" if kept_newer else "") + \
        (f", {failed} could not be stored" if failed else "")
    log(f"claude.ai export {Path(export).name}: {n} chats/projects, {added} new, {updated} updated, {skipped} unchanged{extra}.")
    return {"found": n, "added": added, "updated": updated, "kept_newer": kept_newer}


def run(store: Store, exports: Optional[List[Path]] = None, scan_downloads: bool = True,
        claude_code_roots: Optional[List[Path]] = None, log: Log = print) -> dict:
    """Index everything: Claude Code sessions plus every remembered claude.ai export."""
    cfg = load_config()
    roots = claude_code_roots
    if roots is None:
        roots = [Path(p) for p in cfg.get("claude_code_dirs", []) if Path(p).is_dir()] + paths.claude_code_dirs()
    result = {}
    if roots:
        result["claude_code"] = index_claude_code(store, roots, log)
    else:
        log("Claude Code: no ~/.claude/projects folder found on this computer.")
    # After the transcripts, so a session that still has its transcript is never duplicated.
    result["claude_code_history"] = index_claude_code_history(store, roots, log)

    export_list = [Path(p) for p in (exports or [])]
    export_list += [Path(p) for p in cfg.get("exports", [])]
    if scan_downloads:
        found = claude_web.find_exports(paths.downloads_dir())
        if found:
            export_list.append(found[0])  # the newest export holds the full history
    seen = set()
    # Oldest first, so a newer export's copy of a chat wins.
    export_list = sorted({p for p in export_list if p.exists()}, key=claude_web._mtime)
    for e in export_list:
        try:
            key = str(e.resolve())
        except OSError:
            key = str(e)
        if key in seen:
            continue
        seen.add(key)
        try:
            result[f"export:{e.name}"] = index_export(store, e, log)
        except Exception as exc:  # a broken export should not stop the rest
            if disk_full(exc):
                raise
            log(f"Could not read {e}: {exc}")
    if not export_list:
        log("claude.ai: no export found yet. See README: Settings > Privacy > Export data, then `chatsearch add-export <zip>`.")
    store.set_meta("last_indexed", datetime.now(timezone.utc).isoformat(timespec="seconds"))
    store.commit()
    return result
