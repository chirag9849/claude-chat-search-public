"""The search page's default port stays clear of Relay's server (8765) and from the ports
other local AI tools often use (8766-8767, 8775-8799)."""

from __future__ import annotations

import socket

import pytest

from chatsearch import cli


def test_default_port_is_not_relays():
    from chatsearch.web import server
    assert server.DEFAULT_PORT == cli.DEFAULT_PORT == 8740
    assert cli.build_parser().parse_args(["serve"]).port == 8740
    busy = {8765, 8766, 8767} | set(range(8775, 8800))
    assert not busy & set(range(server.DEFAULT_PORT, server.DEFAULT_PORT + server.PORT_TRIES))


def test_serve_does_not_take_8765(tmp_path, monkeypatch):
    monkeypatch.setenv("CHATSEARCH_HOME", str(tmp_path / "data"))
    from chatsearch.web.server import make_server
    srv = make_server("127.0.0.1", refresh_minutes=0)
    try:
        assert srv.server_address[1] != 8765
    finally:
        srv.server_close()
        srv.app.store.close()
    probe = socket.socket()
    try:
        probe.bind(("127.0.0.1", 8765))  # free again, and never taken by chatsearch
    except OSError:
        pytest.skip("8765 is in use by something else on this machine")
    finally:
        probe.close()
