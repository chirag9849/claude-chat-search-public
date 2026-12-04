"""A small local web page for searching your chats (`chatsearch serve`).

Standard library only. The server listens on 127.0.0.1 by default and refuses
requests whose Host header is not this machine (protection against DNS
rebinding), because chat history is private.

While it runs, a background thread keeps the index fresh: once at start and
then every `refresh_minutes` (or when the page asks via POST /api/reindex).
"""

from __future__ import annotations

import errno
import json
import os
import sys
import re
import threading
import time
import webbrowser
from collections import deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlsplit

from chatsearch import indexer, semantic
from chatsearch.search import find_files, search
from chatsearch.store import Store

STATIC_DIR = Path(__file__).resolve().parent / "static"
LOOPBACK_NAMES = {"localhost", "127.0.0.1", "::1", "[::1]"}
# 8740, not 8765: Relay's server holds 8765 and other local servers sit on 8766-8767 and 8775-8799.
DEFAULT_PORT = 8740
PORT_TRIES = 11  # the requested port plus the next 10
MAX_LIMIT = 200
_CONTROL_CHARS = re.compile(r'[\x00-\x1f\x7f-\x9f]')
_QUIET_ERRORS = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _int(v: Optional[str], default: int, lo: int, hi: int) -> int:
    try:
        n = int(v) if v not in (None, "") else default
    except ValueError:
        n = default
    return max(lo, min(hi, n))


def _read_index_html() -> bytes:
    p = STATIC_DIR / "index.html"
    if p.is_file():
        return p.read_bytes()
    try:  # installed as a zip or similar
        from importlib import resources

        return resources.files("chatsearch.web").joinpath("static/index.html").read_bytes()
    except Exception:
        return b"<!doctype html><title>chatsearch</title><p>The page file (static/index.html) is missing."


class App:
    """Shared state: the store, its lock, and the background refresh."""

    def __init__(self, db_path: Optional[Path] = None, refresh_minutes: float = 10.0):
        self.db_path = Path(db_path) if db_path else None
        # Readers (HTTP request threads) share this connection; sqlite3 connections are
        # not safe for concurrent use, so every access goes through `self.lock`.
        self.store = Store(self.db_path)
        self.lock = threading.Lock()
        self.refresh_minutes = max(0.0, float(refresh_minutes or 0))
        self.log_lines: deque = deque(maxlen=50)
        self.status = {"indexing": False, "last_run": None, "last_error": None}
        self._status_lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ---- log / status -------------------------------------------------
    def log(self, msg: str) -> None:
        line = f"{datetime.now().strftime('%H:%M:%S')}  {msg}"
        with self._status_lock:
            self.log_lines.append(line)
        try:
            # The console line names export files and chat ids from disk: no control characters there.
            clean = _CONTROL_CHARS.sub(' ', str(msg))
            print(f"[index] {clean}", flush=True)
        except Exception:
            pass

    def status_snapshot(self) -> tuple:
        with self._status_lock:
            return dict(self.status), list(self.log_lines)

    # ---- refresh thread ------------------------------------------------
    def start_refresh(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._refresh_loop, name="chatsearch-refresh", daemon=True)
            self._thread.start()

    def request_reindex(self) -> bool:
        """Ask the refresh thread to run now. Returns False if a run is already in progress."""
        with self._status_lock:
            busy = self.status["indexing"]
        if not busy:
            self._wake.set()
        return not busy

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def _refresh_loop(self) -> None:
        while not self._stop.is_set():
            self.refresh_once()
            timeout = self.refresh_minutes * 60 if self.refresh_minutes > 0 else None
            self._wake.wait(timeout)
            self._wake.clear()

    def refresh_once(self) -> None:
        with self._status_lock:
            self.status["indexing"] = True
            self.status["last_error"] = None
        started = time.time()
        try:
            # Indexing writes through this thread's own connection, so the shared
            # connection's lock is never held for the (possibly minutes-long) run.
            # SQLite's WAL mode lets the page keep searching meanwhile; readers see
            # each batch once it is committed.
            writer = Store(self.db_path)
            try:
                indexer.run(writer, log=self.log)
                if semantic.enabled():
                    semantic.update(writer, log=self.log)
                elif semantic.setting() == "off":
                    self.log("Meaning search is switched off (chatsearch meaning on turns it back on).")
                else:
                    self.log('Meaning search is off (pip install -e ".[semantic]" in the folder you cloned to turn it on).')
            finally:
                writer.close()
            self.log(f"Index refreshed in {time.time() - started:.1f}s.")
        except Exception as exc:  # never let the refresh thread die
            self.log(f"Indexing failed: {type(exc).__name__}: {exc}")
            with self._status_lock:
                self.status["last_error"] = f"{type(exc).__name__}: {exc}"
        finally:
            with self._status_lock:
                self.status["indexing"] = False
                self.status["last_run"] = _now_iso()

    # ---- API ----------------------------------------------------------
    def api_search(self, qs: dict) -> dict:
        def one(k, d=""):
            return (qs.get(k) or [d])[0]

        mode = one("mode", "auto")
        if mode not in ("auto", "keyword", "files", "meaning"):
            mode = "auto"
        sources = [s for s in qs.get("source", []) if s and s.lower() != "all"]
        with self.lock:
            return search(
                self.store, one("q"), mode=mode, sources=sources or None, after=one("after"), before=one("before"),
                project=one("project"), limit=_int(one("limit"), 20, 1, MAX_LIMIT), offset=_int(one("offset"), 0, 0, 10**9),
            )

    def api_chat(self, conv_id: str) -> Optional[dict]:
        with self.lock:
            return self.store.conversation(conv_id)

    def api_files(self, name: str, limit: int) -> list:
        with self.lock:
            return find_files(self.store, name, limit=limit)

    def api_stats(self) -> dict:
        with self.lock:
            s = self.store.stats()
        status, log = self.status_snapshot()
        s.update(semantic_installed=semantic.available(), semantic_on=semantic.enabled(), status=status, log=log, refresh_minutes=self.refresh_minutes)
        return s


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets a second server steal a port that is in use.
    allow_reuse_address = os.name != "nt"

    app: App
    allowed_hosts: set

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], _QUIET_ERRORS):
            return
        super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    server: _Server
    server_version = "chatsearch"
    sys_version = ""

    def log_message(self, format, *args):  # quiet
        pass

    # ---- helpers -------------------------------------------------------
    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in self.server.allowed_hosts:
            return False
        origin = self.headers.get("Origin")
        if origin == "null":
            # Sandboxed frames, file:// pages and data: URLs send "null". The page itself never
            # does, so a "null" origin is another page trying to use this one.
            return False
        if origin:
            o = urlsplit(origin)
            if (o.netloc or "").lower() not in self.server.allowed_hosts:
                return False
        return True

    def _send(self, code: int, body: bytes, ctype: str, extra: Optional[dict] = None) -> None:
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except _QUIET_ERRORS:
            self.close_connection = True

    def _json(self, obj, code: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8")

    def _error(self, code: int, msg: str) -> None:
        self._json({"error": msg}, code)

    # ---- routes --------------------------------------------------------
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self._host_ok():
            return self._error(403, "Forbidden host")
        url = urlsplit(self.path)
        qs = parse_qs(url.query, keep_blank_values=True)
        app = self.server.app
        try:
            if url.path in ("/", "/index.html"):
                csp = ("default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                       "connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; "
                       "frame-ancestors 'none'")
                return self._send(200, _read_index_html(), "text/html; charset=utf-8",
                                  {"Content-Security-Policy": csp, "X-Frame-Options": "DENY"})
            if url.path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
            if url.path == "/api/search":
                return self._json(app.api_search(qs))
            if url.path == "/api/chat":
                cid = (qs.get("id") or [""])[0]
                conv = app.api_chat(cid) if cid else None
                if conv is None:
                    return self._error(404, "No chat with that id")
                return self._json(conv)
            if url.path == "/api/files":
                name = (qs.get("name") or [""])[0]
                return self._json(app.api_files(name, _int((qs.get("limit") or [""])[0], 50, 1, 500)))
            if url.path == "/api/stats":
                return self._json(app.api_stats())
            return self._error(404, "Not found")
        except _QUIET_ERRORS:
            self.close_connection = True
        except Exception as exc:
            app.log(f"Error handling {url.path}: {type(exc).__name__}: {exc}")
            self._error(500, f"{type(exc).__name__}: {exc}")

    def do_POST(self):
        if not self._host_ok():
            return self._error(403, "Forbidden host")
        # Drain any body so keep-alive connections stay in sync.
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 0:
                self.rfile.read(min(n, 1 << 16))
        except (ValueError, *_QUIET_ERRORS):
            pass
        url = urlsplit(self.path)
        if url.path == "/api/reindex":
            started = self.server.app.request_reindex()
            return self._json({"ok": True, "already_running": not started})
        return self._error(404, "Not found")


def _allowed_hosts(host: str, port: int) -> set:
    names = set(LOOPBACK_NAMES)
    h = (host or "").lower()
    if h and h not in ("0.0.0.0", "::"):
        names.add(f"[{h}]" if ":" in h and not h.startswith("[") else h)
    return {f"{n}:{port}" for n in names}


def make_server(host: str = "127.0.0.1", port: int = DEFAULT_PORT, refresh_minutes: float = 10.0,
                db_path: Optional[Path] = None) -> _Server:
    """Create (but do not start) the HTTP server. Tries the next 10 ports if `port` is busy.

    The returned server has `.app` (shared state) and `.url`. Call
    `server.app.start_refresh()` to start background indexing and
    `server.serve_forever()` to handle requests.
    """
    app = App(db_path, refresh_minutes)
    last_exc: Optional[OSError] = None
    for p in range(port, port + PORT_TRIES) if port else [0]:
        try:
            httpd = _Server((host, p), Handler)
            break
        except OSError as exc:
            if exc.errno not in (errno.EADDRINUSE, errno.EACCES, getattr(errno, "WSAEADDRINUSE", -1), 10048, 10013):
                app.store.close()
                raise
            last_exc = exc
    else:
        app.store.close()
        raise OSError(f"Ports {port}-{port + PORT_TRIES - 1} are all busy; try --port") from last_exc
    actual = httpd.server_address[1]
    httpd.app = app
    httpd.allowed_hosts = _allowed_hosts(host, actual)
    shown = "127.0.0.1" if host in ("", "0.0.0.0", "::") else host
    httpd.url = f"http://{'[' + shown + ']' if ':' in shown else shown}:{actual}/"
    return httpd


def serve(host: str = "127.0.0.1", port: int = DEFAULT_PORT, open_browser: bool = True, refresh_minutes: float = 10.0,
          db_path: Optional[Path] = None) -> None:
    """Run the search page until Ctrl+C."""
    httpd = make_server(host, port, refresh_minutes, db_path)
    app = httpd.app
    if httpd.server_address[1] != port:
        print(f"Port {port} is busy; using {httpd.server_address[1]} instead.")
    print(f"Chat search is running at {httpd.url}  (press Ctrl+C to stop)", flush=True)
    every = f"every {refresh_minutes:g} minutes" if refresh_minutes and refresh_minutes > 0 else "once now"
    print(f"Refreshing the index {every}.", flush=True)
    app.start_refresh()
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(httpd.url)).start()
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        app.stop()
        httpd.server_close()
        with app.lock:
            app.store.close()
