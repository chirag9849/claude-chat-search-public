"""Keyword recall on a large made-up history: "I type one or two words I half remember".

    python -m eval.recall                    # 400 chats, all three entry points
    python -m eval.recall --chats 5000       # 400 core chats + 4,600 background chats
    python -m eval.recall --json out.json    # also save every query's ranks
    python -m eval.recall --only library     # one entry point (library | web | mcp)
    python -m eval.recall --repeat 3         # time each query 3 times, keep the fastest (busy machine)

Builds the corpus from `eval.recall_corpus` (fixed seed) in a temp folder, indexes it with
the real indexer, then runs every query through the library `search()`, the web API
(`App.api_search`) and the MCP tool (`search_chats`, ids read back from its text answer).
Reports recall@1/3/10 and MRR@10 per query class, latency per query, index build time and
index size. Offline: no network, no model calls (meaning search stays off), unless --semantic:
then the meaning index is built after the word index (fastembed and its model must be on the PC;
FASTEMBED_CACHE_PATH points at a model folder) and its build time and size are reported too.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional

from eval import recall_corpus

ENTRY_POINTS = ("library", "web", "mcp")
_MCP_ID = re.compile(r"^\s+id: (\S+) \|", re.M)


def _metrics(ranks: List[Optional[int]]) -> dict:
    n = len(ranks) or 1
    return {"n": len(ranks),
            "r1": round(100 * sum(1 for r in ranks if r and r <= 1) / n, 1),
            "r3": round(100 * sum(1 for r in ranks if r and r <= 3) / n, 1),
            "r10": round(100 * sum(1 for r in ranks if r and r <= 10) / n, 1),
            "mrr": round(sum(1 / r for r in ranks if r and r <= 10) / n, 3)}


def _lat(ms: List[float]) -> dict:
    s = sorted(ms)
    return {"p50": round(statistics.median(s), 1), "p95": round(s[max(0, int(round(0.95 * len(s))) - 1)], 1),
            "max": round(s[-1], 1)}


def _dir_size(path: Path) -> int:
    return sum(p.stat().st_size for p in Path(path).glob("*") if p.is_file())


def run(chats: int = 400, core: int = 400, per_class: int = 24, entry_points=ENTRY_POINTS,
        root: Optional[Path] = None, log=lambda m: None, repeat: int = 1, semantic: bool = False) -> dict:
    tmp_ctx = None
    if root is None:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="chatsearch-recall-")
        root = Path(tmp_ctx.name)
    root = Path(root)
    saved = {k: os.environ.get(k) for k in ("CHATSEARCH_HOME", "HOME", "USERPROFILE", "CLAUDE_CONFIG_DIR")}
    try:
        t0 = time.perf_counter()
        info = recall_corpus.build(root, core=core, extra=max(0, chats - core), per_class=per_class)
        t_corpus = time.perf_counter() - t0
        home = info["home"]
        os.environ["CHATSEARCH_HOME"] = str(root / "chatsearch-data")
        os.environ["HOME"] = str(home)
        os.environ["USERPROFILE"] = str(home)
        os.environ.pop("CLAUDE_CONFIG_DIR", None)

        from chatsearch import indexer
        from chatsearch.search import search
        from chatsearch.store import Store

        store = Store()
        t0 = time.perf_counter()
        indexer.run(store, claude_code_roots=[home / ".claude" / "projects"], log=log)
        t_index = time.perf_counter() - t0
        store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        size_words = _dir_size(store.path.parent)
        t_sem = None
        if semantic:
            from chatsearch import semantic as sem
            if not sem.available():
                raise SystemExit("--semantic needs fastembed and numpy: pip install -e \".[semantic]\"")
            sem._model(sem.DEFAULT_MODEL)  # load (or download) the model before the clock starts
            t0 = time.perf_counter()
            if not sem.update(store, log=log):
                raise SystemExit("--semantic: the embedding model could not be loaded")
            t_sem = time.perf_counter() - t0
            store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        stats = store.stats()
        size = _dir_size(store.path.parent)

        queries = info["queries"]
        rows = [{"id": q["id"], "class": q["class"], "q": q["q"], "target": q["target_id"]} for q in queries]
        lat: Dict[str, List[float]] = {}

        def timed(fn):
            """fn() once per repeat; the fastest time counts (a busy machine only ever adds time)."""
            best, res = None, None
            for _ in range(max(1, repeat)):
                t = time.perf_counter()
                res = fn()
                ms = (time.perf_counter() - t) * 1000
                best = ms if best is None else min(best, ms)
            return res, best

        def rank_of(ids: List[str], target: str) -> Optional[int]:
            return next((i + 1 for i, x in enumerate(ids[:10]) if x == target), None)

        if "library" in entry_points:
            search(store, "warm up", limit=10)
            lat["library"] = []
            for q, row in zip(queries, rows):
                res, ms = timed(lambda: search(store, q["q"], limit=10))
                lat["library"].append(ms)
                ids = [r["id"] for r in res["results"]]
                row["library"] = rank_of(ids, q["target_id"])
                row["top"] = ids[:3]
        if "web" in entry_points:
            from chatsearch.web.server import App
            app = App(store.path, refresh_minutes=0)
            app.api_search({"q": ["warm up"]})
            lat["web"] = []
            for q, row in zip(queries, rows):
                res, ms = timed(lambda: app.api_search({"q": [q["q"]], "limit": ["10"]}))
                lat["web"].append(ms)
                row["web"] = rank_of([r["id"] for r in res["results"]], q["target_id"])
            app.store.close()
        if "mcp" in entry_points:
            from chatsearch import mcp_server
            mcp_server.set_store(store)
            lat["mcp"] = []
            for q, row in zip(queries, rows):
                text, ms = timed(lambda: mcp_server.search_chats(q["q"], limit=10))
                lat["mcp"].append(ms)
                row["mcp"] = rank_of(_MCP_ID.findall(text), q["target_id"])
            mcp_server.set_store(None)
        store.close()

        classes = recall_corpus.CLASSES
        out = {"chats": info["chats"], "messages_planned": info["turns"], "queries": len(rows),
               "indexed": {k: stats.get(k) for k in ("conversations", "messages", "files") if k in stats},
               "corpus_seconds": round(t_corpus, 1), "index_seconds": round(t_index, 2),
               "index_mb": round(size / 1e6, 1), "entry_points": {}, "rows": rows}
        if semantic:
            n_chunks = stats.get("embedded_chunks") or 0
            out["meaning"] = {"seconds": round(t_sem, 1), "chunks": n_chunks,
                              "mb_added": round((size - size_words) / 1e6, 1),
                              "seconds_per_1000_messages": round(1000 * t_sem / max(1, stats.get("messages") or 1), 1)}
        for ep in entry_points:
            out["entry_points"][ep] = {
                "overall": _metrics([r[ep] for r in rows]),
                "by_class": {c: _metrics([r[ep] for r in rows if r["class"] == c]) for c in classes},
                "latency_ms": _lat(lat[ep]),
                "latency_by_class": {c: _lat([m for m, r in zip(lat[ep], rows) if r["class"] == c]) for c in classes},
            }
        if len(entry_points) > 1:
            first = entry_points[0]
            out["disagree"] = [r["id"] for r in rows if len({r[ep] for ep in entry_points}) > 1]
            out["disagree_note"] = f"queries whose rank differs from {first} in another entry point"
        return out
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def report(out: dict, ep: str = "library") -> str:
    e = out["entry_points"][ep]
    lines = [f"{out['chats']} chats, {out.get('indexed', {}).get('messages', '?')} messages indexed, "
             f"{out['queries']} queries. Index: {out['index_seconds']} s, {out['index_mb']} MB.",
             f"{'class':18} {'n':>3} {'r@1':>6} {'r@3':>6} {'r@10':>6} {'MRR':>6} {'p50ms':>7} {'p95ms':>7}"]
    for c, m in e["by_class"].items():
        lt = e["latency_by_class"][c]
        lines.append(f"{c:18} {m['n']:>3} {m['r1']:>6} {m['r3']:>6} {m['r10']:>6} {m['mrr']:>6} {lt['p50']:>7} {lt['p95']:>7}")
    m, lt = e["overall"], e["latency_ms"]
    lines.append(f"{'ALL':18} {m['n']:>3} {m['r1']:>6} {m['r3']:>6} {m['r10']:>6} {m['mrr']:>6} {lt['p50']:>7} {lt['p95']:>7}"
                 f"   (max {lt['max']} ms)")
    for other in out["entry_points"]:
        if other != ep:
            o = out["entry_points"][other]
            lines.append(f"{other}: r@1 {o['overall']['r1']} r@3 {o['overall']['r3']} r@10 {o['overall']['r10']} "
                         f"MRR {o['overall']['mrr']}, p50 {o['latency_ms']['p50']} ms, p95 {o['latency_ms']['p95']} ms")
    if "meaning" in out:
        m2 = out["meaning"]
        lines.append(f"meaning index: {m2['chunks']} chunks in {m2['seconds']} s "
                     f"({m2['seconds_per_1000_messages']} s per 1,000 messages), +{m2['mb_added']} MB")
    if "disagree" in out:
        lines.append(f"entry points disagree on {len(out['disagree'])} queries" +
                     (f": {out['disagree'][:10]}" if out["disagree"] else ""))
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--chats", type=int, default=400)
    ap.add_argument("--per-class", type=int, default=24)
    ap.add_argument("--only", choices=ENTRY_POINTS)
    ap.add_argument("--json", type=Path)
    ap.add_argument("--repeat", type=int, default=1, help="time each query N times and keep the fastest")
    ap.add_argument("--semantic", action="store_true", help="also build and use meaning search (needs fastembed)")
    ap.add_argument("--misses", action="store_true", help="list the queries the library ranks below 3")
    a = ap.parse_args(argv)
    eps = (a.only,) if a.only else ENTRY_POINTS
    out = run(chats=a.chats, per_class=a.per_class, entry_points=eps, repeat=a.repeat,
              semantic=a.semantic)
    print(report(out, eps[0]))
    if a.misses:
        for r in out["rows"]:
            if not r.get(eps[0]) or r[eps[0]] > 3:
                print(f"  {r['id']:22} rank {r[eps[0]]}  {r['q']!r}")
    if a.json:
        a.json.write_text(json.dumps(out, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
