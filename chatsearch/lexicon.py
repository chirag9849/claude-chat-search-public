"""The person's own vocabulary, used to fix typos in short queries.

Two vocabularies are read straight from the index, so they always match what was indexed:

    message words   every word stem in the full-text index (an FTS5 "vocab" view over messages_fts),
                    with the number of messages it appears in
    name words      words in chat titles, project / folder names and file names

A query word that (almost) never appears in the chats is compared with these words by edit
distance ("ledgr" -> "ledger", "subtitels" -> "subtitles"), preferring close and frequent words.
Nothing is precomputed at index time: the vocab view is a temporary table on the search
connection, and the candidate lists are cached in memory until the index changes.
"""

from __future__ import annotations

import re
import sqlite3
import threading
from typing import Dict, List, Optional, Sequence, Tuple

from chatsearch.store import Store

from chatsearch.store import fts_tokenizer

TOKENIZE = fts_tokenizer()  # the same tokenizer as messages_fts, so stems and words line up

_lock = threading.Lock()
_stem_db: Optional[sqlite3.Connection] = None
_cache: Dict[Tuple, object] = {}


# ---- stemming (with SQLite's own porter tokenizer, so stems match the index exactly) ----

def stems(text: str) -> List[str]:
    """The index tokens for `text`, in order (lowercase, accents removed, porter-stemmed)."""
    global _stem_db
    with _lock:
        if _stem_db is None:
            _stem_db = sqlite3.connect(":memory:", check_same_thread=False)
            _stem_db.execute(f'CREATE VIRTUAL TABLE t USING fts5(x, tokenize="{TOKENIZE}")')
            _stem_db.execute("CREATE VIRTUAL TABLE tv USING fts5vocab(t, 'instance')")
        _stem_db.execute("DELETE FROM t")
        _stem_db.execute("INSERT INTO t(rowid, x) VALUES (1, ?)", (text,))
        rows = _stem_db.execute("SELECT term, \"offset\" FROM tv ORDER BY \"offset\"").fetchall()
    return [r[0] for r in rows]


# ---- edit distance -------------------------------------------------------------------

def distance(a: str, b: str, limit: int) -> int:
    """Optimal-string-alignment distance (insert, delete, substitute, swap neighbours).

    Returns limit + 1 as soon as the distance is known to exceed `limit`.
    """
    la, lb = len(a), len(b)
    if abs(la - lb) > limit:
        return limit + 1
    if a == b:
        return 0
    prev2: List[int] = []
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        ca = a[i - 1]
        best = cur[0]
        for j in range(1, lb + 1):
            cb = b[j - 1]
            v = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                v = min(v, prev2[j - 2] + 1)
            cur[j] = v
            if v < best:
                best = v
        if best > limit:
            return limit + 1
        prev2, prev = prev, cur
    return prev[lb]


def max_typos(word: str) -> int:
    """How many edits a word of this length may carry and still be corrected."""
    n = len(word)
    if n < 4:
        return 0
    if n < 8:
        return 1
    return 2


def closest(word: str, vocab: Sequence[Tuple[str, int]], limit: Optional[int] = None,
            n: int = 3, extra: Sequence[str] = ()) -> List[Tuple[str, int, int]]:
    """[(term, distance, freq)] of vocabulary terms within `limit` edits of word (or of any of
    `extra`, e.g. its stem), closest first, then most frequent."""
    lim = max_typos(word) if limit is None else limit
    if lim <= 0:
        return []
    forms = [word] + [e for e in extra if e and e != word]
    lo = min(len(f) for f in forms) - lim
    hi = max(len(f) for f in forms) + lim
    out = []
    for term, freq in vocab:
        if not lo <= len(term) <= hi:
            continue
        d = min(distance(f, term, lim) for f in forms)
        if 0 < d <= lim:
            out.append((term, d, freq))
    out.sort(key=lambda t: (t[1], -t[2]))
    return out[:n]


# ---- message vocabulary --------------------------------------------------------------

def _version(store: Store) -> Tuple:
    """Changes whenever the index content changes (in this or another connection)."""
    db = store.db
    row = db.execute("SELECT MAX(rowid), (SELECT COUNT(*) FROM conversations), (SELECT MAX(rowid) FROM files) "
                     "FROM messages").fetchone()
    dv = db.execute("PRAGMA data_version").fetchone()[0]
    return (str(store.path), id(db), tuple(row), dv, db.total_changes)


def _ensure_vocab_view(store: Store) -> None:
    store.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.messages_vocab "
                     "USING fts5vocab(main, messages_fts, 'row')")


def doc_freq(store: Store, stem: str) -> int:
    """Number of messages containing this exact index token."""
    _ensure_vocab_view(store)
    row = store.db.execute("SELECT doc FROM temp.messages_vocab WHERE term = ?", (stem,)).fetchone()
    return int(row[0]) if row else 0


_WORDLIKE = re.compile(r"^[^\W\d_]{3,24}$")
# A word said once is still a word the owner may remember ("that chat where Claude mentioned
# the thermistor"), so typo corrections may lead to words seen in a single message.
MIN_DOC = 1


def message_terms(store: Store, first: str) -> List[Tuple[str, int]]:
    """[(token, messages)] for index tokens starting with `first`, words only, seen in MIN_DOC+ messages."""
    key = ("msg", first) + _version(store)
    with _lock:
        hit = _cache.get(key)
    if hit is not None:
        return hit  # type: ignore[return-value]
    _ensure_vocab_view(store)
    upper = first[:-1] + chr(ord(first[-1]) + 1)
    rows = store.db.execute("SELECT term, doc FROM temp.messages_vocab WHERE term >= ? AND term < ? AND doc >= ?",
                            (first, upper, MIN_DOC)).fetchall()
    out = [(r[0], int(r[1])) for r in rows if _WORDLIKE.match(r[0])]
    with _lock:
        for k in [k for k in _cache if k[0] == "msg" and k[2:] != key[2:]]:
            del _cache[k]
        _cache[key] = out
    return out


# Joined names: the index keeps "fetchFreightLedger" or "buildreport" as one token, so a query for a part
# of it ("FreightLedger") matches nothing. Words this long that the chats use are kept in a cached list
# and searched for the part when a query word has no hits at all.
PART_MIN = 5  # shortest query token looked up inside longer tokens
PART_TERM_MIN = 8  # only tokens at least this long are joined names worth looking inside
PART_TERM_MAX = 40  # and at most this long: a longer token is data, not a name, and it is shown to the model


def long_terms(store: Store) -> List[Tuple[str, int]]:
    """[(token, messages)] for word-like index tokens of PART_TERM_MIN+ characters (cached per index state)."""
    key = ("long",) + _version(store)
    with _lock:
        hit = _cache.get(key)
    if hit is not None:
        return hit  # type: ignore[return-value]
    _ensure_vocab_view(store)
    rows = store.db.execute("SELECT term, doc FROM temp.messages_vocab WHERE length(term) BETWEEN ? AND ?",
                            (PART_TERM_MIN, PART_TERM_MAX)).fetchall()
    out = [(r[0], int(r[1])) for r in rows if r[0].isalpha()]
    with _lock:
        for k in [k for k in _cache if k[0] == "long"]:
            del _cache[k]
        _cache[key] = out
    return out


def containing(store: Store, part: str, n: int = 5) -> List[str]:
    """Up to n index tokens that contain `part` inside them (not as their whole), most used first."""
    if len(part) < PART_MIN:
        return []
    hits = [(t, f) for t, f in long_terms(store) if part in t and t != part]
    hits.sort(key=lambda tf: (-tf[1], len(tf[0]), tf[0]))
    return [t for t, _ in hits[:n]]


# ---- name vocabulary: titles, projects, file names -------------------------------------

_SPLIT = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|[^\W\d_]+", re.UNICODE)


def name_words(text: str, joins: bool = True) -> List[str]:
    """Lowercase words in a title, folder or file name: 'ledger_app.py' -> ['ledger', 'app', 'py'],
    'PingLog' -> ['ping', 'log', 'pinglog']."""
    out: List[str] = []
    seq: List[str] = []
    for chunk in re.split(r"[^\w]+|_", text or ""):
        if not chunk:
            continue
        parts = [p.lower() for p in _SPLIT.findall(chunk)]
        out += parts
        seq += parts
        if len(parts) > 1 and chunk.isalpha():
            out.append(chunk.lower())
    # Joined neighbours, so "tabnap" finds "Tab Nap" and "tab_nap".
    if joins:
        out += [a + b for a, b in zip(seq, seq[1:]) if len(a) >= 3 and len(b) >= 3 and a + b not in out]
    return out


def name_vocab(store: Store) -> Dict[str, int]:
    """{word: number of chats} over chat titles, project names, folder names and file names."""
    key = ("names",) + _version(store)
    with _lock:
        hit = _cache.get(key)
    if hit is not None:
        return hit  # type: ignore[return-value]
    per_chat: Dict[str, set] = {}
    for r in store.db.execute("SELECT id, title, project, cwd FROM conversations"):
        cwd_base = re.split(r"[\\/]", (r["cwd"] or "").rstrip("\\/"))[-1]
        for w in name_words(" ".join([r["title"] or "", r["project"] or "", cwd_base]), joins=False):
            per_chat.setdefault(w, set()).add(r["id"])
    for r in store.db.execute("SELECT DISTINCT conv_id, name FROM files"):
        for w in name_words(r["name"], joins=False):
            per_chat.setdefault(w, set()).add(r["conv_id"])
    out = {w: len(ids) for w, ids in per_chat.items() if len(w) >= 3}
    with _lock:
        for k in [k for k in _cache if k[0] == "names"]:
            del _cache[k]
        _cache[key] = out
    return out


def surface(store: Store, stem: str) -> str:
    """A readable word for an index token, as the chats spell it ("subtitl" -> "subtitles")."""
    key = ("surface", stem) + _version(store)
    with _lock:
        hit = _cache.get(key)
    if hit is not None:
        return hit  # type: ignore[return-value]
    counts: Dict[str, int] = {}
    pat = re.compile(r"(?<![^\W_])(" + re.escape(stem) + r"[^\W\d_]*)", re.IGNORECASE)
    try:
        rows = store.db.execute("SELECT m.text FROM messages_fts JOIN messages m ON m.rowid = messages_fts.rowid "
                                "WHERE messages_fts MATCH ? LIMIT 20", (f'"{stem}"',)).fetchall()
    except sqlite3.Error:
        rows = []
    for r in rows:
        for m in pat.findall(r[0]):
            counts[m.lower()] = counts.get(m.lower(), 0) + 1
    word = min(counts, key=lambda w: (-counts[w], len(w))) if counts else stem
    with _lock:
        if len(_cache) > 5000:
            _cache.clear()
        _cache[key] = word
    return word
