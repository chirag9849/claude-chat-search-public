"""A small, fast recall check on a fixed made-up history (eval/recall_corpus.py, fixed seed).

Fails when recall@3 on the half-remembered-keyword classes drops below what this version reaches.
The full benchmark is `python -m eval.recall` (400 or 5,000 chats); this is its 100-chat cut."""

from __future__ import annotations

import io
import re
from contextlib import redirect_stdout

import pytest

from eval import recall, recall_corpus

# recall@3 per class on the mini corpus (100 chats, 6 queries a class). Synonyms need meaning
# search, which is off in tests. One miss in a class of 6 is 16.7 points, so these are exact.
FLOORS = {"exact_rare": 100, "common_plus_rare": 100, "two_words": 100, "misspelt": 66.7, "stem": 100,
          "identifier": 100, "number": 100, "error": 100, "title_only": 100, "assistant_only": 100,
          "code_only": 100, "synonym": 0, "hinglish": 100, "old_long": 100}
OVERALL_FLOOR = 90.0


@pytest.fixture(scope="module")
def mini(tmp_path_factory):
    root = tmp_path_factory.mktemp("recall")
    out = recall.run(chats=100, core=100, per_class=6, entry_points=("library", "mcp"), root=root)
    out["root"] = root
    return out


def test_every_class_is_measured(mini):
    assert set(FLOORS) == set(recall_corpus.CLASSES)
    assert all(m["n"] >= 5 for m in mini["entry_points"]["library"]["by_class"].values())


def test_recall_at_3_does_not_drop(mini):
    lib = mini["entry_points"]["library"]
    low = {c: m["r3"] for c, m in lib["by_class"].items() if m["r3"] < FLOORS[c]}
    assert not low, f"recall@3 fell in: {low}"
    assert lib["overall"]["r3"] >= OVERALL_FLOOR


def test_mcp_answer_ranks_like_the_library(mini):
    assert mini["disagree"] == []


def test_real_index_probe_prints_numbers_only(mini):
    """The probe runs on his real index: its output must hold no chat text and no query."""
    from eval import recall_probe
    db = next((mini["root"] / "chatsearch-data").glob("*.db"))
    buf = io.StringIO()
    with redirect_stdout(buf):
        recall_probe.main(["--db", str(db), "--per-class", "4", "--ab"])
    out = buf.getvalue()
    assert "changes off" in out and "changes on" in out
    for line in out.splitlines():
        words = re.findall(r"[A-Za-z_]{3,}", line)
        assert all(w in _PROBE_WORDS for w in words), line


_PROBE_WORDS = set(recall_corpus.CLASSES) | {"class", "ALL", "MRR", "changes", "off", "current", "max", "chats",
                                             "queries", "index", "messages", "p50ms", "p95ms", "chat", "had",
                                             "one", "no"}
