"""Where a fix plan stands, read live: the relay, the plans folder and the fix run."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from whyline.raaid import fixrun


def _relay(root: Path):
    try:
        from whyline_relay import running, state as relay_state
        saved = relay_state.load(root)
        return saved, bool(running.is_running(root))
    except Exception:
        return None, False


def status(root: Path | str, plan: str, *, relay: Callable | None = None) -> str:
    """The plan's status, or blank with no plan."""
    if not plan:
        return ""
    root = Path(root)
    run = fixrun.load(root)
    if run is not None and run.plan == plan:
        if run.stage == "fix_ready":
            return "Fix ready"
        if run.stage == "pr_open":
            return "Pull request"
        if run.stage == "failed":
            return "Failed"
        if run.stage == "done" and run.pr:
            return "Merged"
    if (root / "plans" / "done" / f"{plan}.plan.md").exists():
        return "Done"
    saved, running = (relay or _relay)(root)
    if saved is not None and getattr(saved, "plan", "") and plan in str(saved.plan):
        if running:
            return "Running"
        if getattr(saved, "paused_reason", ""):
            return "Paused"
    return "Planned"


__all__ = ["status"]
