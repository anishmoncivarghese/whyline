"""The queue runner: one stage at a time, saved after each, never skipping ahead.

A stage process (``whyline queue stage <name>``) answers through its exit code and
its last output line: 0 is done (the line is a detail such as ``nothing left``), 3 means
still waiting (the relay is running, or the go-ahead is not given yet), and anything else is a
hold whose reason is the line.
"""

from __future__ import annotations

import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from whyline.gitdir import git_dir
from whyline.queue import edit, goahead, state, stages
from whyline.queue.state import Item, Queue, QueueError
from whyline.release import state as release_state

POLL_SECONDS = 20
EXIT_WAIT = 3
BRING_IN, RELAY, GO_AHEAD, RELEASE, INSTALL_CHECK = (
    "bring-in", "relay", "go-ahead", "release", "install-check")
HOLD_NOW = "hold_now"
IN_STAGE = "in_stage"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _stage_list(queue: Queue, item: Item) -> list[str]:
    names = [BRING_IN, RELAY]
    if item.after == "release":
        if edit.asks(queue, item):
            names.append(GO_AHEAD)
        names += [RELEASE, INSTALL_CHECK]
    return names


def _next_stage(queue: Queue, item: Item, name: str) -> str:
    names = _stage_list(queue, item)
    if name not in names:
        return names[0]
    index = names.index(name) + 1
    return names[index] if index < len(names) else ""


def _one_line(text: str) -> str:
    return " ".join(str(text).split()) or "The queue stopped unexpectedly"


def _duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60:02d}s"
    return f"{seconds // 3600}h {seconds % 3600 // 60:02d}m"


def _summary(queue: Queue, now: datetime) -> str:
    done = [item for item in queue.items if item.state == "done"]
    released = [item for item in done if item.after == "release"]
    versions = ", ".join(f"v{item.version}" for item in released if item.version) or "none"
    try:
        spent = (now - datetime.fromisoformat(queue.started)).total_seconds()
    except ValueError:
        spent = 0
    return (f"Queue finished: {len(done)} plans, {len(released)} releases "
            f"({versions}), {_duration(spent)}.")


def _finish(root: Path, queue: Queue, now: datetime) -> str:
    queue.finished = _iso(now)
    queue.hold_after_current = False
    queue.extra.pop(HOLD_NOW, None)
    state.save(root, queue)
    state.log(root, _summary(queue, now))
    return "finished"


def _find(queue: Queue, plan: str) -> Item | None:
    return next((item for item in queue.items if item.plan == plan), None)


def _set_held(root: Path, queue: Queue, item: Item, reason: str, stage: str) -> str:
    item.state = "held"
    item.hold_reason = reason
    item.stage = stage
    item.extra[IN_STAGE] = False
    queue.extra.pop(HOLD_NOW, None)
    state.save(root, queue)
    state.log(root, f"Held {item.plan} at {stage or BRING_IN}: {reason}")
    return "held"


def step(root: Path | str, *, stage_fn: Callable, clock: Callable[[], datetime] = _now) -> str:
    """Do one stage for the current item and save; ``continue``, ``wait``, ``held`` or ``finished``.

    ``stage_fn(name, root, item)`` returns a ``stages.Outcome``, or ``None`` while the
    stage is still waiting. It may save the queue file; the file is read again afterwards.
    """
    root = Path(root)
    queue = state.load(root)
    if queue is None:
        raise QueueError("There is no queue to run.")
    if queue.finished:
        return "finished"
    item = state.current(queue)
    now = clock()
    if item is None:
        return _finish(root, queue, now)
    if item.state == "held":
        return "held"
    if not queue.started:
        queue.started = _iso(now)
    name = item.stage or BRING_IN
    if (name == RELEASE and item.version
            and stages.release_done(root, item)):
        name = item.stage = INSTALL_CHECK
    if not item.started:
        item.started = _iso(now)
    if item.state != "waiting-for-you":
        item.state = "releasing" if name == RELEASE else "running"
    item.stage = name
    item.extra[IN_STAGE] = True
    fresh = item.extra.get("logged") != name
    item.extra["logged"] = name
    state.save(root, queue)
    if fresh:
        state.log(root, f"Started {name} for {item.plan}")

    if name == RELEASE:
        refused = goahead.release_refused(root, queue, item)
        if refused is not None:
            return _set_held(root, queue, item, refused.hold, GO_AHEAD)
    outcome = stage_fn(name, root, item)

    queue = state.load(root)
    if queue is None:
        return "finished"
    item = _find(queue, item.plan)
    if item is None:
        raise QueueError(f"{name} removed the plan from the queue.")
    item.extra[IN_STAGE] = False
    hold_now = bool(queue.extra.get(HOLD_NOW))
    if outcome is not None and not outcome.ok:
        return _set_held(root, queue, item, outcome.hold or f"{name} failed", name)

    if outcome is None:
        if hold_now:
            return _set_held(root, queue, item, "You asked to hold", name)
        state.save(root, queue)
        return "wait"

    item.extra.pop("logged", None)
    if item.state == "waiting-for-you":
        item.state = "running"
    state.log(root, f"Finished {name} for {item.plan}")
    following = _next_stage(queue, item, name)
    if name == BRING_IN and outcome.detail == "nothing left":
        following = _next_stage(queue, item, RELAY)
    if not following:
        item.state = "done"
        item.stage = ""
        item.finished = _iso(clock())
        queue.extra.pop(HOLD_NOW, None)
        upcoming = state.current(queue)
        if upcoming is None:
            return _finish(root, queue, clock())
        if queue.hold_after_current or hold_now:
            reason = (f"You asked to hold after {item.plan}"
                      if queue.hold_after_current else "You asked to hold")
            queue.hold_after_current = False
            return _set_held(root, queue, upcoming, reason, "")
        state.save(root, queue)
        return "continue"
    item.stage = following
    if hold_now:
        return _set_held(root, queue, item, "You asked to hold", following)
    state.save(root, queue)
    return "continue"


def subprocess_spawn(argv: list[str], cwd: Path):
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True)


def _last_line(text: object) -> str:
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    return lines[-1] if lines else ""


def _process_stage_fn(spawn: Callable) -> Callable:
    def run_stage(name: str, root: Path, item: Item):
        argv = [sys.executable, "-m", "whyline", "queue", "stage", name]
        result = spawn(argv, root)
        code = getattr(result, "returncode", 1)
        line = _last_line(getattr(result, "stdout", ""))
        if code == 0:
            return stages.Outcome(True, detail=line)
        if code == EXIT_WAIT:
            return None
        reason = line or _last_line(getattr(result, "stderr", ""))
        return stages.Outcome(
            False, hold=reason or f"The {name} stage stopped unexpectedly (exit {code})")

    return run_stage


def _hold_current(root: Path, reason: str) -> None:
    queue = state.load(root)
    item = state.current(queue) if queue is not None else None
    if item is not None:
        _set_held(root, queue, item, reason, item.stage)


def run(root: Path | str, *, spawn: Callable = subprocess_spawn, sleep: Callable[[float], None],
        pid_alive: Callable[[int], bool] = state._pid_alive,
        clock: Callable[[], datetime] = _now) -> str:
    """Take the lock and run stages until the queue is held or finished."""
    import os

    root = Path(root)
    state.acquire(root, pid_alive=pid_alive)
    result = "finished"
    try:
        try:
            queue = state.load(root)
            if queue is not None:
                queue.pid = os.getpid()
                state.save(root, queue)
            stage_fn = _process_stage_fn(spawn)
            while True:
                result = step(root, stage_fn=stage_fn, clock=clock)
                if result == "wait":
                    sleep(POLL_SECONDS)
                elif result != "continue":
                    break
        except Exception as exc:  # the queue must hold, never die silently
            reason = _one_line(exc)
            state.log(root, f"The runner failed: {reason}")
            result = "held"
            try:
                _hold_current(root, reason)
            except Exception as inner:
                state.log(root, f"The hold could not be saved: {_one_line(inner)}")
    finally:
        state.release(root)
    return result


def _current(root: Path, *, need_item: bool = True) -> tuple[Queue, Item | None]:
    queue = state.load(root)
    if queue is None or queue.finished:
        raise QueueError("There is no queue running.")
    item = state.current(queue)
    if item is None and need_item:
        raise QueueError("The queue has no plan left to run.")
    return queue, item


def resume(root: Path | str) -> str:
    root = Path(root)
    queue, item = _current(root)
    if state.running(root):
        raise QueueError("The queue is still running; hold it first.")
    if (git_dir(root) / "MERGE_HEAD").exists():
        raise QueueError("A merge is in progress. Finish or abort it, then resume.")
    stage = item.stage or BRING_IN
    if stage == RELAY and item.base_commit:
        outcome = stages.relay_outcome(root, item)
        if outcome is not None and not outcome.ok:
            raise QueueError(outcome.hold)
    if stage == RELEASE:
        saved = release_state.load(root)
        if saved is not None and (saved.failed_id or "You stopped before" in saved.reason):
            raise QueueError(
                f"The release of v{saved.version} is stopped; resume it, then resume the queue")
        if stages.release_done(root, item):
            stage = INSTALL_CHECK
    if stage != (item.stage or BRING_IN):
        item.stage = stage
    item.state = "running" if item.started else "waiting"
    item.hold_reason = ""
    item.extra[IN_STAGE] = False
    item.extra.pop("logged", None)
    queue.extra.pop(HOLD_NOW, None)
    state.save(root, queue)
    state.log(root, f"Resumed {item.plan} at {stage}")
    return f"Resumed {item.plan} at {stage}."


def skip(root: Path | str, *, run: Callable = subprocess.run,
         clock: Callable[[], datetime] = _now) -> str:
    root = Path(root)
    queue, item = _current(root)
    if state.running(root):
        raise QueueError("The queue is still running; hold it first.")
    if item.base_commit:
        res = run(["git", "rev-list", "--count", f"{item.base_commit}..HEAD"],
                  cwd=root, capture_output=True, text=True)
        count = (getattr(res, "stdout", "") or "").strip()
        if getattr(res, "returncode", 1) != 0 or count != "0":
            raise QueueError(
                f"{item.plan} has commits; later plans may build on them. "
                "Stop the queue or fix and resume.")
    item.state = "skipped"
    item.finished = _iso(clock())
    item.hold_reason = ""
    item.extra[IN_STAGE] = False
    queue.extra.pop(HOLD_NOW, None)
    state.save(root, queue)
    state.log(root, f"Skipped {item.plan}")
    return f"Skipped {item.plan}."


def stop(root: Path | str, *, clock: Callable[[], datetime] = _now) -> str:
    root = Path(root)
    queue, item = _current(root, need_item=False)
    if item is not None and item.state == "releasing" and item.extra.get(IN_STAGE):
        raise QueueError(
            f"A release of {item.plan} is running; stopping now could leave it half done. "
            "Hold the queue to stop after it.")
    queue.finished = _iso(clock())
    queue.extra.pop(HOLD_NOW, None)
    state.save(root, queue)
    state.log(root, "Queue stopped; the checkout and any running relay were left alone")
    return "The queue is stopped. The checkout and any running relay were left alone."


def hold(root: Path | str, *, after_current: bool) -> str:
    root = Path(root)
    queue, item = _current(root)
    if after_current:
        queue.hold_after_current = True
        state.save(root, queue)
        return f"The queue will hold after {item.plan}."
    if item.state == "held":
        return f"{item.plan} is already held."
    if item.extra.get(IN_STAGE):
        queue.extra[HOLD_NOW] = True
        state.save(root, queue)
        return "The queue will hold when the running stage ends."
    _set_held(root, queue, item, "You asked to hold", item.stage)
    return f"Held {item.plan}."
