from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

from chatsearch.web.server import make_server
from tests.conftest import SESSION_A


def test_web_api(store):
    httpd = make_server(port=0, refresh_minutes=0, db_path=store.path)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        def get(path, headers=None):
            req = urllib.request.Request(base + path, headers=headers or {})
            with urllib.request.urlopen(req) as r:
                return r.status, r.read().decode("utf-8")

        status, html = get("/")
        assert status == 200 and "<html" in html.lower()
        _, body = get("/api/search?q=terminal+growth")
        assert json.loads(body)["results"][0]["id"] == f"cc:{SESSION_A}"
        _, body = get(f"/api/chat?id=cc:{SESSION_A}")
        assert json.loads(body)["title"] == "Northwind DCF valuation model"
        _, body = get("/api/stats")
        assert json.loads(body)["conversations"] == 5
        try:
            get("/api/stats", headers={"Host": "evil.example"})
            raise AssertionError("foreign Host header was accepted")
        except urllib.error.HTTPError as e:
            assert e.code == 403
        for origin in ("null", "http://evil.example"):
            try:
                get("/api/stats", headers={"Origin": origin})
                raise AssertionError(f"Origin {origin} was accepted")
            except urllib.error.HTTPError as e:
                assert e.code == 403
        assert get("/api/stats", headers={"Origin": base})[0] == 200
    finally:
        httpd.shutdown()
        httpd.server_close()
