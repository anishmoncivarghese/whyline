"""Global registry of Whyline projects (~/.whyline/projects.json)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

from whyline import paths, worktrees
from whyline.release import state as release_state
from whyline.release.ready import Run, default_run

_SCP_GITHUB_RE = re.compile(r"^[^@]+@github\.com:([^/]+)/([^/]+?)(?:\.git)?/?$", re.IGNORECASE)
_OFFLINE_DETAIL = "Couldn't reach GitHub to check; try again online"
_NO_GITHUB_DETAIL = "Not on GitHub; parking would lose it"


@dataclass(frozen=True)
class Blocker:
    kind: str
    detail: str


@dataclass(frozen=True)
class Project:
    key: str
    path: str
    remote: str = ""
    branch: str = ""
    last_release: str = ""
    parked: bool = False
    parked_at: str = ""
    archive: str = ""


@dataclass(frozen=True)
class ParkResult:
    parked: bool
    blockers: list[Blocker] = field(default_factory=list)
    archive: Path | None = None
    destination: Path | None = None
    cancelled: bool = False
    error: str = ""
    project: Project | None = None


@dataclass(frozen=True)
class ParkPlan:
    resolved: Path
    key: str = ""
    remote: str = ""
    branch: str = ""
    last_release: str = ""
    platform: str = ""
    archive: Path | None = None
    archive_existed: bool = False
    archive_bytes: int = 0
    file_count: int = 0
    summary: str = ""
    blockers: list[Blocker] = field(default_factory=list)
    error: str = ""


def projects_path() -> Path:
    return paths.global_whyline_dir() / "projects.json"


def github_owner_name(remote: str) -> str | None:
    """Return 'owner/name' when `remote` points to github.com, else None."""
    url = (remote or "").strip()
    if not url:
        return None
    scp = _SCP_GITHUB_RE.match(url)
    if scp:
        return f"{scp.group(1)}/{scp.group(2)}"
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() != "github.com":
        return None
    parts = [p for p in parsed.path.strip("/").split("/") if p]
    if len(parts) < 2:
        return None
    owner, repo = parts[0], parts[1]
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not owner or not repo:
        return None
    return f"{owner}/{repo}"


def _git_output(root: Path, *args: str) -> str:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return ""
    if proc.returncode != 0:
        return ""
    return (proc.stdout or "").strip()


def _newest_release_tag(root: Path) -> str:
    out = _git_output(root, "tag", "-l", "v*", "--sort=-v:refname")
    for line in out.splitlines():
        tag = line.strip()
        if tag:
            return tag
    return ""


def _current_branch(root: Path) -> str:
    branch = _git_output(root, "rev-parse", "--abbrev-ref", "HEAD")
    return "" if branch == "HEAD" else branch


def _from_dict(raw: object) -> Project | None:
    if not isinstance(raw, dict):
        return None
    key = str(raw.get("key") or "").strip()
    path = str(raw.get("path") or "").strip()
    if not key or not path:
        return None
    return Project(
        key=key,
        path=path,
        remote=str(raw.get("remote") or ""),
        branch=str(raw.get("branch") or ""),
        last_release=str(raw.get("last_release") or ""),
        parked=bool(raw.get("parked", False)),
        parked_at=str(raw.get("parked_at") or ""),
        archive=str(raw.get("archive") or ""),
    )


def _atomic_write_json(target: Path, payload: object) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".projects-", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def list_projects(*, path: Path | None = None) -> list[Project]:
    """Return all recorded projects from ~/.whyline/projects.json."""
    target = path or projects_path()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    result: list[Project] = []
    for item in raw:
        project = _from_dict(item)
        if project is not None:
            result.append(project)
    return result


def get(key: str, *, path: Path | None = None) -> Project | None:
    """Look up a recorded project by its key."""
    for project in list_projects(path=path):
        if project.key == key:
            return project
    return None


def record(root: Path | str, *, path: Path | None = None) -> Project:
    """Add or refresh `root` in ~/.whyline/projects.json."""
    resolved = Path(root).resolve()
    remote = _git_output(resolved, "remote", "get-url", "origin")
    branch = _current_branch(resolved)
    last_release = _newest_release_tag(resolved)
    key = github_owner_name(remote) or str(resolved)

    target = path or projects_path()
    existing = list_projects(path=target)

    preserved: Project | None = None
    updated: list[Project] = []
    for item in existing:
        if item.key == key or item.path == str(resolved):
            if preserved is None:
                preserved = item
            continue
        updated.append(item)

    entry = Project(
        key=key,
        path=str(resolved),
        remote=remote,
        branch=branch,
        last_release=last_release,
        parked=preserved.parked if preserved is not None else False,
        parked_at=preserved.parked_at if preserved is not None else "",
        archive=preserved.archive if preserved is not None else "",
    )
    updated.append(entry)
    _atomic_write_json(target, [asdict(item) for item in updated])
    return entry


def _git_env() -> dict[str, str]:
    return {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}


def _run_git(run: Run, root: Path, *args: str):
    return run(["git", *args], cwd=root, env=_git_env())


def _default_fetch(root: Path, run: Run) -> None:
    res = _run_git(run, root, "fetch", "origin")
    if getattr(res, "returncode", 1) != 0:
        raise RuntimeError((getattr(res, "stderr", "") or "").strip() or "git fetch failed")


def _dirty_paths(porcelain: str) -> list[str]:
    result: list[str] = []
    for line in porcelain.splitlines():
        if len(line) < 4:
            continue
        item = line[3:]
        if " -> " in item:
            item = item.split(" -> ", 1)[1]
        result.append(item.strip().strip('"'))
    return result


def _check_unpushed_branches(root: Path, run: Run) -> list[Blocker]:
    refs = _run_git(run, root, "for-each-ref", "--format=%(refname:short)", "refs/heads")
    if getattr(refs, "returncode", 1) != 0:
        return []
    blockers: list[Blocker] = []
    for line in (getattr(refs, "stdout", "") or "").splitlines():
        branch = line.strip()
        if not branch:
            continue
        rev = _run_git(run, root, "rev-list", branch, "--not", "--remotes")
        if getattr(rev, "returncode", 1) != 0:
            continue
        commits = [c for c in (getattr(rev, "stdout", "") or "").splitlines() if c.strip()]
        if commits:
            count = len(commits)
            noun = "commit" if count == 1 else "commits"
            blockers.append(
                Blocker("unpushed-branch", f"Branch {branch} has {count} unpushed {noun}")
            )
    return blockers


def _check_stashes(root: Path, run: Run) -> list[Blocker]:
    res = _run_git(run, root, "stash", "list")
    if getattr(res, "returncode", 1) != 0:
        return []
    entries = [line for line in (getattr(res, "stdout", "") or "").splitlines() if line.strip()]
    if not entries:
        return []
    count = len(entries)
    noun = "stash" if count == 1 else "stashes"
    return [Blocker("stash", f"{count} {noun}")]


def _check_dirty_files(root: Path, run: Run) -> list[Blocker]:
    res = _run_git(run, root, "status", "--porcelain", "--untracked-files=all")
    if getattr(res, "returncode", 1) != 0:
        return []
    dirty = _dirty_paths(getattr(res, "stdout", "") or "")
    if not dirty:
        return []
    shown = ", ".join(dirty[:5])
    if len(dirty) > 5:
        detail = f"Uncommitted changes: {shown} (+{len(dirty) - 5} more, {len(dirty)} total)"
    else:
        detail = f"Uncommitted changes: {shown}"
    return [Blocker("dirty", detail)]


def _check_worktrees(root: Path) -> list[Blocker]:
    try:
        all_wt = worktrees.list_all(root)
    except worktrees.WorktreeError:
        return []
    blockers: list[Blocker] = []
    for wt in all_wt:
        if wt.kind == "relay" and wt.exists:
            label = wt.branch or wt.path.name
            blockers.append(Blocker("worktree", f"Relay worktree still exists: {label}"))
    return blockers


def _check_relay_and_release(root: Path) -> list[Blocker]:
    blockers: list[Blocker] = []
    try:
        from whyline_relay import running as relay_running, state as relay_state
    except ImportError:
        relay_running = None
        relay_state = None

    if relay_running is not None:
        live = relay_running.live(root)
        if live is not None:
            task = live.task or "active"
            blockers.append(Blocker("relay-running", f"Relay is running ({task}, pid {live.pid})"))
        elif relay_state is not None:
            paused = relay_state.load(root)
            if paused is not None:
                task = paused.task_id or "task"
                blockers.append(Blocker("relay-paused", f"Relay is paused ({task})"))

    rel = release_state.load(root)
    if rel is not None:
        unfinished = (
            rel.running
            or bool(rel.failed_id)
            or not rel.step_ids
            or any(step not in rel.done for step in rel.step_ids)
        )
        if unfinished:
            blockers.append(Blocker("release", f"Release {rel.version} is not finished"))
    return blockers


def _check_open_relay_prs(root: Path, run: Run) -> tuple[list[Blocker], bool]:
    try:
        res = run(
            ["gh", "pr", "list", "--state", "open", "--json", "number,headRefName,title"],
            cwd=root,
            env=_git_env(),
        )
    except OSError:
        return [], True
    if getattr(res, "returncode", 1) != 0:
        return [], True
    try:
        prs = json.loads(getattr(res, "stdout", "") or "[]")
    except ValueError:
        return [], True
    if not isinstance(prs, list):
        return [], False
    blockers: list[Blocker] = []
    for pr in prs:
        if not isinstance(pr, dict):
            continue
        head = str(pr.get("headRefName") or "")
        if head.startswith("relay/"):
            num = pr.get("number")
            blockers.append(Blocker("open-pr", f"Open PR #{num} from {head}"))
    return blockers, False


def park_check(
    root: Path | str,
    *,
    run: Run = default_run,
    fetch: Callable[[Path], object] | None = None,
) -> list[Blocker]:
    """Return every blocker preventing `root` from being safely parked."""
    resolved = Path(root).resolve()
    blockers: list[Blocker] = []

    remote_res = _run_git(run, resolved, "remote", "get-url", "origin")
    remote_url = (
        (getattr(remote_res, "stdout", "") or "").strip()
        if getattr(remote_res, "returncode", 1) == 0
        else ""
    )
    on_github = github_owner_name(remote_url) is not None
    offline = False

    if not on_github:
        blockers.append(Blocker("origin", _NO_GITHUB_DETAIL))
    else:
        try:
            if fetch is None:
                _default_fetch(resolved, run)
            else:
                res = fetch(resolved)
                if res is not None and getattr(res, "returncode", 0) != 0:
                    offline = True
        except Exception:
            offline = True

    blockers.extend(_check_unpushed_branches(resolved, run))
    blockers.extend(_check_stashes(resolved, run))
    blockers.extend(_check_dirty_files(resolved, run))
    blockers.extend(_check_worktrees(resolved))
    blockers.extend(_check_relay_and_release(resolved))

    if on_github and not offline:
        pr_blockers, pr_offline = _check_open_relay_prs(resolved, run)
        blockers.extend(pr_blockers)
        if pr_offline:
            offline = True

    if offline:
        blockers.append(Blocker("offline", _OFFLINE_DETAIL))

    return blockers


def safe_project_key(key: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", (key or "").strip()).strip(".-")
    return cleaned or "project"


def parked_archive_path(key: str) -> Path:
    return paths.global_whyline_dir() / "parked" / f"{safe_project_key(key)}.tar.gz"


def format_size(num_bytes: int) -> str:
    size = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(size)} B"
            return f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{int(num_bytes)} B"


def folder_size(root: Path) -> int:
    total = 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            fp = Path(dirpath) / name
            try:
                if not fp.is_symlink():
                    total += fp.stat().st_size
            except OSError:
                pass
    return total


def _ignored_whyline_files(root: Path, run: Run) -> list[str]:
    whyline_dir = root / ".whyline"
    if not whyline_dir.exists():
        return []
    res = _run_git(
        run,
        root,
        "ls-files",
        "--others",
        "--ignored",
        "--exclude-standard",
        ".whyline",
    )
    if getattr(res, "returncode", 1) != 0:
        return []
    files: list[str] = []
    for line in (getattr(res, "stdout", "") or "").splitlines():
        rel = line.strip()
        if not rel:
            continue
        candidate = root / rel
        if candidate.is_file():
            files.append(Path(rel).as_posix())
    return files


def _build_archive(root: Path, files: list[str], archive_path: Path) -> None:
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive_path, "w:gz") as tf:
        for rel in files:
            tf.add(root / rel, arcname=rel)


def _verify_archive(archive_path: Path, expected_files: list[str]) -> None:
    with tarfile.open(archive_path, "r:gz") as tf:
        members = {m.name.lstrip("./") for m in tf.getmembers() if m.isfile()}
    missing = [f for f in expected_files if f.lstrip("./") not in members]
    if missing:
        raise ValueError(f"Archive is missing files: {', '.join(missing[:5])}")


def format_park_summary(
    root: Path,
    *,
    dir_bytes: int,
    archive_path: Path,
    archive_bytes: int,
    file_count: int,
    platform: str | None = None,
) -> str:
    plat = platform or sys.platform
    if plat == "darwin":
        next_step = f"Next: move {root} to ~/.Trash and mark the project parked."
    else:
        next_step = (
            f"Next: permanently delete {root} and mark the project parked. "
            f'Type "{root.name}" to confirm.'
        )
    noun = "file" if file_count == 1 else "files"
    return (
        f"Folder: {root} ({format_size(dir_bytes)})\n"
        f"Archive: {archive_path} ({format_size(archive_bytes)}, {file_count} local {noun})\n"
        f"{next_step}"
    )


def _is_confirmed(answer: object, folder_name: str, platform: str) -> bool:
    if platform == "darwin":
        if isinstance(answer, bool):
            return answer
        if isinstance(answer, str):
            return answer.strip().lower() in {"y", "yes"}
        return False
    return isinstance(answer, str) and answer.strip() == folder_name


def _move_to_trash(root: Path, trash_dir: Path) -> Path:
    trash_dir.mkdir(parents=True, exist_ok=True)
    dest = trash_dir / root.name
    if dest.exists():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        dest = trash_dir / f"{root.name}-{stamp}"
        counter = 1
        while dest.exists():
            dest = trash_dir / f"{root.name}-{stamp}-{counter}"
            counter += 1
    shutil.move(str(root), str(dest))
    return dest


def _mark_parked(
    *,
    key: str,
    resolved: Path,
    remote: str,
    branch: str,
    last_release: str,
    archive_path: Path,
    projects_file: Path | None = None,
) -> Project:
    target = projects_file or projects_path()
    existing = list_projects(path=target)
    updated = [
        item for item in existing if item.key != key and item.path != str(resolved)
    ]
    entry = Project(
        key=key,
        path=str(resolved),
        remote=remote,
        branch=branch,
        last_release=last_release,
        parked=True,
        parked_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        archive=str(archive_path),
    )
    updated.append(entry)
    _atomic_write_json(target, [asdict(item) for item in updated])
    return entry


def prepare_park(
    root: Path | str,
    *,
    run: Run = default_run,
    fetch: Callable[[Path], object] | None = None,
    platform: str | None = None,
) -> ParkPlan:
    """Check blockers, build and verify the .whyline archive, and format the summary."""
    resolved = Path(root).resolve()
    plat = platform or sys.platform
    blockers = park_check(resolved, run=run, fetch=fetch)
    if blockers:
        return ParkPlan(resolved=resolved, platform=plat, blockers=blockers)

    remote_res = _run_git(run, resolved, "remote", "get-url", "origin")
    remote = (
        (getattr(remote_res, "stdout", "") or "").strip()
        if getattr(remote_res, "returncode", 1) == 0
        else ""
    )
    branch = _current_branch(resolved)
    last_release = _newest_release_tag(resolved)
    key = github_owner_name(remote) or str(resolved)

    ignored_files = _ignored_whyline_files(resolved, run)
    archive_path = parked_archive_path(key)
    archive_existed = archive_path.exists()

    try:
        _build_archive(resolved, ignored_files, archive_path)
        _verify_archive(archive_path, ignored_files)
    except Exception as exc:
        if not archive_existed:
            try:
                archive_path.unlink(missing_ok=True)
            except OSError:
                pass
        return ParkPlan(
            resolved=resolved,
            key=key,
            remote=remote,
            branch=branch,
            last_release=last_release,
            platform=plat,
            archive=archive_path,
            archive_existed=archive_existed,
            error=f"Archive check failed: {exc}",
        )

    dir_bytes = folder_size(resolved)
    archive_bytes = archive_path.stat().st_size if archive_path.exists() else 0
    summary = format_park_summary(
        resolved,
        dir_bytes=dir_bytes,
        archive_path=archive_path,
        archive_bytes=archive_bytes,
        file_count=len(ignored_files),
        platform=plat,
    )
    return ParkPlan(
        resolved=resolved,
        key=key,
        remote=remote,
        branch=branch,
        last_release=last_release,
        platform=plat,
        archive=archive_path,
        archive_existed=archive_existed,
        archive_bytes=archive_bytes,
        file_count=len(ignored_files),
        summary=summary,
    )


def cancel_park(plan: ParkPlan) -> None:
    """Remove a newly created park archive when the user declines or cancels."""
    if plan.archive is not None and not plan.archive_existed:
        try:
            plan.archive.unlink(missing_ok=True)
        except OSError:
            pass


def finish_park(
    plan: ParkPlan,
    answer: object,
    *,
    trash_dir: Path | None = None,
    projects_file: Path | None = None,
    cleanup_on_cancel: bool = True,
) -> ParkResult:
    """Complete parking for a prepared plan if `answer` confirms it."""
    if plan.blockers:
        return ParkResult(parked=False, blockers=plan.blockers)
    if plan.error or plan.archive is None:
        return ParkResult(parked=False, archive=plan.archive, error=plan.error)

    if not _is_confirmed(answer, plan.resolved.name, plan.platform):
        if cleanup_on_cancel:
            cancel_park(plan)
        return ParkResult(parked=False, archive=plan.archive, cancelled=True)

    destination: Path | None = None
    if plan.platform == "darwin":
        destination = _move_to_trash(plan.resolved, trash_dir or (Path.home() / ".Trash"))
    else:
        shutil.rmtree(plan.resolved)

    entry = _mark_parked(
        key=plan.key,
        resolved=plan.resolved,
        remote=plan.remote,
        branch=plan.branch,
        last_release=plan.last_release,
        archive_path=plan.archive,
        projects_file=projects_file,
    )
    return ParkResult(
        parked=True,
        archive=plan.archive,
        destination=destination,
        project=entry,
    )


def park(
    root: Path | str,
    *,
    confirm: Callable[[str], object],
    run: Run = default_run,
    fetch: Callable[[Path], object] | None = None,
    platform: str | None = None,
    trash_dir: Path | None = None,
    projects_file: Path | None = None,
) -> ParkResult:
    """Archive ignored .whyline files, confirm, remove/trash `root`, and mark parked."""
    plan = prepare_park(root, run=run, fetch=fetch, platform=platform)
    if plan.blockers:
        return ParkResult(parked=False, blockers=plan.blockers)
    if plan.error:
        return ParkResult(parked=False, archive=plan.archive, error=plan.error)

    answer = confirm(plan.summary)
    return finish_park(
        plan,
        answer,
        trash_dir=trash_dir,
        projects_file=projects_file,
        cleanup_on_cancel=True,
    )


def _safe_archive_target(whyline_root: Path, member: tarfile.TarInfo) -> Path:
    raw_name = member.name
    if not raw_name:
        raise ValueError("Unsafe archive member: empty name")
    if raw_name.startswith("/") or raw_name.startswith("\\") or Path(raw_name).is_absolute():
        raise ValueError(f"Unsafe archive member (absolute path): {raw_name}")
    posix_parts = PurePosixPath(raw_name.replace("\\", "/")).parts
    if ".." in posix_parts:
        raise ValueError(f"Unsafe archive member (parent traversal): {raw_name}")
    if member.issym() or member.islnk():
        raise ValueError(f"Unsafe archive member (link): {raw_name}")

    cleaned = raw_name.replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if cleaned == ".whyline":
        rel = ""
    elif cleaned.startswith(".whyline/"):
        rel = cleaned[len(".whyline/") :]
    else:
        rel = cleaned

    dest = (whyline_root / rel).resolve() if rel else whyline_root.resolve()
    base = whyline_root.resolve()
    if dest != base and not dest.is_relative_to(base):
        raise ValueError(f"Unsafe archive member (escapes .whyline): {raw_name}")
    return dest


def _restore_archive(archive_path: Path, target: Path) -> None:
    whyline_root = target / ".whyline"
    with tarfile.open(archive_path, "r:gz") as tf:
        members = tf.getmembers()
        validated: list[tuple[tarfile.TarInfo, Path]] = []
        for member in members:
            dest = _safe_archive_target(whyline_root, member)
            validated.append((member, dest))

        for member, dest in validated:
            if member.isdir():
                dest.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                dest.parent.mkdir(parents=True, exist_ok=True)
                extracted = tf.extractfile(member)
                if extracted is not None:
                    with extracted, open(dest, "wb") as out:
                        shutil.copyfileobj(extracted, out)


def _mark_unparked(
    project: Project,
    target: Path,
    *,
    projects_file: Path | None = None,
) -> Project:
    registry = projects_file or projects_path()
    existing = list_projects(path=registry)
    updated = [
        item
        for item in existing
        if item.key != project.key and item.path != str(target)
    ]
    entry = Project(
        key=project.key,
        path=str(target),
        remote=project.remote,
        branch=_current_branch(target) or project.branch,
        last_release=_newest_release_tag(target) or project.last_release,
        parked=False,
        parked_at="",
        archive=project.archive,
    )
    updated.append(entry)
    _atomic_write_json(registry, [asdict(item) for item in updated])
    return entry


def reopen(
    key: str,
    *,
    dest: Path | str | None = None,
    run: Run = default_run,
    projects_file: Path | None = None,
    on_progress: Callable[[str], None] | None = None,
    on_warning: Callable[[str], None] | None = None,
) -> Path:
    """Clone a parked project, restore its .whyline archive, optionally run uv sync, and unpark it."""
    project = get(key, path=projects_file)
    if project is None:
        raise ValueError(f"Unknown project: {key}")
    if not project.remote:
        raise ValueError(f"Project {key} has no remote to clone from")

    target = Path(dest).expanduser().resolve() if dest is not None else Path(project.path).resolve()
    if target.exists():
        if not target.is_dir():
            raise ValueError(f"Destination exists and is not a directory: {target}")
        if any(target.iterdir()):
            raise ValueError(f"Destination folder is not empty: {target}")

    target.parent.mkdir(parents=True, exist_ok=True)

    if on_progress is not None:
        on_progress(f"Cloning {project.remote} into {target}...")
    clone_res = run(["git", "clone", project.remote, str(target)], cwd=target.parent, env=_git_env())
    if getattr(clone_res, "returncode", 1) != 0:
        detail = (
            (getattr(clone_res, "stderr", "") or "").strip()
            or (getattr(clone_res, "stdout", "") or "").strip()
            or "git clone failed"
        )
        raise RuntimeError(f"git clone failed: {detail}")

    archive_path = Path(project.archive) if project.archive else parked_archive_path(project.key)
    if archive_path.is_file():
        if on_progress is not None:
            on_progress(f"Restoring .whyline files from {archive_path}...")
        _restore_archive(archive_path, target)

    if (target / "uv.lock").is_file():
        if on_progress is not None:
            on_progress("Running uv sync...")
        try:
            sync_res = run(["uv", "sync"], cwd=target, env=_git_env())
            sync_rc = getattr(sync_res, "returncode", 1)
            sync_err = (
                (getattr(sync_res, "stderr", "") or "").strip()
                or (getattr(sync_res, "stdout", "") or "").strip()
            )
        except OSError as exc:
            sync_rc = 1
            sync_err = str(exc)
        if sync_rc != 0:
            warning = f"Warning: uv sync failed: {sync_err or f'exit code {sync_rc}'}"
            if on_warning is not None:
                on_warning(warning)
            else:
                print(warning, file=sys.stderr)
            if on_progress is not None:
                on_progress(warning)

    _mark_unparked(project, target, projects_file=projects_file)
    if on_progress is not None:
        on_progress(f"Reopened {project.key} at {target}.")
    return target
