"""One damaged meaning vector must not break meaning search for the rest (numpy only, no model needed)."""
import logging

import pytest

np = pytest.importorskip("numpy")  # a keyword-only install (pip install -e ".[dev]") skips this file

from chatsearch import semantic


def _row(store, i, vec):
    store.db.execute("INSERT INTO chunks(conv_id, msg_idx, text, vector) VALUES (?, ?, 'x', ?)",
                     ("c%d" % i, i, vec))


def test_a_wrong_length_vector_is_skipped(store, caplog):
    semantic._matrix_cache.clear()
    good = [np.full(8, i + 1, dtype=np.float16).tobytes() for i in range(3)]
    for i, v in enumerate(good):
        _row(store, i, v)
    _row(store, 3, b"\x00")                    # one byte: cannot be float16
    _row(store, 4, bytes(6))                   # even, but not the usual size
    store.commit()
    with caplog.at_level(logging.WARNING):
        mat, meta = semantic._matrix(store)
    assert mat.shape == (3, 8) and len(meta) == 3
    assert [m[1] for m in meta] == ["c0", "c1", "c2"]
    assert sum("wrong size" in r.message for r in caplog.records) == 1
    semantic._matrix_cache.clear()


def test_healthy_vectors_are_all_kept(store):
    semantic._matrix_cache.clear()
    for i in range(4):
        _row(store, i, np.full(8, i, dtype=np.float16).tobytes())
    store.commit()
    mat, meta = semantic._matrix(store)
    assert mat.shape == (4, 8) and len(meta) == 4
    semantic._matrix_cache.clear()
