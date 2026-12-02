"""Claude Code prompt history (~/.claude/history.jsonl): recovering sessions whose transcript is gone,
and `chatsearch keep-history`.

The fixture lines follow the format written by Claude Code 2.1.x
(display, pastedContents, timestamp in ms, project, sessionId) and the older 2.0.x
format, which has no sessionId.
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone

import pytest

from chatsearch import indexer
from chatsearch.ingest import claude_code_history as hist
from chatsearch.ingest.common import shell_cd
from chatsearch.search import search
from chatsearch.store import Store
from tests.conftest import SESSION_A, SESSION_B

DELETED = "33333333-aaaa-4bbb-8ccc-000000000003"
LEGACY_APP = "/home/alex/code/legacy-app"
OLD_PROJ = "C:\\Users\\alex\\code\\thesis"
OTHER_PROJ = "/home/alex/notes"
HOUR = 3600 * 1000


def ms(s: str) -> int:
    return int(datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp() * 1000)


T_OLD = ms("2024-11-02T09:00:00")
T_NEW = ms("2025-01-15T18:30:00")


def history_lines() -> list:
    L = []
    # --- old format (Claude Code 2.0.x and earlier): no sessionId ---------------------------
    L.append({"display": "outline chapter 2 of my thesis on monsoon rainfall", "pastedContents": {},
              "timestamp": T_OLD, "project": OLD_PROJ})
    L.append({"display": "/compact", "pastedContents": {}, "timestamp": T_OLD + 10 * 60 * 1000, "project": OLD_PROJ})
    L.append({"display": "add citations for the IMD gridded dataset", "pastedContents": {},
              "timestamp": T_OLD + 90 * 60 * 1000, "project": OLD_PROJ})
    # More than two hours later: a new pseudo-session in the same folder.
    L.append({"display": "!git log --oneline", "pastedContents": {}, "timestamp": T_OLD + 6 * HOUR, "project": OLD_PROJ})
    L.append({"display": "write the abstract for the thesis", "pastedContents": {},
              "timestamp": T_OLD + 6 * HOUR + 60_000, "project": OLD_PROJ})
    # Same time, other folder: its own pseudo-session.
    L.append({"display": "summarise my reading notes on behavioural finance", "pastedContents": {},
              "timestamp": T_OLD + 30 * 60 * 1000, "project": OTHER_PROJ, "someFutureField": [1, 2]})
    # --- new format: sessionId; this session's transcript is gone -----------------------------
    L.append({"display": "migrate the cron jobs in legacy-app to celery beat [Pasted text #1 +3 lines]",
              "pastedContents": {"1": {"id": 1, "type": "text", "content": "*/5 * * * * python sync_invoices.py\n0 3 * * * backup"}},
              "timestamp": T_NEW, "project": LEGACY_APP, "sessionId": DELETED})
    L.append({"display": "now check @config/settings.py [Pasted text #2 +80 lines] [Image #3]",
              "pastedContents": {"2": {"id": 2, "type": "text", "contentHash": "abcdef0123456789"},
                                 "3": {"id": 3, "type": "image", "mediaType": "image/png", "filename": "screenshot.png"}},
              "timestamp": T_NEW + 5 * 60 * 1000, "project": LEGACY_APP, "sessionId": DELETED})
    L.append({"display": "and the one whose paste expired [Pasted text #4 +900 lines]",
              "pastedContents": {"4": {"id": 4, "type": "text", "contentHash": "0000000000000000"}},
              "timestamp": T_NEW + 7 * 60 * 1000, "project": LEGACY_APP, "sessionId": DELETED})
    # --- new format, but the transcripts still exist: must be skipped ------------------------
    L.append({"display": "Build a DCF valuation model in Python for Northwind with WACC and terminal growth",
              "pastedContents": {}, "timestamp": ms("2025-03-10T09:00:00"), "project": "C:\\Users\\alex\\code\\dcf-tool",
              "sessionId": SESSION_A})
    L.append({"display": "Fix the navbar CSS so it sticks to the top on mobile", "pastedContents": {},
              "timestamp": ms("2025-06-01T12:00:00"), "project": "/home/alex/site", "sessionId": SESSION_B})
    return L


def write_history(claude_dir, lines=None, junk=True):
    out = [json.dumps(x) for x in (history_lines() if lines is None else lines)]
    if junk:
        out[3:3] = ["{not json", "[1, 2, 3]", json.dumps({"display": 42, "timestamp": T_OLD}),
                    json.dumps({"pastedContents": {}, "timestamp": T_OLD}), "", "null"]
    f = claude_dir / "history.jsonl"
    f.write_text("\n".join(out) + "\n", encoding="utf-8")
    paste = claude_dir / "paste-cache"
    paste.mkdir(exist_ok=True)
    (paste / "abcdef0123456789.txt").write_text("CELERY_BEAT_SCHEDULE = {'sync-invoices': ...}\n" * 3, encoding="utf-8")
    return f


@pytest.fixture
def hstore(env):
    write_history(env["home"] / ".claude")
    s = Store()
    logs = []
    indexer.run(s, log=logs.append)
    s.logs = logs
    yield s
    s.close()


def _ids(store, prefix):
    return sorted(r[0] for r in store.db.execute("SELECT id FROM conversations WHERE id LIKE ?", (prefix + "%",)))


def test_deleted_session_recovered_from_prompts(hstore, env):
    c = hstore.conversation(f"cc:{DELETED}")
    assert c is not None
    assert c["source"] == "claude-code"
    assert c["title"].startswith("migrate the cron jobs in legacy-app")
    want = shell_cd(LEGACY_APP, windows=True) if os.name == "nt" else f"cd {LEGACY_APP}"  # quoted for the user's shell
    assert c["resume_cmd"] == want and "--resume" not in c["resume_cmd"]
    assert c["project"] == "legacy-app" and c["cwd"] == LEGACY_APP
    assert c["origin"].endswith("history.jsonl")
    assert c["created_at"] == "2025-01-15T18:30:00Z" and c["updated_at"] == "2025-01-15T18:37:00Z"
    texts = [m["text"] for m in c["messages"]]
    assert texts[0].startswith("Transcript deleted by Claude Code; only your prompts were kept")
    assert c["messages"][0]["role"] == "tool"
    assert [m["role"] for m in c["messages"]].count("user") == 3
    # Inline paste, paste from the paste cache, and a paste whose cached copy is gone.
    assert any("sync_invoices.py" in t for t in texts)
    assert any("CELERY_BEAT_SCHEDULE" in t for t in texts)
    assert any("Pasted text #4 (no longer stored" in t for t in texts)
    names = {f["name"] for f in c["files"]}
    assert {"settings.py", "screenshot.png"} <= names
    # Searchable like any other chat.
    res = search(hstore, "celery beat", mode="keyword")
    assert res["results"] and res["results"][0]["id"] == f"cc:{DELETED}"


def test_live_transcripts_are_not_duplicated(hstore):
    for sid in (SESSION_A, SESSION_B):
        c = hstore.conversation(f"cc:{sid}")
        assert not c["origin"].endswith("history.jsonl")
        assert "--resume" in c["resume_cmd"]
    res = search(hstore, "navbar sticks mobile", mode="keyword")
    assert [r["id"] for r in res["results"]] == [f"cc:{SESSION_B}"]
    n = hstore.db.execute("SELECT COUNT(*) FROM messages WHERE text LIKE 'Build a DCF valuation model%'").fetchone()[0]
    assert n == 1


def test_prompts_without_session_id_grouped_by_project_and_gap(hstore):
    ids = _ids(hstore, "cchist:")
    assert len(ids) == 3
    first = hist.pseudo_session_id(OLD_PROJ, T_OLD)
    second = hist.pseudo_session_id(OLD_PROJ, T_OLD + 6 * HOUR)
    other = hist.pseudo_session_id(OTHER_PROJ, T_OLD + 30 * 60 * 1000)
    assert ids == sorted([first, second, other])
    c1 = hstore.conversation(first)
    assert c1["title"] == "outline chapter 2 of my thesis on monsoon rainfall"
    assert c1["project"] == "thesis"  # Windows path handled
    assert c1["resume_cmd"] == shell_cd(OLD_PROJ, windows=True) and c1["resume_cmd"].startswith("cmd: cd /d ")
    roles = [(m["role"], m["text"]) for m in c1["messages"]]
    assert ("tool", "Command: /compact") in roles
    assert ("user", "add citations for the IMD gridded dataset") in roles
    c2 = hstore.conversation(second)
    assert c2["title"] == "write the abstract for the thesis"  # the shell command is not the title
    assert ("tool", "Shell command: git log --oneline") in [(m["role"], m["text"]) for m in c2["messages"]]
    assert hstore.conversation(other)["messages"][0]["text"].startswith("Recovered from Claude Code's prompt history")


def test_stats_and_log_report_recovery(hstore):
    s = hstore.stats()
    assert s["from_history"] == 4
    assert s["by_source"]["claude-code"] == 6
    assert s["oldest"].startswith("2024-11-02")
    assert any("4 old sessions recovered from prompt history" in line for line in hstore.logs)


def test_reindex_is_idempotent_and_incremental(hstore, env):
    before = hstore.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    r = indexer.run(hstore, log=lambda m: None)["claude_code_history"]
    assert (r["added"], r["updated"], r["removed"], r["recovered"]) == (0, 0, 0, 4)
    assert hstore.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == before
    # A new prompt in the deleted session's file: only that conversation changes.
    f = env["home"] / ".claude" / "history.jsonl"
    with open(f, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"display": "also port the retry decorator", "pastedContents": {},
                             "timestamp": T_NEW + HOUR, "project": LEGACY_APP, "sessionId": DELETED}) + "\n")
    r = indexer.run(hstore, log=lambda m: None)["claude_code_history"]
    assert (r["added"], r["updated"], r["removed"]) == (0, 1, 0)
    assert len(_ids(hstore, "cchist:")) == 3


def test_transcript_deleted_later_then_restored(hstore, env):
    proj = env["cc_root"] / "-home-alex-site"
    saved = env["tmp"] / "saved.jsonl"
    shutil.move(str(proj / f"{SESSION_B}.jsonl"), saved)
    indexer.run(hstore, log=lambda m: None)
    c = hstore.conversation(f"cc:{SESSION_B}")
    assert c["origin"].endswith("history.jsonl")
    assert c["messages"][0]["text"].startswith("Transcript deleted by Claude Code")
    assert c["resume_cmd"] == (shell_cd("/home/alex/site", windows=True) if os.name == "nt" else "cd /home/alex/site")
    # The transcript comes back (e.g. restored from a backup): it replaces the prompts-only copy.
    shutil.move(str(saved), proj / f"{SESSION_B}.jsonl")
    indexer.run(hstore, log=lambda m: None)
    c = hstore.conversation(f"cc:{SESSION_B}")
    assert c["origin"].endswith(f"{SESSION_B}.jsonl") and c["title"] == "Sticky navbar fix"


def test_transcript_cleanup_does_not_remove_history_items(hstore, env):
    # Even when the scanned root contains history.jsonl itself, its sessions are not "removed sessions".
    indexer.index_claude_code(hstore, [env["home"] / ".claude"], log=lambda m: None)
    assert hstore.conversation(f"cc:{DELETED}") is not None
    assert len(_ids(hstore, "cchist:")) == 3


def test_history_file_removed(hstore, env):
    (env["home"] / ".claude" / "history.jsonl").unlink()
    indexer.run(hstore, log=lambda m: None)
    assert hstore.conversation(f"cc:{DELETED}") is None
    assert _ids(hstore, "cchist:") == []
    assert hstore.conversation(f"cc:{SESSION_A}") is not None


def test_claude_config_dir_history(env, monkeypatch):
    cfg = env["tmp"] / "altcfg"
    cfg.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    write_history(cfg, [{"display": "prompt from the alternative config dir", "timestamp": T_NEW,
                         "project": "/srv/app", "sessionId": "44444444-aaaa-4bbb-8ccc-000000000004"}], junk=False)
    s = Store()
    indexer.run(s, log=lambda m: None)
    assert s.conversation("cc:44444444-aaaa-4bbb-8ccc-000000000004")["title"] == "prompt from the alternative config dir"
    s.close()


def test_defensive_reading(tmp_path, monkeypatch):
    f = tmp_path / "history.jsonl"
    monkeypatch.setattr(hist, "MAX_LINE_BYTES", 200)
    lines = [
        json.dumps({"display": "kept one", "timestamp": "2025-01-01T10:00:00Z", "project": "/p"}),
        json.dumps({"display": "x" * 1000, "timestamp": T_OLD, "project": "/p"}),  # oversized: skipped
        json.dumps({"display": "seconds timestamp", "timestamp": 1735725600, "project": "/p"}),
        json.dumps({"display": "no timestamp", "project": "/p", "pastedContents": "weird"}),
        json.dumps({"display": "bad session id type", "timestamp": T_OLD, "project": None, "sessionId": 7}),
    ]
    f.write_bytes(("\n".join(lines) + "\n").encode("utf-8") + b"\xff\xfe broken bytes\n")
    entries = list(hist.iter_entries(f))
    assert [e["display"] for e in entries] == ["kept one", "seconds timestamp", "no timestamp", "bad session id type"]
    assert entries[1]["ms"] == 1735725600 * 1000
    convs = hist.parse_history(f, set())
    ids = [c.id for c in convs]
    assert len(ids) == len(set(ids))  # the untimed prompt gets its own bucket, not a clashing id
    assert {c.title for c in convs} >= {"kept one", "no timestamp", "bad session id type"}
    assert list(hist.iter_entries(tmp_path / "missing.jsonl")) == []


# ---- chatsearch keep-history -------------------------------------------------------------
def _run_keep(capsys, *extra):
    from chatsearch.cli import main

    main(["keep-history", *extra])
    return capsys.readouterr().out


def test_keep_history_preserves_other_keys(env, capsys):
    f = env["home"] / ".claude" / "settings.json"
    original = json.dumps({"model": "opus", "permissions": {"allow": ["Bash(git status)"]}, "cleanupPeriodDays": 30,
                           "env": {"FOO": "bär"}}, indent=4, ensure_ascii=False) + "\n"
    f.write_text(original, encoding="utf-8")
    out = _run_keep(capsys)
    assert "from 30 to 3650" in out
    new = f.read_text(encoding="utf-8")
    data = json.loads(new)
    assert data == {"model": "opus", "permissions": {"allow": ["Bash(git status)"]}, "cleanupPeriodDays": 3650,
                    "env": {"FOO": "bär"}}
    assert list(data) == ["model", "permissions", "cleanupPeriodDays", "env"]  # order kept
    assert new.startswith('{\n    "model"') and new.endswith("}\n")  # 4-space indent kept
    assert (f.parent / "settings.json.bak").read_text(encoding="utf-8") == original
    # Second run: nothing to do, nothing rewritten.
    (f.parent / "settings.json.bak").unlink()
    assert "Nothing to do" in _run_keep(capsys)
    assert not (f.parent / "settings.json.bak").exists()


def test_keep_history_adds_missing_key(env, capsys):
    f = env["home"] / ".claude" / "settings.json"
    f.write_text('{\n  "theme": "dark"\n}\n', encoding="utf-8")
    out = _run_keep(capsys)
    assert "Added" in out
    assert f.read_text(encoding="utf-8") == '{\n  "theme": "dark",\n  "cleanupPeriodDays": 3650\n}\n'


def test_keep_history_creates_file(tmp_path, monkeypatch, capsys):
    home = tmp_path / "freshhome"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    out = _run_keep(capsys)
    f = home / ".claude" / "settings.json"
    assert "Created" in out and json.loads(f.read_text(encoding="utf-8")) == {"cleanupPeriodDays": 3650}
    assert not (home / ".claude" / "settings.json.bak").exists()


def test_keep_history_leaves_higher_value_and_bad_json(env, capsys):
    f = env["home"] / ".claude" / "settings.json"
    f.write_text('{"cleanupPeriodDays": 9999}', encoding="utf-8")
    assert "Nothing to do" in _run_keep(capsys)
    assert f.read_text(encoding="utf-8") == '{"cleanupPeriodDays": 9999}'
    f.write_text('{"cleanupPeriodDays": 0}', encoding="utf-8")
    _run_keep(capsys)
    assert f.read_text(encoding="utf-8") == '{"cleanupPeriodDays": 3650}'  # one-line file stays one line
    f.write_text('{"model": "opus",}', encoding="utf-8")
    with pytest.raises(SystemExit):
        _run_keep(capsys)
    assert f.read_text(encoding="utf-8") == '{"model": "opus",}'


def test_keep_history_uses_claude_config_dir(env, monkeypatch, capsys):
    cfg = env["tmp"] / "cfgdir"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    _run_keep(capsys, "--days", "5000")
    assert json.loads((cfg / "settings.json").read_text(encoding="utf-8")) == {"cleanupPeriodDays": 5000}


def test_custom_roots_still_respect_standard_transcripts(env):
    # Indexing only a custom folder must not treat sessions in ~/.claude/projects as deleted.
    write_history(env["home"] / ".claude")
    other = env["tmp"] / "elsewhere" / "projects"
    other.mkdir(parents=True)
    s = Store()
    indexer.run(s, claude_code_roots=[other], scan_downloads=False, log=lambda m: None)
    assert s.conversation(f"cc:{SESSION_A}") is None
    assert s.conversation(f"cc:{DELETED}") is not None
    s.close()
