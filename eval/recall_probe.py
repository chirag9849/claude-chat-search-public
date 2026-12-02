"""The recall benchmark's query classes, cut from YOUR index: prints numbers only.

    python -m eval.recall_probe               # each class, current settings
    python -m eval.recall_probe --ab          # each class twice: the recall changes off, then on
    python -m eval.recall_probe --set FILE_SIZE_DAMP=0 --set lexicon.MIN_DOC=2

`eval.recall` measures these classes on a made-up history. This tool makes the same kinds of
query from real chats, the way `probe_index` does: it copies the index read-only to a temp
folder, picks chats at random (seeded), cuts a query of each class from one chat and records
where that chat ranks. Only the source chat counts as right, so the numbers are a lower bound.

Nothing is printed but class names and numbers: no query text, no chat ids, no titles, no paths.

Classes (the synonym class needs a person to write descriptions, so it is left out here):
  exact_rare        a word found in this chat only
  common_plus_rare  a word found in at most 3 chats, plus a word found in many
  two_words         two rare words from messages at least 6 apart
  misspelt          a rare word of 6+ letters with one or two slips typed
  stem              another form of a rare word (-ing / -ed / -s / -ion) that has the same stem
  identifier        the tail of a snake_case, camelCase, kebab-case or dotted name
  number            a version (1.2.3) or a 4+ digit number found in this chat only
  error             three words of an error line (... Error: ...)
  title_only        a title word that is not in any of the chat's messages
  assistant_only    a rare word only in Claude's replies
  code_only         a rare word only inside code blocks or tool / file text
  hinglish          a rare Hinglish-looking word typed with one vowel or z/j spelled the other way
  old_long          a rare word plus a common word from a 100+ message chat half a year older than the newest
"""

from __future__ import annotations

import argparse
import importlib
import json
import random
import re
import statistics
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional

from chatsearch import lexicon, paths
from chatsearch.search import search
from chatsearch.store import Store
from eval.probe_index import _STOP, _copy_db
from eval.recall_corpus import CLASSES, _typo

# Settings each recall change added, with the value that turns the change off. --ab runs both.
CHANGES = [("chatsearch.lexicon", "MIN_DOC", 2), ("chatsearch.search", "PARTS", False)]

_WORD = re.compile(r"(?<![\w.\-])[A-Za-z]{5,24}(?![\w\-])")
_CODE = re.compile(r"```.*?```", re.S)
_IDENT = [
    re.compile(r"\b([a-z][a-z0-9]+(?:_[a-z0-9]+){2,})\b"),  # snake_case, 3+ parts
    re.compile(r"\b([a-z]+(?:[A-Z][a-z0-9]+){2,})\b"),  # camelCase, 3+ parts
    re.compile(r"(?<![\w-])([a-z][a-z0-9]+(?:-[a-z0-9]+){2,})(?![\w-])"),  # kebab-case, 3+ parts
    re.compile(r"\b([a-z_][a-z0-9_]+(?:\.[a-z_][a-z0-9_]+){2,})\b"),  # dotted.path, 3+ parts
]
_NUM = re.compile(r"(?<![\w.])(\d+\.\d+\.\d+|\d{4,7})(?![\w.])")
_ERR = re.compile(r"\b([A-Za-z]*(?:Error|Exception))\b:? +([^\n]{8,120})")
_HINGLISH = re.compile(r"(aa|ee|oo|z)")
_HINGLISH_CUE = set("hai hain nahi kya kaise yaar abhi kuch bahut accha theek mujhe tum karo".split())


def _chats_with(db, token_query: str) -> int:
    try:
        return db.execute("SELECT COUNT(DISTINCT m.conv_id) FROM messages_fts f JOIN messages m ON m.rowid = f.rowid "
                          "WHERE messages_fts MATCH ?", (token_query,)).fetchone()[0]
    except Exception:
        return 99


def _chats_like(db, text: str) -> int:
    return db.execute("SELECT COUNT(DISTINCT conv_id) FROM messages WHERE instr(lower(text), ?) > 0",
                      (text.lower(),)).fetchone()[0]


class Cutter:
    def __init__(self, store: Store, seed: int):
        self.db = store.db
        self.rng = random.Random(seed)
        self.freq: Dict[str, int] = {}
        self.n_chats = self.db.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] or 1
        self.common_min = max(5, self.n_chats // 20)

    def f(self, word: str) -> int:
        if word not in self.freq:
            self.freq[word] = _chats_with(self.db, '"' + word.replace('"', "") + '"')
        return self.freq[word]

    def words(self, text: str) -> List[str]:
        out = []
        for w in dict.fromkeys(x.lower() for x in _WORD.findall(text)):
            if w not in _STOP:
                out.append(w)
        self.rng.shuffle(out)
        return out[:30]

    def rare(self, text: str, most: int = 1) -> List[str]:
        return [w for w in self.words(text) if 1 <= self.f(w) <= most]

    def common(self, text: str) -> List[str]:
        return [w for w in self.words(text) if self.f(w) >= self.common_min and self.f(w) < self.n_chats // 2]

    def cut(self, cls: str, cid: str, msgs: list, title: str, meta) -> Optional[str]:
        rng = self.rng
        all_text = "\n".join(m["text"] for m in msgs)
        if cls == "exact_rare":
            w = self.rare(rng.choice(msgs)["text"])
            return w[0] if w else None
        if cls == "common_plus_rare":
            m = rng.choice(msgs)["text"]
            r, c = self.rare(m, 3), self.common(m)
            return f"{c[0]} {r[0]}" if r and c else None
        if cls == "two_words":
            if len(msgs) < 8:
                return None
            i = rng.randrange(0, len(msgs) - 6)
            j = rng.randrange(i + 6, len(msgs))
            a, b = self.rare(msgs[i]["text"], 3), self.rare(msgs[j]["text"], 3)
            a = [w for w in a if w not in b]
            return f"{a[0]} {b[0]}" if a and b else None
        if cls in ("misspelt", "hinglish"):
            cands = [w for w in self.rare(rng.choice(msgs)["text"], 2) if len(w) >= 6]
            if cls == "hinglish":
                if not (_HINGLISH_CUE & set(re.findall(r"[a-z]+", all_text.lower()))):
                    return None
                cands = [w for w in cands if _HINGLISH.search(w)]
                if not cands:
                    return None
                w = cands[0]
                hits = [mm.start() for mm in _HINGLISH.finditer(w)]
                k = rng.choice(hits)
                typed = w[:k] + {"aa": "a", "ee": "i", "oo": "u", "z": "j"}[_HINGLISH.match(w, k).group(1)] + \
                    w[k + len(_HINGLISH.match(w, k).group(1)):]
            else:
                if not cands:
                    return None
                typed = _typo(rng, cands[0])
            return typed if self.f(typed) == 0 else None
        if cls == "stem":
            for w in self.rare(rng.choice(msgs)["text"], 2):
                for a, b in (("ing", "ed"), ("ed", "ing"), ("ions", "ion"), ("es", ""), ("s", ""), ("ation", "ated")):
                    if w.endswith(a) and len(w) > len(a) + 4:
                        t = w[: len(w) - len(a)] + b
                        if t != w and lexicon.stems(t) == lexicon.stems(w) and _chats_like(self.db, t) == 0:
                            return t
            return None
        if cls == "identifier":
            found = []
            for pat in _IDENT:
                found += pat.findall(all_text)
            rng.shuffle(found)
            for ident in found[:6]:
                if _chats_like(self.db, ident) != 1:
                    continue
                if "_" in ident:
                    parts = ident.split("_")
                    return "_".join(parts[1:])
                if "-" in ident:
                    return "-".join(ident.split("-")[:2])
                if "." in ident:
                    return ".".join(ident.split(".")[1:])
                parts = re.findall(r"[A-Z]?[a-z0-9]+", ident)
                return "".join(p.capitalize() for p in parts[1:])
            return None
        if cls == "number":
            found = list(dict.fromkeys(_NUM.findall(all_text)))
            rng.shuffle(found)
            for n in found[:6]:
                if not re.fullmatch(r"(19|20)\d\d", n) and _chats_like(self.db, n) == 1:
                    return n
            return None
        if cls == "error":
            found = _ERR.findall(all_text)
            if not found:
                return None
            name, rest = rng.choice(found)
            if _chats_like(self.db, rest[:60]) != 1:
                return None
            words = [w for w in re.findall(r"[A-Za-z]{3,}", rest) if w.lower() not in _STOP][:2]
            return " ".join([name] + words) if words else None
        if cls == "title_only":
            body = set(re.findall(r"[a-z]+", all_text.lower()))
            ws = [w.lower() for w in re.findall(r"[A-Za-z]{5,}", title or "")]
            ws = [w for w in ws if w not in body and w not in _STOP]
            ws = [w for w in ws if self.db.execute("SELECT COUNT(*) FROM conversations WHERE instr(lower(title), ?) > 0",
                                                    (w,)).fetchone()[0] <= 3]
            return ws[0] if ws else None
        if cls in ("assistant_only", "code_only"):
            if cls == "assistant_only":
                inside = [m["text"] for m in msgs if m["role"] == "assistant"]
                outside = [m["text"] for m in msgs if m["role"] != "assistant"]
            else:
                inside = [m["text"] for m in msgs if m["role"] == "tool"] + \
                    [b for m in msgs if m["role"] != "tool" for b in _CODE.findall(m["text"])]
                outside = [_CODE.sub(" ", m["text"]) for m in msgs if m["role"] != "tool"]
            if not inside:
                return None
            rest = " ".join(outside).lower()
            for w in self.rare(rng.choice(inside)):
                if w not in rest:
                    return w
            return None
        if cls == "old_long":
            n_msgs, created, newest = meta
            if n_msgs < 100 or not created or created > _months_before(newest, 6):
                return None
            m = rng.choice(msgs)["text"]
            r, c = self.rare(m, 5), self.common(m)
            return f"{c[0]} {r[0]}" if r and c else None
        return None


def _months_before(iso: str, months: int) -> str:
    y, mo = int(iso[:4]), int(iso[5:7]) - months
    while mo < 1:
        y, mo = y - 1, mo + 12
    return f"{y:04d}-{mo:02d}{iso[7:]}"


def make(store: Store, per_class: int, seed: int) -> List[dict]:
    c = Cutter(store, seed)
    newest = store.db.execute("SELECT MAX(updated_at) FROM conversations").fetchone()[0] or "2100-01-01"
    rows = store.db.execute("SELECT id, title, n_messages, created_at FROM conversations ORDER BY id").fetchall()
    order = list(rows)
    c.rng.shuffle(order)
    probes = []
    for cls in CLASSES:
        if cls == "synonym":
            continue
        got, tries = 0, 0
        for r in order:
            if got >= per_class or tries > per_class * 40:
                break
            tries += 1
            msgs = store.db.execute("SELECT idx, role, text FROM messages WHERE conv_id=? ORDER BY idx LIMIT 400",
                                    (r["id"],)).fetchall()
            if not msgs:
                continue
            q = c.cut(cls, r["id"], msgs, r["title"], (r["n_messages"] or len(msgs), r["created_at"], newest))
            if q:
                probes.append({"class": cls, "q": q, "chat": r["id"]})
                got += 1
        c.rng.shuffle(order)
    return probes


def run(store: Store, probes: List[dict]) -> dict:
    with lexicon._lock:
        lexicon._cache.clear()  # vocabularies cached under other settings
    for p in probes:
        t = time.perf_counter()
        ids = [r["id"] for r in search(store, p["q"], limit=10)["results"]]
        p["ms"] = (time.perf_counter() - t) * 1000
        p["rank"] = next((i + 1 for i, x in enumerate(ids) if x == p["chat"]), None)
    out = {}
    for cls in [c for c in CLASSES if c != "synonym"] + ["ALL"]:
        ps = [p for p in probes if cls in ("ALL", p["class"])]
        if not ps:
            out[cls] = None
            continue
        n = len(ps)
        ms = sorted(p["ms"] for p in ps)
        out[cls] = {"n": n, "r1": round(100 * sum(1 for p in ps if p["rank"] == 1) / n, 1),
                    "r3": round(100 * sum(1 for p in ps if p["rank"] and p["rank"] <= 3) / n, 1),
                    "r10": round(100 * sum(1 for p in ps if p["rank"]) / n, 1),
                    "mrr": round(sum(1 / p["rank"] for p in ps if p["rank"]) / n, 3),
                    "p50": round(statistics.median(ms), 1), "p95": round(ms[max(0, int(round(0.95 * n)) - 1)], 1)}
    return out


def _set(name: str, val) -> object:
    mod = "chatsearch.search"
    if "." in name and not name.startswith("WEIGHTS."):
        mod, name = "chatsearch." + name.rsplit(".", 1)[0], name.rsplit(".", 1)[1]
    m = importlib.import_module(mod)
    if name.startswith("WEIGHTS."):
        key = name.split(".", 1)[1]
        old = m.WEIGHTS[key]
        m.WEIGHTS[key] = float(val)
        return old
    if not hasattr(m, name):
        raise SystemExit(f"Unknown setting {mod}.{name}")
    old = getattr(m, name)
    setattr(m, name, type(old)(float(val)) if isinstance(old, (int, float, bool)) else val)
    return old


def _table(res: dict, label: str) -> str:
    lines = [label, f"{'class':18} {'n':>3} {'r@1':>6} {'r@3':>6} {'r@10':>6} {'MRR':>6} {'p50ms':>7} {'p95ms':>7}"]
    for cls, m in res.items():
        if m:
            lines.append(f"{cls:18} {m['n']:>3} {m['r1']:>6} {m['r3']:>6} {m['r10']:>6} {m['mrr']:>6} "
                         f"{m['p50']:>7} {m['p95']:>7}")
        else:
            lines.append(f"{cls:18}   0  (no chat had one)")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", help="index file (default: your normal index)")
    ap.add_argument("--per-class", type=int, default=30)
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--ab", action="store_true", help="run with the recall changes off, then on")
    ap.add_argument("--set", action="append", default=[], metavar="NAME=VALUE",
                    help="a search setting (FILE_SIZE_DAMP=0, WEIGHTS.file=1, lexicon.MIN_DOC=2)")
    ap.add_argument("--json", help="write the numbers (no query text) to this file")
    a = ap.parse_args(argv)
    for kv in a.set:
        name, _, val = kv.partition("=")
        _set(name, val)
    src = Path(a.db) if a.db else paths.db_path()
    if not src.exists():
        raise SystemExit("No index found.")
    out = {}
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "probe.db"
        _copy_db(src, copy)
        store = Store(copy)
        try:
            probes = make(store, a.per_class, a.seed)
            if a.ab:
                saved = []
                for mod, name, off in CHANGES:
                    m = importlib.import_module(mod)
                    saved.append((m, name, getattr(m, name)))
                    setattr(m, name, off)
                out["changes off"] = run(store, [dict(p) for p in probes])
                for m, name, val in saved:
                    setattr(m, name, val)
            out["current" if not a.ab else "changes on"] = run(store, [dict(p) for p in probes])
        finally:
            store.close()
    for label, res in out.items():
        print(_table(res, label))
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
