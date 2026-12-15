"""The RAAID fix run's state, its lock, which items a run takes, and one run start to end."""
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

from whyline.raaid import fix, guard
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


@dataclass
class Deps:
    """What a run touches outside itself; tests pass fakes, None means the real thing."""
    run: Callable | None = None
    popen: Callable | None = None
    clock: object = None
    sdlc: object = None
    pid_alive: Callable[[int], bool] = _pid_alive
    relay_running: object = False
    queue_running: object = False
    notify: Callable | None = None  # notify(root, state), RFX-9


def _log(root: Path | str, line: str) -> None:
    file = fix_dir(root) / "runs.log"
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        with open(file, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} {line}\n")
    except OSError:
        pass


def _mark(root: Path | str, ids, status: str, reason: str = "", store=None) -> None:
    store = store or _store()
    for item_id in ids:
        if reason:
            store.set_fix(Path(root), item_id, status=status, reason=reason)
        else:
            store.set_fix(Path(root), item_id, status=status)


def _fail(root: Path | str, state: RunState, reason: str, store=None) -> RunState:
    _mark(root, state.items, "fix_failed", reason, store=store)
    state.stage, state.reason = "failed", reason
    save(root, state)
    _log(root, f"{state.run_id} failed: {reason}")
    return state


def _default_branch(root: Path) -> str:
    from whyline import worktrees
    return worktrees._default_branch(root).removeprefix("origin/")


def _git(run, worktree: str, *args: str) -> str:
    done = run(["git", "-C", worktree, *args], capture_output=True, text=True, check=False)
    return (done.stdout or "").strip() if done.returncode == 0 else ""


def run_once(root: Path | str, *, deps: Deps | None = None, now: datetime | None = None) -> RunState:
    root = Path(root)
    deps = deps or Deps()
    now = now or datetime.now(timezone.utc)
    run = deps.run or subprocess.run
    try:
        settings = raaid_settings.load(root)
    except raaid_settings.SettingsError as exc:
        _log(root, f"skipped: {exc}")
        return RunState(stage="done", reason=str(exc))
    why = skip_reason(root, settings, run=run, pid_alive=deps.pid_alive,
                      relay_running=deps.relay_running, queue_running=deps.queue_running)
    if why:
        _log(root, f"skipped: {why}")
        return RunState(stage="done", reason=why)
    try:
        acquire(root, pid_alive=deps.pid_alive)
    except FixBusy as exc:
        _log(root, f"skipped: {exc}")
        return RunState(stage="done", reason=str(exc))
    state = RunState()
    try:
        items = choose(root, settings)
        state = new_run(items, now=now)
        if not items:
            state.stage, state.reason = "done", "Nothing ticked"
            save(root, state)
            _log(root, f"{state.run_id} done: Nothing ticked")
            return state
        save(root, state)
        _log(root, f"{state.run_id} planning {', '.join(state.items)}")
        try:
            return _run_items(root, state, items, settings, deps, run, now)
        except Exception as exc:
            _fail(root, state, f"The fix run crashed: {exc}")
            raise
    finally:
        release(root)


def _run_items(root: Path, state: RunState, items, settings, deps: Deps, run, now) -> RunState:
    planned = fix.write_plan(root, items, today=now, sdlc=deps.sdlc, settings=settings)
    state.set = planned.set_slug
    if planned.error:
        return _fail(root, state, planned.error)
    state.plan = fix._plan_name(planned.plan_path)
    state.stage = "fixing"
    _mark(root, state.items, "fixing")
    save(root, state)
    result = fix.run_fix(root, planned.plan_path, popen=deps.popen, clock=deps.clock,
                         settings=settings, run=run)
    state.branch, state.worktree = result.branch, result.worktree
    if result.state != "done":
        why = result.reason or f"The relay {result.state}"
        return _fail(root, state, why)  # the worktree stays for the user to look at
    state.stage = "checking"
    save(root, state)
    base = _git(run, state.worktree, "merge-base", f"origin/{_default_branch(root)}", "HEAD")
    head = _git(run, state.worktree, "rev-parse", "HEAD")
    refusals = guard.check(state.worktree, base, items, settings)
    if refusals:
        return _fail(root, state, "; ".join(refusals))
    state.base_sha, state.head_sha, state.stage = base, head, "fix_ready"
    _mark(root, state.items, "fix_ready")
    save(root, state)
    _log(root, f"{state.run_id} fix_ready {head}")
    if deps.notify:
        deps.notify(root, state)
    return state


def reap(root: Path | str, *, pid_alive: Callable[[int], bool] = _pid_alive) -> bool:
    """Fail a run whose process is gone. It is never restarted."""
    state = load(root)
    if state is None or state.stage not in _RUNNING:
        return False
    if state.pid > 0 and pid_alive(state.pid):
        return False
    _fail(root, state, "stopped: whyline was not running")
    return True


def refresh(root: Path | str, *, run=None, store=None, pullrequest=None) -> None:
    """Settle a run in pr_open from its pull request: merged closes the items as Fixed."""
    root = Path(root)
    state = load(root)
    if state is None or state.stage != "pr_open" or not state.pr:
        return
    if pullrequest is None:
        from whyline.release import pullrequest
    number, url = state.pr.get("number"), state.pr.get("url", "")
    found = pullrequest.state(root, number, run=run or subprocess.run)
    if found == "merged":
        store = store or _store()
        for item_id in state.items:
            store.close(root, item_id, outcome="Fixed",
                        reason=f"Merged in pull request #{number} ({url})", by="whyline")
        state.stage, state.reason = "done", ""
        save(root, state)
        _log(root, f"{state.run_id} merged: pull request #{number}")
    elif found == "closed":
        _fail(root, state, "The pull request was closed without merging", store=store)


__all__ = ["refresh", "RunState", "FixBusy", "Deps", "STAGES", "new_run", "load", "save", "active",
           "skip_reason", "choose", "acquire", "release", "state_path", "fix_dir",
           "run_once", "reap"]
