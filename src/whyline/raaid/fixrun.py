"""The RAAID fix run's state, its lock, and which items a run takes."""
from __future__ import annotations

import importlib
import json
import os
import subprocess
import tempfile
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from whyline.raaid import settings as raaid_settings

STAGES = ("planning", "fixing", "checking", "fix_ready", "pr_open", "done", "failed")
_ENDED = ("done", "failed")
_RUNNING = ("planning", "fixing", "checking")
_WAITING = ("fix_ready", "pr_open")
_KINDS = ("issue", "action")


class FixBusy(RuntimeError):
    pass


@dataclass
class RunState:
    run_id: str = ""
    started_at: str = ""
    pid: int = 0
    stage: str = "planning"
    items: list[str] = field(default_factory=list)
    plan: str = ""
    set: str = ""
    branch: str = ""
    worktree: str = ""
    base_sha: str = ""
    head_sha: str = ""
    pr: dict | None = None  # {"number": int, "url": str}
    reason: str = ""


def fix_dir(root: Path | str) -> Path:
    return Path(root) / ".whyline" / "raaid-fix"


def state_path(root: Path | str) -> Path:
    return fix_dir(root) / "state.json"


def _lock_path(root: Path | str) -> Path:
    return fix_dir(root) / "lock"


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def new_run(items, *, pid: int | None = None, now: datetime | None = None) -> RunState:
    """A run starting now; ``items`` is the list ``choose`` returned, fixed from here on."""
    stamp = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    return RunState(run_id=uuid.uuid4().hex[:12], started_at=stamp,
                    pid=os.getpid() if pid is None else pid,
                    items=[i.id for i in items])


def load(root: Path | str) -> RunState | None:
    try:
        data = json.loads(state_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    known = {k: v for k, v in data.items() if k in RunState.__dataclass_fields__}
    try:
        state = RunState(**known)
    except TypeError:
        return None
    if state.stage not in STAGES or not isinstance(state.items, list):
        return None
    return state


def save(root: Path | str, state: RunState) -> None:
    file = state_path(root)
    file.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=file.parent, prefix=".state.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(asdict(state), indent=2) + "\n")
        os.replace(tmp, file)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def active(root: Path | str, *, pid_alive: Callable[[int], bool] = _pid_alive) -> RunState | None:
    """The run that has not ended. A dead pid does not end it: RFX-8 settles that."""
    state = load(root)
    if state is None or state.stage in _ENDED:
        return None
    return state


def _flag(value) -> bool:
    return bool(value()) if callable(value) else bool(value)


def skip_reason(
    root: Path | str,
    settings: raaid_settings.RaaidSettings,
    *,
    run=subprocess.run,
    pid_alive: Callable[[int], bool] = _pid_alive,
    relay_running=False,
    queue_running=False,
) -> str | None:
    """Why a run must not start now, or None. The order is part of the contract."""
    if not settings.fix.on:
        return "Fixing is off"
    ok, why = raaid_settings.fix_available(Path(root), run=run)
    if not ok:
        return why
    current = active(root, pid_alive=pid_alive)
    if current is not None:
        if current.stage in _RUNNING and current.pid > 0 and pid_alive(current.pid):
            return "A fix run is already running"
        if current.stage in _WAITING:
            return f"{current.plan or 'The fix plan'} is waiting for you"
    if _flag(relay_running):
        return "A relay is running here"
    if _flag(queue_running):
        return "The queue is running here"
    return None


def _store():
    return importlib.import_module("whyline.raaid.store")


def choose(root: Path | str, settings: raaid_settings.RaaidSettings) -> list:
    """Open issue and action items ticked Fix it, oldest tick first, at most max_items."""
    wanted = [
        i for i in _store().load(Path(root))
        if getattr(i, "status", "") == "open"
        and getattr(i, "fix_status", "") == "to_fix"
        and getattr(i, "kind", "") in _KINDS
    ]
    wanted.sort(key=lambda i: getattr(i, "ticked_at", "") or "")
    return wanted[: settings.fix.max_items]


def acquire(root: Path | str, *, pid_alive: Callable[[int], bool] = _pid_alive) -> None:
    """Take the fix lock; a dead holder is replaced, a live one raises FixBusy."""
    lock = _lock_path(root)
    lock.parent.mkdir(parents=True, exist_ok=True)
    mine = os.getpid()
    for _ in range(2):
        try:
            descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            holder = _holder(root)
            if holder == mine:
                return
            if holder > 0 and pid_alive(holder):
                raise FixBusy(f"A fix run is already running (process {holder}).") from None
            lock.unlink(missing_ok=True)
            continue
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(f"{mine}\n")
        return
    raise FixBusy("The fix lock could not be taken; try again.")


def _holder(root: Path | str) -> int:
    try:
        return int(_lock_path(root).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0


def release(root: Path | str) -> None:
    _lock_path(root).unlink(missing_ok=True)


__all__ = ["RunState", "FixBusy", "STAGES", "new_run", "load", "save", "active",
           "skip_reason", "choose", "acquire", "release", "state_path", "fix_dir"]
