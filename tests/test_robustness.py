"""Adversarial inputs: broken transcripts, odd export shapes, concurrency, non-English text.

Every test builds its own data under tmp_path. The `env` fixture (conftest.py) points
CHATSEARCH_HOME, HOME and USERPROFILE at the temp dir, so nothing real is read or written.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

import pytest

from chatsearch import indexer, paths
from chatsearch.ingest import claude_code, claude_web
from chatsearch.ingest.common import extract_file_mentions
from chatsearch.models import Conversation, FileRef, Message
from chatsearch.search import search
from chatsearch.store import Store

QUIET = lambda m: None  # noqa: E731


def J(**kw) -> str:
    return json.dumps(kw)


def U(content, **kw) -> str:
    kw.setdefault("timestamp", "2025-01-01T00:00:00Z")
    return J(type="user", message={"role": "user", "content": content}, **kw)


def A(content, **kw) -> str:
    kw.setdefault("timestamp", "2025-01-01T00:00:01Z")
    return J(type="assistant", message={"role": "assistant", "content": content}, **kw)


def write_session(root: Path, sid: str, data, project: str = "-home-u-proj") -> Path:
    p = root / project / f"{sid}.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, (list, tuple)):
        data = "\n".join(data) + "\n"
    p.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
    return p


def ids(res) -> set:
    return {r["id"] for r in res["results"]}


def index_cc(root: Path) -> Store:
    s = Store()
    indexer.run(s, scan_downloads=False, claude_code_roots=[root], log=QUIET)
    return s


# ---------------------------------------------------------------- Claude Code transcripts

def test_utf8_bom_does_not_lose_first_line(tmp_path):
    p = write_session(tmp_path, "s1", b"\xef\xbb\xbf" + (U("first prompt bomword") + "\n").encode())
    conv = claude_code.parse_session("s1", [p])
    assert conv is not None and conv.messages[0].text == "first prompt bomword"


def test_windows_1252_line_keeps_its_letters(tmp_path):
    # A line that is not valid UTF-8 (a transcript saved again in the old Windows code page).
    good = (U("plain utf8 line") + "\n").encode()
    line = json.dumps({"type": "user", "timestamp": "2025-01-01T00:00:00Z",
                       "message": {"role": "user", "content": "caf\u00e9 na\u00efve cp1252word"}},
                      ensure_ascii=False)
    bad = (line + "\n").encode("cp1252")
    assert b"\xe9" in bad
    p = write_session(tmp_path, "s1", good + bad)
    conv = claude_code.parse_session("s1", [p])
    texts = [m.text for m in conv.messages]
    assert "plain utf8 line" in texts
    assert "caf\u00e9 na\u00efve cp1252word" in texts


@pytest.mark.parametrize("codec", ["utf-16", "utf-16-be"])
def test_utf16_transcript_is_read(tmp_path, codec):
    data = (U("first utf16 line") + "\n" + U("second \u00fcber line") + "\n")
    raw = data.encode(codec)
    if codec == "utf-16-be":
        raw = b"\xfe\xff" + raw
    p = write_session(tmp_path, "s1", raw)
    conv = claude_code.parse_session("s1", [p])
    assert [m.text for m in conv.messages] == ["first utf16 line", "second \u00fcber line"]


ODD_LINES = {
    "message is a string": J(type="user", message="hello"),
    "message is a list": J(type="user", message=[1, 2]),
    "user text block null": U([{"type": "text", "text": None}]),
    "assistant text null": A([{"type": "text", "text": None}, {"type": "text", "text": "ok"}]),
    "assistant text int": A([{"type": "text", "text": 5}]),
    "assistant text dict": A([{"type": "text", "text": {"a": 1}}]),
    "tool name null": A([{"type": "tool_use", "name": None, "input": {"file_path": "/a/b.py"}}]),
    "tool name int": A([{"type": "tool_use", "name": 7, "input": None}]),
    "tool input string": A([{"type": "tool_use", "name": "Bash", "input": "ls -la"}]),
    "tool input list": A([{"type": "tool_use", "name": "Bash", "input": [1]}]),
    "file_path int": A([{"type": "tool_use", "name": "Write", "input": {"file_path": 5, "content": "x"}}]),
    "file_path list": A([{"type": "tool_use", "name": "Write", "input": {"file_path": ["a"], "content": "x"}}]),
    "tool_result text null": U([{"type": "tool_result", "content": [{"type": "text", "text": None}]}]),
    "timestamp int": U("a", timestamp=1700000000),
    "cwd int": U("a", cwd=5),
    "gitBranch int": U("a", gitBranch=3),
    "summary dict": J(type="summary", summary={"a": 1}),
    "custom title int": J(type="custom-title", customTitle=5),
    "content dict": U({"text": "x"}),
    "content int": A(5),
    "attachment type int": J(type="attachment", attachment={"type": 5, "filename": "a.pdf"}),
    "attachment type list": J(type="attachment", attachment={"type": ["x"], "filename": "a.pdf"}),
    "queued prompt text null": J(type="attachment", attachment={"type": "queued_command", "prompt": [{"text": None}]}),
    "block type list": A([{"type": ["text"], "text": "hi"}]),
    "json array": "[1, 2]",
    "json string": '"str"',
    "json null": "null",
    "json number": "123",
}


@pytest.mark.parametrize("line", list(ODD_LINES.values()), ids=list(ODD_LINES))
def test_odd_field_types_do_not_crash(tmp_path, line):
    p = write_session(tmp_path, "s1", [U("realword before"), line, A("realword after")])
    conv = claude_code.parse_session("s1", [p])
    texts = [m.text for m in conv.messages]
    assert "realword before" in texts and "realword after" in texts


def test_broken_files_are_skipped_and_the_rest_indexed(env, tmp_path):
    root = tmp_path / "cc"
    write_session(root, "truncated", U("complete line zebrafish") + "\n" + A("partial line that is cut")[:-12])
    write_session(root, "empty", b"")
    write_session(root, "garbage", bytes(range(256)) * 200)
    write_session(root, "crlf", (U("windows line endings walrus") + "\r\n" + A("reply") + "\r\n").encode())
    write_session(root, "badutf8", (U("abc") + "\n").encode()[:-4] + b"\xff\xfe okapi\"}}\n" + (A("okapi reply") + "\n").encode())
    write_session(root, "surrogate", U("broken emoji \ud83d here narwhal") + "\n")  # json.dumps writes \ud83d
    write_session(root, "nested", [U([{"type": "tool_result", "content": [
        [{"type": "text", "text": "deeply nested axolotl"}], {"type": "image", "source": {"data": "xx"}}]}])])
    write_session(root, "onlytools", [A([{"type": "tool_use", "name": "Bash", "input": {"command": "ls quokka"}}]),
                                      U([{"type": "tool_result", "content": "quokka.txt"}])])
    write_session(root, "onlymeta", [J(type="user", isMeta=True, message={"content": "meta only"}),
                                     J(type="summary", summary="x")])
    (root / "-home-u-proj" / "dir.jsonl").mkdir()  # a folder named like a transcript
    s = index_cc(root)
    for word, sid in (("zebrafish", "truncated"), ("walrus", "crlf"), ("okapi", "badutf8"), ("narwhal", "surrogate"),
                      ("axolotl", "nested"), ("quokka", "onlytools")):
        assert f"cc:{sid}" in ids(search(s, word, mode="keyword")), word
    conv = s.conversation("cc:onlytools")
    assert conv["title"] == "(untitled session)" and conv["n_messages"] == 0
    assert s.conversation("cc:onlymeta") is None and s.conversation("cc:empty") is None


def test_session_with_bad_line_does_not_stop_indexing(env, tmp_path, monkeypatch):
    root = tmp_path / "cc"
    write_session(root, "good", [U("good session pangolin")])
    write_session(root, "bad", [U("bad session")])
    real = claude_code.parse_session

    def boom(sid, files):
        if sid == "bad":
            raise RuntimeError("parser bug")
        return real(sid, files)

    monkeypatch.setattr(claude_code, "parse_session", boom)
    logs = []
    s = Store()
    res = indexer.run(s, scan_downloads=False, claude_code_roots=[root], log=logs.append)
    assert res["claude_code"]["failed"] == 1
    assert "cc:good" in ids(search(s, "pangolin"))
    assert any("Skipped session bad" in line for line in logs)


def test_same_session_in_two_project_folders_is_not_duplicated(tmp_path):
    lines = [U("moved session prompt", uuid="e1"), A("moved session reply", uuid="e2")]
    a = write_session(tmp_path, "sid", lines, project="-old-name")
    b = write_session(tmp_path, "sid", lines + [U("added later", uuid="e3")], project="-new-name")
    groups = claude_code.discover([tmp_path])
    conv = claude_code.parse_session("sid", groups["sid"])
    assert sorted(groups["sid"]) == sorted([a, b])
    assert [m.text for m in conv.messages] == ["moved session prompt", "moved session reply", "added later"]


@pytest.mark.skipif(os.name == "nt", reason="symlinks need extra rights on Windows")
def test_symlink_loop_and_dangling_link(tmp_path):
    proj = tmp_path / "projects" / "p1"
    write_session(tmp_path / "projects", "s", [U("x")], project="p1")
    os.symlink("..", proj / "up")
    os.symlink(str(proj), proj / "self")
    os.symlink(str(tmp_path / "missing.jsonl"), proj / "dangling.jsonl")
    groups = claude_code.discover([tmp_path / "projects"])
    assert {k: len(v) for k, v in groups.items()} == {"s": 1}


def test_file_deleted_between_discover_and_parse(env, tmp_path, monkeypatch):
    root = tmp_path / "cc"
    p = write_session(root, "gone", [U("soon deleted")])
    write_session(root, "kept", [U("still here capybara")])
    real = claude_code.discover

    def discover_then_delete(roots):
        groups = real(roots)
        p.unlink()
        return groups

    monkeypatch.setattr(claude_code, "discover", discover_then_delete)
    s = index_cc(root)
    assert s.conversation("cc:gone") is None
    assert "cc:kept" in ids(search(s, "capybara"))


def test_permission_denied_file_is_skipped(env, tmp_path, monkeypatch):
    root = tmp_path / "cc"
    locked = write_session(root, "locked", [U("secret")])
    write_session(root, "open", [U("readable chinchilla")])
    real_open = open

    def guarded_open(path, *a, **kw):
        if Path(path) == locked:
            raise PermissionError(13, "Permission denied", str(path))
        return real_open(path, *a, **kw)

    monkeypatch.setattr(claude_code, "open", guarded_open, raising=False)
    s = index_cc(root)
    assert s.conversation("cc:locked") is None
    assert "cc:open" in ids(search(s, "chinchilla"))


def test_windows_paths_on_any_os(tmp_path):
    cwd = "C:\\Users\\Asha Rao\\code\\dcf tool"
    p = write_session(tmp_path, "w", [
        U("edit the model", cwd=cwd, gitBranch="main"),
        A([{"type": "tool_use", "name": "Edit", "input": {"file_path": cwd + "\\models\\Northwind DCF.xlsx"}}], cwd=cwd)])
    conv = claude_code.parse_session("w", [p])
    assert conv.project == "dcf tool (main)"
    assert conv.resume_cmd == (f'cmd: cd /d "{cwd}" && claude --resume w\n'
                               f"PowerShell: Set-Location -LiteralPath '{cwd}'; claude --resume w")
    assert [(f.name, f.kind) for f in conv.files] == [("Northwind DCF.xlsx", "edited")]


def test_large_session_is_fast_and_small(env, tmp_path):
    """20,000 lines, ~50 MB, mostly long tool output."""
    root = tmp_path / "cc"
    f = root / "-big" / "big.jsonl"
    f.parent.mkdir(parents=True)
    with open(f, "w", encoding="utf-8") as fh:
        for i in range(20000):
            if i % 2:
                ev = A([{"type": "text", "text": f"reply {i} about parsing"},
                        {"type": "tool_use", "name": "Bash", "input": {"command": f"cat file{i}.txt"}}], uuid=f"u{i}")
            else:
                ev = U([{"type": "tool_result", "content": f"output line /usr/lib/x{i}.py " * 150}], uuid=f"u{i}")
            fh.write(ev + "\n")
    assert f.stat().st_size > 40e6
    t0 = time.time()
    s = index_cc(root)
    assert time.time() - t0 < 60
    conv = s.conversation("cc:big")
    assert len(conv["messages"]) == 30000
    # Tool output is shortened, so the index stays far smaller than the transcript.
    assert sum(len(m["text"]) for m in conv["messages"]) < 25e6


@pytest.mark.parametrize("text", [" /x" * 66000, " / " * 66000, "(1) " * 50000, "~/" * 50000])
def test_file_mention_regex_is_not_quadratic(text):
    t0 = time.time()
    extract_file_mentions(text)
    assert time.time() - t0 < 20  # loose for busy CI runners; was 18 s for 60 KB of " /x", minutes for "(1) " * 30000


def test_file_mentions_still_found():
    found = dict(extract_file_mentions("see C:\\Users\\a b\\My Deck (1).pptx and src/app.py, also prep (1).pdf"))
    assert set(found) == {"My Deck (1).pptx", "app.py", "prep (1).pdf"}
    assert found["My Deck (1).pptx"] == "C:\\Users\\a b\\My Deck (1).pptx"


def test_unclosed_noise_tags_are_linear():
    t0 = time.time()
    out = claude_code._clean_user_text("<system-reminder>x" * 20000 + "<command-name>/x</command-name>")
    assert time.time() - t0 < 1  # the regex version took 36 s
    assert out.endswith("/x")
    assert claude_code._clean_user_text(
        "<command-name>/review</command-name><command-args>pr 12</command-args><system-reminder>hide</system-reminder>hi"
    ) == "/review pr 12 hi"


# ---------------------------------------------------------------- non-English text

MULTILINGUAL = [
    ("hindi", "मुझे हिंदी में किराया बढ़ोतरी का ईमेल लिखना है"),
    ("decoy", "हाद और कुछ नहीं"),  # letters ह + द only: matched "हिंदी" with the old tokenizer
    ("hinglish", "yaar ye code kaam nahi kar raha, please fix karo"),
    ("chinese", "我们 的 数据 分析 报告"),
    ("arabic", "مرحبا بالعالم كيف حالك"),
    ("tamil", "தமிழ் மொழி கற்றல்"),
    ("emoji", "launch party 🎉🚀 tonight"),
]


def test_non_english_words_are_searchable(env, tmp_path):
    root = tmp_path / "cc"
    for sid, text in MULTILINGUAL:
        write_session(root, sid, [U(text)])
    s = index_cc(root)
    assert ids(search(s, "हिंदी", mode="keyword")) == {"cc:hindi"}
    assert ids(search(s, "किराया", mode="keyword")) == {"cc:hindi"}
    assert ids(search(s, "बढ़ोतरी", mode="keyword")) == {"cc:hindi"}
    assert ids(search(s, "kaam nahi", mode="keyword")) == {"cc:hinglish"}
    assert ids(search(s, "数据", mode="keyword")) == {"cc:chinese"}
    assert ids(search(s, "حالك", mode="keyword")) == {"cc:arabic"}
    assert ids(search(s, "மொழி", mode="keyword")) == {"cc:tamil"}
    assert ids(search(s, "launch party", mode="keyword")) == {"cc:emoji"}


def test_old_index_is_rebuilt_with_new_tokenizer(env, tmp_path):
    root = tmp_path / "cc"
    for sid, text in MULTILINGUAL:
        write_session(root, sid, [U(text)])
    s = index_cc(root)
    n_before = s.stats()["messages"]
    # Turn it into an index as the previous version wrote it: old tokenizer, no schema marker.
    s.db.executescript("""
        DROP TRIGGER messages_ai; DROP TRIGGER messages_ad; DROP TABLE messages_fts;
        CREATE VIRTUAL TABLE messages_fts USING fts5(text, content='messages', content_rowid='rowid',
            tokenize='porter unicode61 remove_diacritics 2');
        CREATE TRIGGER messages_ai AFTER INSERT ON messages BEGIN
            INSERT INTO messages_fts(rowid, text) VALUES (new.rowid, new.text); END;
        CREATE TRIGGER messages_ad AFTER DELETE ON messages BEGIN
            INSERT INTO messages_fts(messages_fts, rowid, text) VALUES ('delete', old.rowid, old.text); END;
        INSERT INTO messages_fts(messages_fts) VALUES ('rebuild');
        DELETE FROM meta WHERE key='schema';
    """)
    assert ids(search(s, "हिंदी", mode="keyword")) == {"cc:hindi", "cc:decoy"}  # the old false match
    s.close()
    s2 = Store()
    assert ids(search(s2, "हिंदी", mode="keyword")) == {"cc:hindi"}
    assert s2.stats()["messages"] == n_before
    s2.db.execute("INSERT INTO messages_fts(messages_fts) VALUES ('integrity-check')")
    # Changes after the rebuild still reach the FTS index through the triggers.
    write_session(root, "later", [U("नया संदेश हिंदी")])
    indexer.run(s2, scan_downloads=False, claude_code_roots=[root], log=QUIET)
    assert ids(search(s2, "हिंदी", mode="keyword")) == {"cc:hindi", "cc:later"}


# ---------------------------------------------------------------- claude.ai export

def conv(uuid="c1", updated="2025-01-02T00:00:00Z", text="hello world", **kw) -> dict:
    c = {"uuid": uuid, "name": "Chat", "created_at": "2025-01-01T00:00:00Z", "updated_at": updated,
         "chat_messages": [{"sender": "human", "text": text, "content": [{"type": "text", "text": text}]}]}
    c.update(kw)
    return c


def make_zip(path: Path, conversations, projects=None, member="conversations.json", raw: bytes = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(member, raw if raw is not None else json.dumps(conversations))
        if projects is not None:
            zf.writestr("projects.json", json.dumps(projects))
    return path


def test_export_shapes(tmp_path):
    shapes = [
        conv("text-only", chat_messages=[{"sender": "human", "text": "only the text field"}]),
        conv("unknown-blocks", chat_messages=[{"sender": "human", "text": "plain text fallback",
                                               "content": [{"type": "voice_note", "x": 1}]}]),
        conv("thinking-only", chat_messages=[{"sender": "assistant", "text": "the answer",
                                              "content": [{"type": "thinking", "thinking": "hmm"}]}]),
        conv("null-text-block", chat_messages=[{"sender": "human", "text": "fallback again",
                                                "content": [{"type": "text", "text": None}]}]),
        conv("no-extract", chat_messages=[{"sender": "human", "text": "see file", "files": None,
                                           "attachments": [{"file_name": "a.pdf"}, {"file_name": 5, "extracted_content": 7}]}]),
        conv("name-null", name=None),
        conv("name-int", name=5, summary={"not": "text"}),
        {"uuid": "no-dates", "chat_messages": [{"sender": "human", "text": "undated"}]},
        conv("sender-user", chat_messages=[{"sender": "user", "text": "from user"}, {"sender": "system", "text": "sys"}]),
        conv("tool-odd", chat_messages=[{"sender": "assistant", "content": [
            {"type": "tool_use", "name": None, "input": {"path": "/out/report.docx"}},
            {"type": "tool_use", "name": "artifacts", "input": {"title": {"x": 1}, "id": 5}},
            {"type": "tool_result", "content": [{"type": "text", "text": None}]}]}]),
        conv("messages-dict", chat_messages={"a": 1}),
    ]
    z = make_zip(tmp_path / "e.zip", shapes, projects=[{"uuid": "p", "name": None, "description": 5,
                                                         "docs": [{"filename": 5, "content": 7}, "junk"]}])
    got = {c.id: c for c in claude_web.iter_export(z)}
    text = {cid: [m.text for m in c.messages] for cid, c in got.items()}
    assert text["web:text-only"] == ["only the text field"]
    assert text["web:unknown-blocks"] == ["plain text fallback"]
    assert text["web:thinking-only"] == ["the answer"]
    assert text["web:null-text-block"] == ["fallback again"]
    assert text["web:no-extract"] == ["see file\nAttached: a.pdf"]
    assert got["web:name-null"].title == "hello world" and got["web:name-int"].title == "hello world"
    assert got["web:no-dates"].created_at == "" and text["web:no-dates"] == ["undated"]
    assert [m.role for m in got["web:sender-user"].messages] == ["user", "assistant"]
    assert [f.name for f in got["web:tool-odd"].files] == ["report.docx"]
    assert "web:messages-dict" not in got
    assert got["proj:p"].title == "Project: (unnamed)"


@pytest.mark.parametrize("layout", ["dict", "single", "subfolder", "bom", "no-projects", "nested-copy"])
def test_export_container_variants(tmp_path, layout):
    c = conv("x1", text="variant marmoset")
    if layout == "dict":
        z = make_zip(tmp_path / "e.zip", {"conversations": [c]})
    elif layout == "single":
        z = make_zip(tmp_path / "e.zip", c)
    elif layout == "subfolder":
        z = make_zip(tmp_path / "e.zip", [c], member="data-2025/conversations.json")
    elif layout == "bom":
        z = make_zip(tmp_path / "e.zip", None, raw=b"\xef\xbb\xbf" + json.dumps([c]).encode())
    elif layout == "no-projects":
        z = make_zip(tmp_path / "e.zip", [c])
    else:  # an older export zipped inside a folder of the new one: the top-level file wins
        z = make_zip(tmp_path / "e.zip", [c])
        with zipfile.ZipFile(z, "a") as zf:
            zf.writestr("old/conversations.json", json.dumps([conv("x1", text="stale")]))
    assert [m.text for c2 in claude_web.iter_export(z) for m in c2.messages] == ["variant marmoset"]


def test_bom_in_plain_json_and_folder(tmp_path):
    raw = b"\xef\xbb\xbf" + json.dumps([conv("j1")]).encode()
    (tmp_path / "conversations.json").write_bytes(raw)
    assert [c.id for c in claude_web.iter_export(tmp_path / "conversations.json")] == ["web:j1"]
    assert [c.id for c in claude_web.iter_export(tmp_path)] == ["web:j1"]


def test_corrupted_exports_are_reported_not_raised(env, tmp_path):
    bad1 = tmp_path / "bad1.zip"
    bad1.write_bytes(b"PK\x03\x04" + b"\x00" * 100)  # truncated download
    bad2 = tmp_path / "bad2.zip"
    with zipfile.ZipFile(bad2, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("conversations.json", json.dumps([conv(str(i)) for i in range(50)]))
    b = bytearray(bad2.read_bytes())
    b[60:80] = b"\xff" * 20  # damaged compressed data, intact directory
    bad2.write_bytes(bytes(b))
    good = make_zip(tmp_path / "good.zip", [conv("ok", text="healthy export ocelot")])
    s = Store()
    logs = []
    for bad in (bad1, bad2):
        out = indexer.index_export(s, bad, log=logs.append)
        assert "error" in out
    indexer.run(s, exports=[bad1, bad2, good], scan_downloads=False, claude_code_roots=[], log=logs.append)
    assert ids(search(s, "ocelot")) == {"web:ok"}
    assert any("not a readable Claude export" in line for line in logs)


def test_duplicate_uuids_in_one_export_are_stable(env, tmp_path):
    # Same uuid and updated_at, different content: used to be re-written on every run.
    second = conv("dup", chat_messages=[{"sender": "human", "text": "a"}, {"sender": "human", "text": "b"}])
    z = make_zip(tmp_path / "e.zip", [conv("dup", text="first copy"), second])
    s = Store()
    r1 = indexer.index_export(s, z, log=QUIET)
    r2 = indexer.index_export(s, z, log=QUIET)
    r3 = indexer.index_export(s, z, log=QUIET)
    assert r1["added"] == 1
    assert r2["added"] == r2["updated"] == r3["updated"] == 0
    assert [m["text"] for m in s.conversation("web:dup")["messages"]] == ["first copy"]


def test_newer_export_wins_whatever_the_file_dates(env, tmp_path):
    new = make_zip(tmp_path / "new.zip", [conv("c", updated="2025-06-01T00:00:00Z", text="new version heron"),
                                          conv("only-new", text="x")])
    old = make_zip(tmp_path / "old.zip", [conv("c", updated="2025-01-01T00:00:00Z", text="old version heron")])
    # The old export was downloaded again later, so its file is the newest on disk.
    os.utime(new, (1_600_000_000, 1_600_000_000))
    os.utime(old, (1_700_000_000, 1_700_000_000))
    s = Store()
    for _ in range(3):
        res = indexer.run(s, exports=[old, new], scan_downloads=False, claude_code_roots=[], log=QUIET)
        assert [m["text"] for m in s.conversation("web:c")["messages"]] == ["new version heron"]
    assert res["export:old.zip"]["updated"] == 0 and res["export:new.zip"]["updated"] == 0


def test_export_deleted_after_indexing(env, tmp_path):
    z = make_zip(tmp_path / "e.zip", [conv("kept", text="remembered chat")])
    indexer.add_export(z)
    s = Store()
    indexer.run(s, scan_downloads=False, claude_code_roots=[], log=QUIET)
    z.unlink()
    logs = []
    indexer.run(s, scan_downloads=False, claude_code_roots=[], log=logs.append)
    assert s.conversation("web:kept") is not None  # history is kept, not wiped
    assert any("no export found" in line for line in logs)


# ---------------------------------------------------------------- store and indexer

def test_reindex_is_idempotent(env):
    s = Store()
    counts = []
    for i in range(3):
        res = indexer.run(s, log=QUIET)
        st = s.stats()
        counts.append((st["conversations"], st["messages"], st["files"]))
        if i:
            assert res["claude_code"]["added"] == res["claude_code"]["updated"] == 0
            assert all(v.get("updated") == 0 and v.get("added") == 0 for k, v in res.items() if k.startswith("export:"))
    assert counts[0] == counts[1] == counts[2]


def test_failed_upsert_keeps_previous_copy(tmp_path):
    s = Store(tmp_path / "i.db")
    good = Conversation(id="x", source="claude-code", title="t", sig="1",
                        messages=[Message(0, "user", "original text")])
    s.upsert(good)
    s.commit()
    bad = Conversation(id="x", source="claude-code", title="t", sig="2",
                       messages=[Message(0, "user", "new text")], files=[FileRef("f", msg_idx=object())])
    with pytest.raises(sqlite3.Error):
        s.upsert(bad)
    s.commit()
    c = s.conversation("x")
    assert c["sig"] == "1" and [m["text"] for m in c["messages"]] == ["original text"]
    s.db.execute("INSERT INTO messages_fts(messages_fts) VALUES ('integrity-check')")


def test_lone_surrogates_and_odd_values_are_stored(tmp_path):
    s = Store(tmp_path / "i.db")
    s.upsert(Conversation(id="s", source="claude.ai", title={"odd": 1}, sig="1",
                          messages=[Message(0, "user", "half emoji \ud83d gone, whole \ud83d\ude00 kept")],
                          files=[FileRef("f\udc80.txt")]))
    s.commit()
    c = s.conversation("s")
    assert c["messages"][0]["text"] == "half emoji \ufffd gone, whole \U0001F600 kept"


def test_interrupted_index_leaves_db_consistent(env, tmp_path, monkeypatch):
    root = tmp_path / "cc"
    for i in range(6):
        write_session(root, f"s{i}", [U(f"session {i} text")])
    real = claude_code.parse_session
    calls = []

    def stop_midway(sid, files):
        calls.append(sid)
        if len(calls) == 4:
            raise KeyboardInterrupt
        return real(sid, files)

    monkeypatch.setattr(claude_code, "parse_session", stop_midway)
    s = Store()
    with pytest.raises(KeyboardInterrupt):
        indexer.run(s, scan_downloads=False, claude_code_roots=[root], log=QUIET)
    s.close()  # process dies: uncommitted work is rolled back
    monkeypatch.setattr(claude_code, "parse_session", real)
    s = Store()
    s.db.execute("INSERT INTO messages_fts(messages_fts) VALUES ('integrity-check')")
    orphans = s.db.execute("SELECT COUNT(*) FROM messages WHERE conv_id NOT IN (SELECT id FROM conversations)").fetchone()[0]
    assert orphans == 0
    indexer.run(s, scan_downloads=False, claude_code_roots=[root], log=QUIET)
    assert s.stats()["conversations"] == 6


def test_second_writer_waits_instead_of_database_is_locked(env, tmp_path):
    """The web page's refresh and `chatsearch index` can run at the same time."""
    root = tmp_path / "cc"
    write_session(root, "w", [U("concurrent write test")])
    Store().close()
    other = sqlite3.connect(str(paths.db_path()), timeout=1, check_same_thread=False)
    other.execute("BEGIN IMMEDIATE")
    other.execute("INSERT INTO meta(key, value) VALUES ('held', '1')")
    hold = 6.0  # longer than sqlite3's default 5 s timeout, which used to fail here
    t = threading.Timer(hold, other.commit)
    t.start()
    try:
        t0 = time.time()
        s = index_cc(root)
        assert time.time() - t0 >= hold - 0.5
        assert s.conversation("cc:w") is not None
    finally:
        t.join()
        other.close()


def test_long_runs_commit_in_batches(env, tmp_path, monkeypatch):
    root = tmp_path / "cc"
    for i in range(5):
        write_session(root, f"s{i}", [U(f"batch {i}")])
    monkeypatch.setattr(indexer, "COMMIT_EVERY_SECONDS", 0)
    s = Store()
    commits = []
    real_commit = s.commit
    s.commit = lambda: (commits.append(1), real_commit())
    indexer.run(s, scan_downloads=False, claude_code_roots=[root], log=QUIET)
    assert len(commits) >= 5


def test_removal_only_inside_scanned_root(env, tmp_path):
    root = tmp_path / "projects"
    other = tmp_path / "projects-old"
    write_session(root, "a", [U("in root")])
    write_session(other, "b", [U("in sibling folder")])
    s = Store()
    indexer.run(s, scan_downloads=False, claude_code_roots=[root, other], log=QUIET)
    indexer.run(s, scan_downloads=False, claude_code_roots=[root], log=QUIET)
    assert s.conversation("cc:b") is not None  # "projects-old" starts with "projects" but is not inside it


def test_emptied_session_is_dropped(env, tmp_path):
    root = tmp_path / "cc"
    p = write_session(root, "e", [U("had content")])
    s = index_cc(root)
    assert s.conversation("cc:e") is not None
    p.write_text(J(type="user", isMeta=True, message={"content": "x"}) + "\n" + "x" * 10, encoding="utf-8")
    indexer.run(s, scan_downloads=False, claude_code_roots=[root], log=QUIET)
    assert s.conversation("cc:e") is None


@pytest.mark.parametrize("cfg", [b"[]", b"\xff\xfe garbage", b'{"exports": "notalist", "claude_code_dirs": [5]}', b"null"])
def test_broken_config_is_ignored(env, cfg):
    paths.config_path().write_bytes(cfg)
    s = Store()
    indexer.run(s, log=QUIET)
    assert s.stats()["conversations"] > 0
    indexer.add_export(env["export"])
    assert indexer.load_config()["exports"] == [str(env["export"].resolve())]


def test_db_in_unusual_folders(tmp_path, monkeypatch):
    home = tmp_path / "My Data" / "चैट खोज" / "deep" / "er"
    monkeypatch.setenv("CHATSEARCH_HOME", str(home))
    s = Store()
    s.upsert(Conversation(id="u", source="claude.ai", title="t", messages=[Message(0, "user", "unicode folder")]))
    s.commit()
    assert s.path == home / "index.db" and s.path.exists()
    assert s.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_relocated_downloads_folder(env, monkeypatch):
    if os.name == "nt":
        pytest.skip("registry lookup on Windows")
    home = env["home"]
    target = home / "Téléchargements"
    target.mkdir()
    (home / ".config").mkdir(exist_ok=True)
    (home / ".config" / "user-dirs.dirs").write_text('XDG_DOWNLOAD_DIR="$HOME/Téléchargements"\n', encoding="utf-8")
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert paths.downloads_dir() == target


# ---------------------------------------------------------------- CLI end to end

def test_cli_never_shows_a_traceback(env, tmp_path):
    root = env["cc_root"]
    write_session(root, "bom", b"\xef\xbb\xbf" + (U("bom cli hippo") + "\n").encode())
    write_session(root, "odd", "\n".join(ODD_LINES.values()) + "\n" + U("odd cli hippo") + "\n")
    write_session(root, "hindi", [U("हिंदी में ईमेल")])
    write_session(root, "garbage", bytes(range(256)) * 50)
    (env["home"] / "Downloads" / "broken-export.zip").write_bytes(b"PK\x03\x04junk")
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"PK\x03\x04" + b"\x00" * 50)
    envvars = dict(os.environ, PYTHONIOENCODING="utf-8")
    for args in (["index", "--no-semantic"], ["search", "hippo"], ["search", "हिंदी"], ["search", '"unclosed'],
                 ["search", "file:"], ["files", "%"], ["add-export", str(bad), "--no-semantic"], ["stats"]):
        r = subprocess.run([sys.executable, "-m", "chatsearch", *args], capture_output=True, text=True,
                           encoding="utf-8", env=envvars, timeout=120)
        assert "Traceback" not in r.stderr, (args, r.stderr)
        if args[0] == "add-export":  # a bad zip is refused with a clear message and exit code 1
            assert r.returncode == 1 and "not a Claude export" in r.stderr, (args, r.stdout, r.stderr)
            continue
        assert r.returncode == 0, (args, r.stdout, r.stderr)
        if args[:2] == ["search", "hippo"]:
            assert "cc:bom" in r.stdout and "cc:odd" in r.stdout
        if args[:2] == ["search", "हिंदी"]:
            assert "cc:hindi" in r.stdout


def test_desktop_agent_sessions_are_found(env, monkeypatch):
    import json

    from chatsearch import indexer, paths
    from chatsearch.store import Store

    appdata = env["tmp"] / "AppData" / "Roaming"
    monkeypatch.setenv("APPDATA", str(appdata))
    sess = appdata / "Claude" / "local-agent-mode-sessions" / "acct" / "local_abc" / ".claude" / "projects" / "-sessions-x"
    sess.mkdir(parents=True)
    (sess / "cowork-1.jsonl").write_text(json.dumps({
        "type": "user", "sessionId": "cowork-1", "timestamp": "2026-01-01T00:00:00Z",
        "message": {"role": "user", "content": "Plan my Goa trip itinerary"}}) + "\n", encoding="utf-8")
    # an audit log next to it must not be read as a chat
    (sess.parents[2] / "audit.jsonl").write_text('{"type":"user","message":{"content":"x"}}\n', encoding="utf-8")
    assert sess.parent in paths.desktop_agent_session_dirs()
    s = Store()
    indexer.run(s, log=lambda m: None)
    assert s.conversation("cc:cowork-1") is not None
    assert s.conversation("cc:audit") is None


def test_full_disk_stops_with_the_real_error(env, tmp_path, monkeypatch):
    root = env["cc_root"]
    for i in range(3):
        write_session(root, f"s{i}", [U(f"full disk words {i}")])
    s = Store()
    real = Store.upsert
    calls = []

    def full(self, c):
        calls.append(c.id)
        if len(calls) > 1:
            raise sqlite3.OperationalError("database or disk is full")
        return real(self, c)

    monkeypatch.setattr(Store, "upsert", full)
    with pytest.raises(sqlite3.OperationalError, match="full"):
        indexer.run(s, scan_downloads=False, claude_code_roots=[root], log=QUIET)
    assert len(calls) == 2  # stopped at the first failure instead of failing every session
    s.close()

    from chatsearch import cli

    monkeypatch.setattr(cli.indexer, "run", lambda *a, **k: (_ for _ in ()).throw(
        sqlite3.OperationalError("database or disk is full")))
    with pytest.raises(SystemExit) as e:
        cli.main(["index", "--no-semantic"])
    assert "is full" in str(e.value) and "Traceback" not in str(e.value)


def test_upsert_after_sqlite_rolled_back_keeps_the_real_error(tmp_path):
    s = Store(tmp_path / "i.db")
    s.begin()
    # Simulate SQLite having rolled the transaction back on its own (as it does on a full disk).
    conv = Conversation(id="web:x", source="claude.ai", title="t", sig="1",
                        messages=[Message(0, "user", "hello", "")])
    orig = s.db

    class Wrapped:
        def __init__(self, db):
            self._db = db

        def __getattr__(self, k):
            return getattr(self._db, k)

        def executemany(self, sql, rows):
            if sql.startswith("INSERT INTO messages"):
                self._db.rollback()
                raise sqlite3.OperationalError("database or disk is full")
            return self._db.executemany(sql, rows)

    s.db = Wrapped(orig)
    with pytest.raises(sqlite3.OperationalError, match="full"):
        s.upsert(conv)
    s.db = orig
    s.close()
