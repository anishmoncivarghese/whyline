"""Localhost HTTP endpoint for firing saved triggers."""

from __future__ import annotations

import hmac
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from whyline.ideas import triggers

HOST = "127.0.0.1"
MIN_PORT = 1024
MAX_PORT = 65535
MAX_BODY_BYTES = 4096
SOCKET_TIMEOUT = 5.0
TOKEN_REFRESH_SECONDS = 10.0
PORT_KEY = "trigger_port"
ERROR_KEY = "trigger_http_error"

log = logging.getLogger(__name__)


def parse_port(raw: str | None) -> int | None:
    """Parse a configured ``trigger_port`` value (1024..65535), or None."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or not text.isascii() or not text.isdigit():
        return None
    stripped = text.lstrip("0")
    if not stripped or len(stripped) > len(str(MAX_PORT)):
        return None
    port = int(stripped)
    if not (MIN_PORT <= port <= MAX_PORT):
        return None
    return port


def _digest_eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


class _TokenCache:
    """Cache the bearer token; refresh after a failed match at most every 10s."""

    def __init__(
        self,
        token_fn: Callable[[], str],
        *,
        refresh_seconds: float = TOKEN_REFRESH_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._token_fn = token_fn
        self._refresh_seconds = refresh_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._token = str(token_fn())
        self._last_read = clock()

    def matches(self, candidate: str) -> bool:
        if not candidate:
            return False
        with self._lock:
            current = self._token
            if current and _digest_eq(candidate, current):
                return True
            now = self._clock()
            if now - self._last_read < self._refresh_seconds:
                return False
            self._last_read = now
            try:
                refreshed = str(self._token_fn())
            except Exception:
                return False
            self._token = refreshed
            return bool(refreshed) and _digest_eq(candidate, refreshed)


class _TriggerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: type[BaseHTTPRequestHandler],
        *,
        conn_factory: Callable[[], object],
        token_cache: _TokenCache,
        fire: Callable[..., triggers.Fired],
    ) -> None:
        self.conn_factory = conn_factory
        self.token_cache = token_cache
        self.fire = fire
        super().__init__(server_address, handler_cls)

    def handle_error(self, request: object, client_address: object) -> None:
        # Never print tracebacks or request info to stderr.
        return


class _Handler(BaseHTTPRequestHandler):
    timeout = SOCKET_TIMEOUT
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        # Never log request lines, headers, or bodies.
        return

    def send_error(
        self,
        code: int,
        message: str | None = None,
        explain: str | None = None,
    ) -> None:
        # Never emit HTML error pages or echo the request line.
        self._send_empty_404()

    def _send_empty_404(self) -> None:
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def _send_json_200(self, payload: dict[str, object]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def __getattr__(self, name: str):
        if name.startswith("do_"):
            return self._send_empty_404
        raise AttributeError(name)

    def do_POST(self) -> None:  # noqa: N802
        if "Origin" in self.headers:
            self._send_empty_404()
            return

        if "Transfer-Encoding" in self.headers:
            self._send_empty_404()
            return

        cl_headers = self.headers.get_all("Content-Length")
        if not cl_headers or len(cl_headers) != 1:
            self._send_empty_404()
            return
        raw_len = cl_headers[0].strip()
        if not raw_len or not raw_len.isascii() or not raw_len.isdigit():
            self._send_empty_404()
            return
        stripped_len = raw_len.lstrip("0") or "0"
        if len(stripped_len) > len(str(MAX_BODY_BYTES)):
            self._send_empty_404()
            return
        length = int(stripped_len)
        if length < 0 or length > MAX_BODY_BYTES:
            self._send_empty_404()
            return

        req_parts = self.requestline.split()
        if len(req_parts) < 2 or req_parts[1] != self.path:
            self._send_empty_404()
            return
        if not self.path.startswith("/trigger/"):
            self._send_empty_404()
            return
        name = self.path[len("/trigger/") :]
        if not triggers.NAME_RE.fullmatch(name):
            self._send_empty_404()
            return

        auth = self.headers.get("Authorization") or ""
        if not auth.startswith("Bearer "):
            self._send_empty_404()
            return
        candidate = auth[len("Bearer ") :]
        server: _TriggerHTTPServer = self.server  # type: ignore[assignment]
        if not server.token_cache.matches(candidate):
            self._send_empty_404()
            return

        if length > 0:
            try:
                raw_body = self.rfile.read(length)
            except OSError:
                self._send_empty_404()
                return
            if len(raw_body) != length:
                self._send_empty_404()
                return
            try:
                body = raw_body.decode("utf-8")
            except UnicodeDecodeError:
                self._send_empty_404()
                return
        else:
            body = ""

        conn = server.conn_factory()
        try:
            try:
                fired = server.fire(conn, name, text=body, by="http")
            except (KeyError, LookupError, ValueError):
                self._send_empty_404()
                return
            if fired.unknown:
                self._send_empty_404()
                return
        finally:
            close = getattr(conn, "close", None)
            if callable(close):
                close()

        log.info("trigger %s -> %s", name, fired.state)
        self._send_json_200({"state": fired.state})


class Server:
    """Running localhost trigger HTTP server on a daemon thread."""

    def __init__(self, httpd: _TriggerHTTPServer, thread: threading.Thread) -> None:
        self._httpd = httpd
        self._thread = thread
        self._closed = False
        self._lock = threading.Lock()

    @property
    def host(self) -> str:
        return str(self._httpd.server_address[0])

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    @property
    def server_address(self) -> tuple[str, int]:
        return (self.host, self.port)

    def shutdown(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5.0)

    close = shutdown

    def __enter__(self) -> Server:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.shutdown()


def serve(
    conn_factory: Callable[[], object],
    *,
    port: int,
    token_fn: Callable[[], str],
    fire: Callable[..., triggers.Fired] = triggers.fire,
    clock: Callable[[], float] = time.monotonic,
) -> Server:
    """Bind ``127.0.0.1:port`` and serve trigger POSTs on a daemon thread."""
    if isinstance(port, bool) or not isinstance(port, int):
        raise ValueError("port must be an integer")
    if port != 0 and not (MIN_PORT <= port <= MAX_PORT):
        raise ValueError(f"port must be 0 or between {MIN_PORT} and {MAX_PORT}")

    token_cache = _TokenCache(token_fn, clock=clock)
    httpd = _TriggerHTTPServer(
        (HOST, port),
        _Handler,
        conn_factory=conn_factory,
        token_cache=token_cache,
        fire=fire,
    )
    thread = threading.Thread(
        target=httpd.serve_forever,
        name="whyline-trigger-http",
        daemon=True,
    )
    thread.start()
    return Server(httpd, thread)
