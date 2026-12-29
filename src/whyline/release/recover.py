"""Recovery actions when a published release went wrong.

Never deletes tags, never force-pushes, and never deletes GitHub releases.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from whyline.release import config as release_config
from whyline.release import record as release_record
from whyline.release import version as release_version
from whyline.release.config import ReleaseConfig
from whyline.release.github import POLL_SECONDS, StepError
from whyline.release.ready import Run, _dirty_paths, default_run
from whyline.release.targets import npm as npm_target
from whyline.release.targets import pypi as pypi_target

Sleep = Callable[[float], None]
Get = Callable[[str], object]

_NOTICE_PREFIX = "> **Do not use this version.**"
_NOTICE_LINE = re.compile(r"^>\s*\*\*Do not use this version\.\*\*.*$")


def _clean_version(version: str) -> str:
    return version.strip().lstrip("v")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ok(proc: object) -> bool:
    return getattr(proc, "returncode", 1) == 0


def _out(proc: object, name: str = "stdout") -> str:
    return str(getattr(proc, name, "") or "").strip()


def _fail_text(proc: object) -> str:
    return _out(proc, "stderr") or _out(proc) or "no output"


def has_notice(body: str) -> bool:
    """Return True if the GitHub release body already begins with a warning notice."""
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        return bool(_NOTICE_LINE.match(stripped))
    return False


def apply_notice(body: str, reason: str) -> str:
    """Prepend or replace the warning notice at the top of a release body."""
    notice = f"{_NOTICE_PREFIX} {' '.join(reason.split())}".rstrip()  # one line: it is replaced
    lines = body.splitlines()
    idx = 0
    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    if idx < len(lines) and _NOTICE_LINE.match(lines[idx].strip()):
        idx += 1
        while idx < len(lines) and not lines[idx].strip():
            idx += 1
    rest = "\n".join(lines[idx:]).strip()
    if rest:
        return f"{notice}\n\n{rest}\n"
    return f"{notice}\n"


@dataclass(frozen=True)
class GitHubStatus:
    exists: bool
    prerelease: bool = False
    has_notice: bool = False
    url: str = ""
    body: str = ""


@dataclass(frozen=True)
class PyPIStatus:
    configured: bool
    name: str = ""
    exists: bool = False
    yanked: bool = False
    reason: str = ""


@dataclass(frozen=True)
class NpmStatus:
    configured: bool
    name: str = ""
    exists: bool = False
    deprecated: bool = False
    reason: str = ""


@dataclass(frozen=True)
class Status:
    version: str
    github: GitHubStatus
    pypi: PyPIStatus
    npm: NpmStatus


@dataclass(frozen=True)
class Steps:
    name: str
    version: str
    reason: str
    url: str
    steps: tuple[str, ...]


@dataclass(frozen=True)
class PatchBase:
    version: str
    bad_tag: str
    previous_tag: str
    branch_contains_bad_tag: bool
    next_patch: str
    notes_hint: str


def _record_action(
    root: Path | None,
    cfg: ReleaseConfig | None,
    version: str,
    action: str,
    reason: str,
    detail: str,
    *,
    run: Run,
) -> None:
    if root is None:
        return
    v = _clean_version(version)
    summary = f"Release recovery ({action}) for v{v}: {detail}"[:200]
    note_args = [
        "whyline",
        "note",
        summary,
        "--because",
        reason or detail,
        "--actor",
        "release",
        "--role",
        "release",
        "--task",
        f"recover-v{v}",
    ]
    before = _dirty(root, run)
    try:
        run(note_args, cwd=root)
    except Exception:  # noqa: BLE001 - best-effort note
        pass
    release_record.append_recovery(
        Path(root),
        cfg or ReleaseConfig(),
        v,
        release_record.RecoveryRecord(
            action=action,
            time=_now_iso(),
            reason=reason,
            detail=detail,
        ),
    )
    # The next release (the fix, usually) commits these; without this its Ready check
    # would stop on the files this action just wrote.
    for path in sorted(_dirty(root, run) - before):
        release_config.add_pending(Path(root), path)


def _dirty(root: Path, run: Run) -> set[str]:
    try:
        proc = run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=root)
    except (OSError, subprocess.SubprocessError):
        return set()
    out = getattr(proc, "stdout", "") if _ok(proc) else ""
    return set(_dirty_paths(out)) if isinstance(out, str) else set()


def status(
    root: Path,
    cfg: ReleaseConfig,
    version: str,
    *,
    run: Run = default_run,
    get: Get | None = None,
) -> Status:
    """Inspect GitHub release, PyPI, and npm status for a published version."""
    root = Path(root)
    v = _clean_version(version)
    tag = f"v{v}"

    # 1. GitHub release
    gh_status = GitHubStatus(exists=False)
    try:
        proc = run(
            ["gh", "release", "view", tag, "--json", "isPrerelease,body,url"],
            cwd=root,
        )
    except (OSError, subprocess.SubprocessError):
        proc = None
    if proc is not None and _ok(proc):
        try:
            data = json.loads(_out(proc) or "{}")
        except ValueError:
            data = {}
        if isinstance(data, dict):
            body = str(data.get("body") or "")
            gh_status = GitHubStatus(
                exists=True,
                prerelease=bool(data.get("isPrerelease")),
                has_notice=has_notice(body),
                url=str(data.get("url") or ""),
                body=body,
            )

    # 2. PyPI
    pypi_name = pypi_target.project_name(root)
    pypi_configured = bool(cfg.targets.pypi or pypi_name)
    if pypi_configured and pypi_name:
        exists, yanked, yanked_reason = pypi_target.version_status(pypi_name, v, get=get)
        pypi_status = PyPIStatus(
            configured=True,
            name=pypi_name,
            exists=exists,
            yanked=yanked,
            reason=yanked_reason,
        )
    else:
        pypi_status = PyPIStatus(configured=bool(cfg.targets.pypi), name=pypi_name)

    # 3. npm
    npm_name, npm_private = npm_target.package_info(root)
    npm_configured = bool(cfg.targets.npm or (npm_name and not npm_private))
    if npm_configured and npm_name and not npm_private:
        exists, deprecated, dep_msg = npm_target.deprecated_status(npm_name, v, run=run)
        npm_status = NpmStatus(
            configured=True,
            name=npm_name,
            exists=exists,
            deprecated=deprecated,
            reason=dep_msg,
        )
    else:
        npm_status = NpmStatus(configured=bool(cfg.targets.npm), name=npm_name)

    return Status(version=v, github=gh_status, pypi=pypi_status, npm=npm_status)


def warn(
    root: Path,
    version: str,
    reason: str,
    *,
    prerelease: bool = False,
    run: Run = default_run,
    cfg: ReleaseConfig | None = None,
) -> str:
    """Prepend or replace a warning notice on the GitHub release, optionally marking prerelease."""
    root = Path(root)
    v = _clean_version(version)
    tag = f"v{v}"

    view = run(["gh", "release", "view", tag, "--json", "body"], cwd=root)
    if not _ok(view):
        raise StepError(f"gh release view {tag} failed: {_fail_text(view)}")
    try:
        data = json.loads(_out(view) or "{}")
    except ValueError as exc:
        raise StepError(f"gh release view {tag} gave unreadable output: {exc}") from exc
    body = str(data.get("body") or "") if isinstance(data, dict) else ""
    new_body = apply_notice(body, reason)

    with tempfile.TemporaryDirectory(prefix="whyline-recover-") as tmpdir:
        notes_file = Path(tmpdir) / f"{tag}-notes.md"
        notes_file.write_text(new_body, encoding="utf-8")
        cmd = ["gh", "release", "edit", tag, "--notes-file", str(notes_file)]
        if prerelease:
            cmd.append("--prerelease")
        edit = run(cmd, cwd=root)
        if not _ok(edit):
            raise StepError(f"gh release edit {tag} failed: {_fail_text(edit)}")

    detail = f"Updated GitHub release {tag} with warning notice"
    if prerelease:
        detail += " and marked as pre-release"
    _record_action(root, cfg, v, "warn", reason, detail, run=run)
    return detail


def yank_steps(name: str, version: str, reason: str) -> Steps:
    """Return the PyPI manage URL and exact manual yank steps."""
    v = _clean_version(version)
    url = pypi_target.manage_url(name, v)
    steps = (
        f"Open {url} in your browser.",
        "Click Options \u2192 Yank.",
        f"Type the reason: {reason}",
        "Confirm the yank.",
    )
    return Steps(name=name, version=v, reason=reason, url=url, steps=steps)


def wait_yanked(
    name: str,
    version: str,
    *,
    get: Get | None = None,
    sleep: Sleep = time.sleep,
    minutes: int = 10,
    root: Path | None = None,
    cfg: ReleaseConfig | None = None,
    run: Run = default_run,
    reason: str = "",
) -> bool:
    """Poll the PyPI JSON API until the version is yanked or `minutes` elapse."""
    v = _clean_version(version)
    limit = max(0.0, float(minutes) * 60.0)
    waited = 0.0
    while True:
        exists, yanked, yanked_reason = pypi_target.version_status(name, v, get=get)
        if exists and yanked:
            _record_action(
                root,
                cfg,
                v,
                "yank-pypi",
                reason or yanked_reason or f"Yanked {name} {v} on PyPI",
                f"Confirmed {name} {v} is yanked on PyPI",
                run=run,
            )
            return True
        if waited >= limit:
            return False
        sleep(POLL_SECONDS)
        waited += POLL_SECONDS


def deprecate_npm(
    name: str,
    version: str,
    reason: str,
    *,
    run: Run = default_run,
    root: Path | None = None,
    cfg: ReleaseConfig | None = None,
) -> str:
    """Deprecate a published npm version via `npm deprecate <name>@<version> <reason>`."""
    v = _clean_version(version)
    detail = npm_target.deprecate(name, v, reason, run=run)
    _record_action(root, cfg, v, "deprecate-npm", reason, detail, run=run)
    return detail


def patch_notes_hint(version: str, reason: str) -> str:
    """First notes line hint for a patch release fixing a bad version."""
    v = _clean_version(version)
    text = " ".join(reason.split())
    return f"Fixes a problem in v{v}: {text}" if text else f"Fixes a problem in v{v}."


def patch_base(
    root: Path,
    version: str,
    *,
    run: Run = default_run,
) -> PatchBase:
    """Report the previous release tag and whether the current branch contains the bad tag."""
    root = Path(root)
    v = _clean_version(version)
    bad_tag = f"v{v}"

    previous_tag = ""
    tag_proc = run(["git", "tag", "--list", "v*", "--sort=-v:refname"], cwd=root)
    if _ok(tag_proc):
        tags = [line.strip() for line in _out(tag_proc).splitlines() if line.strip()]
        if bad_tag in tags:
            idx = tags.index(bad_tag)
            if idx + 1 < len(tags):
                previous_tag = tags[idx + 1]
        elif tags:
            previous_tag = tags[0]

    anc_proc = run(["git", "merge-base", "--is-ancestor", bad_tag, "HEAD"], cwd=root)
    branch_contains_bad_tag = _ok(anc_proc)

    try:
        next_patch = release_version.bump(v, "patch")
    except release_version.VersionError:
        next_patch = ""

    return PatchBase(
        version=v,
        bad_tag=bad_tag,
        previous_tag=previous_tag,
        branch_contains_bad_tag=branch_contains_bad_tag,
        next_patch=next_patch,
        notes_hint=patch_notes_hint(v, ""),
    )
