"""Typo tolerance, name signals (title / project / file), chat-level keyword fallback and why_text."""

from __future__ import annotations

from chatsearch import lexicon
from chatsearch.models import Conversation, FileRef, Message
from chatsearch.search import search
from tests.conftest import SESSION_A, SESSION_B, WEB_A


def _ids(res):
    return [r["id"] for r in res["results"]]


# ---------- lexicon helpers -------------------------------------------------------

def test_stems_match_the_index_tokenizer():
    assert lexicon.stems("Valuations navbar hey_robin") == ["valuat", "navbar", "hei", "robin"]


def test_distance_and_closest():
    assert lexicon.distance("ledgr", "ledger", 1) == 1
    assert lexicon.distance("teh", "the", 1) == 1  # swapped neighbours count once
    assert lexicon.distance("abc", "xyz", 1) == 2  # stops early: limit + 1
    vocab = [("ledger", 40), ("ledge", 2), ("leader", 9)]
    assert lexicon.closest("ledgr", vocab)[0][0] == "ledger"
    assert lexicon.closest("pin", vocab) == []  # too short to correct


def test_name_words():
    assert lexicon.name_words("ledger_app.py", joins=False) == ["ledger", "app", "py"]
    assert "pinglog" in lexicon.name_words("PingLog")
    assert "tabnap" in lexicon.name_words("Tab nap extension")


# ---------- typo tolerance --------------------------------------------------------

def test_typo_in_message_word(store):
    res = search(store, "terminl growth", mode="keyword")
    assert _ids(res)[0] == f"cc:{SESSION_A}"
    assert res["corrections"] == {"terminl": "terminal"}
    assert "read 'terminl' as 'terminal'" in res["results"][0]["why_text"]


def test_typo_in_name_word(store):
    res = search(store, "navbr")
    assert _ids(res)[0] == f"cc:{SESSION_B}"
    assert "title" in res["results"][0]["why"]


def test_half_typed_last_word_is_not_a_typo(store):
    res = search(store, "navb", mode="keyword")
    assert _ids(res)[0] == f"cc:{SESSION_B}"
    assert res["corrections"] == {}


def test_whole_word_beats_longer_words_that_start_with_it(store, monkeypatch):
    # The last word is prefix-matched; with the opt-in exact-word boost a chat with the exact word comes first.
    import chatsearch.search as S
    monkeypatch.setattr(S, "EXACT_WORD_FIRST", True)
    for i, word in enumerate(["ticket15", "ticket150", "ticket1", "ticket1500"]):
        store.upsert(Conversation(id=f"web:pre-{i}", source="claude.ai", title=f"chat {i}", sig=str(i),
                                  created_at=f"2025-0{i + 1}-01T00:00:00Z", updated_at=f"2025-0{i + 1}-01T00:00:00Z",
                                  messages=[Message(0, "user", f"status of {word} please", "")]))
    store.commit()
    assert _ids(search(store, "ticket1", mode="keyword"))[0] == "web:pre-2"


def test_exact_word_boost_is_off_by_default():
    # d4cca12's ranking (chosen by A/B tests on the owner's index) is kept unless it is turned on.
    import chatsearch.search as S
    assert S._fts_expr(["ticket1"], "AND", False) == '"ticket1"*'


def test_correct_words_are_left_alone(store):
    assert search(store, "fintech pitch")["corrections"] == {}


# ---------- name signals ----------------------------------------------------------

def test_project_name_signal(store):
    r = search(store, "dcf")["results"][0]
    assert r["id"] == f"cc:{SESSION_A}"
    assert "project" in r["why"] and "project dcf-tool" in r["why_text"]


def test_title_matches_whole_words_not_inside_other_words(store):
    store.upsert(Conversation(id="t:refund", source="claude.ai", title="Deposit refund from landlord", sig="1",
                              messages=[Message(0, "user", "my landlord will not return the deposit")]))
    store.upsert(Conversation(id="t:fund", source="claude.ai", title="Index fund or PPF", sig="1",
                              messages=[Message(0, "user", "where should I invest monthly")]))
    store.commit()
    ids = _ids(search(store, "fund"))
    assert ids[0] == "t:fund"


def test_file_name_beats_folder_name(store):
    store.upsert(Conversation(id="t:folder", source="claude-code", title="Rename photos", sig="1",
                              messages=[Message(0, "user", "rename my photos")],
                              files=[FileRef(name="IMG_1.JPG", path="D:/Photos/Goa Trip/IMG_1.JPG", kind="read")]))
    store.upsert(Conversation(id="t:file", source="claude.ai", title="Plan", sig="1",
                              messages=[Message(0, "user", "make a plan")],
                              files=[FileRef(name="goa_trip_plan.pdf", kind="uploaded")]))
    store.commit()
    assert _ids(search(store, "goa trip"))[0] == "t:file"


# ---------- keyword: words spread over several messages ---------------------------

def test_words_in_different_messages_still_rank_the_chat_first(store):
    # "mobile" and "sticky" never share a message, but both are in the navbar chat.
    res = search(store, "mobile sticky", mode="keyword")
    assert _ids(res)[0] == f"cc:{SESSION_B}"


# ---------- explanations ----------------------------------------------------------

def test_why_text_is_readable(store):
    r = search(store, "file:fintrail_pitch")["results"][0]
    assert r["id"] == f"web:{WEB_A}" and "file fintrail_pitch.pptx" in r["why_text"]
    r = search(store, "sticky navbar")["results"][0]
    assert "title has 'sticky', 'navbar'" in r["why_text"]


def test_recent_listing_has_why_text(store):
    assert all(r["why_text"] == "" for r in search(store, "")["results"])
