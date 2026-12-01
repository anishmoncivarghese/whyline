"""Find what is waiting on the user: stopped releases and stopped or finished relays."""

from __future__ import annotations

import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from whyline.release import ci_failure
from whyline.release import state as release_state

RELEASE_STOPPED = "release_stopped"
RELAY_STOPPED = "relay_stopped"
RELAY_FINISHED = "relay_finished"
_STOPPED_BY_USER = "You stopped before"


@dataclass(frozen=True)
class Waiting:
    repo: str
    root: Path
    kind: str
    key: str
    text: str
    buttons: tuple[str, ...]


def _pid_alive(pid: int) -> bool:
    from whyline_relay import running

    return running.pid_is_alive(pid)


def _relay_state(root: Path):
    from whyline_relay import state

    return state.load(root)


def _relay_live(root: Path):
    from whyline_relay import running

    return running.live(root)


def _plan_tasks(root: Path, plan: str) -> list | None:
    """The tasks of a relay's plan file, or None when it can't be read."""
    from whyline_relay import plan as relay_plan

    path = Path(plan)
    if not path.is_absolute():
        path = root / path
    try:
        return relay_plan.parse(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # PlanError is a ValueError
        return None


def _release(repo: str, root: Path, saved, pid_alive) -> Waiting | None:
    if saved is None:
        return None
    if not (saved.failed_id or saved.reason.startswith(_STOPPED_BY_USER)):
        return None
    if saved.running and pid_alive(saved.pid):
        return None
    failure = ci_failure.Failure.from_dict(saved.failure)
    reason = failure.sentence() if failure is not None else saved.reason
    where = saved.failed_id or "the start"
    action = "rerun" if failure is not None and failure.run_id else "resume"
    return Waiting(
        repo=repo, root=root, kind=RELEASE_STOPPED,
        key=f"{saved.version}|{saved.failed_id}|{saved.reason}",
        text=f"{repo} v{saved.version} stopped at {where}: {reason}",
        buttons=("why", action, "ask"),
    )


def _relay(repo: str, root: Path, saved, tasks) -> Waiting | None:
    plan_name = Path(saved.plan).name
    if saved.paused_reason or (tasks is not None and not all(t.checked for t in tasks)):
        text = (f"{repo} relay paused at {saved.task_id}: {saved.paused_reason}"
                if saved.paused_reason else f"{repo} relay stopped at {saved.task_id}")
        stamp = saved.paused_at or saved.paused_reason
        return Waiting(
            repo=repo, root=root, kind=RELAY_STOPPED,
            key=f"{saved.plan}|{saved.task_id}|{stamp}", text=text,
            buttons=("why", "resume", "ask"),
        )
    if tasks:
        stem = plan_name.removesuffix(".md").removesuffix(".plan")
        return Waiting(
            repo=repo, root=root, kind=RELAY_FINISHED, key=f"{saved.plan}|done",
            text=f"{repo} relay finished {stem}: {len(tasks)} tasks", buttons=(),
        )
    return None


def scan(
    repos: list[tuple[str, Path]],
    *,
    relay_state: Callable = _relay_state,
    relay_live: Callable = _relay_live,
    release_state: Callable = release_state.load,
    pid_alive: Callable[[int], bool] = _pid_alive,
    plan_tasks: Callable = _plan_tasks,
) -> list[Waiting]:
    """What is waiting in each repo. A repo that can't be read is skipped."""
    found: list[Waiting] = []
    for repo, root in repos:
        try:
            stopped = _release(repo, root, release_state(root), pid_alive)
            if stopped is not None:
                found.append(stopped)
            saved = relay_state(root)
            if saved is not None and relay_live(root) is None:
                item = _relay(repo, root, saved, plan_tasks(root, saved.plan))
                if item is not None:
                    found.append(item)
        except Exception:  # noqa: BLE001 - one unreadable repo must not hide the others
            continue
    return found


# --- cards --------------------------------------------------------------------

_MASK = "\u2022\u2022\u2022"
_DONE = "\nDone \u2713"
_LABELS = {"why": "Why", "rerun": "Rerun", "resume": "Resume"}
_OFF_KEY = "waiting_cards_off"


def _redact_line(line: str, rules) -> str:
    from whyline.security import secrets as secret_scan

    if not secret_scan.scan_text(line, "waiting.txt", rules):
        return line
    parts = line.split(" ")
    hit = False
    for index, part in enumerate(parts):
        if part and secret_scan.scan_text(part, "waiting.txt", rules):
            parts[index] = _MASK
            hit = True
    # A secret that needs its neighbours (``password = x``) hides the line.
    joined = " ".join(parts)
    if not hit or secret_scan.scan_text(joined, "waiting.txt", rules):
        return _MASK
    return joined


def safe_text(text: str, *, lines: int = 20, rules=None) -> str:
    """``text`` with every secret replaced by \u2022\u2022\u2022, cut for Telegram."""
    from whyline.ideas import bot
    from whyline.security import secrets as secret_scan

    rules = rules or secret_scan._default_rules()
    # Redact the whole text before cutting, so a block that runs past the cut is still seen.
    kept = [_redact_line(line, rules) for line in text.splitlines()]
    # A secret that spans lines (a PEM block, a wrapped curl call) is only seen whole.
    # scan_text gives its first line, not its end, so hide from there to the end.
    for _ in range(len(kept) + 1):
        found = secret_scan.scan_text("\n".join(kept), "waiting.txt", rules)
        if not found:
            break
        start = max(min(f.line for f in found) - 1, 0)
        kept = kept[:start] + [_MASK]
    else:
        kept = [_MASK]
    return "\n".join(kept[: max(lines, 0)])[: bot._MESSAGE_LIMIT - len(_DONE)]


def kind_enabled(conn: sqlite3.Connection) -> Callable[[str], bool]:
    """Every kind is on unless the ``waiting_cards_off`` setting lists it."""
    row = conn.execute("SELECT value FROM kv WHERE key = ?", (_OFF_KEY,)).fetchone()
    off = {part.strip() for part in (row["value"] if row else "").split(",")}
    return lambda kind: kind not in off


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _label(item: Waiting, action: str) -> str:
    if action == "ask":
        return "Ask agent" if item.kind == RELEASE_STOPPED else "Ask"
    return _LABELS.get(action, action.title())


def _keyboard(conn: sqlite3.Connection, item: Waiting, row_id: int, nonce: str,
              chat_id: int) -> list:
    from whyline.ideas import bot, confirm

    cells = []
    for action in item.buttons:
        code = confirm.issue(
            conn, scope="waiting", subject=f"waiting:{row_id}:{nonce}:{action}",
            actor=str(chat_id),
        )
        data = f"wt:{action}:{row_id}:{code}"
        if len(data.encode("utf-8")) > bot.CALLBACK_DATA_LIMIT:
            raise ValueError(f"callback_data exceeds {bot.CALLBACK_DATA_LIMIT} bytes")
        cells.append({"text": _label(item, action), "callback_data": data})
    return [cells] if cells else []


def _send(conn: sqlite3.Connection, item: Waiting, chats: list[int]) -> None:
    from whyline.ideas import bot

    moment = _now()
    nonce = secrets.token_hex(4)
    cursor = conn.execute(
        """
        INSERT OR IGNORE INTO waiting_cards
          (repo, kind, key, chat_id, message_id, nonce, state, created, updated)
        VALUES (?, ?, ?, ?, NULL, ?, 'open', ?, ?)
        """,
        (item.repo, item.kind, item.key, int(chats[0]), nonce, moment, moment),
    )
    if cursor.rowcount == 0:
        return
    row_id = int(cursor.lastrowid)
    text = safe_text(item.text)
    try:
        first = None
        for chat_id in chats:
            keyboard = _keyboard(conn, item, row_id, nonce, int(chat_id))
            queued = bot._enqueue(
                conn, int(chat_id), "message", text, buttons=keyboard or None
            )
            first = queued if first is None else first
    except Exception:
        conn.execute("DELETE FROM waiting_cards WHERE id = ?", (row_id,))
        raise
    # message_id holds the first outbox id; Telegram's id is on that row once sent.
    conn.execute(
        "UPDATE waiting_cards SET message_id = ? WHERE id = ?", (first, row_id)
    )


def _clear(conn: sqlite3.Connection, row) -> None:
    from whyline.ideas import bot

    first = row["message_id"]
    original = conn.execute(
        "SELECT text FROM outbox WHERE id = ?", (first,)
    ).fetchone() if first is not None else None
    if original is not None:
        text = original["text"] + _DONE
        cards = conn.execute(
            "SELECT id FROM outbox WHERE id >= ? AND kind = 'message' AND text = ?",
            (first, original["text"]),
        ).fetchall()
        for card in cards:
            bot._rewrite_card(conn, int(card["id"]), text, None)
    conn.execute(
        "UPDATE waiting_cards SET state = 'done', updated = ? WHERE id = ?",
        (_now(), int(row["id"])),
    )


def sync(
    conn: sqlite3.Connection, items: list[Waiting], *, enabled: Callable[[str], bool]
) -> None:
    """One card per stop; a stop that has cleared gets ``Done ✓`` and no buttons."""
    from whyline.ideas import telegram_in

    chats = telegram_in.allowed_chats(conn)
    if chats:
        for item in items:
            if enabled(item.kind):
                _send(conn, item, chats)
    live = {(item.repo, item.kind, item.key) for item in items}
    for row in conn.execute(
        "SELECT * FROM waiting_cards WHERE state = 'open'"
    ).fetchall():
        if (row["repo"], row["kind"], row["key"]) not in live:
            _clear(conn, row)
