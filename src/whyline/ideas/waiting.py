"""Find what is waiting on the user: stopped releases and stopped or finished relays."""

from __future__ import annotations

from dataclasses import dataclass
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
