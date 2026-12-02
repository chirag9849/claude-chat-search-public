"""Recall improvements found with eval/recall.py: each test pins one change."""

from __future__ import annotations

from chatsearch.models import Conversation, Message
from chatsearch.search import search


def _ids(res):
    return [r["id"] for r in res["results"]]


def _add(store, cid: str, *texts: str, title: str = "Untitled", when: str = "2025-05-01T00:00:00Z", roles=None):
    msgs = [Message(i, (roles or ["user", "assistant"] * 50)[i], t, "") for i, t in enumerate(texts)]
    store.upsert(Conversation(id=cid, source="claude.ai", title=title, sig=cid, created_at=when, updated_at=when,
                              messages=msgs))
    store.commit()


# ---------- typos of a word said only once ---------------------------------------

def test_typo_finds_a_word_seen_in_one_message_only(store):
    _add(store, "web:once", "the fan was fine", "Swap the thermistor on the board, then retest.")
    res = search(store, "thermstor")
    assert _ids(res)[0] == "web:once"
    assert res["corrections"] == {"thermstor": "thermistor"}


def test_hinglish_spelling_variant_of_a_word_said_once(store):
    _add(store, "web:hisaab", "dukaan ka hisaab abhi tak clear nahi hua", "Theek hai, list banao.")
    assert _ids(search(store, "hisab"))[0] == "web:hisaab"


# ---------- part of a joined name -------------------------------------------------

def test_part_of_a_camelcase_name_finds_the_chat(store):
    _add(store, "code:ledger", "it breaks on empty input", "Call fetchFreightLedger(rows) before the export step.")
    _add(store, "web:other", "freight costs went up this month", "Yes, by about four percent.")
    assert _ids(search(store, "FreightLedger"))[0] == "code:ledger"


def test_parts_switch_off_keeps_the_old_answer(store, monkeypatch):
    from chatsearch import search as search_mod
    _add(store, "code:ledger", "it breaks on empty input", "Call fetchFreightLedger(rows) before the export step.")
    monkeypatch.setattr(search_mod, "PARTS", False)
    assert "code:ledger" not in _ids(search(store, "FreightLedger"))


def test_short_parts_are_not_expanded(store):
    from chatsearch import lexicon
    _add(store, "code:ledger", "Call fetchFreightLedger(rows) before the export step.")
    assert lexicon.containing(store, "ledg") == []
    found = lexicon.containing(store, "freightledg")  # index tokens are porter stems
    assert len(found) == 1 and found[0].startswith("fetchfreightledg")


# ---------- words near the end of a long file Claude wrote ------------------------

def _long_write_session(root, sid="33333333-aaaa-4bbb-8ccc-000000000003"):
    import json
    proj = root / "projects" / "-home-alex-pipeline"
    proj.mkdir(parents=True, exist_ok=True)
    body = "\n".join(f"def step_{i}(rows):\n    return [r for r in rows if r]" for i in range(200))
    body += "\n\ndef final_landslide_check(rows):\n    return rows\n"
    lines = [
        {"type": "user", "sessionId": sid, "cwd": "/home/alex/pipeline", "timestamp": "2025-04-01T10:00:00Z",
         "message": {"role": "user", "content": "Write the pipeline module please"}},
        {"type": "assistant", "sessionId": sid, "cwd": "/home/alex/pipeline", "timestamp": "2025-04-01T10:00:05Z",
         "message": {"role": "assistant", "content": [
             {"type": "text", "text": "Here is the module."},
             {"type": "tool_use", "id": "t1", "name": "Write",
              "input": {"file_path": "/home/alex/pipeline/steps.py", "content": body}}]}},
    ]
    (proj / f"{sid}.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    return root / "projects", body


def test_written_text_keeps_new_words_past_the_limit():
    from chatsearch.ingest import claude_code as cc
    body = "alpha beta gamma " * 400 + " zeppelin alpha 42 zeppelin 8784 quokka"
    out = cc.written_text(body)
    assert out.startswith(body[:cc.WRITE_TEXT_LIMIT])
    assert out.endswith(cc.WRITE_TAIL_LABEL + "zeppelin 8784 quokka]")
    assert cc.written_text("short file") == "short file"


def test_word_at_the_end_of_a_long_written_file_finds_the_chat(store, tmp_path):
    from chatsearch import indexer
    roots, _ = _long_write_session(tmp_path)
    indexer.index_claude_code(store, [roots], log=lambda m: None)
    assert _ids(search(store, "landslide"))[:1] == ["cc:33333333-aaaa-4bbb-8ccc-000000000003"]


def test_an_index_from_the_old_version_is_refreshed_in_place(store, tmp_path, monkeypatch):
    """A chat indexed with the cut file gets the words in place on the next run: same chat row,
    same meaning vectors (nothing re-embedded), same file list; only the message text changes."""
    from chatsearch import indexer
    from chatsearch.ingest import claude_code as cc
    from chatsearch.ingest.common import short
    roots, _ = _long_write_session(tmp_path)
    cid = "cc:33333333-aaaa-4bbb-8ccc-000000000003"
    with monkeypatch.context() as m:  # the old version: cut at the limit, no rules meta
        m.setattr(cc, "written_text", lambda content: short(content, cc.WRITE_TEXT_LIMIT))
        indexer.index_claude_code(store, [roots], log=lambda m: None)
    store.db.execute("DELETE FROM meta WHERE key='cc_write_rules'")
    store.db.execute("UPDATE conversations SET embedded_sig=sig WHERE id=?", (cid,))
    store.db.execute("INSERT INTO chunks(conv_id, msg_idx, text, vector) VALUES (?, 0, 'x', ?)",
                    (cid, bytes(384 * 2)))  # 384 float16 values: the default model's size
    store.commit()
    with monkeypatch.context() as m:  # keyword search only: with fastembed installed, meaning search
        from chatsearch import semantic   # would match the one chat in this index on any query
        m.setattr(semantic, "available", lambda: False)
        assert search(store, "landslide")["results"] == []
    before = dict(store.db.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone())
    files = store.db.execute("SELECT name, path, kind, msg_idx FROM files WHERE conv_id=?", (cid,)).fetchall()

    stats = indexer.index_claude_code(store, [roots], log=lambda m: None)
    assert stats["updated"] == 0 and stats["added"] == 0  # the normal refresh saw no change
    assert _ids(search(store, "landslide"))[:1] == [cid]
    after = dict(store.db.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone())
    assert after == before
    assert store.db.execute("SELECT name, path, kind, msg_idx FROM files WHERE conv_id=?", (cid,)).fetchall() == files
    assert store.db.execute("SELECT COUNT(*) FROM chunks WHERE conv_id=?", (cid,)).fetchone()[0] == 1
    assert store.get_meta("cc_write_rules") == indexer.WRITE_RULES
    store.db.execute("INSERT INTO messages_fts(messages_fts) VALUES('integrity-check')")


def test_old_index_chat_whose_file_changed_is_left_to_the_normal_refresh(store, tmp_path, monkeypatch):
    from chatsearch import indexer
    from chatsearch.ingest import claude_code as cc
    from chatsearch.ingest.common import short
    roots, _ = _long_write_session(tmp_path)
    cid = "cc:33333333-aaaa-4bbb-8ccc-000000000003"
    with monkeypatch.context() as m:
        m.setattr(cc, "written_text", lambda content: short(content, cc.WRITE_TEXT_LIMIT))
        indexer.index_claude_code(store, [roots], log=lambda m: None)
    store.db.execute("DELETE FROM meta WHERE key='cc_write_rules'")
    store.commit()
    text_before = [r[0] for r in store.db.execute("SELECT text FROM messages WHERE conv_id=? ORDER BY idx", (cid,))]
    indexer._refresh_long_writes(store, {})  # transcript not found: nothing changes
    assert [r[0] for r in store.db.execute("SELECT text FROM messages WHERE conv_id=? ORDER BY idx", (cid,))] == text_before
