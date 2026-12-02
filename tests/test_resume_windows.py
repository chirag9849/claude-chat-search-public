"""The resume line for a Windows folder: one line for cmd, one for PowerShell 5.1.
cmd: plain "cd" stays on the old drive, so it needs /d, and a UNC folder needs pushd.
PowerShell 5.1 has no "&&", so its line uses ";" and Set-Location -LiteralPath with '...' quoting."""

from __future__ import annotations

import pytest

from chatsearch import mcp_server as m
from chatsearch.ingest.common import command_lines, resume_command, shell_cd


def _two(cwd, sid="abc"):
    lines = resume_command(cwd, sid, windows=True).split("\n")
    assert len(lines) == 2 and lines[0].startswith("cmd: ") and lines[1].startswith("PowerShell: ")
    return lines[0][5:], lines[1][12:]


def test_plain_folder():
    c, p = _two("C:\\Users\\alex\\X")
    assert c == 'cd /d "C:\\Users\\alex\\X" && claude --resume abc'
    assert p == "Set-Location -LiteralPath 'C:\\Users\\alex\\X'; claude --resume abc"


def test_spaces_and_ampersand_stay_inside_the_quotes():
    c, p = _two("C:\\Users\\alex\\My Files\\a & b")
    assert c == 'cd /d "C:\\Users\\alex\\My Files\\a & b" && claude --resume abc'
    assert p == "Set-Location -LiteralPath 'C:\\Users\\alex\\My Files\\a & b'; claude --resume abc"


def test_single_quote_is_doubled_for_powershell_only():
    c, p = _two("C:\\Users\\alex\\Bob's Stuff")
    assert c == 'cd /d "C:\\Users\\alex\\Bob\'s Stuff" && claude --resume abc'
    assert p == "Set-Location -LiteralPath 'C:\\Users\\alex\\Bob''s Stuff'; claude --resume abc"


def test_curly_single_quotes_are_doubled_too():
    _, p = _two("C:\\a\u2019b\u2018c")
    assert p == "Set-Location -LiteralPath 'C:\\a\u2019\u2019b\u2018\u2018c'; claude --resume abc"


def test_unc_folder_uses_pushd_in_cmd():
    c, p = _two("\\\\server\\share\\my dir")
    assert c == 'pushd "\\\\server\\share\\my dir" && claude --resume abc'
    assert p == "Set-Location -LiteralPath '\\\\server\\share\\my dir'; claude --resume abc"


@pytest.mark.parametrize("cwd", ['C:\\a"b', "C:\\Users\\alex\\50%", "C:\\Users\\alex\\$env:x", "C:\\a`b", "C:\\a\u201cb", "C:\\a\nb", "C:\\a\u2028b"])
def test_unsafe_folder_gets_no_cd_part_on_either_line(cwd):
    assert resume_command(cwd, "abc", windows=True) == "claude --resume abc"
    assert shell_cd(cwd, windows=True) == ""


def test_folder_only_command_has_both_lines_and_no_resume():
    s = shell_cd("C:\\Users\\alex\\proj", windows=True)
    assert s == "cmd: cd /d \"C:\\Users\\alex\\proj\"\nPowerShell: Set-Location -LiteralPath 'C:\\Users\\alex\\proj'"


def test_posix_folder_keeps_its_one_line():
    assert resume_command("/home/u/my proj", "abc", windows=False) == "cd '/home/u/my proj' && claude --resume abc"
    assert "\n" not in resume_command("/home/u/p", "abc", windows=False)


def test_command_lines_splits_labels():
    assert command_lines(resume_command("C:\\Users\\alex\\p", "s1", windows=True)) == [
        ("cmd", 'cd /d "C:\\Users\\alex\\p" && claude --resume s1'),
        ("PowerShell", "Set-Location -LiteralPath 'C:\\Users\\alex\\p'; claude --resume s1")]
    assert command_lines("cd /w && claude --resume x") == [("", "cd /w && claude --resume x")]


def test_old_stored_windows_line_is_made_again(store):
    store.db.execute("INSERT INTO conversations(id, source, title, cwd, resume_cmd) VALUES (?,?,?,?,?)",
                     ("cc:w1", "claude-code", "t", "C:\\Users\\alex\\X", 'cd "C:\\Users\\alex\\X" && claude --resume w1'))
    store.commit()
    got = store.conversation("cc:w1")["resume_cmd"]
    assert got == resume_command("C:\\Users\\alex\\X", "w1", windows=True)
    assert "cd /d" in got and "Set-Location" in got


def test_mcp_prints_both_lines_inside_the_fence(store):
    store.db.execute("INSERT INTO conversations(id, source, title, cwd, resume_cmd) VALUES (?,?,?,?,?)",
                     ("cc:w2", "claude-code", "needle chat", "C:\\Users\\alex\\X", "claude --resume w2"))
    store.db.execute("INSERT INTO messages(conv_id, idx, role, ts, text) VALUES ('cc:w2', 0, 'user', '', 'needle')")
    store.commit()
    m.set_store(store)
    try:
        out = m.search_chats("needle")
        assert 'resume (cmd): cd /d "C:\\Users\\alex\\X" && claude --resume w2' in out
        assert "resume (PowerShell): Set-Location -LiteralPath 'C:\\Users\\alex\\X'; claude --resume w2" in out
        assert m.QUOTE_BEGIN in out and out.index(m.QUOTE_BEGIN) < out.index("resume (cmd)") < out.index(m.QUOTE_END)
    finally:
        m.set_store(None)
