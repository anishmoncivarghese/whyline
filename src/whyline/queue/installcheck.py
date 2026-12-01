"""After a release is published, install the new version somewhere clean and start it."""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import tempfile
import time
import tomllib
from pathlib import Path
from typing import Callable

from whyline.queue.stages import Outcome
from whyline.release import ready as release_ready
from whyline.release.config import ReleaseConfig

TIMEOUT = 300.0
RETRY_EVERY = 30.0
RETRY_FOR = 300.0


def _pyproject(root: Path) -> dict:
    try:
        return tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def _package(root: Path) -> dict:
    try:
        data = json.loads((root / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def command(root: Path, cfg: ReleaseConfig, version: str) -> list[str] | None:
    root = Path(root)
    setting = (cfg.install_check or "").strip()
    if setting == "off":
        return None
    if setting:
        return [part.replace("{version}", version) for part in shlex.split(setting)]
    if cfg.targets.pypi and shutil.which("uv"):
        project = _pyproject(root).get("project", {})
        scripts = project.get("scripts") if isinstance(project, dict) else None
        name = project.get("name") if isinstance(project, dict) else None
        if isinstance(scripts, dict) and scripts and isinstance(name, str) and name:
            return ["uvx", "--no-cache", "--from", f"{name}=={version}",
                    next(iter(scripts)), "--version"]
    if cfg.targets.npm:
        package = _package(root)
        if package.get("bin") and isinstance(package.get("name"), str):
            return ["npx", "--yes", f"{package['name']}@{version}", "--version"]
    return None


def _tail(text: str, lines: int = 3) -> str:
    return "\n".join((text or "").strip().splitlines()[-lines:])


def run(root: Path, cfg: ReleaseConfig, version: str, *, run=release_ready.default_run,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep) -> Outcome:
    argv = command(root, cfg, version)
    if argv is None:
        return Outcome(True, detail="No install check for this target")
    start = clock()
    last = ""
    with tempfile.TemporaryDirectory(prefix="whyline-install-") as folder:
        while True:
            try:
                res = run(argv, cwd=folder, timeout=TIMEOUT)
            except (OSError, subprocess.TimeoutExpired) as exc:
                code, last = 1, str(exc) or type(exc).__name__
            else:
                code = getattr(res, "returncode", 1)
                last = (getattr(res, "stderr", "") or "") + "\n" + (getattr(res, "stdout", "") or "")
            if code == 0:
                return Outcome(True, detail=f"{' '.join(argv)} started")
            if clock() - start >= RETRY_FOR:
                break
            sleep(RETRY_EVERY)
    return Outcome(False, hold=f"v{version} was published but doesn't install or start: "
                               f"{_tail(last)}")
