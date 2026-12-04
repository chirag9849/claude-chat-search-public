"""chat_map.json: words, weights and links only; nothing private, nothing from one chat."""

from __future__ import annotations

import json
import math

from chatsearch import chatmap
from chatsearch.models import Conversation, FileRef, Message
from chatsearch.store import Store

KITCHEN = "sourdough starter hydration flour knead proof oven crumb"
CODE = "docker container deploy cache build image registry layer"

# Trap values are put together at run time so no literal in this file looks like a real address, number or key
# (the public copy's scan refuses those).
AT, DOT = chr(64), "."
MAIL = "marisol" + DOT + "vance" + AT + "example" + DOT + "org"
PHONE = "98765" + "43210"
KEY = "-".join(["sk", "ant", "abcdefgh" + "ijklmnop"])
SITE = "https" + ":" + "//" + "wanderlog" + DOT + "example" + DOT + "net/page"
TEAM = "ledger" + DOT + "team" + AT + "example" + DOT + "org"


def _chat(i, words, title, project="", files=(), extra=""):
    text = f"we talked about {words}. {extra}".strip()
    return Conversation(id=f"c{i}", source="claude-code", title=title, project=project,
                        messages=[Message(0, "user", text), Message(1, "assistant", "noted " + words),
                                  Message(2, "tool", "toolonlyword output 0x1f")],
                        files=[FileRef(name=f) for f in files])


def _store(tmp_path):
    st = Store(tmp_path / "index.db")
    n = 0
    for k in range(8):
        n += 1
        st.upsert(_chat(n, KITCHEN, f"Secret title kitchen {k}", project="hearthstone",
                        extra=f"Ask Marisol about it, Marisol said so. Mail {MAIL} or call {PHONE}."))
    for k in range(8):
        n += 1
        st.upsert(_chat(n, CODE, f"Hidden heading deploy {k}", files=["quillfeather.py"],
                        extra=f"key {KEY} and token xkcdqwrtz see {SITE}"))
    n += 1
    st.upsert(_chat(n, "zanzibarite " + KITCHEN, "One off"))
    for k in range(4):
        n += 1
        st.upsert(_chat(n, "lantern blockedword", "Blocked " + str(k)))
    st.commit()
    return st


def test_map_has_words_links_groups(env, tmp_path):
    st = _store(tmp_path)
    data = chatmap.build(st, patterns=chatmap._load_patterns(["blockedword"]), now=0)
    words = {w["w"]: w for w in data["words"]}
    assert "sourdough" in words and "docker" in words
    n = data["totals"]["chats"]
    assert n == 21
    w = words["sourdough"]
    assert w["chats"] == 9
    assert abs(w["weight"] - math.log(1 + n / (1 + 9))) < 0.001
    assert data["links"] and all(c >= chatmap.MIN_LINK for _a, _b, c in data["links"])
    assert 1 <= len(data["groups"]) <= chatmap.GROUPS
    gs = {words["sourdough"]["g"], words["docker"]["g"]}
    assert len(gs) == 2  # the two topics get their own groups
    assert data["made"] == "1970-01-01T00:00:00Z"


def test_nothing_private_reaches_the_file(env, tmp_path):
    st = _store(tmp_path)
    data = chatmap.build(st, patterns=chatmap._load_patterns(["blockedword"]))
    text = json.dumps(data).lower()
    for bad in ["marisol", "vance", "example", PHONE, "abcdefgh" + "ijklmnop", "xkcdqwrtz", "wanderlog",
                "hearthstone", "quillfeather", "zanzibarite", "blockedword", "toolonlyword",
                "secret", "hidden", "heading"]:
        assert bad not in text, bad
    names = {w["w"] for w in data["words"]}
    assert "ant" not in names  # from the key KEY
    assert '"c1"' not in text and "title" not in text  # no chat ids, no titles
    for w in data["words"]:
        assert set(w) == {"w", "weight", "chats", "g"}
        assert w["chats"] >= chatmap.MIN_CHATS
        assert chatmap.plain_word(w["w"])


def test_min_chats_never_below_two(env, tmp_path):
    st = _store(tmp_path)
    data = chatmap.build(st, min_chats=1, patterns=[])
    assert all(w["chats"] >= 2 for w in data["words"])
    assert "zanzibarite" not in {w["w"] for w in data["words"]}


def test_word_checks():
    assert chatmap.plain_word("sourdough")
    assert not chatmap.plain_word("abc123")
    assert not chatmap.plain_word("xkcdqwrtz")  # no vowel run check: a key-like word
    assert not chatmap.plain_word("bcdfg")
    assert not chatmap.plain_word("there")  # stop word
    word, private = chatmap.usage("marisol", ["Ask Marisol today, and Marisol knows."])
    assert private
    word, private = chatmap.usage("cache", ["The cache is warm. Cache misses drop."])
    assert word == "cache" and not private
    _w, private = chatmap.usage("ledger", [f"mail {TEAM} now"])
    assert private


def test_block_file_and_off_switch(env, tmp_path, monkeypatch):
    from chatsearch import paths
    (paths.data_dir() / "chat_map_block.txt").write_text("# mine\nsourdough\nre:^dock\n", encoding="utf-8")
    pats = chatmap.block_patterns()
    assert chatmap.blocked("sourdough", pats) and chatmap.blocked("docker", pats)
    st = _store(tmp_path)
    data = chatmap.build(st)
    names = {w["w"] for w in data["words"]}
    assert "sourdough" not in names and "docker" not in names
    st.close()
    out = tmp_path / "out" / "chat_map.json"
    monkeypatch.setenv("CHATSEARCH_CHATMAP", "off")
    assert chatmap.main(["--db", str(tmp_path / "index.db"), "--out", str(out)]) == 0
    assert not out.exists()
    monkeypatch.delenv("CHATSEARCH_CHATMAP")
    assert chatmap.main(["--db", str(tmp_path / "index.db"), "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["version"] == chatmap.VERSION
