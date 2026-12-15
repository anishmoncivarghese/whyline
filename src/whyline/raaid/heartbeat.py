"""The RAAID part of the heartbeat: for each registered repository, settle fix runs, import GitHub
issues when due, and start a fix run when due. One repository's error never stops the next."""
from __future__ import annotations

import json
import logging
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from whyline.agents import schedule
from whyline.raaid import fixrun, github, settings

log = logging.getLogger(__name__)


def schedule_path(root: Path | str) -> Path:
    return fixrun.fix_dir(root) / "schedule.json"


def _last(root: Path) -> dict[str, datetime]:
    try:
        data = json.loads(schedule_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, datetime] = {}
    for key, value in (data.items() if isinstance(data, dict) else []):
        try:
            out[key] = datetime.fromisoformat(value)
        except (TypeError, ValueError):
            continue
    return out


def _record(root: Path, last: dict[str, datetime], key: str, now: datetime) -> None:
    last[key] = now
    text = json.dumps({k: v.isoformat() for k, v in last.items()}, indent=2) + "\n"
    settings._write_atomic(schedule_path(root), text)


def _due(root: Path, last: dict[str, datetime], key: str, section, now: datetime) -> bool:
    """A missed time counts once. With no record yet, counting starts now."""
    before = last.get(key)
    if before is None:
        _record(root, last, key, now)
        return False
    upcoming = schedule.next_due(settings.trigger(section), now=before)
    return upcoming is not None and upcoming <= now


def _spawn_fix(command: list[str]) -> None:
    from whyline.agents import tick

    tick.detached(command)


def _one(root: Path, now: datetime, spawn, run) -> None:
    fixrun.reap(root)
    fixrun.refresh(root)
    config = settings.load(root)
    last = _last(root)
    if config.github.on and _due(root, last, "github", config.github, now):
        _record(root, last, "github", now)
        result = github.import_issues(root, run=run, now=lambda: now)
        for problem in result.problems:
            log.warning("raaid import for %s: %s", root, problem)
    if config.fix.on and _due(root, last, "fix", config.fix, now):
        _record(root, last, "fix", now)
        spawn([sys.executable, "-m", "whyline", "raaid", "fix", "_run", "--repo", str(root)])


def tick(now: datetime, *, spawn=None, run=None) -> list[str]:
    """Look after every registered repository; returns the ones that raised."""
    spawn = spawn or _spawn_fix
    run = run or subprocess.run
    failed: list[str] = []
    for name in settings.repos():
        root = Path(name)
        if not (root / ".whyline").is_dir():
            continue
        try:
            _one(root, now, spawn, run)
        except Exception:
            log.exception("raaid heartbeat failed for %s", root)
            failed.append(name)
    return failed
