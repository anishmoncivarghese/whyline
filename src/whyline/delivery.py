"""Delivery mode (`pr` vs `direct`) and merge ownership (`you` vs `auto`)."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import tomllib
from pathlib import Path

from whyline import gitflow
from whyline.release.ready import Run, default_run

DELIVER_CHOICES = ("pr", "direct")
WHO_MERGES_CHOICES = ("you", "auto")

_DELIVERY_TOML = Path(".whyline") / "delivery.toml"
_RUN_WHO_MERGES_REL = ".whyline/relay/who-merges.json"


def _delivery_toml_path(root: Path | str) -> Path:
    return Path(root) / _DELIVERY_TOML


def _global_delivery_path(base: Path | None = None) -> Path:
    root = Path(base) if base is not None else Path.home() / ".whyline"
    return root / "delivery.json"


def run_who_merges_path(root: Path | str) -> Path:
    return Path(root) / _RUN_WHO_MERGES_REL


def deliver_as(root: Path | str, *, run: Run = default_run) -> str:
    """Return `'pr'` or `'direct'` for this project.

    Reads `.whyline/delivery.toml` (`deliver = "pr" | "direct"`). When unset,
    defaults to `'pr'` if `gitflow.on_github(root)` is `""`, else `'direct'`.
    A saved `'pr'` on a project that isn't on GitHub reads as `'direct'`.
    """
    root_path = Path(root)
    saved: str | None = None
    path = _delivery_toml_path(root_path)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    raw = data.get("deliver")
    if isinstance(raw, str) and raw in DELIVER_CHOICES:
        saved = raw

    if saved == "direct":
        return "direct"
    if gitflow.on_github(root_path, run=run) == "":
        return "pr"
    return "direct"


def save_deliver_as(
    root: Path | str,
    value: str,
    *,
    run: Run = default_run,
) -> str:
    """Persist `deliver = "pr" | "direct"` in `.whyline/delivery.toml`."""
    if value not in DELIVER_CHOICES:
        raise ValueError(f"deliver must be 'pr' or 'direct', not {value!r}")
    root_path = Path(root)
    if value == "pr":
        reason = gitflow.on_github(root_path, run=run)
        if reason:
            raise ValueError(reason)

    target = _delivery_toml_path(root_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
    )
    temporary_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(f'deliver = "{value}"\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, target)
    finally:
        temporary_path.unlink(missing_ok=True)
    return value


def who_merges(base: Path | None = None) -> str:
    """Return the global Who merges setting (`'you'` or `'auto'`, default `'you'`)."""
    path = _global_delivery_path(base)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "you"
    if isinstance(data, dict):
        raw = data.get("who_merges")
        if isinstance(raw, str) and raw in WHO_MERGES_CHOICES:
            return raw
    return "you"


def save_who_merges(value: str, base: Path | None = None) -> str:
    """Persist the global Who merges setting in `~/.whyline/delivery.json`."""
    if value not in WHO_MERGES_CHOICES:
        raise ValueError(f"who_merges must be 'you' or 'auto', not {value!r}")
    target = _global_delivery_path(base)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    rendered = json.dumps({"who_merges": value}, indent=2, sort_keys=True) + "\n"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(rendered)
    temporary.replace(target)
    return value


def _ignore_run_who_merges(root: Path) -> None:
    """Keep `.whyline/relay/who-merges.json` out of `git status` via `.git/info/exclude`."""
    try:
        res = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--git-path", "info/exclude"],
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return
    target = Path(res.stdout.strip())
    if not target.is_absolute():
        target = root / target
    existing = target.read_text(encoding="utf-8") if target.exists() else ""
    if _RUN_WHO_MERGES_REL in existing.splitlines():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        if existing and not existing.endswith("\n"):
            handle.write("\n")
        handle.write(_RUN_WHO_MERGES_REL + "\n")


def run_who_merges(root: Path | str, *, base: Path | None = None) -> str:
    """Return the per-run Who merges override in `.whyline/relay/`, else global `who_merges()`."""
    path = run_who_merges_path(root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if isinstance(data, dict):
        raw = data.get("who_merges")
        if isinstance(raw, str) and raw in WHO_MERGES_CHOICES:
            return raw
    return who_merges(base=base)


def save_run_who_merges(root: Path | str, value: str) -> str:
    """Persist the per-run Who merges override in `.whyline/relay/` (ignored by git)."""
    if value not in WHO_MERGES_CHOICES:
        raise ValueError(f"who_merges must be 'you' or 'auto', not {value!r}")
    root_path = Path(root)
    _ignore_run_who_merges(root_path)
    target = run_who_merges_path(root_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
    )
    temporary_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump({"schema": 1, "who_merges": value}, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, target)
    finally:
        temporary_path.unlink(missing_ok=True)
    return value


def clear_run_who_merges(root: Path | str) -> None:
    """Remove any per-run Who merges override for this repository."""
    run_who_merges_path(root).unlink(missing_ok=True)


__all__ = [
    "DELIVER_CHOICES",
    "WHO_MERGES_CHOICES",
    "clear_run_who_merges",
    "deliver_as",
    "run_who_merges",
    "run_who_merges_path",
    "save_deliver_as",
    "save_run_who_merges",
    "save_who_merges",
    "who_merges",
]
