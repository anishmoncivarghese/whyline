"""Instant Telegram feedback: a reaction on the user's own message.

The switch lives in kv ``feedback_reactions`` and is on unless set to ``0``.
Nothing here raises: a failed reaction must never lose or block a message.
"""
from __future__ import annotations

import logging
import sqlite3

from whyline.agents import telegram

ENABLED_KEY = "feedback_reactions"

log = logging.getLogger(__name__)


def enabled(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT value FROM kv WHERE key = ?", (ENABLED_KEY,)
    ).fetchone()
    if row is None:
        return True
    return str(row["value"]).strip() != "0"


def set_enabled(conn: sqlite3.Connection, on: bool) -> None:
    conn.execute(
        """
        INSERT INTO kv (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (ENABLED_KEY, "1" if on else "0"),
    )


def seen(
    conn: sqlite3.Connection,
    token: str,
    chat_id: int,
    message_id: int,
    *,
    http=None,
) -> None:
    """React 👀 to a stored message when reactions are on. Never raises."""
    try:
        if not enabled(conn):
            return
        telegram.set_reaction(
            token,
            chat_id,
            message_id,
            telegram.SEEN,
            http=http,
            sleep=lambda _seconds: None,
        )
    except Exception as exc:  # noqa: BLE001 - feedback is best effort
        log.warning("could not react to a Telegram message: %s", exc)


WORKING_DELAY_KEY = "feedback_working_delay"
DEFAULT_WORKING_DELAY = 8


def working_delay(conn: sqlite3.Connection) -> int:
    """Seconds before ``Working on it…`` is sent. 0 turns it off."""
    row = conn.execute(
        "SELECT value FROM kv WHERE key = ?", (WORKING_DELAY_KEY,)
    ).fetchone()
    if row is None:
        return DEFAULT_WORKING_DELAY
    try:
        return max(0, int(str(row["value"]).strip()))
    except ValueError:
        return DEFAULT_WORKING_DELAY


def set_working_delay(conn: sqlite3.Connection, seconds: int) -> None:
    """Save the delay. Raises ValueError outside 0 to 60."""
    if isinstance(seconds, bool) or not isinstance(seconds, int) or not 0 <= seconds <= 60:
        raise ValueError("delay must be a whole number of seconds from 0 to 60")
    conn.execute(
        """
        INSERT INTO kv (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (WORKING_DELAY_KEY, str(seconds)),
    )


def reaction(
    conn: sqlite3.Connection,
    token: str,
    chat_id: int,
    message_id: int,
    emoji: str,
    *,
    http=None,
) -> None:
    """React with ``emoji`` when reactions are on. Never raises."""
    try:
        if not enabled(conn):
            return
        telegram.set_reaction(
            token,
            chat_id,
            message_id,
            emoji,
            http=http,
            sleep=lambda _seconds: None,
        )
    except Exception as exc:  # noqa: BLE001 - feedback is best effort
        log.warning("could not react to a Telegram message: %s", exc)
