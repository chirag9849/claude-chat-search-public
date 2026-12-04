"""Meaning-based search with a small local embedding model.

An embedding model turns a piece of text into a list of numbers (a vector) so
that texts with similar meaning get similar vectors. We split each chat into
chunks, store one vector per chunk, and at search time compare the query's
vector with every chunk (cosine similarity). This finds "the chat where I
planned my investor pitch" even if the chat never used the word "investor".

The model runs on your CPU through fastembed (ONNX). Nothing is sent to any
server after the one-time model download (about 70 MB).
Install with:  pip install -e ".[semantic]" in the folder you cloned
"""

from __future__ import annotations

import os
import threading
from typing import Callable, Dict, List, Optional, Tuple

from chatsearch.store import Store

DEFAULT_MODEL = "BAAI/bge-small-en-v1.5"
CHUNK_CHARS = 900
CHUNK_OVERLAP = 150
MAX_CHUNKS_PER_CHAT = 60
BATCH = 64

_lock = threading.Lock()
_model_cache: Dict[str, object] = {}
_matrix_cache: Dict[str, object] = {}


class ModelUnavailable(RuntimeError):
    """The embedding model is not on disk and could not be downloaded (offline, blocked, rate-limited)."""


MODEL_HELP = ("Meaning search needs its model, downloaded once (about 70 MB) from Hugging Face, and the "
              "download failed ({why}). Keyword search works without it. Run `chatsearch index` again when "
              "you are online, or add --no-semantic to skip meaning search.")


def available() -> bool:
    try:
        import fastembed  # noqa: F401
        import numpy  # noqa: F401
        return True
    except ImportError:
        return False


SETTINGS = ("auto", "on", "off")


def setting() -> str:
    """The one switch for meaning search: "auto" (the default: on when fastembed is installed), "on" or "off".

    Read from the environment variable CHATSEARCH_MEANING, else from "meaning" in config.json in the data
    folder (`chatsearch meaning on|off|auto` writes it). "off" keeps meaning search out of indexing and
    searching; vectors already stored stay on disk and are used again when it is switched back on.
    """
    env = (os.environ.get("CHATSEARCH_MEANING") or "").strip().lower()
    if env in SETTINGS:
        return env
    try:
        from chatsearch import indexer

        val = indexer.load_config().get("meaning")
    except Exception:  # unreadable config: behave as before the setting existed
        val = None
    if isinstance(val, bool):
        return "on" if val else "off"
    return val.strip().lower() if isinstance(val, str) and val.strip().lower() in SETTINGS else "auto"


def enabled() -> bool:
    """Meaning search runs: the package is installed and the setting is not "off"."""
    return setting() != "off" and available()


def _model(name: str):
    with _lock:
        if name not in _model_cache:
            import os

            os.environ.setdefault("HF_HUB_VERBOSITY", "error")  # hide Hugging Face token warnings
            from fastembed import TextEmbedding

            from chatsearch import paths

            # Keep the model next to the index (not in the temp folder, which cleaners empty).
            cache = os.environ.get("FASTEMBED_CACHE_PATH") or str(paths.data_dir() / "models")
            try:
                _model_cache[name] = TextEmbedding(model_name=name, cache_dir=cache)
            except Exception as exc:  # no network, proxy, rate limit, half-downloaded files
                raise ModelUnavailable(MODEL_HELP.format(why=str(exc).splitlines()[0][:200] or type(exc).__name__)) from exc
        return _model_cache[name]


def _split(text: str) -> List[str]:
    text = " ".join(text.split())
    if len(text) <= CHUNK_CHARS:
        return [text] if text else []
    out, start = [], 0
    while start < len(text):
        end = start + CHUNK_CHARS
        if end < len(text):
            space = text.rfind(" ", start + CHUNK_CHARS // 2, end)
            if space > 0:
                end = space
        out.append(text[start:end])
        if end >= len(text):
            break
        start = max(end - CHUNK_OVERLAP, start + 1)
    return out


def build_chunks(title: str, messages: List[dict]) -> List[Tuple[int, str]]:
    """(msg_idx, text) chunks for one chat. Tool output is left to keyword search."""
    chunks: List[Tuple[int, str]] = [(-1, f"Chat title: {title}")]
    for m in messages:
        if m["role"] not in ("user", "assistant"):
            continue
        prefix = "User: " if m["role"] == "user" else "Claude: "
        for piece in _split(m["text"]):
            chunks.append((m["idx"], prefix + piece))
    if len(chunks) > MAX_CHUNKS_PER_CHAT:
        # Keep the title, the opening (where intent is stated) and an even spread of the rest.
        head = chunks[:11]
        rest = chunks[11:]
        step = len(rest) / (MAX_CHUNKS_PER_CHAT - len(head))
        chunks = head + [rest[int(i * step)] for i in range(MAX_CHUNKS_PER_CHAT - len(head))]
    return chunks


def update(store: Store, model_name: str = DEFAULT_MODEL, log: Callable[[str], None] = print,
           progress_every: int = 2000) -> int:
    """Embed every chat that changed since it was last embedded. Returns chunks embedded."""
    import numpy as np

    stored_model = store.get_meta("embed_model")
    if stored_model and stored_model != model_name:
        log(f"Embedding model changed ({stored_model} -> {model_name}); re-embedding everything.")
        store.db.execute("DELETE FROM chunks")
        store.db.execute("UPDATE conversations SET embedded_sig=NULL")
    store.set_meta("embed_model", model_name)
    store.commit()  # release the write lock before the (possibly slow) model download

    # Newest chats first: on a long first run, the chats you are most likely to look for get
    # meaning search soonest. Keyword search covers every chat already.
    todo = [dict(r) for r in store.db.execute(
        "SELECT id, title, sig FROM conversations WHERE embedded_sig IS NULL OR embedded_sig != sig "
        "ORDER BY updated_at DESC")]
    if not todo:
        log("Meaning index: up to date.")
        return 0
    note = (" Keyword search already works; a first run over a long history can take an hour or more."
            if len(todo) >= 300 else "")
    log(f"Meaning index: embedding {len(todo)} chats, newest first.{note}")
    try:
        model = _model(model_name)
    except ModelUnavailable as exc:
        log(str(exc))
        return 0
    total = chats_done = 0
    pending: List[Tuple[str, int, str]] = []
    done_ids: List[Tuple[str, str]] = []

    def flush():
        nonlocal total, chats_done, pending, done_ids
        if pending:
            vecs = list(model.passage_embed([p[2] for p in pending], batch_size=BATCH))
            rows = []
            for (cid, idx, text), v in zip(pending, vecs):
                v = np.asarray(v, dtype=np.float32)
                n = float(np.linalg.norm(v)) or 1.0
                rows.append((cid, idx, text, (v / n).astype(np.float16).tobytes()))
            store.db.executemany("INSERT INTO chunks(conv_id, msg_idx, text, vector) VALUES (?,?,?,?)", rows)
            before = total
            total += len(rows)
            if total // progress_every > before // progress_every:
                log(f"  ...{chats_done + len(done_ids)} of {len(todo)} chats ({total} chunks)")
        chats_done += len(done_ids)
        for cid, sig in done_ids:
            store.db.execute("UPDATE conversations SET embedded_sig=? WHERE id=?", (sig, cid))
        store.commit()
        pending, done_ids = [], []

    for conv in todo:
        store.db.execute("DELETE FROM chunks WHERE conv_id=?", (conv["id"],))
        msgs = [dict(r) for r in store.db.execute(
            "SELECT idx, role, text FROM messages WHERE conv_id=? ORDER BY idx", (conv["id"],))]
        for idx, text in build_chunks(conv["title"], msgs):
            pending.append((conv["id"], idx, text))
        done_ids.append((conv["id"], conv["sig"]))
        if len(pending) >= 512:
            flush()
    flush()
    _matrix_cache.clear()
    log(f"Meaning index: {total} chunks embedded.")
    return total


def _matrix(store: Store):
    import numpy as np

    key = f"{store.path}:{store.db.execute('SELECT COUNT(*), MAX(id) FROM chunks').fetchone()[:]}"
    with _lock:
        cached = _matrix_cache.get("m")
        if cached and cached[0] == key:
            return cached[1], cached[2]
    rows = store.db.execute("SELECT id, conv_id, msg_idx, vector FROM chunks WHERE vector IS NOT NULL").fetchall()
    if not rows:
        return None, []
    sizes: Dict[int, int] = {}
    for r in rows:
        sizes[len(r["vector"])] = sizes.get(len(r["vector"]), 0) + 1
    want = max(sizes, key=lambda n: (sizes[n], n))  # the usual length is the expected one
    if want % 2 == 0 and want > 0:
        good = [r for r in rows if len(r["vector"]) == want]
    else:
        good = []
    if len(good) != len(rows):
        import logging
        logging.getLogger(__name__).warning(
            "Meaning index: %d stored vector(s) with the wrong size were skipped.", len(rows) - len(good))
    if not good:
        return None, []
    rows = good
    mat = np.frombuffer(b"".join(r["vector"] for r in rows), dtype=np.float16).reshape(len(rows), -1)
    meta = [(r["id"], r["conv_id"], r["msg_idx"]) for r in rows]
    with _lock:
        _matrix_cache["m"] = (key, mat, meta)
    return mat, meta


RELATIVE_CUTOFF = 0.12  # drop chats whose best chunk is this far below the overall best match


def search(store: Store, query: str, top_k: int = 100, model_name: Optional[str] = None,
           allowed: Optional[set] = None) -> List[dict]:
    """Best-matching chats for a query: [{conv_id, score, chunk_id, msg_idx}] ordered by score."""
    import numpy as np

    if not query.strip() or not available():
        return []
    mat, meta = _matrix(store)
    if mat is None:
        return []
    name = model_name or store.get_meta("embed_model") or DEFAULT_MODEL
    q = np.asarray(next(iter(_model(name).query_embed([query]))), dtype=np.float32)
    q /= float(np.linalg.norm(q)) or 1.0
    scores = np.empty(len(meta), dtype=np.float32)
    step = 50_000
    for i in range(0, len(meta), step):
        scores[i:i + step] = mat[i:i + step].astype(np.float32) @ q
    order = np.argsort(-scores)
    best: Dict[str, dict] = {}
    for i in order:
        cid = meta[i][1]
        if allowed is not None and cid not in allowed:
            continue
        if cid in best:
            continue
        if best and float(scores[i]) < next(iter(best.values()))["score"] - RELATIVE_CUTOFF:
            break
        best[cid] = {"conv_id": cid, "score": float(scores[i]), "chunk_id": meta[i][0], "msg_idx": meta[i][2]}
        if len(best) >= top_k:
            break
    return list(best.values())
