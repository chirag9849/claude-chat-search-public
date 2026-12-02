from __future__ import annotations

from chatsearch.cli import main
from tests.conftest import SESSION_A


def test_cli_end_to_end(env, capsys):
    main(["index", "--no-semantic"])
    out = capsys.readouterr().out
    assert "Index ready: 5 chats" in out
    main(["search", "terminal", "growth"])
    out = capsys.readouterr().out
    assert "Northwind DCF valuation model" in out and f"claude --resume {SESSION_A}" in out
    main(["files", "dcf_model"])
    assert "dcf_model.py  [created]" in capsys.readouterr().out
    main(["show", SESSION_A])  # id without the cc: prefix
    assert "[You] Build a DCF valuation model" in capsys.readouterr().out
    main(["stats"])
    assert "conversations: 5" in capsys.readouterr().out


def test_no_arguments_opens_search_page(env, monkeypatch):
    import chatsearch.cli as cli

    called = {}
    monkeypatch.setattr(cli, "cmd_serve", lambda a: called.setdefault("serve", a))
    parser = cli.build_parser()
    monkeypatch.setattr(cli, "build_parser", lambda: parser)
    for action in parser._subparsers._group_actions[0].choices.values():
        if action.get_default("func") is not None and action.get_default("func").__name__ == "cmd_serve":
            action.set_defaults(func=cli.cmd_serve)
    cli.main([])
    assert called["serve"].port == 8740 and called["serve"].no_browser is False


def test_shortcut_on_linux(env, capsys):
    import sys

    if sys.platform != "linux":
        return
    main(["shortcut"])
    f = env["home"] / "Desktop" / "chat-search.desktop"
    assert f.exists() and "-m chatsearch" in f.read_text()


def test_add_export_rejects_non_claude_zip(env, tmp_path):
    import zipfile

    import pytest

    z = tmp_path / "photos.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("img.txt", "not a chat")
    with pytest.raises(SystemExit) as e:
        main(["add-export", str(z)])
    assert "not a Claude export" in str(e.value)


def test_search_before_index_explains(env, capsys):
    main(["search", "anything"])
    assert "Run `chatsearch index` first" in capsys.readouterr().out
