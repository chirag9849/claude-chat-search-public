"""Sessions that background tools run for their own use (the claude-mem plugin's "observer"
sessions) are left out of the index, so they do not crowd real chats out of the results."""

from __future__ import annotations

import json

from chatsearch import indexer
from chatsearch.ingest.common import is_machine_cwd
from chatsearch.search import search
from chatsearch.store import Store

OBS_WIN = "C:\\Users\\alex\\.claude-mem\\observer-sessions\\-12"
OBS_MAC = "/Users/alex/.claude-mem/observer-sessions/-3"
OBS_SID = "44444444-aaaa-4bbb-8ccc-000000000004"
ODD_SID = "55555555-aaaa-4bbb-8ccc-000000000005"


def _session(folder, sid, cwd, text):
    folder.mkdir(parents=True, exist_ok=True)
    lines = [
        {"type": "user", "uuid": sid + "-u", "sessionId": sid, "cwd": cwd, "timestamp": "2025-07-01T10:00:00Z",
         "message": {"role": "user", "content": text}},
        {"type": "assistant", "uuid": sid + "-a", "sessionId": sid, "cwd": cwd, "timestamp": "2025-07-01T10:00:05Z",
         "message": {"role": "assistant", "content": [{"type": "text", "text": "Observation recorded: " + text}]}},
    ]
    (folder / f"{sid}.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")


def test_is_machine_cwd():
    assert is_machine_cwd(OBS_WIN)
    assert is_machine_cwd(OBS_MAC)
    assert is_machine_cwd("/home/alex/.claude-mem")
    assert not is_machine_cwd("/home/alex/code/claude-mem")  # someone working on the plugin's own code
    assert not is_machine_cwd("C:\\Users\\alex\\code\\dcf-tool")
    assert not is_machine_cwd("")
    assert not is_machine_cwd(None)
    # Throwaway folders in the system temp folder (tools that run `claude -p`).
    assert is_machine_cwd("C:\\Users\\alex\\AppData\\Local\\Temp\\batch-run-8f2c")
    assert is_machine_cwd("c:/users/alex/appdata/local/temp/batch-run-1")
    assert is_machine_cwd("/private/var/folders/xy/abc123/T/batch-run-2")
    assert is_machine_cwd("/tmp/batch-run-3")
    # A folder of your own with "Temp" in its name is a real project.
    assert not is_machine_cwd("D:\\My Temp\\claude-chat-search")
    assert not is_machine_cwd("D:\\Temp Projects\\site")
    assert not is_machine_cwd("/home/alex/tmp-notes")


def test_observer_sessions_are_not_indexed(env):
    projects = env["cc_root"]
    # The normal folder name Claude Code gives a session run in OBS_WIN.
    _session(projects / "C--Users-alex--claude-mem-observer-sessions--12", OBS_SID, OBS_WIN,
             "Summarise the zebrafish assay session for memory")
    # A folder name we do not recognise: the cwd inside the transcript still marks it.
    _session(projects / "renamed-folder", ODD_SID, OBS_MAC, "Summarise the zebrafish assay session again")
    s = Store()
    indexer.run(s, log=lambda m: None)
    ids = {r["id"] for r in s.db.execute("SELECT id FROM conversations")}
    assert f"cc:{OBS_SID}" not in ids and f"cc:{ODD_SID}" not in ids
    assert "cc:11111111-aaaa-4bbb-8ccc-000000000001" in ids  # real sessions are still there
    assert search(s, "zebrafish assay")["results"] == []
    s.close()


def test_temp_folder_sessions_are_not_indexed(env):
    projects = env["cc_root"]
    _session(projects / "C--Users-alex-AppData-Local-Temp-batch-run-8f2c", "88888888-aaaa-4bbb-8ccc-000000000008",
             "C:\\Users\\alex\\AppData\\Local\\Temp\\batch-run-8f2c", "Rate this zebrafish assay answer from 1 to 10")
    _session(projects / "D--My-Temp-lab", "99999999-aaaa-4bbb-8ccc-000000000009",
             "D:\\My Temp\\lab", "Plan the zebrafish assay for next week")
    s = Store()
    indexer.run(s, log=lambda m: None)
    hits = search(s, "zebrafish assay")["results"]
    assert [h["id"] for h in hits] == ["cc:99999999-aaaa-4bbb-8ccc-000000000009"]
    s.close()


def test_observer_sessions_indexed_by_an_older_version_are_removed(env):
    projects = env["cc_root"]
    _session(projects / "renamed-folder", ODD_SID, OBS_MAC, "Summarise the zebrafish assay session")
    s = Store()
    # Simulate an index built before the filter existed: store the session directly.
    from chatsearch.ingest import claude_code
    from chatsearch.ingest import common

    real = common.is_machine_cwd
    try:
        claude_code.is_machine_cwd = lambda cwd: False
        conv = claude_code.parse_session(ODD_SID, [projects / "renamed-folder" / f"{ODD_SID}.jsonl"])
    finally:
        claude_code.is_machine_cwd = real
    s.upsert(conv)
    s.commit()
    assert s.get_sig(f"cc:{ODD_SID}") is not None
    logs = []
    indexer.run(s, log=logs.append)  # same file, same signature: still dropped, and the log says so
    assert s.get_sig(f"cc:{ODD_SID}") is None
    assert any("1 background-tool sessions" in m for m in logs), logs
    s.close()


def test_observer_prompts_in_history_are_not_recovered(env):
    claude_dir = env["home"] / ".claude"
    lines = [
        {"display": "summarise the zebrafish assay session", "pastedContents": {}, "timestamp": 1735725600000,
         "project": OBS_WIN, "sessionId": "66666666-aaaa-4bbb-8ccc-000000000006"},
        {"display": "summarise the zebrafish assay chat", "pastedContents": {}, "timestamp": 1735725600000,
         "project": OBS_MAC},
        {"display": "plan the zebrafish assay for the seed round", "pastedContents": {}, "timestamp": 1735725600000,
         "project": "/home/alex/startup", "sessionId": "77777777-aaaa-4bbb-8ccc-000000000007"},
    ]
    (claude_dir / "history.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    s = Store()
    indexer.run(s, log=lambda m: None)
    hits = search(s, "zebrafish assay")["results"]
    assert [h["id"] for h in hits] == ["cc:77777777-aaaa-4bbb-8ccc-000000000007"]
    s.close()


def test_title_skips_a_tool_written_first_message(tmp_path):
    from chatsearch.ingest import claude_code

    sid = "aaaaaaaa-1111-4bbb-8ccc-00000000000a"
    lines = [
        {"type": "user", "uuid": "u1", "cwd": "/home/alex/app", "timestamp": "2025-07-01T10:00:00Z",
         "message": {"role": "user", "content": '<wake reason="scheduled">check the build</wake>'}},
        {"type": "user", "uuid": "u2", "cwd": "/home/alex/app", "timestamp": "2025-07-01T10:01:00Z",
         "message": {"role": "user", "content": "Set up nightly backups of the invoices folder"}},
    ]
    f = tmp_path / f"{sid}.jsonl"
    f.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    conv = claude_code.parse_session(sid, [f])
    assert conv.title == "Set up nightly backups of the invoices folder"
    assert "wake" in conv.messages[0].text  # the message itself is still kept and searchable


def test_old_tool_written_titles_are_fixed_without_re_embedding(env):
    from chatsearch.ingest import claude_code

    projects = env["cc_root"]
    sid = "bbbbbbbb-1111-4bbb-8ccc-00000000000b"
    folder = projects / "-home-alex-app"
    folder.mkdir(parents=True, exist_ok=True)
    lines = [
        {"type": "user", "uuid": "w1", "cwd": "/home/alex/app", "timestamp": "2025-07-01T10:00:00Z",
         "message": {"role": "user", "content": '<wake reason="scheduled">check the build</wake>'}},
        {"type": "user", "uuid": "w2", "cwd": "/home/alex/app", "timestamp": "2025-07-01T10:01:00Z",
         "message": {"role": "user", "content": "Set up nightly backups of the invoices folder"}},
    ]
    (folder / f"{sid}.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    s = Store()
    indexer.run(s, log=lambda m: None)
    # Make it look like an index built by an older version: old title, marked as already embedded.
    s.db.execute("UPDATE conversations SET title=?, embedded_sig=sig WHERE id=?",
                 ('<wake reason="scheduled">check the build</wake>', f"cc:{sid}"))
    s.db.execute("DELETE FROM meta WHERE key='cc_title_rules'")
    s.commit()
    indexer.run(s, log=lambda m: None)
    row = s.db.execute("SELECT title, embedded_sig, sig FROM conversations WHERE id=?", (f"cc:{sid}",)).fetchone()
    assert row["title"] == "Set up nightly backups of the invoices folder"
    assert row["embedded_sig"] == row["sig"]  # not queued for re-embedding
    s.close()
