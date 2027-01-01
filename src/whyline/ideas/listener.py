"""The always-on Telegram listener behind ``whyline idea listen``.

launchd keeps this process running (``com.whyline.listen``). It long-polls
Telegram through the same loop the scheduler tick uses, but the quiet window
never ends it. When the loop returns because Telegram failed, the process
waits before exiting so launchd's restarts are slow, not a tight loop.
"""

from __future__ import annotations

import json
import logging
import time

from whyline import credentials
from whyline.ideas import store, trigger_http, triggers, worker

ERROR_WAIT_SECONDS = 30
log = logging.getLogger(__name__)


def _record_trigger_error(message: str) -> None:
    conn = store.connect()
    try:
        with store._txn(conn):
            conn.execute(
                """
                INSERT INTO kv (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (
                    trigger_http.ERROR_KEY,
                    json.dumps({"at": store._now(), "message": message}),
                ),
            )
    finally:
        conn.close()


def _clear_trigger_error() -> None:
    if worker.read_kv(trigger_http.ERROR_KEY) is None:
        return
    conn = store.connect()
    try:
        with store._txn(conn):
            conn.execute(
                "DELETE FROM kv WHERE key = ?",
                (trigger_http.ERROR_KEY,),
            )
    finally:
        conn.close()


def _start_trigger_server(*, serve, token_fn):
    port = trigger_http.parse_port(worker.read_kv(trigger_http.PORT_KEY))
    if port is None:
        _clear_trigger_error()
        return None
    try:
        server = serve(store.connect, port=port, token_fn=token_fn)
    except (OSError, ValueError, credentials.Locked) as exc:
        message = f"Could not start trigger endpoint on 127.0.0.1:{port}: {exc}"
        log.warning(message)
        _record_trigger_error(message)
        return None
    _clear_trigger_error()
    return server


def run(
    *,
    sleeper=time.sleep,
    serve=trigger_http.serve,
    token_fn=triggers.token,
    **kwargs,
) -> None:
    """Listen until the loop ends. ``kwargs`` pass through to ``run_once``."""
    from whyline.ideas import telegram_in

    server = _start_trigger_server(serve=serve, token_fn=token_fn)
    try:
        worker.run_once(forever=True, **kwargs)
    finally:
        if server is not None:
            server.shutdown()
    if worker.read_kv(telegram_in.LAST_ERROR_KEY):
        sleeper(ERROR_WAIT_SECONDS)
