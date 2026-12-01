"""The queue's bring-in and relay stages; each returns an Outcome the runner acts on."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from whyline.console import relay_ops
from whyline.queue.state import Item
from whyline.release import config as release_config
from whyline.release import ready as release_ready
from whyline.release import source as release_source
from whyline.release import state as release_state
from whyline.release.config import ReleaseConfig


@dataclass(frozen=True)
class Outcome:
    ok: bool
    hold: str = ""
    detail: str = ""


def _hold(text: str) -> Outcome:
    return Outcome(False, hold=text)


def _plan_path(root: Path, item: Item) -> Path:
    return root / item.plan


def bring_in(root: Path, cfg: ReleaseConfig, item: Item, *, run, fetch) -> Outcome:
    from whyline.release.github import StepError
    from whyline_relay import plan as relay_plan

    root = Path(root)
    res = release_ready._git(run, root, "status", "--porcelain")
    if getattr(res, "returncode", 1) != 0:
        return _hold(release_ready._short(getattr(res, "stderr", "")) or "git status failed")
    pending = [p.as_posix() for p in release_config.pending(root)]
    dirty = [p for p in release_ready._dirty_paths(getattr(res, "stdout", "") or "")
             if not release_ready._is_pending(p, pending)]
    if dirty:
        return _hold("Commit or stash these first: " + ", ".join(dirty))
    plan = _plan_path(root, item)
    try:
        branch = cfg.branch
        release_source.merge_main(
            root, cfg, f"merge: bring {branch} in before {plan.name}", run=run, fetch=fetch)
    except StepError as exc:
        return _hold(str(exc))
    except RuntimeError as exc:
        return _hold(str(exc))
    if not plan.is_file():
        return _hold(f"{item.plan} is missing after bringing in {branch}")
    try:
        tasks = relay_plan.parse(plan.read_text(encoding="utf-8"))
    except relay_plan.PlanError as exc:
        return _hold(str(exc))
    if not any(not task.checked for task in tasks):
        return Outcome(True, detail="nothing left")
    return Outcome(True)


def _head(root: Path) -> str:
    res = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True)
    return res.stdout.strip() if res.returncode == 0 else ""


def start_relay(root: Path, item: Item, *, launch: Callable | None = None,
                checks: Callable | None = None) -> Outcome:
    root = Path(root)
    if launch is None:
        from whyline.ideas.run import launch
    plan = _plan_path(root, item)
    relay_ops.select_plan(root, plan)
    lines = (checks or relay_ops.run_checks)(root, plan)
    failed = next((line for line in lines if line.status == "FAIL"), None)
    if failed is not None:
        return _hold(failed.message)
    item.base_commit = _head(root)
    launch(relay_ops.start_args(root, plan), root=root)
    return Outcome(True)


def relay_outcome(root: Path, item: Item, *, live: Callable | None = None,
                  paused: Callable | None = None,
                  plan_tasks: Callable | None = None) -> Outcome | None:
    from whyline_relay import plan as relay_plan, running, status

    root = Path(root)
    if (live or running.live)(root) is not None:
        return None
    path = _plan_path(root, item)
    if plan_tasks is None:
        def plan_tasks(p):
            return relay_plan.parse(p.read_text(encoding="utf-8"))
    try:
        tasks = plan_tasks(path)
    except (OSError, relay_plan.PlanError) as exc:
        return _hold(f"{item.plan} cannot be read: {exc}")
    left = [task for task in tasks if not task.checked]
    if not left:
        return Outcome(True)
    state = (paused or status.pause_state)(root)
    line = status.pause_line(state) if state is not None else None
    return _hold(line or f"The relay stopped at {left[0].task_id} with {len(left)} tasks left")


def release(root: Path, cfg: ReleaseConfig, item: Item, *, run_auto: Callable | None = None) -> Outcome:
    from whyline.release import engine

    root = Path(root)
    saved = release_state.load(root)
    if saved is not None and (saved.failed_id or "You stopped before" in saved.reason):
        return _hold(f"The release of v{saved.version} is stopped; "
                     "resume it, then resume the queue")
    if run_auto is None:
        from whyline.release.cli import run_auto
    result = run_auto(root, cfg, bump=item.bump, say=lambda text: None)
    version = getattr(result, "version", "")
    if version:
        item.version = version  # kept on a hold too: release_done needs it after a hand finish
    if result.status != engine.DONE:
        return _hold(result.message or f"The release {result.status}")
    return Outcome(True)


def release_done(root: Path, item: Item, *, run: Callable | None = None) -> bool:
    root = Path(root)
    if release_state.load(root) is not None or not item.version:
        return False
    res = release_ready._git(run or release_ready.default_run, root,
                             "ls-remote", "--tags", "origin", f"refs/tags/v{item.version}")
    return getattr(res, "returncode", 1) == 0 and bool((getattr(res, "stdout", "") or "").strip())
