"""Export a word map of the index, for drawing a map of your chats.

    python -m chatsearch.chatmap [--out FILE] [--db FILE]

Writes chat_map.json (default: next to the index) with:

    totals   number of chats, words and links, and when the file was made
    words    the most telling words: the word, its rarity weight (the same formula the search
             uses: ln(1 + chats / (1 + chats with the word))), the number of chats it is in,
             and its group
    links    pairs of those words with the number of chats that use both
    groups   up to 10 groups of words that are used together, for colour and placement

What it never contains: message text, chat titles, file names, project or folder names, ids,
dates of chats, or any word that looks private. A word is left out when it:
    - is in fewer than MIN_CHATS chats (a word from one chat never appears),
    - is not a plain word of letters (numbers, phone or account numbers, keys, ids),
    - looks like a key (no vowel, or a long run of consonants),
    - is part of an email address, a web address or a key-like token in the chats,
    - is mostly written with a capital letter inside a sentence (names of people and places),
    - is a word of a project name, folder name or file name,
    - matches a .publiccheck block list in the repo root (if there is one) or your own block file
      (chat_map_block.txt next to the index: one word or "re:" pattern per line).
Tool output (role "tool") is not read: only what you and Claude wrote.

Off switch: set CHATSEARCH_CHATMAP=off and the command writes nothing.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from chatsearch import paths
from chatsearch.lexicon import name_words
from chatsearch.store import Store

VERSION = 1
MIN_CHATS = 3  # a word must be in at least this many chats
MAX_SHARE = 0.5  # a word in more than half the chats tells nothing
POOL = 4000  # candidates read from the index, most used first
WORDS = 300
LINKS = 900
MIN_LINK = 2  # a link needs at least this many shared chats
GROUPS = 10
SAMPLE = 40  # messages read per word for the privacy checks
MAX_LEN = 20

_WORD = re.compile(r"^[^\W\d_]{3,%d}$" % MAX_LEN)
_VOWELS = set("aeiouyàáâäãåèéêëìíîïòóôöõùúûüÿ")
_CONSONANT_RUN = re.compile(r"[bcdfghjklmnpqrstvwxz]{5,}")
_ADDRESS = re.compile(r"@|://|www\.", re.IGNORECASE)
# a key or token: a known key prefix, or a long run of letters, digits, - and _
_KEYLIKE = re.compile(r"(?<![a-z0-9])(sk|pk|rk|ghp|gho|ghs|github_pat|xox[abprs]|akia|aiza|eyj)[-_]|[A-Za-z0-9_\-]{24,}",
                      re.IGNORECASE)
_STARTERS = ".!?:\n\r\"'([-*#>`|"
STOP = frozenset("""
about above after again against also although always among another anything around because been before
being below between both cannot could does doing done down during each either else enough even every
from further have having here hers herself himself however into itself just like made make many might
more most much must myself need never once only other ought ours ourselves over same shall should since
some such than that their theirs them themselves then there these they this those though through thus
under until upon very want were what when where whether which while whom whose will with within without
would your yours yourself yourselves the and for are but not you all any can had her was one our out
has him his how its may new now old see two way who did get got let put say she too use yes okay sure
please thanks thank also really still well here there something someone anyone everything nothing
""".split())


def enabled() -> bool:
    return os.environ.get("CHATSEARCH_CHATMAP", "").strip().lower() not in ("off", "0", "false", "no")


# ---- block lists ------------------------------------------------------------------------

def _load_patterns(lines: Iterable[str]) -> List[re.Pattern]:
    out = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            if line.startswith("re:"):
                out.append(re.compile(line[3:]))
            else:
                out.append(re.compile(r"(?<![^\W_])" + re.escape(line) + r"(?![^\W_])", re.IGNORECASE))
        except re.error:
            continue
    return out


def block_patterns(extra: Sequence[Path] = ()) -> List[re.Pattern]:
    """A .publiccheck block list in the repo root (if any), your own block file, and any extra files."""
    files = [Path(__file__).resolve().parent.parent / ".publiccheck", paths.data_dir() / "chat_map_block.txt"]
    pats: List[re.Pattern] = []
    for f in list(files) + list(extra):
        try:
            pats += _load_patterns(Path(f).read_text(encoding="utf-8").splitlines())
        except OSError:
            continue
    return pats


# ---- checks on one word -------------------------------------------------------------------

def plain_word(word: str) -> bool:
    """Letters only, 3 to MAX_LEN long, with a vowel and no long consonant run (not a key or an id)."""
    if not _WORD.match(word):
        return False
    low = word.lower()
    if low in STOP:
        return False
    if low.isascii() and (not (set(low) & _VOWELS) or _CONSONANT_RUN.search(low)):
        return False
    return True


def blocked(word: str, patterns: Sequence[re.Pattern]) -> bool:
    return any(p.search(word) for p in patterns)


def usage(word_stem: str, texts: Iterable[str]) -> Tuple[Optional[str], bool]:
    """(the commonest written form, looks private) from sample messages.

    Private: any use inside an email or web address, or a name (written with a capital inside a
    sentence at least half the time it appears inside a sentence)."""
    pat = re.compile(r"(?<![^\W_])(" + re.escape(word_stem) + r"[^\W\d_]*)", re.IGNORECASE)
    forms: Counter = Counter()
    mid = caps = 0
    for text in texts:
        for m in pat.finditer(text):
            s, e = m.span()
            # the whole token around the word, split only on spaces
            ts = s
            while ts > 0 and not text[ts - 1].isspace():
                ts -= 1
            te = e
            while te < len(text) and not text[te].isspace():
                te += 1
            token = text[ts:te]
            if _ADDRESS.search(token) or _KEYLIKE.search(token):
                return None, True
            if any(ch.isdigit() for ch in token):
                continue  # glued to a number: an id, not a use of the word
            forms[m.group(1).lower()] += 1
            before = text[:s].rstrip(" \t")
            if before and before[-1] not in _STARTERS:
                mid += 1
                caps += m.group(1)[0].isupper()
    if mid >= 2 and caps * 2 >= mid:
        return None, True
    if not forms:
        return None, False
    word = min(forms, key=lambda w: (-forms[w], len(w)))
    return word, False


# ---- reading the index -------------------------------------------------------------------

def _name_parts(store: Store) -> Set[str]:
    """Words of project names, folder names and file names: never shown on the map."""
    out: Set[str] = set()
    for r in store.db.execute("SELECT project, cwd FROM conversations"):
        for part in [r["project"] or ""] + re.split(r"[\\/]", r["cwd"] or ""):
            out.update(name_words(part, joins=True))
    for r in store.db.execute("SELECT DISTINCT name FROM files"):
        out.update(name_words(r["name"] or "", joins=True))
    return {w for w in out if len(w) >= 3}


def _candidates(store: Store, min_docs: int, pool: int) -> List[str]:
    store.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.chatmap_vocab "
                     "USING fts5vocab(main, messages_fts, 'row')")
    rows = store.db.execute("SELECT term, doc FROM temp.chatmap_vocab WHERE doc >= ? ORDER BY doc DESC",
                            (min_docs,)).fetchall()
    out = []
    for term, _doc in rows:
        if plain_word(term):
            out.append(term)
            if len(out) >= pool:
                break
    return out


def _chats_and_sample(store: Store, stem: str) -> Tuple[Set[str], List[str]]:
    q = '"' + stem.replace('"', '""') + '"'
    try:
        chats = {r[0] for r in store.db.execute(
            "SELECT DISTINCT m.conv_id FROM messages_fts JOIN messages m ON m.rowid = messages_fts.rowid "
            "WHERE messages_fts MATCH ? AND m.role != 'tool'", (q,))}
        texts = [r[0] for r in store.db.execute(
            "SELECT m.text FROM messages_fts JOIN messages m ON m.rowid = messages_fts.rowid "
            "WHERE messages_fts MATCH ? AND m.role != 'tool' LIMIT ?", (q, SAMPLE))]
    except Exception:
        return set(), []
    return chats, texts


def _groups(n: int, links: Sequence[Tuple[int, int, int]], max_groups: int) -> List[int]:
    """Words used together get the same group (weighted label propagation, fixed order, so the
    same index gives the same groups). The biggest max_groups - 1 groups keep their own colour;
    the rest share the last one."""
    adj: Dict[int, List[Tuple[int, int]]] = defaultdict(list)
    for a, b, c in links:
        adj[a].append((b, c))
        adj[b].append((a, c))
    label = list(range(n))
    for _ in range(30):
        changed = False
        for i in range(n):
            if not adj[i]:
                continue
            score: Dict[int, int] = defaultdict(int)
            for j, c in adj[i]:
                score[label[j]] += c
            best = max(score, key=lambda k: (score[k], -k))
            if best != label[i] and score[best] > score.get(label[i], 0):
                label[i] = best
                changed = True
        if not changed:
            break
    sizes = Counter(label)
    keep = [lab for lab, _ in sorted(sizes.items(), key=lambda kv: (-kv[1], kv[0]))[:max_groups - 1]]
    index = {lab: k for k, lab in enumerate(keep)}
    rest = len(keep)
    return [index.get(lab, rest) for lab in label]


def build(store: Store, words: int = WORDS, links: int = LINKS, min_chats: int = MIN_CHATS,
          patterns: Optional[Sequence[re.Pattern]] = None, now: Optional[float] = None) -> dict:
    """The map as a dict, ready for json.dumps. Reads the index only."""
    min_chats = max(2, int(min_chats))
    pats = block_patterns() if patterns is None else list(patterns)
    n_chats = store.db.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] or 0
    names = _name_parts(store)
    picked: List[Tuple[float, str, Set[str]]] = []
    seen: Set[str] = set()
    for stem in _candidates(store, min_chats, POOL):
        if stem in names or blocked(stem, pats):
            continue
        chats, texts = _chats_and_sample(store, stem)
        if len(chats) < min_chats or (n_chats and len(chats) > MAX_SHARE * n_chats):
            continue
        word, private = usage(stem, texts)
        if private or not word or word in seen:
            continue
        if not plain_word(word) or word in names or blocked(word, pats):
            continue
        seen.add(word)
        weight = math.log(1 + n_chats / (1 + len(chats)))
        picked.append((len(chats) * weight, word, chats))
    picked.sort(key=lambda t: (-t[0], t[1]))
    picked = picked[:max(0, int(words))]
    by_chat: Dict[str, List[int]] = defaultdict(list)
    for i, (_s, _w, chats) in enumerate(picked):
        for c in chats:
            by_chat[c].append(i)
    pair: Counter = Counter()
    for ids in by_chat.values():
        ids = sorted(ids)
        for x in range(len(ids)):
            for y in range(x + 1, len(ids)):
                pair[(ids[x], ids[y])] += 1
    kept = sorted(((a, b, c) for (a, b), c in pair.items() if c >= MIN_LINK), key=lambda t: (-t[2], t[0], t[1]))
    kept = kept[:max(0, int(links))]
    group = _groups(len(picked), kept, GROUPS)
    degree: Counter = Counter()
    for a, b, c in kept:
        degree[a] += c
        degree[b] += c
    group_ids = sorted(set(group))
    groups = []
    for g in group_ids:
        members = [i for i in range(len(picked)) if group[i] == g]
        lead = max(members, key=lambda i: (degree[i], picked[i][0], -i))
        groups.append({"name": picked[lead][1], "size": len(members)})
    remap = {g: k for k, g in enumerate(group_ids)}
    return {
        "version": VERSION,
        "made": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now if now is not None else time.time())),
        "totals": {"chats": n_chats, "words": len(picked), "links": len(kept), "groups": len(groups)},
        "words": [{"w": w, "weight": round(math.log(1 + n_chats / (1 + len(chats))), 3), "chats": len(chats),
                   "g": remap[group[i]]} for i, (_s, w, chats) in enumerate(picked)],
        "links": [[a, b, c] for a, b, c in kept],
        "groups": groups,
    }


def write(data: dict, out: Path) -> Path:
    """Write atomically, so a reader never sees half a file."""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".chat_map.", suffix=".tmp", dir=str(out.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, out)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return out


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m chatsearch.chatmap", description="Write chat_map.json (words only).")
    ap.add_argument("--out", type=Path, help="output file (default: chat_map.json next to the index)")
    ap.add_argument("--db", type=Path, help="index file (default: the normal index)")
    ap.add_argument("--words", type=int, default=WORDS)
    ap.add_argument("--links", type=int, default=LINKS)
    ap.add_argument("--min-chats", type=int, default=MIN_CHATS)
    args = ap.parse_args(argv)
    if not enabled():
        print("chat map export is off (CHATSEARCH_CHATMAP=off)")
        return 0
    store = Store(args.db) if args.db else Store()
    try:
        data = build(store, args.words, args.links, args.min_chats)
    finally:
        store.close()
    out = write(data, args.out or paths.data_dir() / "chat_map.json")
    t = data["totals"]
    print(f"wrote {out}: {t['words']} words, {t['links']} links, {t['groups']} groups from {t['chats']} chats")
    return 0


if __name__ == "__main__":
    sys.exit(main())
