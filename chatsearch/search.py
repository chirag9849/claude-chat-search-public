"""Search across the index.

Five signals, each producing a ranked list of chats:
    keyword  - full-text match on message text (SQLite FTS5, BM25 ranking)
    title    - query words found in the chat title
    project  - query words found in the project or folder name the chat belongs to
    file     - query words found in names of files the chat uploaded, created, edited or mentioned
    meaning  - semantic similarity from local embeddings (if installed, built and not switched off);
               when every query word was found together it only breaks ties (MEANING_GATE)
The lists are merged with Reciprocal Rank Fusion (RRF): each chat gets
sum(weight * quality / (60 + rank)) over the lists it appears in, where quality (0-1) says how
completely the query matched in that list (all words as whole words = 1). RRF rewards chats
that rank well on several signals without needing the raw scores to be comparable.

Typos: a query word that (almost) never occurs in the chats is matched to close words that do
("ledgr" -> "ledger", "subtitels" -> "subtitles"); see chatsearch/lexicon.py.

Query syntax (all optional):
    "exact phrase"      phrase match
    file:deck.pptx      only match file names
    source:code | source:web
    after:2025-06-01  before:2025-07
    project:myrepo
"""

from __future__ import annotations

import math
import os
import re
import sqlite3
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from chatsearch import lexicon, semantic
from chatsearch.store import Store

HL_START, HL_END = "\x02", "\x03"  # highlight markers inside snippets
RRF_K = 60
WEIGHTS = {"keyword": 1.0, "title": 1.2, "project": 1.0, "file": 1.5, "meaning": 1.0, "together": 1.0}
ROLE_WEIGHT = {"user": 1.15, "assistant": 1.0, "tool": 0.55}
KIND_RANK = {"created": 0, "uploaded": 0, "artifact": 0, "project_doc": 1, "edited": 1, "read": 2, "mentioned": 3}
TYPOS = True  # correct words that are (almost) absent from the index
FEW_HITS = 0  # a word in at most this many messages is a typo candidate
PARTS = True  # a word with no hits and no typo fix may be part of a longer joined name (camelCase, joinedwords)
NAME_IDF = True  # weight query words by rarity when matching names
KW_CONV = True  # when no message has all the words, score chats by word coverage across messages
RECENCY_TIEBREAK = True  # equal scores: newer chat first (recency never outweighs a better match)
FILE_QUERY_MEANING = 0.25  # meaning weight when the query looks like a file name
GRADED = True  # scale each list's RRF contribution by match quality
# Meaning fills in where the words fail. When every query word was found together (one message has them all,
# or a title, project or file name matches them all), the meaning list only breaks ties: its weight is scaled
# by MEANING_GATE. 1.0 = off (the old fusion). Chosen on eval/recall.py with meaning on (4 Dec 2026): at full
# weight the meaning list took first place from the right chat on 1 in 6 exact-word queries.
MEANING_GATE = 0.25
# All the words in one message: when only a few chats have a message with every query word, that is strong
# evidence, so those chats get one more list ("together"). Its quality falls as more chats share the words,
# so common word pairs ("dcf model") barely move. Without it, a chat matching half the query in its title
# plus a fair meaning score outranked the one chat whose message had every word (probe on the fictional eval).
# OFF: on a real index with a few very long sessions it moved random probes by only 1 point and cost 2 of 15
# hand-written queries their first place (2 Dec 2026). Kept for A/B tests: eval.probe_index --set TOGETHER=1.
TOGETHER = False
# File matches in chats that touch hundreds of files are often chance ("test" is in some file name of every long
# session). A chat's file-match quality is divided by 1 + D * ln(files / 10) above 10 files (0 = off).
# Chosen on a real index (2 Dec 2026, read-only A/B): D=1 left 15 tuning queries unchanged, lifted 15 held-out
# queries from 13 to 15 in the top 5, and random probes by about 4 points (r@1 and r@5). D=0.5 did less.
FILE_SIZE_DAMP = 1.0

STOPWORDS = set("""
a an the and or but if then of to in on at by for with from about into over after before is are was were be been
being i me my we our you your it its this that these those there here what which who whom when where why how do did
does done can could should would will shall may might must have has had having not no yes so than too very just also
chat chats conversation conversation where find search show me something thing things some any all one
""".split()) | set("""
woh wo voh vo yeh ye wala wali wale waala waali ka ki ke ko se mein hai hain tha thi the jo jis jisme jisse jaha
kya kaun kaise kab kahan wahi wohi sab saare sabhi bhi aur ya ek toh na nahi bas yaar mera meri mere apna apni
""".split())  # Hinglish fillers ("woh budget wala chat"): they matched unrelated chats and pushed the right one down

SOURCE_ALIASES = {
    "code": "claude-code", "cc": "claude-code", "claude-code": "claude-code", "claudecode": "claude-code",
    "web": "claude.ai", "claude.ai": "claude.ai", "ai": "claude.ai", "desktop": "claude.ai", "app": "claude.ai",
    "project": "claude.ai-project", "projects": "claude.ai-project",
}


@dataclass
class Query:
    text: str = ""
    terms: List[str] = field(default_factory=list)  # words and phrases for keyword search
    file_terms: List[str] = field(default_factory=list)
    sources: List[str] = field(default_factory=list)
    after: str = ""
    before: str = ""
    project: str = ""


# A pasted paragraph can build an SQLite expression too deep to run (about 1000 words fail). Only then
# is the query cut to its first MAX_TERMS words: every query SQLite accepts is searched in full, as before.
MAX_TERMS = 64
# One very long word (a pasted blob with no spaces) makes a LIKE pattern SQLite refuses ("pattern too
# complex"). Only then is every word also cut to MAX_TERM_CHARS characters.
MAX_TERM_CHARS = 200


def _too_deep(exc: Exception) -> bool:
    msg = str(exc).lower()
    return isinstance(exc, sqlite3.OperationalError) and ("too large" in msg or "too complex" in msg)


def parse_query(raw: str, max_terms: Optional[int] = None, max_chars: Optional[int] = None) -> Query:
    q = Query()
    free = []
    for tok in re.findall(r'(\w+:"[^"]*"|"[^"]*"|\S+)', raw or ""):
        key, _, val = tok.partition(":")
        val = val.strip('"')
        k = key.lower()
        if _ and val and k in ("file", "files", "filename"):
            q.file_terms.append(val)
        elif _ and val and k == "source":
            q.sources.append(SOURCE_ALIASES.get(val.lower(), val))
        elif _ and val and k in ("after", "since"):
            q.after = val
        elif _ and val and k in ("before", "until"):
            q.before = val
        elif _ and val and k == "project":
            q.project = val
        else:
            free.append(tok)
    q.text = " ".join(free).strip()
    q.terms = [t for t in (x.strip() for x in re.findall(r'"[^"]+"|[^\s"]+', q.text)) if t][:max_terms]
    if max_chars:
        q.terms = [t[:max_chars] for t in q.terms]
        q.file_terms = [t[:max_chars] for t in q.file_terms][:max_terms]
        q.text = " ".join(q.terms)
    return q


def _like(s: str) -> str:
    """A LIKE pattern for 'contains s', with %, _ and \\ treated literally."""
    return "%" + s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


ESC = " ESCAPE '\\'"


def _clean_term(t: str) -> str:
    return re.sub(r'["*^():{}\[\]]', " ", t).strip()


def _is_phrase(t: str) -> bool:
    return t.startswith('"') and t.endswith('"') and len(t) > 2


# ---- understanding the query words ------------------------------------------------------

@dataclass
class _Word:
    term_idx: int  # position in Query.terms
    text: str  # cleaned, lowercase
    stem: str  # index token ("" if the word is several tokens, e.g. a file name)
    phrase: bool
    last: bool  # last bare word: prefix-matched in keyword search
    msg_alts: List[str] = field(default_factory=list)  # corrected index tokens for keyword search
    name_alts: List[str] = field(default_factory=list)  # corrected title / project / file-name words
    weight: float = 1.0  # rarer words in chat names count more (inverse document frequency)


def _words(store: Store, q: Query) -> List[_Word]:
    """The meaningful words of the query, with typo corrections."""
    out: List[_Word] = []
    n = len(q.terms)
    for i, t in enumerate(q.terms):
        phrase = _is_phrase(t)
        c = _clean_term(t).lower()
        if not c or (not phrase and c in STOPWORDS):
            continue
        toks = lexicon.stems(c)
        w = _Word(i, c, toks[0] if len(toks) == 1 else "", phrase, i == n - 1 and not phrase)
        out.append(w)
    if TYPOS:
        for w in out:
            _correct(store, w)
    if NAME_IDF and out:
        names = lexicon.name_vocab(store)
        n_chats = store.db.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] or 1
        for w in out:
            df = max([names.get(w.text, 0)] + [names.get(a, 0) for a in w.name_alts])
            w.weight = math.log(1 + n_chats / (1 + (0 if w.phrase else df)))
    return out


def _correct(store: Store, w: _Word) -> None:
    if w.phrase or not w.stem or not w.text.isalpha() or lexicon.max_typos(w.text) == 0:
        return
    hits = lexicon.doc_freq(store, w.stem)
    if w.last and hits <= FEW_HITS:  # a half-typed last word is not a typo
        hits += sum(f for t, f in lexicon.message_terms(store, w.stem[0]) if t.startswith(w.stem) and t != w.stem)
    if hits > FEW_HITS:
        return  # the chats use this word: not a typo
    cands = lexicon.closest(w.text, lexicon.message_terms(store, w.stem[0]), extra=[w.stem], n=2)
    w.msg_alts = [t for t, d, f in cands if f > hits]
    if not w.msg_alts and PARTS:  # part of a joined name: "FreightLedger" in "fetchFreightLedger"
        w.msg_alts = lexicon.containing(store, w.stem)
    names = lexicon.name_vocab(store)
    if w.text not in names and not any(w.text in nm for nm in names if len(w.text) >= 4):
        cands = lexicon.closest(w.text, list(names.items()), n=2)
        w.name_alts = [t for t, d, f in cands]


# ---- keyword (message text) ---------------------------------------------------------------

# Off by default: the ranking on the owner's own index was chosen by A/B tests without it, and the
# fictional eval shows no gain. Turn it on (CHATSEARCH_EXACT_WORD_FIRST=1) only after an A/B on a real index
# (eval/probe_index.py) shows it helps.
EXACT_WORD_FIRST = os.environ.get("CHATSEARCH_EXACT_WORD_FIRST", "") == "1"


def _term_expr(t: str, prefix: bool, alts: Optional[List[str]] = None, exact_first: bool = False) -> str:
    """FTS5 expression for one query term ("" if nothing searchable is left)."""
    phrase = _is_phrase(t)
    c = _clean_term(t)
    if not c:
        return ""
    expr = f'"{c}"'
    # Prefix-match the last bare word so half-typed words still match.
    if prefix and not phrase and len(c) >= 3 and " " not in c:
        # exact_first (a one-word query): list the whole word too, so bm25 scores a message with
        # it above one that only has a longer word starting with it ("note1" before "note15").
        # Not for longer queries: it would count the last word twice against the others.
        expr = f'("{c}" OR "{c}"*)' if exact_first else expr + "*"
    if alts:
        expr = "(" + " OR ".join([expr] + [f'"{a}"' for a in alts]) + ")"
    return expr


def _fts_expr(terms: List[str], op: str, drop_stop: bool, alts: Optional[Dict[int, List[str]]] = None) -> str:
    parts = []
    for i, t in enumerate(terms):
        if drop_stop and not _is_phrase(t) and _clean_term(t).lower() in STOPWORDS:
            continue
        expr = _term_expr(t, i == len(terms) - 1, (alts or {}).get(i),
                          exact_first=EXACT_WORD_FIRST and len(terms) == 1)
        if expr:
            parts.append(expr)
    return f" {op} ".join(parts)


def _keyword(store: Store, q: Query, fw: List[str], fa: list, alts: Optional[Dict[int, List[str]]] = None,
             limit_hits: int = 4000) -> Dict[str, dict]:
    if not q.terms:
        return {}
    base = ("SELECT m.conv_id, m.idx, m.role, bm25(messages_fts) AS s, "
            f"snippet(messages_fts, 0, '{HL_START}', '{HL_END}', '…', 24) AS snip "
            "FROM messages_fts JOIN messages m ON m.rowid = messages_fts.rowid "
            "JOIN conversations c ON c.id = m.conv_id WHERE messages_fts MATCH ?")
    if fw:
        base += " AND " + " AND ".join(fw)
    base += " ORDER BY s LIMIT ?"
    rows = []
    strict = False
    # Try strict (all words) first, then loose (any meaningful word).
    for op, drop in (("AND", False), ("AND", True), ("OR", True)):
        expr = _fts_expr(q.terms, op, drop, alts)
        if not expr:
            continue
        try:
            rows = store.db.execute(base, [expr] + fa + [limit_hits]).fetchall()
        except Exception:
            rows = []
        if rows:
            strict = op == "AND"
            break
    out: Dict[str, dict] = {}
    for r in rows:
        w = -r["s"] * ROLE_WEIGHT.get(r["role"], 1.0)
        e = out.setdefault(r["conv_id"], {"best": 0.0, "count": 0, "snippets": []})
        e["count"] += 1
        e["best"] = max(e["best"], w)
        if len(e["snippets"]) < 6:
            e["snippets"].append((w, {"msg_idx": r["idx"], "role": r["role"], "text": r["snip"]}))
    for e in out.values():
        e["score"] = e["best"] * (1 + 0.15 * math.log1p(e["count"] - 1))
        e["strict"] = strict
        # Best three by role-weighted score: your own words and Claude's replies before tool output.
        e["snippets"] = [s for _, s in sorted(e["snippets"], key=lambda t: -t[0])[:3]]
    return out


def _keyword_by_word(store: Store, q: Query, words: List[_Word], fw: List[str], fa: list,
                     limit_hits: int = 3000) -> Dict[str, dict]:
    """Chat-level keyword score: each query word is looked up on its own, and a chat scores the sum of
    its best message per word. A chat that uses all the words in different messages ("ledger" in one,
    "balance" in another) then beats one that uses only one of them many times."""
    sql = ("SELECT m.conv_id, m.role, bm25(messages_fts) AS s FROM messages_fts "
           "JOIN messages m ON m.rowid = messages_fts.rowid JOIN conversations c ON c.id = m.conv_id "
           "WHERE messages_fts MATCH ?")
    if fw:
        sql += " AND " + " AND ".join(fw)
    sql += " ORDER BY s LIMIT ?"
    n_chats = store.db.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] or 1
    per_word: List[Tuple[float, Dict[str, float]]] = []
    n_msgs = store.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] or 1
    for w in words:
        expr = _term_expr(q.terms[w.term_idx], w.last, w.msg_alts)
        if not expr:
            continue
        if n_msgs > 5000 and w.stem and not w.msg_alts and lexicon.doc_freq(store, w.stem) > 0.2 * n_msgs:
            continue  # a word in most messages says little and is slow to rank
        try:
            rows = store.db.execute(sql, [expr] + fa + [limit_hits]).fetchall()
        except Exception:
            rows = []
        best: Dict[str, float] = {}
        for r in rows:
            v = -r["s"] * ROLE_WEIGHT.get(r["role"], 1.0)
            if v > best.get(r["conv_id"], 0.0):
                best[r["conv_id"]] = v
        idf = math.log(1 + n_chats / (1 + len(best)))
        per_word.append((idf, best))
    total_idf = sum(i for i, _ in per_word) or 1.0
    out: Dict[str, dict] = {}
    for idf, best in per_word:
        for cid, v in best.items():
            e = out.setdefault(cid, {"score": 0.0, "coverage": 0.0})
            e["score"] += v
            e["coverage"] += idf / total_idf
    return out


# ---- names: titles, projects, files ---------------------------------------------------------

_stem_cache: Dict[str, str] = {}


def _stem_words(words: List[str]) -> Dict[str, str]:
    """{word: index token} for single words (cached)."""
    todo = [w for w in dict.fromkeys(words) if w not in _stem_cache]
    if todo:
        toks = lexicon.stems(" ".join(todo))
        if len(toks) == len(todo):
            _stem_cache.update(zip(todo, toks))
        else:  # should not happen for name_words() output; fall back to one at a time
            for w in todo:
                t = lexicon.stems(w)
                _stem_cache[w] = t[0] if len(t) == 1 else w
        if len(_stem_cache) > 200_000:
            _stem_cache.clear()
    return {w: _stem_cache.get(w, w) for w in words}


def _word_quality(w: _Word, name_ws: List[str], stems: Dict[str, str], text_l: str) -> float:
    """How well one query word matches a name (title, project, file name): 0..1."""
    if w.phrase:
        return 1.0 if w.text in text_l else 0.0
    best = 0.0
    for nw in name_ws:
        if nw == w.text or (w.stem and stems.get(nw) == w.stem):
            return 1.0
        if nw in w.name_alts:
            best = max(best, 0.8)
        elif len(w.text) >= 3 and nw.startswith(w.text):
            best = max(best, 0.75)
        elif len(w.text) >= 4 and w.text in nw:
            best = max(best, 0.5)
    if best == 0.0 and len(w.text) >= 4 and not w.text.isalpha() and w.text in text_l:
        best = 0.9  # a fragment like "ledger_app" or "v2.1" inside the name
    return best


def _name_scores(words: List[_Word], texts: Dict[str, str]) -> Dict[str, float]:
    """{id: quality} for named things whose name matches the query words."""
    if not words:
        return {}
    per = {k: lexicon.name_words(v) for k, v in texts.items()}
    total = sum(w.weight for w in words) or 1.0
    stems = _stem_words([nw for ws in per.values() for nw in ws])
    out = {}
    for k, ws in per.items():
        tl = (texts[k] or "").lower()
        s = sum(w.weight * _word_quality(w, ws, stems, tl) for w in words) / total
        if s > 0:
            out[k] = s
    return out


def _like_any(cols: List[str], words: List[_Word]) -> Tuple[str, list]:
    pats = []
    for w in words:
        pats.append(w.text)
        pats += w.name_alts
        if w.stem and w.stem != w.text and len(w.stem) >= 3:
            pats.append(w.stem)
    pats = list(dict.fromkeys(p for p in pats if p))
    cond = " OR ".join(f"{c} LIKE ?{ESC}" for p in pats for c in cols)
    args = [_like(p) for p in pats for _ in cols]
    return cond, args


def _title(store: Store, words: List[_Word], fw: List[str], fa: list) -> Dict[str, float]:
    words = [w for w in words if len(w.text) >= 2]
    if not words:
        return {}
    cond, args = _like_any(["c.title"], words)
    sql = f"SELECT c.id, c.title FROM conversations c WHERE ({cond})"
    if fw:
        sql += " AND " + " AND ".join(fw)
    return _name_scores(words, {r["id"]: r["title"] for r in store.db.execute(sql, args + fa)})


def _project_label(project: str, cwd: str) -> str:
    base = re.split(r"[\\/]", (cwd or "").rstrip("\\/"))[-1] if cwd else ""
    proj = re.sub(r"\s*\([^)]*\)$", "", project or "")  # drop the "(branch)" suffix
    return proj if base.lower() == proj.lower() or not base else f"{proj} {base}".strip()


def _project(store: Store, words: List[_Word], fw: List[str], fa: list) -> Dict[str, float]:
    words = [w for w in words if len(w.text) >= 3]
    if not words:
        return {}
    cond, args = _like_any(["c.project", "c.cwd"], words)
    sql = f"SELECT c.id, c.project, c.cwd FROM conversations c WHERE ({cond})"
    if fw:
        sql += " AND " + " AND ".join(fw)
    labels = {r["id"]: _project_label(r["project"], r["cwd"]) for r in store.db.execute(sql, args + fa)}
    return _name_scores(words, {k: v for k, v in labels.items() if v})


def _files(store: Store, q: Query, words: List[_Word], fw: List[str], fa: list) -> Dict[str, dict]:
    explicit = bool(q.file_terms)
    if explicit:
        pats = list(q.file_terms)
    else:
        words = [w for w in words if len(w.text) >= 3]
        pats = [w.text for w in words] + [a for w in words for a in w.name_alts]
    if not pats:
        return {}
    cond = " OR ".join(f"(f.name LIKE ?{ESC} OR f.path LIKE ?{ESC})" for _ in pats)
    args = []
    for p in pats:
        args += [_like(p), _like(p)]
    sql = ("SELECT f.conv_id, f.name, f.path, f.kind, f.msg_idx FROM files f JOIN conversations c ON c.id = f.conv_id "
           f"WHERE ({cond})")
    if fw:
        sql += " AND " + " AND ".join(fw)
    rows = store.db.execute(sql + " LIMIT 5000", args + fa).fetchall()
    stems = _stem_words([nw for r in rows for nw in lexicon.name_words(r["name"])])
    whole = q.text.lower().strip()
    out: Dict[str, dict] = {}
    for r in rows:
        name_l = r["name"].lower()
        path_l = (r["path"] or "").lower()
        if explicit:
            hits = sum(1.0 if p.lower() in name_l else 0.5 for p in pats if p.lower() in name_l or p.lower() in path_l)
            quality = hits / len(pats)
        else:
            nws = lexicon.name_words(r["name"])
            per = []
            for w in words:
                v = _word_quality(w, nws, stems, name_l)
                if v == 0.0 and w.text in name_l:
                    v = 0.5
                if v == 0.0 and w.text in path_l:
                    v = 0.25  # only a folder on the way to the file
                per.append(v)
            quality = sum(w.weight * v for w, v in zip(words, per)) / (sum(w.weight for w in words) or 1.0)
            if len(whole) >= 4 and whole in name_l:
                quality = max(quality, 1.0)
        if quality <= 0:
            continue
        score = quality + (0.3 if any(p.lower() == name_l for p in pats) else 0) - 0.05 * KIND_RANK.get(r["kind"], 3)
        e = out.setdefault(r["conv_id"], {"score": 0.0, "quality": 0.0, "files": []})
        e["score"] = max(e["score"], score)
        e["quality"] = max(e["quality"], min(1.0, quality))
        if len(e["files"]) < 8 and not any(f["name"] == r["name"] and f["kind"] == r["kind"] for f in e["files"]):
            e["files"].append({"name": r["name"], "path": r["path"], "kind": r["kind"], "msg_idx": r["msg_idx"]})
    for e in out.values():
        e["files"].sort(key=lambda f: KIND_RANK.get(f["kind"], 3))
    if FILE_SIZE_DAMP > 0 and out and not explicit:
        ids = list(out)
        for i in range(0, len(ids), 500):
            batch = ids[i:i + 500]
            for cid, n in store.db.execute("SELECT conv_id, COUNT(*) FROM files WHERE conv_id IN (%s) GROUP BY conv_id"
                                           % ",".join("?" * len(batch)), batch):
                if n > 10:
                    d = 1 + FILE_SIZE_DAMP * math.log(n / 10)
                    out[cid]["quality"] /= d
                    out[cid]["score"] /= d
    return out


def _rank(d: Dict[str, float], recency: Optional[Dict[str, str]] = None) -> Dict[str, int]:
    """{id: rank} by score; equal scores go newest first."""
    items = sorted(d.items(), key=lambda kv: (recency or {}).get(kv[0], ""), reverse=True) if recency else list(d.items())
    return {cid: i for i, (cid, _) in enumerate(sorted(items, key=lambda kv: -kv[1]))}


def _matched_words(words: List[_Word], text: str) -> List[str]:
    ws = lexicon.name_words(text)
    stems = _stem_words(ws)
    tl = (text or "").lower()
    return [w.text for w in words if _word_quality(w, ws, stems, tl) > 0]


_FILE_LIKE = re.compile(r"\.[A-Za-z][A-Za-z0-9]{1,4}$|[A-Za-z0-9]_[A-Za-z0-9]")


def _looks_like_file_name(q: Query) -> bool:
    """A query word with a file extension ("deck.pptx") or an underscore ("ledger_app")."""
    return any(_FILE_LIKE.search(t) for t in q.terms if not _is_phrase(t))


def _recency(store: Store, ids) -> Dict[str, str]:
    ids = list(ids)
    out: Dict[str, str] = {}
    for i in range(0, len(ids), 500):
        batch = ids[i:i + 500]
        for r in store.db.execute("SELECT id, COALESCE(NULLIF(updated_at,''), created_at, '') FROM conversations "
                                  "WHERE id IN (%s)" % ",".join("?" * len(batch)), batch):
            out[r[0]] = r[1] or ""
    return out


def _why_text(cid: str, why: List[str], words: List[_Word], fixes: Dict[str, str], fi: Dict[str, dict],
              kw: Dict[str, dict], meta: dict) -> str:
    """A short readable reason, e.g. "title has 'ledger'; file ledger.py; words in 3 messages"."""
    def quoted(ws: List[str]) -> str:
        return ", ".join(f"'{fixes.get(w, w)}'" for w in ws[:3])

    parts = []
    if "title" in why:
        m = _matched_words(words, meta.get("title") or "")
        if m:
            parts.append("title has " + quoted(m))
    if "project" in why:
        parts.append("project " + _project_label(meta.get("project") or "", meta.get("cwd") or ""))
    if "file" in why:
        names = [f["name"] for f in fi.get(cid, {}).get("files", [])[:2]]
        if names:
            parts.append("file " + ", ".join(names))
    if "keyword" in why:
        n = kw.get(cid, {}).get("count", 0)
        parts.append(f"words in {n} message{'s' if n != 1 else ''}" if n else "words in the chat")
    if "meaning" in why:
        parts.append("similar meaning")
    text = "; ".join(parts)
    if fixes and set(why) & {"keyword", "title", "project", "file"}:
        text += " (read " + ", ".join(f"'{a}' as '{b}'" for a, b in fixes.items()) + ")"
    return text


MEANING_ONLY_MARGIN = 0.05  # see search(): how far below the best meaning match a meaning-only chat may be
MEANING_ONLY_MAX = 10  # and at most this many meaning-only chats when words matched somewhere

_DATE_RE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")


def _valid_date(value: str, notices: List[str], label: str) -> str:
    """'2025', '2025-06' or '2025-06-01'; anything else is dropped with a notice."""
    value = (value or "").strip()
    if not value:
        return ""
    if _DATE_RE.match(value):
        parts = [int(x) for x in value.split("-")]
        try:
            import datetime as _dt
            _dt.date(parts[0], parts[1] if len(parts) > 1 else 1, parts[2] if len(parts) > 2 else 1)
            return value
        except ValueError:
            pass
    notices.append(f"Ignored {label}:{value} - write dates like 2025, 2025-06 or 2025-06-01")
    return ""


def _has_quoted_phrase(q: Query) -> bool:
    return any(t.startswith('"') and t.endswith('"') and len(t) > 2 for t in q.terms)


def search(store: Store, raw: str, mode: str = "auto", sources: Optional[List[str]] = None, after: str = "",
           before: str = "", project: str = "", limit: int = 20, offset: int = 0, debug: bool = False) -> dict:
    """Return {"results": [...], "total": n, "modes_used": [...], "query": {...}, "corrections": {...}}.

    mode: auto (everything available), keyword, files, meaning.
    Each result has `why` (list of signals that matched) and `why_text` (a short readable reason).
    debug: each result also gets `parts` = {signal: [rank in that signal's list, match quality]}, for eval tools.
    """
    args = (mode, sources, after, before, project, limit, offset, debug)
    try:
        return _search(store, parse_query(raw), *args)
    except sqlite3.OperationalError as exc:
        if not _too_deep(exc):
            raise
    return _search(store, parse_query(raw, MAX_TERMS, MAX_TERM_CHARS), *args)


def _search(store: Store, q: Query, mode: str, sources: Optional[List[str]], after: str, before: str,
            project: str, limit: int, offset: int, debug: bool) -> dict:
    notices: List[str] = []
    after, q.after = _valid_date(after, notices, "after"), _valid_date(q.after, notices, "after")
    before, q.before = _valid_date(before, notices, "before"), _valid_date(q.before, notices, "before")
    fw, fa = _filters(q, sources, after, before, project)

    if not q.terms and not q.file_terms:
        sql = "SELECT c.* FROM conversations c"
        if fw:
            sql += " WHERE " + " AND ".join(fw)
        sql += " ORDER BY COALESCE(NULLIF(c.updated_at,''), c.created_at) DESC LIMIT ? OFFSET ?"
        rows = [store.row(r) for r in store.db.execute(sql, fa + [limit, offset])]
        total = store.db.execute("SELECT COUNT(*) FROM conversations c" + (" WHERE " + " AND ".join(fw) if fw else ""), fa).fetchone()[0]
        for r in rows:
            r.update(score=0.0, why=[], why_text="", snippets=[], matched_files=[])
        return {"results": rows, "total": total, "modes_used": ["recent"], "query": q.__dict__, "corrections": {},
                "notices": notices}

    sem_ready = bool(q.text) and semantic.enabled() \
        and store.db.execute("SELECT 1 FROM chunks LIMIT 1").fetchone() is not None
    if mode == "meaning" and not sem_ready:
        mode = "auto"  # meaning search not installed or not built yet: fall back to keywords
    use_kw = mode in ("auto", "keyword") and not (q.file_terms and not q.terms)
    use_files = mode in ("auto", "files", "keyword") or bool(q.file_terms)
    use_sem = mode in ("auto", "meaning") and sem_ready

    words = _words(store, q) if (use_kw or use_files) else []
    alts = {w.term_idx: w.msg_alts for w in words if w.msg_alts}
    fixes = {}  # typo -> the word it was read as, for display
    for w in words:
        if w.name_alts:
            fixes[w.text] = w.name_alts[0]
        elif w.msg_alts:
            fixes[w.text] = lexicon.surface(store, w.msg_alts[0])

    kw = _keyword(store, q, fw, fa, alts) if use_kw else {}
    kw_quality: Dict[str, float] = {}
    if use_kw and KW_CONV and len(words) >= 2 and not any(v["strict"] for v in kw.values()):
        # No message has all the words: rank chats by how many of the words they use anywhere
        # (rarer words count more), instead of a plain "any word" match.
        by_word = _keyword_by_word(store, q, words, fw, fa)
        for cid, k in kw.items():
            e = by_word.get(cid, {"score": k["score"], "coverage": 0.1})
            k["score"] = e["score"] * e["coverage"]
            kw_quality[cid] = e["coverage"]
        for cid, e in by_word.items():
            if cid not in kw:
                kw[cid] = {"best": 0.0, "count": 0, "snippets": [], "strict": False, "score": e["score"] * e["coverage"]}
                kw_quality[cid] = e["coverage"]
    together: Dict[str, float] = {}
    together_q: Dict[str, float] = {}
    if use_kw and TOGETHER and len(words) >= 2 and any(v["strict"] for v in kw.values()):
        n_chats = store.db.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] or 1
        spec = math.log(1 + n_chats / len(kw)) / math.log(1 + n_chats)
        together = {k: v["score"] for k, v in kw.items()}
        together_q = {k: spec for k in kw}
    ti = _title(store, words, fw, fa) if use_kw else {}
    pr = _project(store, words, fw, fa) if use_kw else {}
    fi = _files(store, q, words, fw, fa) if use_files else {}
    se: Dict[str, dict] = {}
    if use_sem:
        allowed = None
        if fw:
            allowed = {r[0] for r in store.db.execute("SELECT c.id FROM conversations c WHERE " + " AND ".join(fw), fa)}
        try:
            for r in semantic.search(store, q.text, allowed=allowed):
                se[r["conv_id"]] = r
        except semantic.ModelUnavailable:
            # The model files were removed and cannot be fetched again right now: words still work.
            notices.append("Meaning search is unavailable right now (its model could not be loaded); "
                           "showing word matches only.")
            use_sem = False

    lists = {
        "keyword": ({k: v["score"] for k, v in kw.items()}, kw_quality),
        "title": (ti, ti),
        "project": (pr, pr),
        "file": ({k: v["score"] for k, v in fi.items()}, {k: v["quality"] for k, v in fi.items()}),
        "meaning": ({k: v["score"] for k, v in se.items()}, {}),
        "together": (together, together_q),
    }
    # Every query word found together somewhere (see MEANING_GATE).
    words_found = any(v.get("strict") for v in kw.values()) or any(
        q_ >= 0.999 for q_ in list(kw_quality.values()) + list(ti.values()) + list(pr.values())
        + [v["quality"] for v in fi.values()])
    recency: Dict[str, str] = {}
    if RECENCY_TIEBREAK:
        ids = {cid for scores, _ in lists.values() for cid in scores}
        recency = _recency(store, ids)
    fused: Dict[str, float] = {}
    why: Dict[str, List[str]] = {}
    parts: Dict[str, dict] = {}
    for name, (scores, quality) in lists.items():
        weight = WEIGHTS[name]
        if name == "meaning" and (_looks_like_file_name(q) or _has_quoted_phrase(q)):
            # "Q3 deck.pptx" or "exact words" are things to find, not ideas: meaning only breaks ties
            weight *= FILE_QUERY_MEANING
        elif name == "meaning" and words_found:
            weight *= MEANING_GATE
        if weight <= 0:
            continue
        for cid, rank in _rank(scores, recency).items():
            qual = quality.get(cid, 1.0) if GRADED else 1.0
            fused[cid] = fused.get(cid, 0.0) + weight * qual / (RRF_K + rank + 1)
            if name != "together":  # the same evidence as "keyword", which already explains it
                why.setdefault(cid, []).append(name)
            if debug:
                parts.setdefault(cid, {})[name] = [rank + 1, round(qual, 3)]

    if se and MEANING_ONLY_MARGIN is not None and any(set(w) - {"meaning"} for w in why.values()):
        # When words matched somewhere, chats found ONLY by meaning must be close to the best
        # meaning match; otherwise they are filler ("biryni" should not list 100 chats).
        best = max(v["score"] for v in se.values())
        only = sorted((c for c, w in why.items() if w == ["meaning"]), key=lambda c: -se[c]["score"])
        for i, cid in enumerate(only):
            if i >= MEANING_ONLY_MAX or se[cid]["score"] < best - MEANING_ONLY_MARGIN:
                fused.pop(cid, None)
    ordered = sorted(fused.items(), key=lambda kv: recency.get(kv[0], ""), reverse=True)
    ordered.sort(key=lambda kv: -round(kv[1], 12))  # stable: ties stay newest first
    page = ordered[offset:offset + limit]
    metas = store.conversations_meta([cid for cid, _ in page])
    results = []
    for cid, score in page:
        r = metas.get(cid)
        if not r:
            continue
        snippets = list(kw.get(cid, {}).get("snippets", []))
        if cid in se and len(snippets) < 3:
            ch = store.db.execute("SELECT msg_idx, text FROM chunks WHERE id=?", (se[cid]["chunk_id"],)).fetchone()
            if ch and ch["msg_idx"] is not None and ch["msg_idx"] >= 0:
                text = re.sub(r"^(User|Claude): ", "", ch["text"])
                snippets.append({"msg_idx": ch["msg_idx"], "role": "meaning", "text": text[:300] + ("…" if len(text) > 300 else "")})
        r.update(
            score=round(score * 1000, 3),
            why=why.get(cid, []),
            why_text=_why_text(cid, why.get(cid, []), words, fixes, fi, kw, r),
            snippets=snippets,
            matched_files=fi.get(cid, {}).get("files", []),
            meaning_score=round(se[cid]["score"], 3) if cid in se else None,
        )
        if debug:
            r["parts"] = parts.get(cid, {})
            r["strict"] = bool(kw.get(cid, {}).get("strict"))
        results.append(r)
    modes = [m for m, on in (("keyword", use_kw), ("files", use_files), ("meaning", use_sem)) if on]
    return {"results": results, "total": len(ordered), "modes_used": modes, "query": q.__dict__,
            "corrections": fixes, "notices": notices}


def _filters(q: Query, sources: Optional[List[str]], after: str, before: str, project: str, alias: str = "c"):
    where, args = [], []
    srcs = [SOURCE_ALIASES.get(s.lower(), s) for s in (sources or [])] + q.sources
    if srcs:
        where.append(f"{alias}.source IN (%s)" % ",".join("?" * len(srcs)))
        args += srcs
    a = after or q.after
    if a:
        where.append(f"COALESCE(NULLIF({alias}.updated_at,''), {alias}.created_at) >= ?")
        args.append(a)
    b = before or q.before
    if b:
        # Strictly before the date: before:2025-07 means up to the end of June 2025.
        where.append(f"COALESCE(NULLIF({alias}.created_at,''), {alias}.updated_at, '') BETWEEN '0' AND ?")
        args.append(b)
    p = project or q.project
    if p:
        where.append(f"({alias}.project LIKE ?{ESC} OR {alias}.cwd LIKE ?{ESC})")
        args += [_like(p), _like(p)]
    return where, args


def find_files(store: Store, name: str, limit: int = 50) -> List[dict]:
    """Every indexed file whose name or path contains `name`, newest chat first."""
    if len(name) > 10_000:
        return []  # SQLite refuses a LIKE pattern this long, and no indexed name or path is that long
    rows = store.db.execute(
        "SELECT f.name, f.path, f.kind, f.msg_idx, c.id AS conv_id, c.title, c.source, c.updated_at, c.url, c.resume_cmd, c.cwd "
        "FROM files f JOIN conversations c ON c.id=f.conv_id WHERE f.name LIKE ?" + ESC + " OR f.path LIKE ?" + ESC + " "
        "ORDER BY c.updated_at DESC LIMIT ?",
        (_like(name), _like(name), limit),
    )
    return [store.row(r) for r in rows]
