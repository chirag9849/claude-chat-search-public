from __future__ import annotations

import os

from chatsearch import indexer
from chatsearch.ingest import claude_code, claude_web
from chatsearch.ingest.common import extract_file_mentions
from chatsearch.search import find_files, parse_query, search
from tests.conftest import PROJ, SESSION_A, SESSION_B, WEB_A, WEB_B


# ---------- parsing ----------------------------------------------------------

def test_claude_code_session_parsing(env):
    groups = claude_code.discover([env["cc_root"]])
    assert set(groups) == {SESSION_A, SESSION_B}
    assert len(groups[SESSION_A]) == 2  # main + sub-agent
    conv = claude_code.parse_session(SESSION_A, groups[SESSION_A])
    assert conv.title == "Northwind DCF valuation model"
    assert conv.project == "dcf-tool (main)"
    assert "claude --resume " + SESSION_A in conv.resume_cmd
    texts = " ".join(m.text for m in conv.messages)
    assert "secret internal thoughts" not in texts  # thinking is not indexed
    assert "Caveat:" not in texts
    assert "sensitivity table" in texts  # prompt typed while Claude was busy
    assert "beta coefficient" in texts  # sub-agent transcript
    kinds = {(f.name, f.kind) for f in conv.files}
    assert ("dcf_model.py", "created") in kinds
    assert ("assumptions.yaml", "edited") in kinds
    assert ("Northwind annual report FY24.pdf", "uploaded") in kinds
    assert conv.created_at == "2025-03-10T09:00:00Z"


def test_custom_title_and_head_branch(env):
    groups = claude_code.discover([env["cc_root"]])
    conv = claude_code.parse_session(SESSION_B, groups[SESSION_B])
    assert conv.title == "Sticky navbar fix"
    assert conv.project == "site"  # "HEAD" is not shown as a branch
    assert ("navbar.css", "read") in {(f.name, f.kind) for f in conv.files}


def test_export_parsing(env):
    convs = {c.id: c for c in claude_web.iter_export(env["export"])}
    assert set(convs) == {f"web:{WEB_A}", f"web:{WEB_B}", f"proj:{PROJ}"}  # empty chat skipped
    a = convs[f"web:{WEB_A}"]
    assert a.url == f"https://claude.ai/chat/{WEB_A}"
    kinds = {(f.name, f.kind) for f in a.files}
    assert ("case_brief.pdf", "uploaded") in kinds
    assert ("logo.png", "uploaded") in kinds
    assert ("Fintrail pitch outline", "artifact") in kinds
    assert ("fintrail_pitch.pptx", "created") in kinds
    assert "account aggregator based fintech" in " ".join(m.text for m in a.messages)  # attachment text
    b = convs[f"web:{WEB_B}"]
    assert b.title.startswith("Translate this email to Hindi")  # untitled -> first prompt
    assert convs[f"proj:{PROJ}"].files[0].kind == "project_doc"


def test_find_exports_in_downloads(env):
    assert claude_web.find_exports(env["home"] / "Downloads") == [env["export"]]


def test_file_mentions():
    got = dict(extract_file_mentions(r"see C:\Users\A B\Q3 deck.pptx, report.pdf and console.log(x), res.json(), e.g. v1.2"))
    assert got == {"Q3 deck.pptx": r"C:\Users\A B\Q3 deck.pptx", "report.pdf": "report.pdf"}
    assert extract_file_mentions("visit https://example.com/page.html") == []


# ---------- indexing ---------------------------------------------------------

def test_index_counts_and_incremental(store, env):
    s = store.stats()
    assert s["conversations"] == 5
    assert s["by_source"] == {"claude-code": 2, "claude.ai": 2, "claude.ai-project": 1}
    logs = []
    res = indexer.run(store, log=logs.append)
    assert res["claude_code"]["added"] == 0 and res["claude_code"]["updated"] == 0
    # Touch one session -> only it is re-read.
    p = env["cc_root"] / "-home-alex-site" / f"{SESSION_B}.jsonl"
    with open(p, "a", encoding="utf-8") as fh:
        fh.write('{"type":"user","sessionId":"%s","timestamp":"2025-06-02T00:00:00Z","message":{"role":"user","content":"one more question about flexbox"}}\n' % SESSION_B)
    os.utime(p, (p.stat().st_atime + 5, p.stat().st_mtime + 5))
    res = indexer.run(store, log=logs.append)
    assert res["claude_code"]["updated"] == 1
    assert search(store, "flexbox")["results"][0]["id"] == f"cc:{SESSION_B}"
    # Deleted session -> removed from index.
    p.unlink()
    res = indexer.run(store, log=logs.append)
    assert res["claude_code"]["removed"] == 1
    assert store.conversation(f"cc:{SESSION_B}") is None


# ---------- searching --------------------------------------------------------

def _ids(res):
    return [r["id"] for r in res["results"]]


def test_keyword_search(store):
    res = search(store, "terminal growth", mode="keyword")
    assert _ids(res)[0] == f"cc:{SESSION_A}"
    assert any("\x02" in s["text"] for s in res["results"][0]["snippets"])


def test_stemming_and_prefix(store):
    assert f"cc:{SESSION_A}" in _ids(search(store, "valuations", mode="keyword"))  # porter: valuation(s)
    assert f"cc:{SESSION_B}" in _ids(search(store, "navb", mode="keyword"))  # prefix of last word


def test_natural_language_falls_back(store):
    # Not every word appears; the search drops filler words and still finds the chat.
    res = search(store, "the chat where I asked about a pitch for the account aggregator", mode="keyword")
    assert _ids(res)[0] == f"web:{WEB_A}"


def test_file_name_search(store):
    res = search(store, "file:fintrail_pitch")
    assert _ids(res) == [f"web:{WEB_A}"]
    assert res["results"][0]["matched_files"][0]["kind"] == "created"
    assert _ids(search(store, "dcf_model.py"))[0] == f"cc:{SESSION_A}"
    assert _ids(search(store, "file:coverage_universe")) == [f"proj:{PROJ}"]
    rows = find_files(store, "navbar")
    assert rows and rows[0]["conv_id"] == f"cc:{SESSION_B}"


def test_filters(store):
    assert _ids(search(store, "source:web rent")) == [f"web:{WEB_B}"]
    assert search(store, "rent", sources=["code"])["results"] == []
    assert _ids(search(store, "", after="2025-05-01", sources=["web"])) == [f"web:{WEB_B}"]
    assert f"web:{WEB_A}" not in _ids(search(store, "pitch before:2025-01-15"))
    assert _ids(search(store, "model project:dcf")) == [f"cc:{SESSION_A}"]


def test_recent_when_query_empty(store):
    res = search(store, "")
    assert res["modes_used"] == ["recent"]
    assert res["total"] == 5
    dates = [r["updated_at"] for r in res["results"]]
    assert dates == sorted(dates, reverse=True)


def test_parse_query():
    q = parse_query('"exact phrase" deck file:a.pptx source:code after:2025-01 before:2025-02 project:x')
    assert q.terms == ['"exact phrase"', "deck"]
    assert q.file_terms == ["a.pptx"] and q.sources == ["claude-code"]
    assert (q.after, q.before, q.project) == ("2025-01", "2025-02", "x")


def test_weird_queries_do_not_crash(store):
    for q in ['"', "AND OR NOT", "(", "*", "C:\\Users\\x", "na\"me", "NEAR(a b)", "-", "''"]:
        search(store, q)


def test_meaning_mode_falls_back_when_not_built(store):
    # No embeddings built in this fixture: "meaning" must still return keyword hits.
    res = search(store, "terminal growth", mode="meaning")
    assert _ids(res)[0] == f"cc:{SESSION_A}"


def test_partial_roots_do_not_delete_other_sessions(store, env, tmp_path):
    other = tmp_path / "elsewhere"
    other.mkdir()
    res = indexer.run(store, claude_code_roots=[other], scan_downloads=False, log=lambda m: None)
    assert res["claude_code"]["removed"] == 0
    assert store.conversation(f"cc:{SESSION_A}") is not None


def test_to_is_not_a_date_filter():
    assert parse_query("to:do list").before == ""


def test_invalid_dates_are_ignored_with_a_notice(store):
    res = search(store, "pitch before:2025-13-45")
    assert res["notices"] and "before:2025-13-45" in res["notices"][0]
    assert _ids(res)  # the filter was dropped, the words still search


def test_before_is_exclusive(store):
    # WEB_A was created 2025-02-01: "before:2025-02-01" must not include it, "before:2025-03" must.
    assert f"web:{WEB_A}" not in _ids(search(store, "pitch before:2025-02-01"))
    assert f"web:{WEB_A}" in _ids(search(store, "pitch before:2025-03"))
