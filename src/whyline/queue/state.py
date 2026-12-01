"""Queue state, runner lock and log, kept under ``.git/whyline-queue``."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from whyline.gitdir import git_dir
from whyline.ledgerops import redact
from whyline.processes import windows_pid_alive
from whyline.state import atomic_write_json

SCHEMA = 1
LOG_LINES = 2000

STATES = (
    "waiting",
    "running",
    "releasing",
    "waiting-for-you",
    "held",
    "done",
    "skipped",
)


class QueueError(Exception):
    """The queue file could not be used; the message says why."""


class QueueBusy(QueueError):
    """Another live runner holds the lock."""


@dataclass
class Item:
    plan: str
    after: str = "release"
    bump: str = "patch"
    ask: bool = False
    state: str = "waiting"
    stage: str = ""
    version: str = ""
    base_commit: str = ""
    started: str = ""
    finished: str = ""
    hold_reason: str = ""
    extra: dict = field(default_factory=dict, repr=False, compare=False)


@dataclass
class Queue:
    schema: int = SCHEMA
    publish: str = "ask"
    items: list[Item] = field(default_factory=list)
    started: str = ""
    finished: str = ""
    hold_after_current: bool = False
    pid: int = 0
    go_ahead: dict = field(default_factory=dict)
    extra: dict = field(default_factory=dict, repr=False, compare=False)


_ITEM_KEYS = {f.name for f in fields(Item)} - {"extra"}
_QUEUE_KEYS = {f.name for f in fields(Queue)} - {"extra", "items"}


def queue_dir(root: Path | str) -> Path:
    return git_dir(root) / "whyline-queue"


def path(root: Path | str) -> Path:
    return queue_dir(root) / "queue.json"


def _item_from(data: object) -> Item:
    if not isinstance(data, dict) or not isinstance(data.get("plan"), str):
        raise ValueError("an item has no plan")
    known = {k: v for k, v in data.items() if k in _ITEM_KEYS}
    extra = {k: v for k, v in data.items() if k not in _ITEM_KEYS}
    return Item(**known, extra=extra)


def load(root: Path | str) -> Queue | None:
    file = path(root)
    try:
        text = file.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise QueueError(f"The queue file {file} could not be read: {exc}.") from exc
    try:
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("it is not a JSON object")
        schema = data.get("schema", SCHEMA)
        if not isinstance(schema, int) or isinstance(schema, bool):
            raise ValueError("its schema is not a number")
        if schema > SCHEMA:
            raise QueueError(
                f"The queue file {file} was written by a newer whyline "
                f"(schema {schema}, this one reads {SCHEMA}). Upgrade whyline to use it."
            )
        raw_items = data.get("items", [])
        if not isinstance(raw_items, list):
            raise ValueError("its items are not a list")
        items = [_item_from(entry) for entry in raw_items]
        known = {k: v for k, v in data.items() if k in _QUEUE_KEYS}
        extra = {k: v for k, v in data.items() if k not in _QUEUE_KEYS and k != "items"}
        return Queue(**known, items=items, extra=extra)
    except QueueError:
        raise
    except (ValueError, TypeError) as exc:
        raise QueueError(f"The queue file {file} is not readable: {exc}.") from exc


def _item_dict(item: Item) -> dict:
    data = dict(item.extra)
    data.update({k: getattr(item, k) for k in _ITEM_KEYS})
    return data


def save(root: Path | str, queue: Queue) -> None:
    data = dict(queue.extra)
    data.update({k: getattr(queue, k) for k in _QUEUE_KEYS})
    data["items"] = [_item_dict(item) for item in queue.items]
    atomic_write_json(path(root), data)


def current(queue: Queue) -> Item | None:
    for item in queue.items:
        if item.state not in ("done", "skipped"):
            return item
    return None


def active(queue: Queue) -> bool:
    return bool(queue.started) and not queue.finished


def _pid_alive(pid: int) -> bool:
    if not pid or pid < 0:
        return False
    if os.name == "nt":
        return windows_pid_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _lock_path(root: Path | str) -> Path:
    return queue_dir(root) / "runner.lock"


def _read_lock(root: Path | str) -> int:
    try:
        return int(_lock_path(root).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0


def running(root: Path | str, *, pid_alive: Callable[[int], bool] = _pid_alive) -> bool:
    holder = _read_lock(root)
    return holder > 0 and pid_alive(holder)


def acquire(
    root: Path | str, *, pid_alive: Callable[[int], bool] = _pid_alive
) -> None:
    """Take the runner lock; a dead holder is replaced, a live one raises."""
    lock = _lock_path(root)
    lock.parent.mkdir(parents=True, exist_ok=True)
    mine = os.getpid()
    for _ in range(2):
        try:
            descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            holder = _read_lock(root)
            if holder == mine:
                return
            if holder > 0 and pid_alive(holder):
                raise QueueBusy(
                    f"The queue is already running (process {holder})."
                ) from None
            lock.unlink(missing_ok=True)
            continue
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(f"{mine}\n")
        return
    raise QueueBusy("The queue lock could not be taken; try again.")


def release(root: Path | str) -> None:
    _lock_path(root).unlink(missing_ok=True)


def log(root: Path | str, line: str) -> None:
    file = queue_dir(root) / "queue.log"
    file.parent.mkdir(parents=True, exist_ok=True)
    text = redact(line)
    home = str(Path.home())
    if home and home not in ("/", "\\"):
        text = text.replace(home, "~")
    text = " ".join(text.splitlines())
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with file.open("a", encoding="utf-8") as handle:
        handle.write(f"{stamp} {text}\n")
    try:
        lines = file.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return
    if len(lines) > LOG_LINES:
        file.write_text("\n".join(lines[-LOG_LINES:]) + "\n", encoding="utf-8")
