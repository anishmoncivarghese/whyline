"""Bring a checkout up to date before a relay starts, and check GitHub readiness."""

from __future__ import annotations

import os
import subprocess
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from whyline.release import config as release_config
from whyline.release.ready import Result, Run, default_run

Fetch = Callable[[Path, str], object]

STATES = frozenset({
    "current",
    "updated",
    "behind_dirty",
    "diverged",
    "off_main",
    "offline",
    "no_remote",
})
_STARTABLE = frozenset({"current", "updated", "offline", "no_remote"})
_MAX_DIRTY_SHOWN = 5


@dataclass(frozen=True)
class Fresh:
    state: str
    detail: str = ""


def _ok(proc: object) -> bool:
    return getattr(proc, "returncode", 1) == 0


def _out(proc: object, name: str = "stdout") -> str:
    return (getattr(proc, name, "") or "").strip()


def _git(run: Run, root: Path, *args: str) -> object:
    return run(["git", *args], cwd=root)


def _plural(count: int, word: str) -> str:
    return word if count == 1 else f"{word}s"


def _remote_host(url: str) -> str:
    url = url.strip()
    if "://" in url:
        return (urlparse(url).hostname or "").lower()
    if "@" in url and ":" in url:
        return url.split("@", 1)[1].split(":", 1)[0].lower()
    return ""


def _dirty_paths(porcelain: str) -> list[str]:
    paths: list[str] = []
    for line in porcelain.splitlines():
        if len(line) < 4:
            continue
        path = line[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        paths.append(path.strip().strip('"'))
    return paths


def default_branch(root: Path | str, *, run: Run = default_run) -> str:
    """Return the repository's default branch.

    Prefers `ReleaseConfig.branch` when `.whyline/release.toml` exists,
    otherwise `origin/HEAD`, otherwise `"main"`.
    """
    root_path = Path(root)
    if (root_path / release_config.CONFIG_PATH).exists():
        try:
            branch = release_config.load(root_path).branch.strip()
        except release_config.ConfigError:
            branch = ""
        if branch:
            return branch

    res = _git(run, root_path, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if _ok(res):
        ref = _out(res)
        for prefix in ("refs/remotes/origin/", "origin/"):
            if ref.startswith(prefix):
                ref = ref[len(prefix):]
                break
        if ref:
            return ref

    return "main"


def _fetch_origin(root: Path, branch: str, run: Run, fetch: Fetch | None) -> bool:
    try:
        if fetch is not None:
            res = fetch(root, branch)
            return res is None or _ok(res)
        res = _git(run, root, "fetch", "origin", branch)
        return _ok(res)
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return False


def _ahead_behind(root: Path, default: str, run: Run) -> tuple[int, int]:
    res = _git(run, root, "rev-list", "--left-right", "--count", f"HEAD...origin/{default}")
    if not _ok(res):
        return (0, 0)
    parts = _out(res).split()
    if len(parts) != 2:
        return (0, 0)
    try:
        return (int(parts[0]), int(parts[1]))
    except ValueError:
        return (0, 0)


def freshen(
    root: Path | str,
    *,
    run: Run = default_run,
    fetch: Fetch | None = None,
) -> Fresh:
    """Bring the checkout up to date with `origin/<default>` when safe."""
    root_path = Path(root)

    origin = _git(run, root_path, "remote", "get-url", "origin")
    if not _ok(origin) or not _out(origin):
        return Fresh("no_remote", "No origin remote")

    default = default_branch(root_path, run=run)
    head = _git(run, root_path, "rev-parse", "--abbrev-ref", "HEAD")
    current = _out(head) if _ok(head) and _out(head) else default

    if not _fetch_origin(root_path, default, run, fetch):
        return Fresh(
            "offline",
            f"Couldn't reach GitHub; starting from your local {current}",
        )

    ahead, behind = _ahead_behind(root_path, default, run)

    if current != default:
        if behind > 0:
            detail = (
                f"You're on {current}, {behind} {_plural(behind, 'commit')} "
                f"behind origin/{default}"
            )
        else:
            detail = f"You're on {current}, up to date with origin/{default}"
        return Fresh("off_main", detail)

    if ahead > 0:
        verb = "isn't" if ahead == 1 else "aren't"
        return Fresh(
            "diverged",
            f"{ahead} local {_plural(ahead, 'commit')} {verb} on GitHub",
        )

    if behind == 0:
        return Fresh("current", f"{default} is up to date with origin/{default}")

    status = _git(run, root_path, "status", "--porcelain")
    dirty = _dirty_paths(getattr(status, "stdout", "") or "") if _ok(status) else []
    if dirty:
        shown = ", ".join(dirty[:_MAX_DIRTY_SHOWN])
        extra = f" (+{len(dirty) - _MAX_DIRTY_SHOWN} more)" if len(dirty) > _MAX_DIRTY_SHOWN else ""
        return Fresh(
            "behind_dirty",
            f"Behind origin/{default} with uncommitted changes: {shown}{extra}",
        )

    merge = _git(run, root_path, "merge", "--ff-only", f"origin/{default}")
    if not _ok(merge):
        reason = _out(merge, "stderr") or _out(merge) or "fast-forward merge failed"
        return Fresh("behind_dirty", reason)

    return Fresh(
        "updated",
        f"Brought in {behind} {_plural(behind, 'commit')} from GitHub",
    )


def may_start(fresh: Fresh) -> bool:
    """Return True if a relay may start given the freshen result."""
    return fresh.state in _STARTABLE


def on_github(root: Path | str, *, run: Run = default_run) -> str:
    """Return "" when `origin` is on github.com and `origin/<default>` exists, else the reason."""
    root_path = Path(root)
    origin = _git(run, root_path, "remote", "get-url", "origin")
    if not _ok(origin) or not _out(origin):
        return "Not on GitHub yet; publish it first"

    if _remote_host(_out(origin)) != "github.com":
        return "origin isn't on GitHub"

    default = default_branch(root_path, run=run)
    ref = _git(run, root_path, "rev-parse", "--verify", f"refs/remotes/origin/{default}")
    if not _ok(ref):
        return "Not on GitHub yet; publish it first"

    return ""


def _settings_path(base: Path | None = None) -> Path:
    root = Path(base) if base is not None else Path.home() / ".whyline"
    return root / "gitflow.toml"


def start_from_latest(base: Path | None = None) -> bool:
    """Whether a relay start fetches and checks `origin/<default>` first (default True)."""
    path = _settings_path(base)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    value = data.get("start_from_latest", True)
    return value if isinstance(value, bool) else True


def save_start_from_latest(value: bool, base: Path | None = None) -> bool:
    """Persist `start_from_latest` in `~/.whyline/gitflow.toml`."""
    if not isinstance(value, bool):
        raise ValueError(f"start_from_latest must be a boolean, not {value!r}")
    target = _settings_path(base)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    rendered = f"start_from_latest = {'true' if value else 'false'}\n"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(rendered)
    temporary.replace(target)
    return value


def before_start(
    root: Path | str,
    *,
    run: Run = default_run,
    fetch: Fetch | None = None,
) -> Fresh:
    """Bring the checkout up to date before a relay starts, unless `start_from_latest` is off."""
    if not start_from_latest():
        return Fresh("current", "")
    fresh = freshen(root, run=run, fetch=fetch)
    if fresh.state == "diverged":
        from whyline import delivery

        ahead, behind = _ahead_behind(Path(root), default_branch(root, run=run), run)
        if ahead and not behind and delivery.deliver_as(root, run=run) == "pr":
            # The plan's branch starts from these commits, so its pull request
            # carries them and merging it brings the two back in line.
            return Fresh("updated", f"{fresh.detail} yet; this plan's pull request will include "
                                    f"{'it' if ahead == 1 else 'them'}")
    return fresh


def push(root: Path | str, *, run: Run = default_run) -> tuple[bool, str]:
    """Push the current branch to `origin`. Returns `(ok, error_detail)`."""
    res = _git(run, Path(root), "push")
    if _ok(res):
        return True, ""
    detail = _out(res, "stderr") or _out(res) or "git push failed"
    return False, detail


__all__ = [
    "Fresh",
    "Result",
    "before_start",
    "default_branch",
    "freshen",
    "may_start",
    "on_github",
    "push",
    "save_start_from_latest",
    "start_from_latest",
]
