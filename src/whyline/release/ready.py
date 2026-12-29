"""The Ready check: everything that must be true before a release can start."""

from __future__ import annotations

import json
import os
import subprocess
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from whyline.release import config as release_config
from whyline.release.config import ReleaseConfig

BUDGET_SECONDS = 30.0

# relay_state() returns one of these.
RELAY_IDLE = "idle"
RELAY_RUNNING = "running"
RELAY_PAUSED_RELEASE = "paused-release"
RELAY_PAUSED_OTHER = "paused"


@dataclass(frozen=True)
class ReadyItem:
    key: str
    ok: bool
    text: str
    fix: str = ""


@dataclass(frozen=True)
class Result:
    returncode: int
    stdout: str = ""
    stderr: str = ""


@dataclass(frozen=True)
class Suggestion:
    name: str
    command: str
    why: str


_ESLINT_CONFIGS = (
    "eslint.config.js",
    "eslint.config.mjs",
    "eslint.config.cjs",
    "eslint.config.ts",
    "eslint.config.mts",
    "eslint.config.cts",
    ".eslintrc",
    ".eslintrc.js",
    ".eslintrc.cjs",
    ".eslintrc.yaml",
    ".eslintrc.yml",
    ".eslintrc.json",
)


def _read_pyproject(root: Path) -> dict:
    path = root / "pyproject.toml"
    if not path.is_file():
        return {}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _has_eslint_config(root: Path) -> str:
    for name in _ESLINT_CONFIGS:
        if (root / name).is_file():
            return name
    pkg = root / "package.json"
    if pkg.is_file():
        try:
            data = json.loads(pkg.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if isinstance(data, dict) and "eslintConfig" in data:
            return "package.json"
    return ""


def suggest_checks(root: Path | str, cfg: ReleaseConfig | None = None) -> list[Suggestion]:
    """Suggest lint and type checks based on tool configs already present in the repo."""
    root = Path(root)
    if cfg is None:
        cfg = release_config.load(root)
    existing = set(cfg.checks) | set(cfg.warn_checks)
    pyproject = _read_pyproject(root)
    tool = pyproject.get("tool")
    tool_table = tool if isinstance(tool, dict) else {}

    candidates: list[Suggestion] = []

    if isinstance(tool_table.get("ruff"), dict):
        candidates.append(Suggestion("ruff", "uv run ruff check .", "Found [tool.ruff] in pyproject.toml"))
    elif (root / "ruff.toml").is_file():
        candidates.append(Suggestion("ruff", "uv run ruff check .", "Found ruff.toml"))
    elif (root / ".ruff.toml").is_file():
        candidates.append(Suggestion("ruff", "uv run ruff check .", "Found .ruff.toml"))

    if isinstance(tool_table.get("mypy"), dict):
        candidates.append(Suggestion("mypy", "uv run mypy .", "Found [tool.mypy] in pyproject.toml"))
    elif (root / "mypy.ini").is_file():
        candidates.append(Suggestion("mypy", "uv run mypy .", "Found mypy.ini"))

    if (root / "pyrightconfig.json").is_file():
        candidates.append(Suggestion("pyright", "uv run pyright", "Found pyrightconfig.json"))

    eslint_file = _has_eslint_config(root)
    if eslint_file:
        candidates.append(Suggestion("eslint", "npx eslint .", f"Found {eslint_file}"))

    if (root / "tsconfig.json").is_file():
        candidates.append(Suggestion("tsc", "npx tsc --noEmit", "Found tsconfig.json"))

    return [s for s in candidates if s.command not in existing]


# run(args, cwd=..., env=...) -> object with returncode, stdout, stderr
Run = Callable[..., object]
Fetch = Callable[[Path, str], object]
RelayState = Callable[[], str]
TargetCheck = Callable[[Path, ReleaseConfig, str, Run], ReadyItem | None]

_TARGET_CHECKS: dict[str, TargetCheck] = {}

# Checks that run on every release rather than for one switched-on target.
_ALWAYS = frozenset({"security", "security-history", "new-dependencies"})


def register_ready(target: str, fn: TargetCheck) -> None:
    """Add a target's ready item; it runs only when that target is switched on."""
    _TARGET_CHECKS[target] = fn


def default_run(args: list[str], *, cwd: Path | str | None = None,
                env: dict[str, str] | None = None, timeout: float = 30.0) -> Result:
    proc = subprocess.run(
        args, cwd=cwd, env=env, capture_output=True, timeout=timeout, check=False,
    )
    # Decoded here, not by subprocess: on Windows its reader thread drops a decode error
    # and returns no output, and the locale codepage would read non-UTF-8 bytes as text.
    # Non-UTF-8 stdout raises UnicodeDecodeError on every platform (conflicts: binary).
    return Result(proc.returncode, _text(proc.stdout), _text(proc.stderr, errors="replace"))


def _text(data: bytes | None, *, errors: str = "strict") -> str:
    text = (data or b"").decode("utf-8", errors)
    return text.replace("\r\n", "\n").replace("\r", "\n")


def default_fetch(root: Path, branch: str) -> None:
    res = default_run(["git", "fetch", "origin", branch], cwd=root, env=_git_env())
    if res.returncode != 0:
        raise RuntimeError(_short(res.stderr) or "git fetch failed")


def ok(items: list[ReadyItem]) -> bool:
    return all(i.ok for i in items)


def _git_env() -> dict[str, str]:
    return {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}


def _short(text: str, limit: int = 120) -> str:
    line = (text or "").strip().splitlines()
    first = line[0].strip() if line else ""
    return first if len(first) <= limit else first[: limit - 1] + "…"


def _git(run: Run, root: Path, *args: str):
    return run(["git", *args], cwd=root, env=_git_env())


def _installed(key: str, name: str, fix: str, run: Run, root: Path) -> ReadyItem:
    try:
        res = run([name, "--version"], cwd=root, env=_git_env())
    except FileNotFoundError:
        return ReadyItem(key, False, f"{name} is not installed", fix)
    if res.returncode != 0:
        return ReadyItem(key, False, f"{name} is not installed", fix)
    return ReadyItem(key, True, f"{name} is installed")


def _git_installed(root, cfg, version, run, **_):
    return _installed("git", "git", "Install git from https://git-scm.com", run, root)


def _gh_installed(root, cfg, version, run, **_):
    return _installed("gh", "gh", "Install the GitHub CLI: https://cli.github.com", run, root)


def _gh_auth(root, cfg, version, run, **_):
    try:
        res = run(["gh", "auth", "status"], cwd=root, env=_git_env())
    except FileNotFoundError:
        return ReadyItem("gh-auth", False, "gh is not signed in (gh is not installed)",
                         "Install gh, then run: gh auth login")
    if res.returncode != 0:
        return ReadyItem("gh-auth", False, "gh is not signed in", "Run: gh auth login")
    return ReadyItem("gh-auth", True, "gh is signed in")


def _remote_host(url: str) -> str:
    url = url.strip()
    if "://" in url:
        return (urlparse(url).hostname or "").lower()
    if "@" in url and ":" in url:  # scp-like: git@github.com:owner/repo.git
        return url.split("@", 1)[1].split(":", 1)[0].lower()
    return ""


def _origin(root, cfg, version, run, **_):
    fix = "Add a GitHub remote: git remote add origin https://github.com/<owner>/<repo>.git"
    res = _git(run, root, "remote", "get-url", "origin")
    if res.returncode != 0:
        return ReadyItem("origin", False, "No origin remote", fix)
    if _remote_host(res.stdout) != "github.com":
        return ReadyItem("origin", False, "origin is not on GitHub", fix)
    return ReadyItem("origin", True, "origin is on GitHub")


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


def _is_pending(path: str, allowed: list[str]) -> bool:
    return any(path == a or path.startswith(a.rstrip("/") + "/") for a in allowed)


def _clean(root, cfg, version, run, **_):
    fix = "Commit or stash your changes, then check again"
    res = _git(run, root, "status", "--porcelain", "--untracked-files=all")
    if res.returncode != 0:
        raise RuntimeError(_short(res.stderr) or "git status failed")
    # the release commits whyline's own RAAID log when it starts
    allowed = [*(p.as_posix() for p in release_config.pending(root)), ".whyline/raaid.jsonl"]
    dirty = [p for p in _dirty_paths(res.stdout) if not _is_pending(p, allowed)]
    if dirty:
        more = f" and {len(dirty) - 1} more" if len(dirty) > 1 else ""
        return ReadyItem("clean", False, f"Uncommitted changes: {dirty[0]}{more}", fix)
    return ReadyItem("clean", True, "Working tree is clean")


def _relay(root, cfg, version, run, *, relay_state, **_):
    state = relay_state()
    if state == RELAY_RUNNING:
        return ReadyItem("relay", False, "A relay is running",
                         "Pause the relay (or wait for it to finish), then check again")
    if state == RELAY_PAUSED_OTHER:
        return ReadyItem("relay", False, "A relay is paused on another task",
                         "Finish or close that relay, then check again")
    return ReadyItem("relay", True, "No relay is running")


def _synced(root, cfg, version, run, *, fetch, **_):
    branch = cfg.branch
    fix = f"Pull or push so that {branch} matches origin/{branch}, then check again"
    fetch(root, branch)
    res = _git(run, root, "merge-base", "--is-ancestor", f"origin/{branch}", "HEAD")
    if res.returncode == 0:
        return ReadyItem("synced", True, f"HEAD is up to date with origin/{branch}")
    if res.returncode == 1:
        behind = ReadyItem("synced", False, f"HEAD is behind origin/{branch}", fix)
        if not cfg.bring_in_main:
            return behind
        head = _git(run, root, "rev-parse", "--abbrev-ref", "HEAD")
        current = (getattr(head, "stdout", "") or "").strip()
        if head.returncode != 0 or current in ("", "HEAD", branch):
            return behind
        from whyline.release import source

        conflicts = source.trial_merge(root, branch, run=run)
        if conflicts:
            names = ", ".join(conflicts[:2])
            if len(conflicts) > 2:
                names = f"{conflicts[0]}, {conflicts[1]} and {len(conflicts) - 2} more"
            elif len(conflicts) == 2:
                names = f"{conflicts[0]} and {conflicts[1]}"
            return ReadyItem(
                "synced", False, f"Bringing in {branch} would conflict: {names}",
                f"Merge origin/{branch} into this branch, resolve the conflicts, "
                "then check again")
        count = _git(run, root, "rev-list", "--count", f"HEAD..origin/{branch}")
        n = (getattr(count, "stdout", "") or "").strip() or "0"
        return ReadyItem("synced", True,
                         f"{n} commits behind origin/{branch}; Release brings them in first")
    raise RuntimeError(_short(res.stderr) or "git merge-base failed")


def _tag_free(root, cfg, version, run, **_):
    tag = f"v{version}"
    fix = f"Pick another version; {tag} is already used"
    local = _git(run, root, "rev-parse", "-q", "--verify", f"refs/tags/{tag}")
    if local.returncode == 0:
        return ReadyItem("tag", False, f"Tag {tag} exists locally", fix)
    remote = _git(run, root, "ls-remote", "--tags", "origin", f"refs/tags/{tag}")
    if remote.returncode != 0:
        raise RuntimeError(_short(remote.stderr) or "git ls-remote failed")
    if remote.stdout.strip():
        return ReadyItem("tag", False, f"Tag {tag} exists on origin", fix)
    return ReadyItem("tag", True, f"Tag {tag} is free")


_BASE = (
    ("git", _git_installed),
    ("gh", _gh_installed),
    ("gh-auth", _gh_auth),
    ("origin", _origin),
    ("clean", _clean),
    ("relay", _relay),
    ("synced", _synced),
    ("tag", _tag_free),
)

_GH_KEYS = frozenset({"gh", "gh-auth"})
_TIMEOUT = object()  # job raised subprocess.TimeoutExpired


def _timeout_item(key: str) -> ReadyItem:
    if key in _GH_KEYS:
        text = f"{key}: GitHub didn't answer in time; press Check again"
    else:
        text = "git didn't answer in time; press Check again"
    return ReadyItem(key, False, text)


def _run_item(key: str, job: Callable[[], ReadyItem | None]):
    try:
        return job()
    except subprocess.TimeoutExpired:
        return _TIMEOUT
    except Exception as exc:  # noqa: BLE001 - one broken item must not stop the rest
        reason = _short(str(exc)) or type(exc).__name__
        return ReadyItem(key, False, f"could not check: {reason}")


def check(root: Path | str, cfg: ReleaseConfig, version: str, *,
          run: Run = default_run, fetch: Fetch = default_fetch,
          relay_state: RelayState = lambda: RELAY_IDLE,
          clock: Callable[[], float] = time.monotonic,
          budget: float = BUDGET_SECONDS) -> list[ReadyItem]:
    root = Path(root)
    jobs: list[tuple[str, Callable[[], ReadyItem]]] = []
    for key, fn in _BASE:
        jobs.append((key, lambda fn=fn: fn(root, cfg, version, run,
                                           fetch=fetch, relay_state=relay_state)))
    for target, fn in _TARGET_CHECKS.items():
        if target in _ALWAYS or getattr(cfg.targets, target, False):
            jobs.append((target, lambda fn=fn: fn(root, cfg, version, run)))

    start = clock()
    out: list[ReadyItem | None] = [None] * len(jobs)
    retry: list[int] = []
    for i, (key, job) in enumerate(jobs):
        if clock() - start >= budget:
            retry.append(i)
            continue
        item = _run_item(key, job)
        if item is _TIMEOUT:
            retry.append(i)
        else:
            out[i] = item

    # Timed-out items and items the budget skipped are each tried once more,
    # alone, with the same 30-second command timeout (default_run's default).
    for i in retry:
        key, job = jobs[i]
        item = _run_item(key, job)
        out[i] = _timeout_item(key) if item is _TIMEOUT else item
    return [item for item in out if item is not None]


_SECURITY_FIX = "Open Security to review"


def _security(root, cfg, version, run, **_):
    from whyline.security import scan

    report = scan.run(root, "release", cfg.security, branch=cfg.branch)
    from whyline.release import record  # it imports this module

    record.update(root, security=record.security_counts(
        report.findings, len(report.decision.allowed)))
    good, text = scan.ready_text(report)
    return ReadyItem("security", good, text, "" if good else _SECURITY_FIX)


def _security_history(root, cfg, version, run, **_):
    """Before the first push, suggest a one-off scan of the whole history."""
    if cfg.security.history_scanned or cfg.security.secrets == "off":
        return None
    if _git(run, root, "rev-parse", "--verify", "-q", f"origin/{cfg.branch}").returncode == 0:
        return None
    return ReadyItem("security-history", cfg.security.secrets != "block",
                     "History has not been scanned for secrets", "Scan history")


def _new_dependencies(root, cfg, version, run, **_):
    """Informational item listing dependencies added since the latest tag."""
    from whyline.security import deps, licences

    tag_res = _git(run, root, "describe", "--tags", "--abbrev=0")
    if getattr(tag_res, "returncode", 1) != 0:
        return None
    tag = (getattr(tag_res, "stdout", "") or "").strip()
    if not tag:
        return None
    added = licences.new_since(
        root,
        tag,
        run=lambda args, cwd=None, **_: run(args, cwd=cwd or root, env=_git_env()),
    )
    if cfg.security.skip_paths and added:
        from whyline.security.lockfiles import LockfileReport

        added = deps.without_skipped(LockfileReport(dependencies=added), cfg.security.skip_paths).dependencies
    if not added:
        return None
    lic_map = licences.read(root, added)
    items = ", ".join(f"{d.name} ({lic_map.get(d.name, licences.UNKNOWN)})" for d in added)
    return ReadyItem("new-dependencies", True, f"New dependencies since {tag}: {items}")


register_ready("security", _security)
register_ready("security-history", _security_history)
register_ready("new-dependencies", _new_dependencies)
