"""Search-quality evaluation: build the fake corpus, index it, run every query, score.

Usage (from the repo root):
    python -m eval.run_eval                       # keyword only, mode=auto
    python -m eval.run_eval --semantic            # also build embeddings (default model)
    python -m eval.run_eval --semantic --model sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2
    python -m eval.run_eval --show-failures --json out.json

Metrics: recall@1 and recall@5 (any relevant chat in the top k), MRR@10 (1/rank of the
first relevant chat, 0 if not in the top 10). Reported overall, per kind and per split.
Failures (relevant chat not in the top 5) are listed for the dev split only, so the
test split stays unseen while tuning.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eval import corpus  # noqa: E402
from eval.queries import QUERIES  # noqa: E402


def _metrics(rows: List[dict]) -> dict:
    n = len(rows)
    if not n:
        return {"n": 0, "r@1": 0.0, "r@5": 0.0, "mrr@10": 0.0}
    r1 = sum(1 for r in rows if r["rank"] == 1) / n
    r5 = sum(1 for r in rows if r["rank"] and r["rank"] <= 5) / n
    mrr = sum(1.0 / r["rank"] for r in rows if r["rank"] and r["rank"] <= 10) / n
    return {"n": n, "r@1": round(r1, 3), "r@5": round(r5, 3), "mrr@10": round(mrr, 3)}


def evaluate(root: Optional[Path] = None, semantic: bool = False, model: Optional[str] = None,
             mode: str = "auto", noise: int = corpus.DEFAULT_NOISE, log=lambda m: None) -> dict:
    """Build corpus + index in temp dirs, run all queries, return metrics and per-query rows."""
    tmp_ctx = None
    if root is None:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="chatsearch-eval-")
        root = Path(tmp_ctx.name)
    root = Path(root)
    saved = {k: os.environ.get(k) for k in ("CHATSEARCH_HOME", "HOME", "USERPROFILE", "CLAUDE_CONFIG_DIR")}
    try:
        info = corpus.build(root, noise=noise)
        home = info["home"]
        os.environ["CHATSEARCH_HOME"] = str(root / "chatsearch-data")
        os.environ.setdefault("FASTEMBED_CACHE_PATH", os.path.join(tempfile.gettempdir(), "fastembed_cache"))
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
        t_embed = None
        model_used = None
        if semantic:
            from chatsearch import semantic as sem
            model_used = model or sem.DEFAULT_MODEL
            t0 = time.perf_counter()
            sem.update(store, model_name=model_used, log=log)
            t_embed = time.perf_counter() - t0
            search(store, "warm up the model", mode=mode, limit=10)  # first call loads the model

        id2key = {v: k for k, v in info["ids"].items()}
        rows, lat = [], []
        for q in QUERIES:
            t0 = time.perf_counter()
            res = search(store, q["q"], mode=mode, limit=10)
            lat.append((time.perf_counter() - t0) * 1000)
            got = [id2key.get(r.get("id"), r.get("id")) for r in res.get("results", [])][:10]
            rank = next((i + 1 for i, k in enumerate(got) if k in q["relevant"]), None)
            rows.append({"q": q["q"], "kind": q["kind"], "split": q["split"], "relevant": q["relevant"],
                         "got": got, "rank": rank})
        store.close()

        out = {
            "config": {"semantic": semantic, "model": model_used, "mode": mode, "queries": len(rows),
                       "chats": len(info["ids"]), "background_chats": noise},
            "overall": _metrics(rows),
            "by_split": {s: _metrics([r for r in rows if r["split"] == s]) for s in ("dev", "test")},
            "by_kind": {k: _metrics([r for r in rows if r["kind"] == k])
                        for k in sorted({r["kind"] for r in rows})},
            "by_kind_split": {f"{k}/{s}": _metrics([r for r in rows if r["kind"] == k and r["split"] == s])
                              for k in sorted({r["kind"] for r in rows}) for s in ("dev", "test")},
            "latency_ms": {"median": round(statistics.median(lat), 1),
                           "p95": round(sorted(lat)[max(0, int(round(0.95 * len(lat))) - 1)], 1),
                           "max": round(max(lat), 1)},
            "index_seconds": round(t_index, 2),
            "embed_seconds": round(t_embed, 2) if t_embed is not None else None,
            "titles": info["titles"],
            "rows": rows,
        }
        return out
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def _fmt(m: dict) -> str:
    return f"n={m['n']:3d}  R@1={m['r@1']:.3f}  R@5={m['r@5']:.3f}  MRR@10={m['mrr@10']:.3f}"


def summary(res: dict) -> str:
    c = res["config"]
    lines = [f"config: mode={c['mode']} semantic={c['semantic']} model={c['model']} "
             f"queries={c['queries']} chats={c['chats']} (incl. {c['background_chats']} background)",
             f"OVERALL      {_fmt(res['overall'])}"]
    for s, m in res["by_split"].items():
        lines.append(f"split {s:6} {_fmt(m)}")
    lines.append("by kind (all | dev | test R@5):")
    for k, m in res["by_kind"].items():
        d, t = res["by_kind_split"][f"{k}/dev"], res["by_kind_split"][f"{k}/test"]
        lines.append(f"  {k:9}  {_fmt(m)}   dev R@5={d['r@5']:.2f} test R@5={t['r@5']:.2f}")
    L = res["latency_ms"]
    lines.append(f"latency ms: median={L['median']} p95={L['p95']} max={L['max']}   "
                 f"index={res['index_seconds']}s embed={res['embed_seconds']}s")
    return "\n".join(lines)


def failures(res: dict, split: str = "dev") -> List[str]:
    t = res["titles"]
    out = []
    for r in res["rows"]:
        if r["split"] != split or (r["rank"] and r["rank"] <= 5):
            continue
        exp = "; ".join(f"{k} {t.get(k, '?')[:50]!r}" for k in r["relevant"])
        got = "; ".join(f"{k} {t.get(k, k)[:40]!r}" for k in r["got"][:3]) or "(nothing)"
        out.append(f"[{r['kind']}] {r['q']!r} (rank {r['rank'] or '>10'})\n    expected: {exp}\n    got: {got}")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, help="build the corpus here instead of a temp dir")
    ap.add_argument("--semantic", action="store_true", help="build embeddings before searching")
    ap.add_argument("--model", help="embedding model name (default: chatsearch's default)")
    ap.add_argument("--mode", default="auto", help="search mode: auto, keyword, files, meaning")
    ap.add_argument("--noise", type=int, default=corpus.DEFAULT_NOISE,
                    help=f"generated background chats (default {corpus.DEFAULT_NOISE}; 0 = hand-written chats only)")
    ap.add_argument("--show-failures", action="store_true", help="list dev-split queries that missed the top 5")
    ap.add_argument("--json", type=Path, help="write metrics (and per-query rows) to this file")
    a = ap.parse_args(argv)
    res = evaluate(root=a.root, semantic=a.semantic, model=a.model, mode=a.mode, noise=a.noise)
    print(summary(res))
    if a.show_failures:
        f = failures(res, "dev")
        print(f"\nDEV failures ({len(f)}):")
        print("\n".join(f))
    if a.json:
        a.json.write_text(json.dumps({k: v for k, v in res.items() if k != "titles"}, indent=1, ensure_ascii=False),
                          encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
