"""The search index: one SQLite file with full-text search (FTS5).

Tables
    conversations  one row per chat or session
    messages       every message, linked to its conversation
    messages_fts   FTS5 index over messages.text (porter stemming: "decks" finds "deck")
                   Combining marks (category M) count as letters, so Hindi, Tamil and other
                   Indic words stay whole: with the default categories "हिंदी" was split into
                   the single letters "ह" and "द" and matched unrelated words.
    files          files each chat uploaded, created, edited, read or mentioned
    chunks         text chunks and their embedding vectors for meaning-based search
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path
from typing import Iterable, List, Optional

from chatsearch import paths
from chatsearch.ingest.common import checked_resume
from chatsearch.models import Conversation

# Bump when the layout changes in a way that needs existing indexes rebuilt (see _migrate).
SCHEMA_VERSION = "2"
_TOKENIZER = "porter unicode61 remove_diacritics 2 categories 'L* N* Co M*'"
_TOKENIZER_FALLBACK = "porter unicode61 remove_diacritics 2"  # SQLite without the categories option
BUSY_TIMEOUT = 30.0  # seconds to wait for another process (web page refresh, CLI index) to finish writing

_FTS = (
    """CREATE VIRTUAL TABLE messages_fts USING fts5(
    text, content='messages', content_rowid='rowid', tokenize="{tokenizer}"
)""",
    """CREATE TRIGGER messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, text) VALUES (new.rowid, new.text);
END""",
    """CREATE TRIGGER messages_ad AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, text) VALUES ('delete', old.rowid, old.text);
END""",
)

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    title TEXT NOT NULL,
    created_at TEXT,
    updated_at TEXT,
    project TEXT,
    cwd TEXT,
    url TEXT,
    resume_cmd TEXT,
    sig TEXT,
    origin TEXT,
    n_messages INTEGER DEFAULT 0,
    embedded_sig TEXT
);
CREATE INDEX IF NOT EXISTS conv_updated ON conversations(updated_at);
CREATE TABLE IF NOT EXISTS messages (
    rowid INTEGER PRIMARY KEY,
    conv_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    role TEXT NOT NULL,
    ts TEXT,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS msg_conv ON messages(conv_id, idx);
CREATE TABLE IF NOT EXISTS files (
    conv_id TEXT NOT NULL,
    name TEXT NOT NULL,
    path TEXT,
    kind TEXT,
    msg_idx INTEGER
);
CREATE INDEX IF NOT EXISTS files_conv ON files(conv_id);
CREATE INDEX IF NOT EXISTS files_name ON files(name COLLATE NOCASE);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    conv_id TEXT NOT NULL,
    msg_idx INTEGER,
    text TEXT NOT NULL,
    vector BLOB
);
CREATE INDEX IF NOT EXISTS chunks_conv ON chunks(conv_id);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


_tokenizer_cache: List[str] = []


def fts_tokenizer() -> str:
    """The preferred FTS5 tokenizer, or the plain one if this SQLite rejects the categories option."""
    if not _tokenizer_cache:
        tok = _TOKENIZER
        try:
            probe = sqlite3.connect(":memory:")
            try:
                probe.execute(f'CREATE VIRTUAL TABLE t USING fts5(x, tokenize="{tok}")')
            finally:
                probe.close()
        except sqlite3.Error:
            tok = _TOKENIZER_FALLBACK
        _tokenizer_cache.append(tok)
    return _tokenizer_cache[0]


def _clean(value):
    """A value SQLite can store. Lone UTF-16 surrogates (JSON like "\\ud83d", from text cut
    mid-emoji) make sqlite3 raise UnicodeEncodeError, so they become U+FFFD."""
    if value is None or isinstance(value, (int, float)):
        return value
    if not isinstance(value, str):
        value = str(value)
    try:
        value.encode("utf-8")
        return value
    except UnicodeEncodeError:
        # Valid surrogate pairs become the real character; a lone half becomes U+FFFD.
        return value.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def _damaged(exc: Exception) -> bool:
    """A file that is not an SQLite database, or a broken one (not 'locked', not 'unable to open')."""
    msg = str(exc).lower()
    return "file is not a database" in msg or "malformed" in msg


class Store:
    def __init__(self, db: Optional[Path] = None):
        self.path = Path(db) if db else paths.db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._open()
        except sqlite3.DatabaseError as exc:
            if not _damaged(exc):
                raise
            # The index is rebuilt from the chats, so a damaged or foreign file is moved aside, not fatal.
            self.close()
            bad = self.path.with_name(self.path.name + ".bad")
            n = 1
            while bad.exists():
                n += 1
                bad = self.path.with_name(f"{self.path.name}.bad{n}")
            self.path.replace(bad)
            for side in ("-wal", "-shm", "-journal"):
                extra = self.path.with_name(self.path.name + side)
                if extra.exists():
                    extra.replace(bad.with_name(bad.name + side))
            self.moved_aside = bad
            print(f"The index file was damaged ({exc}); moved it to {bad} and started a new one. "
                  "Run `chatsearch index` to fill it again.", file=sys.stderr)
            self._open()

    moved_aside: Optional[Path] = None

    def _open(self) -> None:
        self.db = None
        # timeout: wait (instead of failing with "database is locked") while another
        # process, e.g. the web page's background refresh, is writing.
        self.db = sqlite3.connect(str(self.path), timeout=BUSY_TIMEOUT, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute(f"PRAGMA busy_timeout={int(BUSY_TIMEOUT * 1000)}")
        self.db.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """Create the FTS index, or rebuild it if it was made by an older version or another tokenizer."""
        tok = fts_tokenizer()
        want = f"{SCHEMA_VERSION}|{tok}"
        if self.get_meta("schema") == want and self._has_fts():
            return
        self.db.commit()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if self.get_meta("schema") != want or not self._has_fts():  # another process may have done it
                self.db.execute("DROP TRIGGER IF EXISTS messages_ai")
                self.db.execute("DROP TRIGGER IF EXISTS messages_ad")
                self.db.execute("DROP TABLE IF EXISTS messages_fts")
                for stmt in _FTS:
                    self.db.execute(stmt.format(tokenizer=tok))
                # External-content table: re-tokenize every stored message, no re-reading of chats needed.
                self.db.execute("INSERT INTO messages_fts(messages_fts) VALUES ('rebuild')")
                self.set_meta("schema", want)
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def _has_fts(self) -> bool:
        return self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='messages_fts'").fetchone() is not None

    def close(self) -> None:
        if self.db is not None:
            self.db.close()

    # ---- writing -------------------------------------------------------
    def get_sig(self, conv_id: str) -> Optional[str]:
        row = self.db.execute("SELECT sig FROM conversations WHERE id=?", (_clean(conv_id),)).fetchone()
        return row["sig"] if row else None

    def delete(self, conv_id: str) -> None:
        self.begin()
        self.db.execute("DELETE FROM messages WHERE conv_id=?", (conv_id,))
        self.db.execute("DELETE FROM files WHERE conv_id=?", (conv_id,))
        self.db.execute("DELETE FROM chunks WHERE conv_id=?", (conv_id,))
        self.db.execute("DELETE FROM conversations WHERE id=?", (conv_id,))

    def begin(self) -> None:
        """Start a write transaction if none is open. IMMEDIATE takes the write lock now (waiting
        up to the busy timeout), so a later write cannot fail on a snapshot another process changed."""
        if not self.db.in_transaction:
            self.db.execute("BEGIN IMMEDIATE")

    def upsert(self, c: Conversation) -> None:
        """Replace one chat. All or nothing: a failure leaves the previous copy in place."""
        self.begin()
        self.db.execute("SAVEPOINT upsert")
        try:
            self.delete(c.id)
            self.db.execute(
                "INSERT INTO conversations(id, source, title, created_at, updated_at, project, cwd, url, resume_cmd, sig, origin, n_messages)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                tuple(_clean(v) for v in (
                    c.id, c.source, c.title or "(untitled)", c.created_at, c.updated_at, c.project, c.cwd, c.url,
                    c.resume_cmd, c.sig, c.origin, sum(1 for m in c.messages if m.role != "tool"))),
            )
            self.db.executemany(
                "INSERT INTO messages(conv_id, idx, role, ts, text) VALUES (?,?,?,?,?)",
                [(_clean(c.id), m.idx, _clean(m.role), _clean(m.ts), _clean(m.text) or "") for m in c.messages],
            )
            self.db.executemany(
                "INSERT INTO files(conv_id, name, path, kind, msg_idx) VALUES (?,?,?,?,?)",
                [(_clean(c.id), _clean(f.name) or "", _clean(f.path), _clean(f.kind), f.msg_idx) for f in c.files],
            )
        except BaseException:
            # On some errors (a full disk) SQLite has already rolled back the whole transaction and the
            # savepoint is gone: then only the original error matters.
            if self.db.in_transaction:
                try:
                    self.db.execute("ROLLBACK TO upsert")
                    self.db.execute("RELEASE upsert")
                except sqlite3.OperationalError:
                    pass
            raise
        self.db.execute("RELEASE upsert")

    def commit(self) -> None:
        self.db.commit()

    def ids_for_source(self, source: str, origin: Optional[str] = None) -> List[str]:
        if origin is None:
            rows = self.db.execute("SELECT id FROM conversations WHERE source=?", (source,))
        else:
            rows = self.db.execute("SELECT id FROM conversations WHERE source=? AND origin=?", (source, origin))
        return [r["id"] for r in rows]

    def set_meta(self, key: str, value: str) -> None:
        self.begin()
        self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (key, value))

    def get_meta(self, key: str, default: str = "") -> str:
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    # ---- reading -------------------------------------------------------
    def conversation(self, conv_id: str) -> Optional[dict]:
        row = self.db.execute("SELECT * FROM conversations WHERE id=?", (conv_id,)).fetchone()
        if not row:
            return None
        out = self.row(row)
        out["messages"] = [dict(r) for r in self.db.execute(
            "SELECT idx, role, ts, text FROM messages WHERE conv_id=? ORDER BY idx", (conv_id,))]
        out["files"] = [dict(r) for r in self.db.execute(
            "SELECT name, path, kind, msg_idx FROM files WHERE conv_id=? ORDER BY msg_idx", (conv_id,))]
        return out

    def conversations_meta(self, ids: Iterable[str]) -> dict:
        ids = list(ids)
        out = {}
        for i in range(0, len(ids), 500):
            batch = ids[i:i + 500]
            q = "SELECT * FROM conversations WHERE id IN (%s)" % ",".join("?" * len(batch))
            for r in self.db.execute(q, batch):
                out[r["id"]] = self.row(r)
        return out

    @staticmethod
    def row(r) -> dict:
        """A conversation row as a dict, its resume command re-quoted (see ingest.common.checked_resume)."""
        d = dict(r)
        if "resume_cmd" in d:
            d["resume_cmd"] = checked_resume(d["resume_cmd"], d.get("cwd") or "", d.get("id") or d.get("conv_id") or "")
        return d

    def stats(self) -> dict:
        def one(q, *a):
            return self.db.execute(q, a).fetchone()[0]

        by_source = {r[0]: r[1] for r in self.db.execute("SELECT source, COUNT(*) FROM conversations GROUP BY source")}
        return {
            "conversations": one("SELECT COUNT(*) FROM conversations"),
            "by_source": by_source,
            "messages": one("SELECT COUNT(*) FROM messages"),
            "files": one("SELECT COUNT(DISTINCT name) FROM files"),
            "embedded_chunks": one("SELECT COUNT(*) FROM chunks WHERE vector IS NOT NULL"),
            # Claude Code sessions rebuilt from ~/.claude/history.jsonl after their transcript was deleted.
            "from_history": one("SELECT COUNT(*) FROM conversations WHERE origin LIKE '%history.jsonl'"),
            "oldest": one("SELECT MIN(created_at) FROM conversations WHERE created_at != ''"),
            "newest": one("SELECT MAX(updated_at) FROM conversations"),
            "last_indexed": self.get_meta("last_indexed"),
            "db_path": str(self.path),
        }
