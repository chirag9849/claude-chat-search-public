"""Ranking fixes found by eval/probe_index.py on a real index: chats that touch hundreds of files no longer win on
chance file-name matches; Hinglish fillers are ignored; the optional "together" signal (off by default) works."""

from __future__ import annotations

from chatsearch import search as search_mod
from chatsearch.models import Conversation, FileRef, Message
from chatsearch.search import search
from chatsearch.store import Store


def _store(tmp_path) -> Store:
    s = Store(tmp_path / "t.db")
    # The quokka project: "quokka" in its title, project and a file name, but it never says "lantern".
    s.upsert(Conversation(
        id="cc:proj", source="claude-code", title="Quokka plans", project="quokka", cwd="/home/alex/quokka",
        updated_at="2026-11-01T10:00:00Z",
        messages=[Message(0, "user", "Set up the quokka app skeleton"), Message(1, "assistant", "Done, quokka is ready.")],
        files=[FileRef("quokka.py", "/home/alex/quokka/quokka.py", "created", 1)]))
    # The chat the person means: one message has both words.
    s.upsert(Conversation(
        id="cc:target", source="claude-code", title="Weekend errands", project="misc", cwd="/home/alex/misc",
        updated_at="2026-10-01T10:00:00Z",
        messages=[Message(0, "user", "Where did I put the quokka lantern for the camping trip?"),
                  Message(1, "assistant", "It was in the garage box.")]))
    for i in range(20):  # ordinary chats, so the word pair is rare
        s.upsert(Conversation(id=f"cc:n{i}", source="claude-code", title=f"Note {i}", updated_at="2026-09-01T10:00:00Z",
                              messages=[Message(0, "user", f"Plan item {i} for the week")]))
    s.commit()
    return s


def test_all_words_in_one_message_beats_half_the_words_in_names(tmp_path, monkeypatch):
    s = _store(tmp_path)
    monkeypatch.setattr(search_mod, "TOGETHER", True)  # off by default; see search.TOGETHER
    res = search(s, "quokka lantern", mode="keyword", debug=True)["results"]
    assert res[0]["id"] == "cc:target"
    assert "together" in res[0]["parts"]
    assert "together" not in res[0]["why"]  # not shown to people: "keyword" already explains it
    s.close()


def test_without_the_signal_the_half_match_won(tmp_path, monkeypatch):
    """Guards the test above: it really exercises the case the signal fixes."""
    s = _store(tmp_path)
    monkeypatch.setattr(search_mod, "TOGETHER", False)
    assert search(s, "quokka lantern", mode="keyword")["results"][0]["id"] == "cc:proj"
    s.close()


def test_one_word_queries_are_unchanged(tmp_path, monkeypatch):
    s = _store(tmp_path)
    monkeypatch.setattr(search_mod, "TOGETHER", True)
    res = search(s, "quokka", mode="keyword", debug=True)["results"]
    assert all("together" not in r["parts"] for r in res)
    s.close()


def test_hinglish_fillers_are_ignored(tmp_path):
    s = _store(tmp_path)
    s.upsert(Conversation(id="cc:filler", source="claude-code", title="Wala ka plan", updated_at="2026-11-02T10:00:00Z",
                          messages=[Message(0, "user", "woh wala ka sab kuch")]))
    s.commit()
    res = search(s, "woh lantern wala", mode="keyword")["results"]
    assert [r["id"] for r in res] == ["cc:target"]
    s.close()


def test_file_matches_in_huge_sessions_count_less(tmp_path, monkeypatch):
    """A session that touched hundreds of files matches almost any word in some file name by chance."""
    s = Store(tmp_path / "d.db")
    s.upsert(Conversation(
        id="cc:huge", source="claude-code", title="Everything session", updated_at="2026-11-05T10:00:00Z",
        messages=[Message(0, "user", "work on many things")],
        files=[FileRef(f"module_{i}.py", f"/w/module_{i}.py", "edited", 0) for i in range(500)]
        + [FileRef("budget_notes.md", "/w/budget_notes.md", "read", 0)]))
    s.upsert(Conversation(
        id="cc:small", source="claude-code", title="Trip planning", updated_at="2026-10-05T10:00:00Z",
        messages=[Message(0, "user", "plan the trip")],
        files=[FileRef("budget.xlsx", "/t/budget.xlsx", "created", 0)]))
    s.commit()
    res = search(s, "budget", mode="keyword", debug=True)["results"]
    assert res[0]["id"] == "cc:small"
    huge = next(r for r in res if r["id"] == "cc:huge")
    assert huge["parts"]["file"][1] < 0.5  # damped from 0.75
    monkeypatch.setattr(search_mod, "FILE_SIZE_DAMP", 0.0)
    huge = next(r for r in search(s, "budget", mode="keyword", debug=True)["results"] if r["id"] == "cc:huge")
    assert huge["parts"]["file"][1] >= 0.75
    s.close()
