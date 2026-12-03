"""Free-text turns: queued by the poll, answered by a detached process.

``bot.handle`` only inserts a ``queued`` row. The worker starts
``whyline idea turn <id>`` for it, and ``run`` answers through the outbox.
"""

from __future__ import annotations

import os
import sqlite3

from whyline.ideas import intent, store


def enqueue(conn: sqlite3.Connection, row) -> int | None:
    """Insert a queued turn for this inbound row, once per update."""
    from whyline.ideas import bot

    update_id = bot._field(row, "update_id")
    chat_id = bot._field(row, "chat_id")
    if update_id is None or chat_id is None:
        return None
    conn.execute(
        """
        INSERT OR IGNORE INTO turns (update_id, chat_id, message_id, state, created)
        VALUES (?, ?, ?, 'queued', ?)
        """,
        (int(update_id), int(chat_id), bot._message_id(row), store._now()),
    )
    found = conn.execute(
        "SELECT id FROM turns WHERE update_id = ?", (int(update_id),)
    ).fetchone()
    return int(found["id"]) if found else None


def run(turn_id: int, *, run_fn=None, conn=None, flush=None) -> int:
    """Answer one turn. Returns a process exit code."""
    from whyline.ideas import bot

    own = conn is None
    if own:
        conn = store.connect()
    try:
        turn = conn.execute("SELECT * FROM turns WHERE id = ?", (turn_id,)).fetchone()
        if turn is None:
            return 1
        if turn["state"] not in ("queued", "running"):
            return 0
        conn.execute(
            "UPDATE turns SET state = 'running', pid = ?, started = COALESCE(started, ?) "
            "WHERE id = ?",
            (os.getpid(), store._now(), turn_id),
        )
        row = conn.execute(
            "SELECT * FROM inbound WHERE update_id = ?", (turn["update_id"],)
        ).fetchone()
        try:
            if row is None:
                raise RuntimeError("inbound message is gone")
            routed = intent.route(row["text"] or "", None, open_question=None)
            bot.free_turn(conn, row, routed, run_fn)
        except Exception as exc:  # noqa: BLE001 - recorded on the row
            conn.execute(
                "UPDATE turns SET state = 'failed', error = ?, finished = ? WHERE id = ?",
                (str(exc) or type(exc).__name__, store._now(), turn_id),
            )
            return 1
        conn.execute(
            "UPDATE turns SET state = 'done', finished = ? WHERE id = ?",
            (store._now(), turn_id),
        )
        if own:
            (flush or bot.flush_outbox)(conn)
        return 0
    finally:
        if own:
            conn.close()
