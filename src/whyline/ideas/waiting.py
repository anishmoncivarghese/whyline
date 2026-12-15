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
QUEUE_HELD = "queue_held"
QUEUE_GOAHEAD = "queue_goahead"
QUEUE_FINISHED = "queue_finished"
FIX_READY = "fix_ready"
# Queue cards follow the existing on/off setting of the card they sit beside.
_SETTING = {QUEUE_HELD: RELAY_STOPPED, QUEUE_GOAHEAD: RELEASE_STOPPED,
            QUEUE_FINISHED: RELAY_FINISHED}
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


def _queue_load(root: Path):
    from whyline.queue import state as queue_state

    return queue_state.load(root)


def _queue_stem(plan: str) -> str:
    name = Path(plan).name
    return name[: -len(".plan.md")] if name.endswith(".plan.md") else Path(name).stem


def _queue(repo: str, root: Path, queue, clock: Callable | None = None) -> list[Waiting]:
    """The cards a repo's queue file asks for: held, waiting for a go-ahead, finished."""
    from datetime import datetime

    from whyline.queue import goahead, runner
    from whyline.queue import state as queue_state

    if queue is None or not queue.items:
        return []
    found: list[Waiting] = []
    if queue.finished:
        if all(item.state in ("done", "skipped") for item in queue.items):
            try:
                ended = datetime.fromisoformat(queue.finished)
            except ValueError:
                return found
            found.append(Waiting(
                repo=repo, root=root, kind=QUEUE_FINISHED,
                key=f"{queue.started}|{queue.finished}",
                text=runner._summary(queue, ended), buttons=(),
            ))
        return found
    item = queue_state.current(queue)
    if item is None:
        return found
    if item.state == "held":
        behind = sum(1 for other in queue.items if other.state == "waiting")
        found.append(Waiting(
            repo=repo, root=root, kind=QUEUE_HELD,
            key=f"{item.plan}|{item.stage}|{item.hold_reason}",
            text=(f"{repo} queue is holding at {_queue_stem(item.plan)}: {item.hold_reason}. "
                  f"{behind} plans are waiting behind this."),
            buttons=("queue_resume",),
        ))
    elif item.state == "waiting-for-you":
        ask = goahead.saved_ask(queue)
        if ask is not None and ask.ready_ok and ask.plan == item.plan:
            key = f"{ask.version}|{ask.commit}"
            found.append(Waiting(
                repo=repo, root=root, kind=QUEUE_GOAHEAD, key=key, text=ask.text,
                buttons=("queue_publish", "queue_hold"),
            ))
            due = goahead.reminder_due(queue, **({"clock": clock} if clock else {}))
            if due or ask.reminded:
                found.append(Waiting(
                    repo=repo, root=root, kind=QUEUE_GOAHEAD, key=f"{key}|reminder",
                    text=f"Still waiting: {ask.text}",
                    buttons=("queue_publish", "queue_hold"),
                ))
    return found


def _fix_load(root: Path):
    from whyline.raaid import fixrun

    return fixrun.load(root)


def _fix_items(root: Path, ids: list[str]) -> list:
    """The run's items with their titles when the RAAID store can be read, else the ids."""
    try:
        from whyline.raaid import fixrun

        known = {getattr(i, "id", ""): i for i in fixrun._store().load(root)}
    except Exception:  # noqa: BLE001
        known = {}
    return [known.get(item_id, item_id) for item_id in ids]


def _fix_ready(repo: str, root: Path, run) -> Waiting | None:
    """The card for a fix run waiting on Approve, Ask for changes or Discard."""
    from whyline.raaid import changes

    if run is None or run.stage != "fix_ready":
        return None
    text = f"Fix ready: {run.plan} \u00b7 {len(run.items)} items"
    detail = changes.summary(run.worktree, run.base_sha, run.head_sha,
                             _fix_items(root, run.items))
    if detail:
        text += "\n" + detail
    return Waiting(
        repo=repo, root=root, kind=FIX_READY, key=f"{run.run_id}|{run.head_sha}",
        text=text, buttons=("fix_approve", "fix_changes", "fix_discard"),
    )


def scan(
    repos: list[tuple[str, Path]],
    *,
    relay_state: Callable = _relay_state,
    relay_live: Callable = _relay_live,
    release_state: Callable = release_state.load,
    pid_alive: Callable[[int], bool] = _pid_alive,
    plan_tasks: Callable = _plan_tasks,
    queue_state: Callable = _queue_load,
    fix_state: Callable = _fix_load,
    clock: Callable | None = None,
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
            pass
        try:
            ready = _fix_ready(repo, root, fix_state(root))
            if ready is not None:
                found.append(ready)
        except Exception:  # noqa: BLE001
            pass
        try:  # the queue card follows the stop's own card
            found.extend(_queue(repo, root, queue_state(root), clock))
        except Exception:  # noqa: BLE001
            continue
    return found


# --- cards --------------------------------------------------------------------

_MASK = "\u2022\u2022\u2022"
_DONE = "\nDone \u2713"
_LABELS = {"why": "Why", "rerun": "Rerun", "resume": "Resume", "queue_resume": "Resume",
           "queue_publish": "Publish", "queue_hold": "Hold", "queue_yes": "Yes, publish",
           "fix_approve": "Approve", "fix_changes": "Ask for changes",
           "fix_discard": "Discard"}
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


def safe_text(text: str, *, lines: int = 20, rules=None, limit: int | None = None) -> str:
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
    cut = bot._MESSAGE_LIMIT - len(_DONE) if limit is None else limit
    return "\n".join(kept[: max(lines, 0)])[:cut]


def kind_enabled(conn: sqlite3.Connection) -> Callable[[str], bool]:
    """Every kind is on unless the ``waiting_cards_off`` setting lists it."""
    row = conn.execute("SELECT value FROM kv WHERE key = ?", (_OFF_KEY,)).fetchone()
    off = {part.strip() for part in (row["value"] if row else "").split(",")}
    return lambda kind: kind not in off


KINDS = (RELEASE_STOPPED, RELAY_STOPPED, RELAY_FINISHED, FIX_READY)


def settings(conn: sqlite3.Connection) -> dict[str, bool]:
    enabled = kind_enabled(conn)
    return {kind: enabled(kind) for kind in KINDS}


def set_enabled(conn: sqlite3.Connection, kind: str, on: bool) -> None:
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}; use one of {', '.join(KINDS)}")
    current = settings(conn)
    current[kind] = bool(on)
    off = ",".join(name for name in KINDS if not current[name])
    conn.execute(
        """
        INSERT INTO kv (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (_OFF_KEY, off),
    )


def open_cards(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM waiting_cards WHERE state = 'open' ORDER BY id"
    ).fetchall()


def card_text(conn: sqlite3.Connection, row) -> str:
    """First line of the card as sent, or the key when its outbox row is gone."""
    found = None
    if row["message_id"] is not None:
        found = conn.execute(
            "SELECT text FROM outbox WHERE id = ?", (row["message_id"],)
        ).fetchone()
    text = (found["text"] if found else "") or row["key"]
    return text.strip().splitlines()[0] if text.strip() else row["key"]


def age(row, now: datetime | None = None) -> str:
    try:
        made = datetime.strptime(row["created"], "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        return "?"
    seconds = int(((now or datetime.now(timezone.utc)) - made).total_seconds())
    if seconds < 3600:
        return f"{max(seconds, 0) // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


def last_card(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT MAX(created) AS at FROM waiting_cards").fetchone()
    return row["at"] if row else None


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
            if enabled(_SETTING.get(item.kind, item.kind)):
                _send(conn, item, chats)
    live = {(item.repo, item.kind, item.key) for item in items}
    for row in conn.execute(
        "SELECT * FROM waiting_cards WHERE state = 'open'"
    ).fetchall():
        if (row["repo"], row["kind"], row["key"]) not in live:
            _clear(conn, row)


# --- Why and Ask taps (read-only) ---------------------------------------------

OUT_OF_DATE = "This card is out of date."
WHY_HELP = "Tap Why on a waiting card to see why it stopped."
_LOG_LINES = 20


def is_tap(data: str | None) -> bool:
    return bool(data) and data.startswith("wt:")


def _call_release_cli(call: Callable) -> str:
    """Run a ``whyline release`` command function and return what it printed."""
    import contextlib
    import io

    from whyline.release import cli as release_cli

    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = call(release_cli)
    if code == release_cli.EXIT_OK:
        return out.getvalue().strip()
    return err.getvalue().strip() or out.getvalue().strip() or "That did not work."


def release_why(root: Path) -> str:
    """The text ``whyline release why`` prints."""
    return _call_release_cli(lambda cli: cli._why(None, root, None))


def release_ask(root: Path) -> str:
    """The answer ``whyline release ask`` prints."""
    return _call_release_cli(lambda cli: cli._ask_agent(None, root, None))


def relay_why(root: Path) -> str:
    """The relay's pause line, then the last lines of its log."""
    from whyline_relay import state as relay_state
    from whyline_relay import status

    line = status.pause_line(status.pause_state(root)) or "The relay is not paused."
    saved = relay_state.load(root)
    tail = ""
    if saved is not None and saved.log_path:
        try:
            lines = Path(saved.log_path).read_text(
                encoding="utf-8", errors="replace").splitlines()
            tail = "\n".join(lines[-_LOG_LINES:])
        except OSError:
            tail = ""
    return line + ("\n\n" + tail if tail else "")


def relay_ask(root: Path, question: str) -> str:
    from whyline.relaychat import ask

    return ask.ask(root, question).text


def _audited(conn: sqlite3.Connection, chat_id: int, action: str, args: dict,
             work: Callable[[], str], lines: int = 20,
             refusal: type[Exception] | None = None) -> str:
    """Record one request, run ``work`` and send its text through ``safe_text``."""
    import os

    from whyline.ideas import requests, store

    created = requests.create(
        conn, channel="telegram", actor=str(chat_id), chat_id=chat_id,
        action=action, args=args, proposed_by="keyword",
    )
    if created.state == "waiting_tap":  # the card tap was the approval
        with store._txn(conn):
            requests._move(conn, requests._require(conn, created.id), "queued",
                           confirmed_at=store._now())
    elif created.state != "queued":
        return created.error or "That is turned off in the console."
    with store._txn(conn):
        requests._move(conn, requests._require(conn, created.id), "running",
                       started_at=store._now(), pid=os.getpid())
    try:
        text = safe_text(work(), lines=lines)
    except Exception as error:  # noqa: BLE001 - a failed lookup is told, not raised
        if refusal is not None and isinstance(error, refusal):  # answered with its reason
            requests.finish(conn, created.id, error=str(error))
            return safe_text(str(error))
        requests.finish(conn, created.id, error=str(error))
        return safe_text(f"That did not work: {error}")
    requests.finish(conn, created.id)
    return text


ALREADY_RUNNING = "Already running (started in the console)."
RERUN_QUESTION = "Tests failed. Rerunning won't fix a real failure. Rerun anyway?"
_TAP_NAMES = ("why", "ask", "resume", "rerun", "rerun_yes", "cancel")
QUEUE_OUT_OF_DATE = "That card is out of date."
_QUEUE_TAPS = ("queue_resume", "queue_publish", "queue_yes", "queue_hold")


def _release_running(root: Path) -> bool:
    saved = release_state.load(root)
    return saved is not None and saved.running and _pid_alive(saved.pid)


def spawn_release(root: Path, argv: list[str]) -> int:
    """Start ``whyline release <argv>`` detached in ``root``, like a relay launch."""
    import os
    import subprocess
    import sys

    options: dict = {
        "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL, "cwd": str(root),
    }
    if os.name == "nt":
        options["creationflags"] = (
            subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
    else:
        options["start_new_session"] = True
    return subprocess.Popen([sys.executable, "-m", "whyline", "release", *argv],
                            **options).pid


def _resume_relay(conn: sqlite3.Connection, root: Path) -> None:
    from whyline.ideas import watch

    watch.resume_relay(root, None, conn)


def _release_verb(root: Path, verb: str, yes: bool) -> str:
    saved = release_state.load(root)
    argv = [verb, "--confirm-via", "telegram"] + (["--yes"] if yes else [])
    spawn_release(root, argv)
    return f"Resuming v{saved.version}." if saved is not None else "Resuming the release."


def _rerun_question(conn: sqlite3.Connection, row, chat_id: int):
    from whyline.ideas import confirm

    cells = []
    for name, text in (("rerun_yes", "Rerun anyway"), ("cancel", "Cancel")):
        code = confirm.issue(
            conn, scope="waiting", subject=f"waiting:{row['id']}:{row['nonce']}:{name}",
            actor=str(chat_id),
        )
        cells.append({"text": text, "callback_data": f"wt:{name}:{row['id']}:{code}"})
    return RERUN_QUESTION, [cells]


def _tests_failed(root: Path) -> bool:
    saved = release_state.load(root)
    failure = ci_failure.Failure.from_dict(saved.failure) if saved is not None else None
    return failure is not None and failure.cause == ci_failure.TESTS


def _spawn_queue_runner(root: Path) -> None:
    from whyline.queue import cli as queue_cli

    queue_cli._spawn_runner(root)


def _targets(root: Path) -> str:
    from whyline.release import config as release_config

    t = release_config.load(root).targets
    names = [name for name in ("github", "pypi", "npm", "docker", "homebrew") if getattr(t, name)]
    names += [target.name for target in t.custom]
    return ", ".join(names) or "your targets"


def _second_card(conn: sqlite3.Connection, row, chat_id: int, version: str, root: Path):
    from whyline.ideas import confirm

    cells = []
    for name in ("queue_yes", "queue_hold"):
        code = confirm.issue(
            conn, scope="waiting", subject=f"waiting:{row['id']}:{row['nonce']}:{name}",
            actor=str(chat_id),
        )
        cells.append({"text": _LABELS[name], "callback_data": f"wt:{name}:{row['id']}:{code}"})
    return f"Release v{version} to {_targets(root)}? This can't be undone.", [cells]


def _queue_tap(conn: sqlite3.Connection, name: str, row_id: int, code: str, chat_id: int):
    """A queue card's button. The version and commit come from the card's stored key."""
    from whyline.ideas import actions, confirm, setup
    from whyline.queue import goahead, runner
    from whyline.queue.state import QueueError

    row = conn.execute("SELECT * FROM waiting_cards WHERE id = ?", (row_id,)).fetchone()
    expected = QUEUE_HELD if name == "queue_resume" else QUEUE_GOAHEAD
    if row is None or row["state"] != "open" or row["kind"] != expected:
        return QUEUE_OUT_OF_DATE
    path = setup.list_repos(conn).get(row["repo"])
    if not path:
        return QUEUE_OUT_OF_DATE
    root = Path(path)
    try:
        live = _queue(row["repo"], root, _queue_load(root))
    except Exception:  # noqa: BLE001 - an unreadable queue file is an old card
        return QUEUE_OUT_OF_DATE
    if (row["kind"], row["key"]) not in {(item.kind, item.key) for item in live}:
        return QUEUE_OUT_OF_DATE  # the queue has moved past this card
    if not confirm.consume(
        conn, code, scope="waiting",
        subject=f"waiting:{row['id']}:{row['nonce']}:{name}", actor=str(chat_id),
    ):
        return QUEUE_OUT_OF_DATE
    args = {"repo": row["repo"]}
    version, _, rest = row["key"].partition("|")
    commit = rest.split("|")[0]
    if name == "queue_resume":
        def resume_work() -> str:
            done = runner.resume(root)
            _spawn_queue_runner(root)
            return f"{done} The queue is running again."

        return _audited(conn, chat_id, "queue_resume", args, resume_work, refusal=QueueError)
    if name == "queue_publish":
        if not actions.policy(conn)["queue_publish"]["enabled"]:
            return "That is turned off in the console."
        return _second_card(conn, row, chat_id, version, root)
    if name == "queue_yes":
        return _audited(
            conn, chat_id, "queue_publish", {**args, "version": version, "commit": commit},
            lambda: goahead.give(root, version, commit, by="telegram"), refusal=QueueError)
    return _audited(conn, chat_id, "queue_hold", args,
                    lambda: goahead.decline(root), refusal=QueueError)


def handle_tap(conn: sqlite3.Connection, data: str, chat_id: int):
    """The reply to a ``wt:<action>:<row>:<code>`` tap: text, or ``(text, buttons)``."""
    from whyline.ideas import bot, confirm, setup

    parts = data.split(":")
    if len(parts) != 4 or not parts[2].isdigit():
        return OUT_OF_DATE
    _, name, row_s, code = parts
    if name in _QUEUE_TAPS:
        return _queue_tap(conn, name, int(row_s), code, chat_id)
    if name not in _TAP_NAMES:
        return "Not available yet."
    row = conn.execute(
        "SELECT * FROM waiting_cards WHERE id = ?", (int(row_s),)
    ).fetchone()
    if row is None or row["state"] != "open":
        return OUT_OF_DATE
    if not confirm.consume(
        conn, code, scope="waiting",
        subject=f"waiting:{row['id']}:{row['nonce']}:{name}", actor=str(chat_id),
    ):
        return OUT_OF_DATE
    path = setup.list_repos(conn).get(row["repo"])
    if not path:
        return OUT_OF_DATE
    root = Path(path)
    is_release = row["kind"] == RELEASE_STOPPED
    action = f"{'release' if is_release else 'relay'}_{name}"
    args = {"repo": row["repo"]}
    if name == "cancel":
        return "Cancelled."
    if name in ("resume", "rerun", "rerun_yes"):
        if name != "resume" and not is_release:
            return OUT_OF_DATE
        if name == "rerun_yes":
            action = "release_rerun"
        busy = _release_running(root) if is_release else _relay_live(root) is not None
        if busy:
            return ALREADY_RUNNING
        if name == "rerun" and _tests_failed(root):
            return _rerun_question(conn, row, chat_id)
        if not is_release:
            def resume_work() -> str:
                _resume_relay(conn, root)
                return f"Resuming the {row['repo']} relay."

            return _audited(conn, chat_id, action, args, resume_work)
        verb = "resume" if name == "resume" else "rerun"
        return _audited(conn, chat_id, action, args,
                        lambda: _release_verb(root, verb, name == "rerun_yes"))
    if name == "why":
        work = (lambda: release_why(root)) if is_release else (lambda: relay_why(root))
        # The relay's header lines come before its 20 log lines; keep them all.
        return _audited(conn, chat_id, action, args, work,
                        lines=_LOG_LINES + 10 if not is_release else 20)
    if is_release:
        return _audited(conn, chat_id, action, args, lambda: release_ask(root))
    bot._set_open(conn, chat_id,
                  {"kind": "relay_ask", "repo": row["repo"], "root": str(root)})
    return f"What do you want to ask about the {row['repo']} relay?"


def answer_relay_ask(conn: sqlite3.Connection, chat_id: int, question: dict, text: str) -> str:
    """The chat's next message is the question; answer it with the relay chat."""
    root = str(question.get("root") or "")
    asked = text.strip()
    if not asked or not root:
        return OUT_OF_DATE
    return _audited(conn, chat_id, "relay_ask",
                    {"repo": question.get("repo"), "question": asked},
                    lambda: relay_ask(Path(root), asked))
