"""Probe a real index: can search find a chat again from a few words taken out of it?

The hand-made eval (run_eval.py) uses a fictional history. This probe runs on YOUR index instead, so it shows
how search does on real chats, without anyone writing queries by hand:

1. Pick chats at random (seeded, so a re-run picks the same ones).
2. From each, take one message of each kind that is long enough: something you typed, Claude's reply, and
   tool or file text (file contents Claude wrote or read, command output, uploaded files).
3. Make queries the way a person recalls a chat:
   - rare:    the two least common words of that message (a strong memory: "zebrafish assay")
   - topical: two words that appear in a few other chats too (a weaker memory, harder to rank)
   - phrase:  four words in a row from the middle of the message, typed without quotes
4. Search and record where the chat it came from is ranked.

Only the source chat counts as right, so "topical" is a lower bound: another chat with both words may be a fair
answer too. Nothing is written to your index: it is copied to a temp folder first and the copy is searched.

    python -m eval.probe_index                # 60 chats, prints a summary
    python -m eval.probe_index --n 150 --show-misses
    python -m eval.probe_index --json probe.json
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sqlite3
import statistics
import tempfile
import time
from pathlib import Path

from chatsearch import paths
from chatsearch.search import search
from chatsearch.store import Store

KINDS = {"user": "typed", "assistant": "reply", "tool": "file/tool"}
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]{4,}")
_STOP = set("""
about above after again against along already although always among another anything around because
before being below between could doesn during either every first found further going hasn haven having here
however input itself lines might never nothing number other output please quite rather really right second
should since something still their there these thing things think those though three through under until using
where whether which while within without would yours false return value print import class string files
claude system message model chats """.split())


def _copy_db(src: Path, dst: Path) -> None:
    """Copy the index with SQLite's backup API from a read-only connection: the original is never written."""
    a = sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True)
    b = sqlite3.connect(str(dst))
    try:
        a.backup(b)
    finally:
        a.close()
        b.close()


def _chat_freq(store: Store, word: str, cache: dict) -> int:
    """How many chats contain the word (after stemming, as search sees it)."""
    if word not in cache:
        cache[word] = store.db.execute(
            "SELECT COUNT(DISTINCT m.conv_id) FROM messages_fts f JOIN messages m ON m.rowid = f.rowid "
            "WHERE messages_fts MATCH ?", ('"' + word + '"',)).fetchone()[0]
    return cache[word]


def _candidates(text: str) -> list:
    seen, out = set(), []
    for w in _WORD.findall(text):
        lw = w.lower()
        if lw in _STOP or lw in seen or lw.isdigit() or sum(c.isdigit() for c in lw) > 2:
            continue
        seen.add(lw)
        out.append(lw)
    return out


def _phrase(text: str, rng: random.Random) -> str:
    words = re.findall(r"[^\W_]+", text)
    if len(words) < 12:
        return ""
    start = rng.randrange(len(words) // 4, max(len(words) // 4 + 1, 3 * len(words) // 4 - 4))
    return " ".join(words[start:start + 4])


def make_probes(store: Store, n: int, seed: int) -> list:
    rng = random.Random(seed)
    ids = [r["id"] for r in store.db.execute("SELECT id FROM conversations ORDER BY id")]
    rng.shuffle(ids)
    total = len(ids)
    topical_max = max(5, total // 20)
    cache: dict = {}
    probes = []
    for cid in ids[:n]:
        rows = store.db.execute(
            "SELECT idx, role, text FROM messages WHERE conv_id=? AND length(text) >= 200 ORDER BY idx",
            (cid,)).fetchall()
        by_kind: dict = {}
        for r in rows:
            by_kind.setdefault(KINDS.get(r["role"], "reply"), []).append(r)
        for kind, msgs in sorted(by_kind.items()):
            m = rng.choice(msgs)
            words = _candidates(m["text"])
            rng.shuffle(words)
            scored = [(w, _chat_freq(store, w, cache)) for w in words[:25]]
            scored = [(w, f) for w, f in scored if f >= 1]
            rare = sorted(scored, key=lambda t: t[1])[:2]
            topical = [t for t in scored if 2 <= t[1] <= topical_max][:2]
            base = {"chat": cid, "kind": kind, "msg": m["idx"]}
            if len(rare) == 2:
                probes.append({**base, "type": "rare", "query": " ".join(w for w, _ in rare)})
            if len(topical) == 2:
                probes.append({**base, "type": "topical", "query": " ".join(w for w, _ in topical)})
            ph = _phrase(m["text"], rng)
            if ph:
                probes.append({**base, "type": "phrase", "query": ph})
    return probes


def _raw_file_texts(files: list) -> list:
    """Full file text from a Claude Code session's raw transcript, before the index trims it:
    what Claude wrote (Write), the new text of edits (Edit, MultiEdit, NotebookEdit) and what tools returned
    (file reads, command output). Returns (label, text) pairs."""
    from chatsearch.ingest.claude_code import _iter_events, _tool_result_text

    out = []
    for f in files:
        for ev in _iter_events(f):
            msg = ev.get("message")
            content = msg.get("content") if isinstance(msg, dict) else None
            if not isinstance(content, list):
                continue
            for b in content:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use" and isinstance(b.get("input"), dict):
                    inp, name = b["input"], str(b.get("name") or "")
                    if name == "Write" and isinstance(inp.get("content"), str):
                        out.append(("written", inp["content"]))
                    elif name in ("Edit", "NotebookEdit"):
                        t = inp.get("new_string") or inp.get("new_source")
                        if isinstance(t, str):
                            out.append(("edited", t))
                    elif name == "MultiEdit" and isinstance(inp.get("edits"), list):
                        t = "\n".join(e.get("new_string", "") for e in inp["edits"] if isinstance(e, dict))
                        out.append(("edited", t))
                elif b.get("type") == "tool_result":
                    out.append(("tool output", _tool_result_text(b.get("content"))))
    return [(k, t) for k, t in out if isinstance(t, str) and len(t) >= 200]


def make_file_probes(store: Store, n: int, seed: int) -> list:
    """Queries from text inside files, read from the raw transcripts. Each probe notes how far into the text
    the words were (chars), since the index keeps only the start of long file text."""
    from chatsearch.ingest import claude_code

    rng = random.Random(seed + 1)
    groups = claude_code.discover(paths.claude_code_dirs())
    ids = [r["id"][3:] for r in store.db.execute("SELECT id FROM conversations WHERE source='claude-code' ORDER BY id")]
    ids = [i for i in ids if i in groups]
    rng.shuffle(ids)
    cache: dict = {}
    probes = []
    for sid in ids:
        if len(probes) >= n:
            break
        texts = _raw_file_texts(groups[sid])
        if not texts:
            continue
        label, text = rng.choice(texts)
        start = rng.randrange(0, max(1, len(text) - 300))
        window = text[start:start + 300]
        window = re.sub(r"^\w*\W|\W\w*$", " ", window) if start else re.sub(r"\W\w*$", " ", window)  # no cut words
        words = _candidates(window)
        rng.shuffle(words)
        scored = sorted(((w, _chat_freq(store, w, cache)) for w in words[:20]), key=lambda t: t[1])
        if len(scored) < 2:
            continue
        query = " ".join(w for w, _ in scored[:2])
        probes.append({"chat": "cc:" + sid, "kind": label, "type": "inside file", "msg": None, "query": query,
                       "chars_in": start, "in_index": all(f >= 1 for _, f in scored[:2])})
    return probes


def run(store: Store, probes: list, mode: str) -> list:
    for p in probes:
        t = time.perf_counter()
        res = search(store, p["query"], mode=mode, limit=10)["results"]
        p["secs"] = round(time.perf_counter() - t, 3)
        ranks = [i + 1 for i, r in enumerate(res) if r["id"] == p["chat"]]
        p["rank"] = ranks[0] if ranks else None
    return probes


def explain(store: Store, probes: list, mode: str, every: bool = False) -> list:
    """For each miss: where the source chat really ranked, which signals it matched, and which signals the
    chats above it matched. Signals: keyword (message text), title, project, file (file names and paths), meaning."""
    lines, lacks = [], {}
    for p in probes:
        if p["rank"] and p["rank"] <= 5 and not every:
            continue
        res = search(store, p["query"], mode=mode, limit=500, debug=True)["results"]
        pos = next((i for i, r in enumerate(res) if r["id"] == p["chat"]), None)
        tgt = res[pos] if pos is not None else None
        top = res[:3]
        tparts = tgt["parts"] if tgt else {}
        for r in top:
            for sig in r["parts"]:
                if sig not in tparts:
                    lacks[sig] = lacks.get(sig, 0) + 1
        sizes = chat_sizes(store, [r["id"] for r in top] + ([tgt["id"]] if tgt else []))
        fmt = lambda r: (f"{r['id'][:11]} ({sizes[r['id']][0]} msgs, {sizes[r['id']][1]} files) {r['parts']}"
                         f"{' all-words' if r.get('strict') else ''}")
        lines.append(f"  [{p['type']}/{p['kind']}] {p['query']!r}: source chat at "
                     f"{pos + 1 if pos is not None else 'not found'} {fmt(tgt) if tgt else ''}")
        lines += [f"      {'top 3' if every else 'above it'}: {fmt(r)}" for r in top if r is not tgt]
    lines.append(f"  Signals the top 3 had that the source chat lacked (count over misses): {lacks}")
    return lines


def load_queries(store: Store, path: str) -> list:
    """Hand-written probes from a text file: one per line, "query<TAB>chat id" (an id prefix is enough)."""
    ids = [r["id"] for r in store.db.execute("SELECT id FROM conversations")]
    out = []
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        if "\t" not in line or line.startswith("#"):
            continue
        q, cid = (x.strip() for x in line.split("\t", 1))
        full = [i for i in ids if i == cid or i.startswith(cid) or i[i.find(":") + 1:].startswith(cid)]
        if len(full) != 1:
            print(f"  skipped (chat id {cid!r} matches {len(full)} chats): {q}")
            continue
        out.append({"chat": full[0], "kind": "hand", "type": "hand", "msg": None, "query": q})
    return out


def chat_sizes(store: Store, ids) -> dict:
    out = {}
    for cid in ids:
        n = store.db.execute("SELECT n_messages FROM conversations WHERE id=?", (cid,)).fetchone()
        f = store.db.execute("SELECT COUNT(*) FROM files WHERE conv_id=?", (cid,)).fetchone()[0]
        out[cid] = (n[0] if n else 0, f)
    return out


def summarise(probes: list) -> dict:
    def stats(ps):
        if not ps:
            return None
        r1 = sum(1 for p in ps if p["rank"] == 1) / len(ps)
        r5 = sum(1 for p in ps if p["rank"] and p["rank"] <= 5) / len(ps)
        return {"n": len(ps), "r@1": round(r1, 3), "r@5": round(r5, 3)}

    out = {"overall": stats(probes)}
    for key in ("type", "kind"):
        for v in sorted({p[key] for p in probes}):
            out[f"{key}={v}"] = stats([p for p in probes if p[key] == v])
    inside = [p for p in probes if p["type"] == "inside file"]
    for lo, hi in ((0, 2000), (2000, 4000), (4000, 10 ** 9)):
        band = [p for p in inside if lo <= p["chars_in"] < hi]
        if band:
            label = f"inside file {lo}-{hi}" if hi < 10 ** 9 else f"inside file {lo}+"
            out[label + " chars"] = stats(band)
    secs = [p["secs"] for p in probes]
    if secs:
        out["median_secs"] = round(statistics.median(secs), 3)
        out["p95_secs"] = round(sorted(secs)[int(0.95 * (len(secs) - 1))], 3)
    return out


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", help="index file (default: your normal index)")
    ap.add_argument("--n", type=int, default=60, help="number of chats to sample")
    ap.add_argument("--files", type=int, default=60,
                    help="number of probes from text inside files, read from the raw Claude Code transcripts")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--mode", default="auto", help="search mode: auto, keyword or meaning")
    ap.add_argument("--show-misses", action="store_true", help="list probes whose chat was not in the top 5")
    ap.add_argument("--explain", action="store_true",
                    help="for each miss, show which signals (keyword, title, project, file, meaning) ranked it down")
    ap.add_argument("--queries", help='hand-written probes instead of random ones: "query<TAB>chat id" per line')
    ap.add_argument("--set", action="append", default=[], metavar="NAME=VALUE",
                    help="change a search setting for this run, e.g. --set TOGETHER=0 or --set RRF_K=30 (A/B tests)")
    ap.add_argument("--all", action="store_true", help="with --explain, explain every probe, not only misses")
    ap.add_argument("--json", help="write every probe and the summary to this file")
    a = ap.parse_args(argv)
    import chatsearch.search as search_mod
    for kv in a.set:
        name, _, val = kv.partition("=")
        if name.startswith("WEIGHTS."):  # one signal's weight, e.g. WEIGHTS.file=0.5
            key = name.split(".", 1)[1]
            if key not in search_mod.WEIGHTS:
                raise SystemExit(f"Unknown signal {key}")
            print(f"  setting {name} = {float(val)} (was {search_mod.WEIGHTS[key]})")
            search_mod.WEIGHTS[key] = float(val)
            continue
        if not hasattr(search_mod, name):
            raise SystemExit(f"Unknown search setting {name}")
        old = getattr(search_mod, name)
        setattr(search_mod, name, type(old)(float(val)) if isinstance(old, (int, float, bool)) else val)
        print(f"  setting {name} = {getattr(search_mod, name)} (was {old})")
    src = Path(a.db) if a.db else paths.db_path()
    if not src.exists():
        raise SystemExit(f"No index at {src}")
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "probe.db"
        _copy_db(src, copy)
        store = Store(copy)
        try:
            probes = load_queries(store, a.queries) if a.queries else make_probes(store, a.n, a.seed)
            if not a.db and not a.queries:  # the raw transcripts on this computer match only the normal index
                probes += make_file_probes(store, a.files, a.seed)
            probes = run(store, probes, a.mode)
            why = explain(store, probes, a.mode, a.all) if a.explain else []
        finally:
            store.close()
    summary = summarise(probes)
    print(f"Probe of {src} ({a.n} chats sampled, mode {a.mode}). r@1 = right chat first, r@5 = in the top 5.")
    for k, v in summary.items():
        print(f"  {k:22} {v}")
    if a.show_misses:
        for p in probes:
            if not p["rank"] or p["rank"] > 5:
                print(f"  MISS rank={p['rank']} {p['type']:8} {p['kind']:9} {p['chat']} msg {p['msg']}: {p['query']}")
    if why:
        print(("Each probe" if a.all else "Why the misses missed") + ". {signal: [rank in that list, match quality 0-1]}; all-words = one message has every word.")
        print("\n".join(why))
    if a.json:
        Path(a.json).write_text(json.dumps({"summary": summary, "probes": probes}, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
