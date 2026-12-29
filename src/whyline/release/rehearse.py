"""Rehearse a release in a detached temporary worktree without leaving any trace."""

from __future__ import annotations

import shutil
import subprocess
import tarfile
import tempfile
import threading
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from whyline.release import engine, github, notes as release_notes, plan as release_plan
from whyline.release import ready as release_ready
from whyline.release import record as release_record
from whyline.release import source as source_mod
from whyline.release import targets
from whyline.release.config import ReleaseConfig
from whyline.release.engine import AlreadyReleasing, Plan, Progress, Step
from whyline.security import contents


@dataclass(frozen=True)
class FailedStep:
    title: str
    reason: str


@dataclass(frozen=True)
class RehearsalNotes:
    text: str = ""
    summary: str = ""


@dataclass(frozen=True)
class CheckResult:
    command: str
    ok: bool
    output: str = ""


@dataclass(frozen=True)
class SecurityCounts:
    blocking: int = 0
    warning: int = 0
    total: int = 0
    high: int = 0
    medium: int = 0
    low: int = 0


@dataclass(frozen=True)
class ArtifactInfo:
    name: str
    size: int
    file_count: int


@dataclass(frozen=True)
class Rehearsal:
    ok: bool
    stopped_at: str
    failed: FailedStep | None
    version: str
    commits: tuple[str, ...]
    notes: RehearsalNotes
    checks: tuple[CheckResult, ...]
    security: SecurityCounts
    artifacts: tuple[ArtifactInfo, ...]
    would: tuple[str, ...]


def _ok(proc: object) -> bool:
    return getattr(proc, "returncode", 1) == 0


def _out(proc: object, name: str = "stdout") -> str:
    return (getattr(proc, name, "") or "").strip()


def _git(root: Path, run: Callable[..., object], *args: str) -> object:
    return run(["git", *args], cwd=root)


def _commit_subjects(root: Path, cfg: ReleaseConfig, run: Callable[..., object]) -> tuple[str, ...]:
    """Commit subjects since the last tag, or since origin/<branch>, or recent HEAD commits."""
    tag_proc = _git(root, run, "describe", "--tags", "--abbrev=0")
    if _ok(tag_proc) and _out(tag_proc):
        rev_range = f"{_out(tag_proc)}..HEAD"
        proc = _git(root, run, "log", "--format=%s", rev_range)
    elif _ok(_git(root, run, "rev-parse", "--verify", "--quiet", f"origin/{cfg.branch}")):
        proc = _git(root, run, "log", "--format=%s", f"origin/{cfg.branch}..HEAD")
    else:
        proc = _git(root, run, "log", f"-n{release_notes.NO_TAG_LIMIT}", "--format=%s", "HEAD")
    if not _ok(proc):
        return ()
    return tuple(line.strip() for line in _out(proc).splitlines() if line.strip())


def _commits_to_push(root: Path, cfg: ReleaseConfig, run: Callable[..., object]) -> int:
    remote = f"origin/{cfg.branch}"
    if _ok(_git(root, run, "rev-parse", "--verify", "--quiet", remote)):
        proc = _git(root, run, "rev-list", "--count", f"{remote}..HEAD")
    else:
        proc = _git(root, run, "rev-list", "--count", "HEAD")
    if not _ok(proc):
        return 0
    try:
        return int(_out(proc) or "0")
    except ValueError:
        return 0


def _artifact_file_count(path: Path) -> int:
    name = path.name.lower()
    try:
        if name.endswith((".whl", ".zip")):
            with zipfile.ZipFile(path) as zf:
                return len(zf.namelist())
        if name.endswith((".tar.gz", ".tgz", ".tar")):
            with tarfile.open(path) as tf:
                return sum(1 for m in tf.getmembers() if m.isfile())
    except (OSError, zipfile.BadZipFile, tarfile.TarError):
        return 0
    return 1


def _build_artifacts(root: Path, out: Path, cfg: ReleaseConfig) -> tuple[ArtifactInfo, ...]:
    """Build the packages as the contents check does, and describe the files."""
    out.mkdir(parents=True, exist_ok=True)
    if cfg.security.contents != "off":
        # contents reported a build that fails; here it only means nothing to list
        if contents._is_python_project(root):
            contents._call(subprocess.run, ["uv", "build", "--out-dir", str(out)], root)
        if contents._is_npm_project(root):
            contents._call(subprocess.run, ["npm", "pack", "--pack-destination", str(out)], root)
    found = sorted(p for folder in (out, root / "dist") if folder.is_dir()
                   for p in folder.iterdir() if p.is_file() and not p.name.startswith("."))
    return tuple(ArtifactInfo(p.name, p.stat().st_size, _artifact_file_count(p)) for p in found)


def _security_counts(record: release_record.SecurityRecord) -> SecurityCounts:
    """The counts of the scan Ready made. It passed, so none of them blocks."""
    levels: dict[str, int] = {}
    for kinds in record.counts.values():
        for level, count in kinds.items():
            levels[level] = levels.get(level, 0) + count
    total = sum(levels.values())
    return SecurityCounts(
        blocking=0, warning=max(0, total - record.allowed), total=total,
        high=levels.get("high", 0) + levels.get("critical", 0),
        medium=levels.get("medium", 0), low=levels.get("low", 0))


def _would_lines(
    root: Path,
    cfg: ReleaseConfig,
    version: str,
    remaining_steps: list[Step],
    run: Callable[..., object],
    behind: int = 0,
) -> tuple[str, ...]:
    lines: list[str] = []
    tag = f"v{version}"
    branch = cfg.branch
    count = _commits_to_push(root, cfg, run)
    if behind:
        noun = "commit" if behind == 1 else "commits"
        lines.append(f"Bring in {behind} {noun} from {branch}")
    seen_targets: set[str] = set()

    for step in remaining_steps:
        sid = step.id
        if sid == "push":
            if count > 0:
                noun = "commit" if count == 1 else "commits"
                lines.append(f"Push {count} {noun} to origin/{branch}")
            else:
                lines.append(f"Push to origin/{branch}")
        elif sid == "push_branch":
            lines.append(f"Push branch release/{tag} to origin")
        elif sid == "open_pr":
            lines.append(f"Open pull request for {tag}")
        elif sid == "merge":
            lines.append(f"Merge pull request for {tag}")
        elif sid == "tag":
            lines.append(f"Tag {tag}")
        elif sid == "github_release":
            lines.append("Create the GitHub release")
        else:
            for target in targets.enabled(cfg):
                if target.key in seen_targets:
                    continue
                if sid == target.key or sid.startswith(f"{target.key}-") or sid.startswith(f"{target.key}_"):
                    seen_targets.add(target.key)
                    if target.key == "pypi":
                        lines.append("Publish to PyPI")
                    elif target.key == "npm":
                        lines.append("Publish to npm")
                    elif target.key == "docker":
                        lines.append("Publish to Docker")
                    elif target.key == "homebrew":
                        lines.append("Update Homebrew formula")
                    elif target.key == "custom":
                        lines.append(f"Publish to {target.title}")
                    else:
                        lines.append(f"Publish to {target.title}")
                    break
    return tuple(lines)


def run(
    root: Path | str,
    cfg: ReleaseConfig,
    version: str,
    *,
    run: Callable[..., object] = release_ready.default_run,
    fetch: release_ready.Fetch = release_ready.default_fetch,
    ask_agent: Callable[[str], str] | None = None,
    on_progress: Callable[[Progress], None] | None = None,
    cancel_event: threading.Event | None = None,
    run_shell: github.RunShell = github.shell_runner,
    pid_alive: Callable[[int], bool] = engine._pid_alive,
    ready_check: Callable[[], list[release_ready.ReadyItem]] | None = None,
    say: Callable[[str], None] = lambda _msg: None,
) -> Rehearsal:
    """Run a rehearsal of the release in a detached temporary worktree."""
    root = Path(root)
    engine._guard(root, pid_alive)

    cancel = cancel_event or threading.Event()
    tmp_dir = Path(tempfile.mkdtemp(prefix="whyline-rehearse-"))
    wt_path = tmp_dir / "worktree"
    wt_created = False

    try:
        add_proc = _git(root, run, "worktree", "add", "--detach", str(wt_path), "HEAD")
        if not _ok(add_proc):
            err = _out(add_proc, "stderr") or _out(add_proc) or "git worktree add failed"
            raise RuntimeError(f"Could not create rehearsal worktree: {err}")
        wt_created = True

        captured_checks: list[CheckResult] = []
        captured_notes: list[RehearsalNotes] = []

        def tracked_shell(
            command: str, cwd: Path, on_line: Callable[[str], None]
        ) -> tuple[int, list[str]]:
            code, lines = run_shell(command, cwd, on_line)
            captured_checks.append(
                CheckResult(command=command, ok=(code == 0), output="\n".join(lines[-20:]))
            )
            return code, lines

        def capture_notes(_path: Path, checked: object = None) -> bool:
            if checked is not None:
                captured_notes.append(
                    RehearsalNotes(
                        text=str(getattr(checked, "text", "")),
                        summary=str(getattr(checked, "summary", "")),
                    )
                )
            return True

        # Bringing in main can't be undone in the user's checkout, but here it is a merge
        # in a throwaway copy, so it is rehearsed: left in the plan, it would be the first
        # irreversible step and nothing after it would run.
        behind = 0
        bring = source_mod.should_bring_in_main(root, cfg, run=run)
        cfg = replace(cfg, bring_in_main=False)
        if bring:
            try:
                behind = source_mod.merge_main(
                    wt_path, cfg, f"merge: {cfg.branch} for v{version}", run=run, fetch=fetch)
            except (RuntimeError, github.StepError) as error:
                return Rehearsal(
                    ok=False, stopped_at="", version=version, commits=(),
                    failed=FailedStep(title="Bring in main", reason=str(error)),
                    notes=RehearsalNotes(), checks=(), security=SecurityCounts(),
                    artifacts=(), would=())

        effective_ready = ready_check or (
            lambda: release_ready.check(wt_path, cfg, version, run=run, fetch=fetch)
        )

        full_plan = release_plan.build(
            wt_path,
            cfg,
            version,
            run=run,
            run_shell=tracked_shell,
            ask_agent=ask_agent,
            confirm_notes=capture_notes,
            ready_check=effective_ready,
            fetch=fetch,
            say=say,
        )

        first_irreversible = next(
            (i for i, step in enumerate(full_plan.steps) if step.irreversible),
            None,
        )
        if first_irreversible is not None:
            stopped_at = full_plan.steps[first_irreversible].title
            rehearsal_steps = list(full_plan.steps[:first_irreversible])
            remaining_steps = list(full_plan.steps[first_irreversible:])
        else:
            stopped_at = ""
            rehearsal_steps = list(full_plan.steps)
            remaining_steps = []

        step_titles = {s.id: s.title for s in rehearsal_steps}
        commits_before = _commit_subjects(wt_path, cfg, run)

        # Kept in the worktree's own git folder, which goes when the worktree does.
        release_record.start(wt_path, version, mode="auto", run=run)
        result = engine.run(
            wt_path,
            Plan(full_plan.version, rehearsal_steps),
            mode="auto",
            on_progress=on_progress,
            cancel_event=cancel,
            pid_alive=pid_alive,
            say=say,
            rehearsal=True,
        )

        notes_info = captured_notes[-1] if captured_notes else RehearsalNotes()
        if not notes_info.text:
            notes_path = release_plan.notes_file(wt_path, cfg, version)
            text = ""
            if notes_path is not None and notes_path.is_file():
                try:
                    text = notes_path.read_text(encoding="utf-8")
                except OSError:
                    text = ""
            working = release_record.load_working(wt_path)
            summary = working.notes if working is not None else notes_info.summary
            notes_info = RehearsalNotes(text=text, summary=summary)

        working = release_record.load_working(wt_path)
        sec_counts = _security_counts(working.security) if working is not None else SecurityCounts()

        artifacts = (_build_artifacts(wt_path, tmp_dir / "dist", cfg)
                     if result.status == engine.DONE else ())
        would = _would_lines(wt_path, cfg, version, remaining_steps, run, behind)

        failed: FailedStep | None = None
        if result.status == engine.FAILED:
            title = step_titles.get(result.failed_id, result.failed_id or "Rehearsal")
            failed = FailedStep(title=title, reason=result.message)
        elif result.status == engine.CANCELLED:
            failed = FailedStep(title="Cancelled", reason=result.message)

        return Rehearsal(
            ok=(result.status == engine.DONE),
            stopped_at=stopped_at,
            failed=failed,
            version=version,
            commits=commits_before,
            notes=notes_info,
            checks=tuple(captured_checks),
            security=sec_counts,
            artifacts=artifacts,
            would=would,
        )
    finally:
        if wt_created:
            _git(root, run, "worktree", "remove", "--force", str(wt_path))
            _git(root, run, "worktree", "prune")
        shutil.rmtree(tmp_dir, ignore_errors=True)
