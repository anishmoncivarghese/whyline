"""Tests for the localhost trigger HTTP endpoint."""

from __future__ import annotations

import http.client
import json
import logging
import socket

import pytest

from whyline.ideas import store, telegram_in, trigger_http, triggers


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    ideas_home = tmp_path / "ideas"
    monkeypatch.setenv("WHYLINE_IDEAS_HOME", str(ideas_home))

    conn = store.connect()
    telegram_in._save_allowed(conn, [101])

    repo_dir = home / "demo-repo"
    repo_dir.mkdir()
    (repo_dir / "plan.md").write_text("- [ ] TASK-1: Check\n", encoding="utf-8")
    config = repo_dir / ".whyline" / "relay" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text('plan = "plan.md"\n', encoding="utf-8")
    conn.execute(
        "INSERT INTO kv (key, value) VALUES ('repos', ?)",
        (json.dumps({"demo": str(repo_dir)}),),
    )

    triggers.save(
        conn,
        name="deploy-hook",
        source="script",
        action="ask_repo",
        args={"repo": "demo", "question": "What changed?"},
        chat_id=101,
    )
    conn.close()
    return home, ideas_home


def _request(
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes = b"",
) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        hdrs = dict(headers or {})
        hdrs.setdefault("Content-Length", str(len(body)))
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def _raw_request(port: int, payload: bytes) -> tuple[int, bytes]:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(payload)
        chunks = []
        while True:
            data = sock.recv(4096)
            if not data:
                break
            chunks.append(data)
    raw = b"".join(chunks)
    head, _, body = raw.partition(b"\r\n\r\n")
    status_line = head.split(b"\r\n", 1)[0].decode("ascii")
    code = int(status_line.split(" ")[1])
    return code, body


def test_endpoint_binds_localhost_only(env):
    with trigger_http.serve(
        store.connect, port=0, token_fn=lambda: "secret-token"
    ) as srv:
        assert srv.host == "127.0.0.1"
        assert srv.server_address[0] == "127.0.0.1"
        assert srv.port > 0

    assert trigger_http._Handler.timeout == 5.0
    assert trigger_http.parse_port(None) is None
    assert trigger_http.parse_port("0") is None
    assert trigger_http.parse_port("1023") is None
    assert trigger_http.parse_port("65536") is None
    assert trigger_http.parse_port("1024") == 1024
    assert trigger_http.parse_port("65535") == 65535


def test_good_call_fires_and_returns_state(env, caplog):
    seen = []

    def fake_fire(conn, name, *, text="", by=""):
        seen.append((name, text, by))
        return triggers.Fired(state="run", detail="ok", request_id=7)

    caplog.set_level(logging.INFO, logger=trigger_http.log.name)
    with trigger_http.serve(
        store.connect,
        port=0,
        token_fn=lambda: "super-secret-token",
        fire=fake_fire,
    ) as srv:
        status, body = _request(
            srv.port,
            "POST",
            "/trigger/deploy-hook",
            headers={"Authorization": "Bearer super-secret-token"},
            body="build #42 passed".encode("utf-8"),
        )

    assert status == 200
    assert json.loads(body.decode("utf-8")) == {"state": "run"}
    assert seen == [("deploy-hook", "build #42 passed", "http")]
    # Only trigger name and state are logged — never the token or body.
    messages = [rec.getMessage() for rec in caplog.records]
    assert any("deploy-hook" in m and "run" in m for m in messages)
    assert all("super-secret-token" not in m for m in messages)
    assert all("build #42 passed" not in m for m in messages)


def test_endpoint_refuses_everything_else(env):
    token = "valid-token-123"
    auth = {"Authorization": f"Bearer {token}"}

    with trigger_http.serve(
        store.connect, port=0, token_fn=lambda: token
    ) as srv:
        # Wrong methods
        for method in ("GET", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "TRACE"):
            status, body = _request(
                srv.port, method, "/trigger/deploy-hook", headers=auth
            )
            assert status == 404, method
            assert body == b"", method

        # Wrong paths
        for path in (
            "/",
            "/trigger",
            "/trigger/",
            "/trigger/deploy-hook/extra",
            "/trigger/deploy-hook?x=1",
            "/other/deploy-hook",
            "/trigger/BAD_NAME",
        ):
            status, body = _request(srv.port, "POST", path, headers=auth)
            assert status == 404, path
            assert body == b"", path

        # Missing or wrong token
        for hdrs in (
            {},
            {"Authorization": "Basic dXNlcjpwYXNz"},
            {"Authorization": "Bearer "},
            {"Authorization": "Bearer wrong-token"},
        ):
            status, body = _request(
                srv.port, "POST", "/trigger/deploy-hook", headers=hdrs
            )
            assert status == 404
            assert body == b""

        # Unknown trigger name
        status, body = _request(
            srv.port, "POST", "/trigger/does-not-exist", headers=auth
        )
        assert status == 404
        assert body == b""

        # Origin header refused (browser protection)
        status, body = _request(
            srv.port,
            "POST",
            "/trigger/deploy-hook",
            headers={**auth, "Origin": "https://evil.example"},
        )
        assert status == 404
        assert body == b""

        # Invalid UTF-8 body refused
        status, body = _request(
            srv.port,
            "POST",
            "/trigger/deploy-hook",
            headers=auth,
            body=b"\xff\xfe",
        )
        assert status == 404
        assert body == b""

        # Missing Content-Length refused
        status, body = _raw_request(
            srv.port,
            (
                f"POST /trigger/deploy-hook HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{srv.port}\r\n"
                f"Authorization: Bearer {token}\r\n"
                f"\r\n"
            ).encode("ascii"),
        )
        assert status == 404
        assert body == b""

        # Bad Content-Length refused (including >4300-digit integer DoS)
        for bad_len in ("-1", "abc", "+5", "9" * 5000):
            status, body = _raw_request(
                srv.port,
                (
                    f"POST /trigger/deploy-hook HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{srv.port}\r\n"
                    f"Authorization: Bearer {token}\r\n"
                    f"Content-Length: {bad_len}\r\n"
                    f"\r\n"
                ).encode("ascii"),
            )
            assert status == 404, bad_len[:20]
            assert body == b"", bad_len[:20]

        # Chunked body refused
        status, body = _raw_request(
            srv.port,
            (
                f"POST /trigger/deploy-hook HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{srv.port}\r\n"
                f"Authorization: Bearer {token}\r\n"
                f"Transfer-Encoding: chunked\r\n"
                f"\r\n"
                f"5\r\nhello\r\n0\r\n\r\n"
            ).encode("ascii"),
        )
        assert status == 404
        assert body == b""


def test_5kb_body_refused_and_4kb_accepted(env):
    token = "valid-token-456"
    auth = {"Authorization": f"Bearer {token}"}
    with trigger_http.serve(
        store.connect,
        port=0,
        token_fn=lambda: token,
        fire=lambda _c, _n, **_kw: triggers.Fired(state="run", detail="ok"),
    ) as srv:
        status, body = _request(
            srv.port,
            "POST",
            "/trigger/deploy-hook",
            headers=auth,
            body=b"a" * 5120,
        )
        assert status == 404
        assert body == b""

        status, body = _request(
            srv.port,
            "POST",
            "/trigger/deploy-hook",
            headers=auth,
            body=b"a" * 4096,
        )
        assert status == 200
        assert json.loads(body.decode("utf-8")) == {"state": "run"}


def test_token_refresh_throttled_and_rotation_takes_effect(env):
    current = {"token": "first-token"}
    reads = []
    now = {"t": 100.0}

    def token_fn():
        reads.append(now["t"])
        return current["token"]

    with trigger_http.serve(
        store.connect,
        port=0,
        token_fn=token_fn,
        fire=lambda _c, _n, **_kw: triggers.Fired(state="run", detail="ok"),
        clock=lambda: now["t"],
    ) as srv:
        assert len(reads) == 1

        # Wrong tokens within 10s do not re-read the keychain.
        for _ in range(3):
            status, _ = _request(
                srv.port,
                "POST",
                "/trigger/deploy-hook",
                headers={"Authorization": "Bearer wrong"},
            )
            assert status == 404
        assert len(reads) == 1

        # Rotate token; after 10s a failed match refreshes once and accepts it.
        current["token"] = "second-token"
        now["t"] = 110.5
        status, body = _request(
            srv.port,
            "POST",
            "/trigger/deploy-hook",
            headers={"Authorization": "Bearer second-token"},
        )
        assert status == 200
        assert json.loads(body.decode("utf-8")) == {"state": "run"}
        assert len(reads) == 2

        # Old token is now refused.
        status, _ = _request(
            srv.port,
            "POST",
            "/trigger/deploy-hook",
            headers={"Authorization": "Bearer first-token"},
        )
        assert status == 404


def test_non_ascii_content_length_and_bearer_and_malformed_requests_return_empty_404(env):
    token = "valid-token-789"
    assert trigger_http.parse_port("²²²²") is None

    with trigger_http.serve(
        store.connect, port=0, token_fn=lambda: token
    ) as srv:
        # Non-ASCII superscript digit Content-Length (ISO-8859-1 0xb2 -> '²')
        status, body = _raw_request(
            srv.port,
            (
                b"POST /trigger/deploy-hook HTTP/1.1\r\n"
                + f"Host: 127.0.0.1:{srv.port}\r\n".encode("ascii")
                + f"Authorization: Bearer {token}\r\n".encode("ascii")
                + b"Content-Length: \xb2\r\n\r\n"
            ),
        )
        assert status == 404
        assert body == b""

        # Non-ASCII bytes in Authorization: Bearer header
        status, body = _raw_request(
            srv.port,
            (
                b"POST /trigger/deploy-hook HTTP/1.1\r\n"
                + f"Host: 127.0.0.1:{srv.port}\r\n".encode("ascii")
                + b"Authorization: Bearer \xff\xfe\r\n"
                + b"Content-Length: 0\r\n\r\n"
            ),
        )
        assert status == 404
        assert body == b""

        # Leading // path must not collapse to /trigger/<name>
        status, body = _raw_request(
            srv.port,
            (
                f"POST //trigger/deploy-hook HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{srv.port}\r\n"
                f"Authorization: Bearer {token}\r\n"
                f"Content-Length: 0\r\n\r\n"
            ).encode("ascii"),
        )
        assert status == 404
        assert body == b""

        # Malformed request line must return empty 404, not 400 HTML
        status, body = _raw_request(
            srv.port,
            (
                f"POST /trigger/a b HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{srv.port}\r\n"
                f"Authorization: Bearer {token}\r\n"
                f"Content-Length: 0\r\n\r\n"
            ).encode("ascii"),
        )
        assert status == 404
        assert body == b""


def test_non_sqlite_stub_conn_factory_and_real_deletion_and_disabled_refused(env):
    token = "stub-token"
    closed = []

    class DummyConn:
        def close(self):
            closed.append(True)

    with trigger_http.serve(
        DummyConn,
        port=0,
        token_fn=lambda: token,
        fire=lambda _c, _n, **_kw: triggers.Fired(state="run", detail="ok"),
    ) as srv:
        status, body = _request(
            srv.port,
            "POST",
            "/trigger/deploy-hook",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert status == 200
        assert json.loads(body.decode("utf-8")) == {"state": "run"}
    assert closed == [True]

    # Disabled trigger is a valid refused state -> 200 {"state": "refused"}
    conn = store.connect()
    try:
        triggers.set_enabled(conn, "deploy-hook", False)
    finally:
        conn.close()

    with trigger_http.serve(
        store.connect,
        port=0,
        token_fn=lambda: token,
    ) as srv:
        status, body = _request(
            srv.port,
            "POST",
            "/trigger/deploy-hook",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert status == 200
        assert json.loads(body.decode("utf-8")) == {"state": "refused"}

        # Real SQLite deletion followed by real triggers.fire -> empty 404
        conn = store.connect()
        try:
            assert triggers.remove(conn, "deploy-hook") is True
        finally:
            conn.close()

        status, body = _request(
            srv.port,
            "POST",
            "/trigger/deploy-hook",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert status == 404
        assert body == b""
