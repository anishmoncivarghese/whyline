"""Trigger definitions: validated script and gate triggers stored in SQLite."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass

from whyline.agents import gates
from whyline.ideas import actions, assistant, setup, store, telegram_in

ACTIONS = ("run_agent", "ask_repo", "do_task")
SOURCES = ("script", "gate")
MIN_EVERY_MINUTES = 5
MAX_EVERY_MINUTES = 720
NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,39}$")


class TriggerError(ValueError):
    """A trigger definition is invalid and cannot be saved."""


@dataclass(frozen=True)
class Trigger:
    name: str
    source: str
    gate: str
    gate_args: dict[str, object]
    every_minutes: int
    action: str
    args: dict[str, object]
    chat_id: int
    enabled: bool
    gate_state: dict[str, object]
    last_fired: str | None
    fired_today: int
    dropped: int
    created: str


def _parse_json_dict(raw: str | None) -> dict[str, object]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _trigger(row: sqlite3.Row) -> Trigger:
    return Trigger(
        name=row["name"],
        source=row["source"],
        gate=row["gate"],
        gate_args=_parse_json_dict(row["gate_args"]),
        every_minutes=int(row["every_minutes"]),
        action=row["action"],
        args=_parse_json_dict(row["args"]),
        chat_id=int(row["chat_id"]),
        enabled=bool(row["enabled"]),
        gate_state=_parse_json_dict(row["gate_state"]),
        last_fired=row["last_fired"],
        fired_today=int(row["fired_today"]),
        dropped=int(row["dropped"]),
        created=row["created"],
    )


def save(
    conn: sqlite3.Connection,
    *,
    name: str,
    source: str,
    action: str,
    args: Mapping[str, object],
    chat_id: int,
    gate: str = "",
    gate_args: Mapping[str, object] | None = None,
    every_minutes: int = 15,
) -> Trigger:
    """Validate and save a trigger definition."""
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise TriggerError(
            "Trigger name must start with a lowercase letter and use only "
            "lowercase letters, digits, and hyphens (at most 40 characters)."
        )
    if source not in SOURCES:
        raise TriggerError(f"Unknown trigger source: {source}")
    if action not in actions.REGISTRY:
        raise TriggerError(f"Unknown action: {action}")
    if action not in ACTIONS:
        raise TriggerError(f"A trigger can't use {action}.")
    if not isinstance(args, Mapping):
        raise TriggerError("Trigger arguments must be a mapping.")

    allowed = assistant.allowlist(conn)
    checked = assistant.validate(
        assistant.Proposal(kind=action, fields=args, summary=""),
        allowed,
    )
    if checked.error or checked.card is None:
        raise TriggerError(checked.error or f"Invalid arguments for {action}.")
    cleaned_args = assistant._action_args(action, checked.fields, allowed=allowed)
    # Assistant fields may name lists; unattended worker requests need scalars.
    if action in ("ask_repo", "do_task"):
        repo = cleaned_args.get("repo")
        if not isinstance(repo, str) or not repo or repo not in allowed.repos:
            raise TriggerError(f"Unknown repo: {repo}")
    if action == "ask_repo":
        question = cleaned_args.get("question")
        if not isinstance(question, str) or not question.strip():
            raise TriggerError("ask_repo needs a question.")
    if action == "do_task":
        task = cleaned_args.get("task")
        if (
            not isinstance(task, str)
            or not task
            or task not in allowed.tasks_by_repo.get(repo, ())
        ):
            raise TriggerError(f"Unknown task: {task}")
    if action == "run_agent":
        agent_name = str(cleaned_args.get("agent") or "").strip()
        if not agent_name or agent_name not in allowed.saved_agents:
            raise TriggerError(f"Unknown agent: {agent_name or '(none)'}")

    if source == "gate":
        if (
            isinstance(every_minutes, bool)
            or not isinstance(every_minutes, int)
            or not (MIN_EVERY_MINUTES <= every_minutes <= MAX_EVERY_MINUTES)
        ):
            raise TriggerError(
                f"every_minutes must be between {MIN_EVERY_MINUTES} and {MAX_EVERY_MINUTES}."
            )
        if gate_args is not None and not isinstance(gate_args, Mapping):
            raise TriggerError("Gate arguments must be a mapping.")
        readers = gates.Readers(repos=lambda: setup.list_repos(conn))
        try:
            cleaned_gate_args = gates.validate(
                gate,
                dict(gate_args or {}),
                readers=readers,
            )
        except gates.GateError as exc:
            raise TriggerError(str(exc)) from exc
        cleaned_gate = gate
        cleaned_every = every_minutes
    else:
        cleaned_gate = ""
        cleaned_gate_args = {}
        cleaned_every = (
            every_minutes
            if not isinstance(every_minutes, bool) and isinstance(every_minutes, int)
            else 15
        )

    if isinstance(chat_id, bool) or not isinstance(chat_id, int):
        raise TriggerError("chat_id must be an integer.")
    if chat_id not in telegram_in.allowed_chats(conn):
        raise TriggerError(f"Chat {chat_id} is not allowed.")

    now = store._now()
    with store._txn(conn):
        conn.execute(
            """
            INSERT INTO triggers (
              name, source, gate, gate_args, every_minutes,
              action, args, chat_id, enabled, gate_state,
              last_fired, fired_today, dropped, created
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, '{}', NULL, 0, 0, ?)
            ON CONFLICT(name) DO UPDATE SET
              source = excluded.source,
              gate = excluded.gate,
              gate_args = excluded.gate_args,
              every_minutes = excluded.every_minutes,
              action = excluded.action,
              args = excluded.args,
              chat_id = excluded.chat_id
            """,
            (
                name,
                source,
                cleaned_gate,
                json.dumps(cleaned_gate_args, sort_keys=True),
                cleaned_every,
                action,
                json.dumps(cleaned_args, sort_keys=True),
                chat_id,
                now,
            ),
        )
        row = conn.execute(
            "SELECT * FROM triggers WHERE name = ?", (name,)
        ).fetchone()
    return _trigger(row)


def list_all(conn: sqlite3.Connection) -> list[Trigger]:
    rows = conn.execute("SELECT * FROM triggers ORDER BY name").fetchall()
    return [_trigger(row) for row in rows]


def get(conn: sqlite3.Connection, name: str) -> Trigger | None:
    row = conn.execute("SELECT * FROM triggers WHERE name = ?", (name,)).fetchone()
    return None if row is None else _trigger(row)


def remove(conn: sqlite3.Connection, name: str) -> bool:
    with store._txn(conn):
        cursor = conn.execute("DELETE FROM triggers WHERE name = ?", (name,))
    return cursor.rowcount > 0


def set_enabled(conn: sqlite3.Connection, name: str, on: bool) -> Trigger:
    with store._txn(conn):
        cursor = conn.execute(
            "UPDATE triggers SET enabled = ? WHERE name = ?",
            (1 if on else 0, name),
        )
        if cursor.rowcount == 0:
            raise LookupError(f"no trigger {name}")
        row = conn.execute(
            "SELECT * FROM triggers WHERE name = ?", (name,)
        ).fetchone()
    return _trigger(row)
