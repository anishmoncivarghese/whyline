"""Go-ahead from Telegram for a release: the questions ``--confirm-via telegram`` asks.

The release process queues a card and polls one ``release_go`` request row. A tap
(``go:<name>:<request>:<code>``) is answered by the bot, which moves that row.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

ACTION = "release_go"
TIMED_OUT = ("No answer in {minutes} minutes; the release is paused. "
             "Press Resume on the stopped card to go on.")
OUT_OF_DATE = "This card is out of date."
STOPPED = "Stopped."
_TAP_NAMES = ("go", "yes", "approve", "stop")
_LABELS = {"go": "Go on", "approve": "Approve notes", "stop": "Stop"}
_VERBS = {
    "push": "push",
    "push_branch": "push the branch",
    "open_pr": "open the pull request",
    "merge": "merge",
    "tag": "tag",
    "github_release": "release",
}
_POLL_SECONDS = 2.0


def is_tap(data: str | None) -> bool:
    return bool(data) and data.startswith("go:")


def _verb(step_id: str) -> str:
    return _VERBS.get(step_id, "publish")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _git(root: Path, *argv: str) -> str:
    done = subprocess.run(["git", *argv], cwd=root, capture_output=True, text=True,
                          timeout=30, check=False)
    if done.returncode != 0:
        raise RuntimeError(done.stderr.strip() or "git failed")
    return done.stdout.strip()


def _commits_ahead(root: Path) -> int | None:
    """Commits on this branch that origin does not have yet, or None when unknown."""
    try:
        branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
        return int(_git(root, "rev-list", "--count", f"origin/{branch}..HEAD"))
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError):
        return None


def _buttons(conn: sqlite3.Connection, request_id: int, stage: str, names: tuple[str, ...],
             chat_id: int, labels: dict) -> list:
    """One row of buttons bound to ``go:<name>:<request>:<code>``, under 64 bytes."""
    from whyline.ideas import bot, confirm

    cells = []
    for name in names:
        code = confirm.issue(
            conn, scope="goahead", subject=f"goahead:{request_id}:{stage}:{name}",
            actor=str(chat_id),
        )
        data = f"go:{name}:{request_id}:{code}"
        if len(data.encode("utf-8")) > bot.CALLBACK_DATA_LIMIT:
            raise ValueError(f"callback_data exceeds {bot.CALLBACK_DATA_LIMIT} bytes")
        cells.append({"text": labels[name], "callback_data": data})
    return [cells]


def _args(row) -> dict:
    try:
        parsed = json.loads(row["args_json"])
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _set_args(conn: sqlite3.Connection, request_id: int, **changes) -> None:
    row = conn.execute("SELECT args_json FROM requests WHERE id = ?", (request_id,)).fetchone()
    merged = {**_args(row), **changes}
    conn.execute("UPDATE requests SET args_json = ? WHERE id = ?",
                 (json.dumps(merged), request_id))


def _open_request(conn: sqlite3.Connection, args: dict):
    """The waiting request and the chats to ask, or None when nobody can be asked."""
    from whyline.ideas import requests, telegram_in

    chats = telegram_in.allowed_chats(conn)
    if not chats:
        return None
    created = requests.create(
        conn, channel="telegram", actor=str(chats[0]), chat_id=int(chats[0]),
        action=ACTION, args={**args, "pid": os.getpid()}, proposed_by="keyword",
    )
    if created.state != "waiting_tap":  # turned off in the console
        return None
    return created, chats


def _queue(conn: sqlite3.Connection, request_id: int, chats: list[int], text: str,
           stage: str, names: tuple[str, ...], labels: dict, *,
           document_path: str | None = None) -> None:
    from whyline.ideas import bot

    for chat_id in chats:
        keyboard = _buttons(conn, request_id, stage, names, int(chat_id), labels)
        kind = "document" if document_path else "message"
        bot._enqueue(conn, int(chat_id), kind, text, buttons=keyboard,
                     document_path=document_path)


def _wait(conn: sqlite3.Connection, request_id: int, *,
          wait_minutes: int, clock: Callable[[], datetime],
          poll: Callable[[], None]) -> bool:
    """Poll the request row. True after the final yes; False on Stop or no answer."""
    from whyline.ideas import bot, requests

    deadline = clock() + timedelta(minutes=wait_minutes)
    while True:
        row = requests._require(conn, request_id)
        if row["state"] in ("queued", "running"):
            if row["state"] == "queued":
                with _txn(conn):
                    row = requests._require(conn, request_id)
                    requests._move(conn, row, "running", started_at=_now(), pid=os.getpid())
            requests.finish(conn, request_id)
            return True
        if row["state"] != "waiting_tap":
            return False
        if clock() >= deadline:
            with _txn(conn):
                row = requests._require(conn, request_id)
                if row["state"] == "waiting_tap":
                    requests._move(conn, row, "cancelled")
                    timed_out = True
                else:
                    timed_out = False
            if not timed_out:
                continue  # answered in the last instant: read it again
            text = TIMED_OUT.format(minutes=wait_minutes)
            for outbox_id in _all_cards(conn, request_id):
                bot._rewrite_card(conn, outbox_id, text, None)
            return False
        poll()


def _all_cards(conn, request_id: int) -> list[int]:
    """Every card still carrying this request's buttons: the first and any second one."""
    rows = conn.execute(
        "SELECT id FROM outbox WHERE buttons_json LIKE ?", (f'%"go:%:{request_id}:%',)
    ).fetchall()
    return [int(row["id"]) for row in rows]


def _txn(conn):
    from whyline.ideas import store

    return store._txn(conn)


def _now() -> str:
    from whyline.ideas import store

    return store._now()


def _default_poll() -> None:
    time.sleep(_POLL_SECONDS)


def confirm_step(
    root: Path,
    version: str,
    step,
    *,
    wait_minutes: int = 30,
    clock: Callable[[], datetime] = _utcnow,
    poll: Callable[[], None] = _default_poll,
    conn: sqlite3.Connection | None = None,
) -> bool:
    """Ask on Telegram before ``step``. True only after Go on, then Yes."""
    from whyline.ideas import store

    owned = conn is None
    conn = conn if conn is not None else store.connect()
    try:
        repo = Path(root).name
        text = f"{repo} v{version} is ready to: {step.title}."
        if step.id in ("push", "push_branch"):
            count = _commits_ahead(Path(root))
            if count is not None:
                text = f"{text[:-1]} ({count} commits)."
        opened = _open_request(conn, {
            "repo": repo, "version": version, "step": step.id, "title": step.title,
            "stage": "first",
        })
        if opened is None:
            return False
        created, chats = opened
        _queue(conn, created.id, chats, text, "first", ("go", "stop"), _LABELS)
        return _wait(conn, created.id, wait_minutes=wait_minutes, clock=clock, poll=poll)
    finally:
        if owned:
            conn.close()


def confirm_notes(
    root: Path,
    version: str,
    path: Path,
    *,
    wait_minutes: int = 30,
    clock: Callable[[], datetime] = _utcnow,
    poll: Callable[[], None] = _default_poll,
    conn: sqlite3.Connection | None = None,
) -> bool:
    """Send the release notes and wait for Approve notes."""
    from whyline.ideas import bot, store, waiting

    owned = conn is None
    conn = conn if conn is not None else store.connect()
    try:
        try:
            notes = Path(path).read_text(encoding="utf-8")
        except OSError:
            notes = ""
        repo = Path(root).name
        opened = _open_request(conn, {
            "repo": repo, "version": version, "step": "notes", "stage": "notes",
        })
        if opened is None:
            return False
        created, chats = opened
        heading = f"{repo} v{version} release notes:"
        names = ("approve", "stop")
        safe = waiting.safe_text(notes, lines=len(notes.splitlines()) + 1, limit=len(notes) + 1)
        body = f"{heading}\n\n{safe}"
        if len(body) <= bot._MESSAGE_LIMIT:
            _queue(conn, created.id, chats, body, "notes", names, _LABELS)
        else:
            _queue(conn, created.id, chats, heading, "notes", names, _LABELS,
                   document_path=str(_safe_file(Path(path), safe)))
        return _wait(conn, created.id, wait_minutes=wait_minutes, clock=clock, poll=poll)
    finally:
        if owned:
            conn.close()


def _safe_file(path: Path, safe: str) -> Path:
    """The notes with secrets hidden, as a file Telegram can carry."""
    from whyline.ideas import paths

    folder = paths.home() / "goahead"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / Path(path).name
    target.write_text(safe + "\n", encoding="utf-8")
    return target


# --- taps -----------------------------------------------------------------------


def handle_tap(conn: sqlite3.Connection, data: str, chat_id: int):
    """The reply to a ``go:<name>:<request>:<code>`` tap: text, or ``(text, buttons)``."""
    from whyline.ideas import confirm, requests

    parts = data.split(":")
    if len(parts) != 4 or not parts[2].isdigit() or parts[1] not in _TAP_NAMES:
        return OUT_OF_DATE
    _, name, request_s, code = parts
    request_id = int(request_s)
    row = conn.execute("SELECT * FROM requests WHERE id = ?", (request_id,)).fetchone()
    if row is None or row["action"] != ACTION or row["state"] != "waiting_tap":
        return OUT_OF_DATE
    args = _args(row)
    stage = str(args.get("stage", ""))
    if not confirm.consume(
        conn, code, scope="goahead", subject=f"goahead:{request_id}:{stage}:{name}",
        actor=str(chat_id),
    ):
        return OUT_OF_DATE
    if name == "stop":
        with _txn(conn):
            requests._move(conn, requests._require(conn, request_id), "cancelled")
        return STOPPED
    if name == "go":
        text = f"{args.get('title', 'This step')} for v{args.get('version', '')}? This can't be undone."
        verb = _verb(str(args.get("step", "")))
        labels = {"yes": f"Yes, {verb}", "stop": "Stop"}
        buttons = _buttons(conn, request_id, "second", ("yes", "stop"), chat_id, labels)
        with _txn(conn):
            _set_args(conn, request_id, stage="second")
        return text, buttons
    if name == "yes" and (stage == "pr_merge" or args.get("verb") == "merge"):
        from whyline import merge as merge_mod
        from whyline.release.pullrequest import PullRequestError

        wt = Path(str(args.get("root", "")))
        pr_number = int(args["pr_number"])
        project = merge_mod.project_root(wt)
        worktree = wt if wt.resolve() != project.resolve() else None
        try:
            result = merge_mod.merge_plan(project, worktree, pr_number)
        except PullRequestError as err:
            return str(err)
        with _txn(conn):
            current = requests._require(conn, request_id)
            requests._move(conn, current, "queued", confirmed_at=_now())
        return result.format_summary()
    # yes (second card) or approve (notes): the answer the release is waiting for
    with _txn(conn):
        current = requests._require(conn, request_id)
        requests._move(conn, current, "queued", confirmed_at=_now())
    return "Going ahead." if name == "yes" else "Notes approved."
