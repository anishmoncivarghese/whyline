"""Global registry of Whyline projects (~/.whyline/projects.json)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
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
_FETCH_SECONDS = 300.0
_CLONE_SECONDS = 3600.0
# Folders and files git ignores that a tool rebuilds; not worth a warning before parking.
_REBUILT = frozenset({
    ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache",
    ".mypy_cache", ".tox", ".DS_Store",
})
_MAX_NOT_SAVED_SHOWN = 8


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
    staged: Path | None = None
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
    # --prune: a branch deleted on GitHub must not still count as pushed.
    res = run(["git", "fetch", "--prune", "origin"], cwd=root, env=_git_env(),
              timeout=_FETCH_SECONDS)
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


def _unsure(what: str, res: object) -> Blocker:
    """A check that couldn't run blocks: parking removes the folder, so unsure means no."""
    lines = (getattr(res, "stderr", "") or "").strip().splitlines()
    return Blocker("unchecked", f"Couldn't check {what}: {lines[-1] if lines else 'git failed'}")


def _lines(res: object) -> list[str]:
    return [line for line in (getattr(res, "stdout", "") or "").splitlines() if line.strip()]


def _failed(res: object) -> bool:
    return getattr(res, "returncode", 1) != 0


def _check_top_folder(root: Path, run: Run) -> list[Blocker]:
    """Only a project's own top folder can be parked, never a part or a worktree of it."""
    res = _run_git(run, root, "rev-parse", "--show-toplevel")
    if _failed(res):
        return [Blocker("not-a-project", f"{root} is not a git project")]
    top = Path((getattr(res, "stdout", "") or "").strip()).resolve()
    if top != root and not (top.exists() and top.samefile(root)):
        return [Blocker("not-a-project", f"{root} is a folder inside {top}; park {top} instead")]
    if not (root / ".git").is_dir():
        return [Blocker("not-a-project",
                        f"{root} is a worktree of another folder; park the project itself")]
    return []


def _check_unpushed_branches(root: Path, run: Run) -> list[Blocker]:
    refs = _run_git(run, root, "for-each-ref", "--format=%(refname:short)", "refs/heads")
    if _failed(refs):
        return [_unsure("the branches", refs)]
    blockers: list[Blocker] = []
    for line in _lines(refs):
        branch = line.strip()
        rev = _run_git(run, root, "rev-list", f"refs/heads/{branch}", "--not", "--remotes=origin")
        if _failed(rev):
            blockers.append(_unsure(f"branch {branch}", rev))
            continue
        count = len(_lines(rev))
        if count:
            noun = "commit" if count == 1 else "commits"
            blockers.append(
                Blocker("unpushed-branch", f"Branch {branch} has {count} unpushed {noun}")
            )
    # Commits no branch names: a detached checkout, or a tag only this computer has.
    for args, what in (
        (("HEAD",), "the checked-out commit, which is on no branch"),
        (("--tags",), "local tags"),
    ):
        rev = _run_git(run, root, "rev-list", *args, "--not", "--branches", "--remotes=origin")
        if _failed(rev):
            blockers.append(_unsure(what, rev))
        elif _lines(rev):
            blockers.append(Blocker(
                "unpushed-commits", f"{len(_lines(rev))} unpushed commits under {what}"))
    return blockers


def _check_stashes(root: Path, run: Run) -> list[Blocker]:
    res = _run_git(run, root, "stash", "list")
    if _failed(res):
        return [_unsure("the stashes", res)]
    count = len(_lines(res))
    if not count:
        return []
    noun = "stash" if count == 1 else "stashes"
    return [Blocker("stash", f"{count} {noun}")]


def _check_dirty_files(root: Path, run: Run) -> list[Blocker]:
    res = _run_git(run, root, "status", "--porcelain", "--untracked-files=all")
    if _failed(res):
        return [_unsure("for uncommitted changes", res)]
    dirty = _dirty_paths(getattr(res, "stdout", "") or "")
    if not dirty:
        return []
    shown = ", ".join(dirty[:5])
    if len(dirty) > 5:
        detail = f"Uncommitted changes: {shown} (+{len(dirty) - 5} more, {len(dirty)} total)"
    else:
        detail = f"Uncommitted changes: {shown}"
    return [Blocker("dirty", detail)]


def _check_worktrees(root: Path, run: Run) -> list[Blocker]:
    """Any worktree of this project stops working once the project folder is gone."""
    res = _run_git(run, root, "worktree", "list", "--porcelain")
    if _failed(res):
        return [_unsure("the worktrees", res)]
    blockers: list[Blocker] = []
    path: Path | None = None
    branch = ""
    # One blank-line-separated block each; the first is the project folder itself.
    for line in [*(getattr(res, "stdout", "") or "").splitlines(), ""]:
        key, _, value = line.partition(" ")
        if key == "worktree":
            path, branch = Path(value), ""
        elif key == "branch":
            branch = value.removeprefix("refs/heads/")
        elif not line and path is not None:
            if path.exists() and not path.samefile(root):
                blockers.append(Blocker(
                    "worktree", f"Worktree still exists: {branch or path.name} at {path}"))
            path = None
    return blockers


def _local_blockers(root: Path, run: Run) -> list[Blocker]:
    """Everything that can be checked without GitHub."""
    blockers = _check_top_folder(root, run)
    if blockers:
        return blockers
    return [
        *_check_unpushed_branches(root, run),
        *_check_stashes(root, run),
        *_check_dirty_files(root, run),
        *_check_worktrees(root, run),
        *_check_relay_and_release(root),
    ]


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
    blockers = _check_top_folder(resolved, run)
    if blockers:
        return blockers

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

    blockers.extend(_local_blockers(resolved, run))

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
    # The digest keeps a/b-c and a-b/c, which clean to the same name, apart.
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]
    return paths.global_whyline_dir() / "parked" / f"{safe_project_key(key)}-{digest}.tar.gz"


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


def _ls_ignored(root: Path, run: Run, *args: str) -> list[str]:
    """Files git ignores. -z because git otherwise quotes names with accents."""
    res = _run_git(run, root, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", *args)
    if _failed(res):
        raise RuntimeError(_unsure("which files git ignores", res).detail)
    return [name for name in (getattr(res, "stdout", "") or "").split("\0") if name]


def _ignored_whyline_files(root: Path, run: Run) -> list[str]:
    if not (root / ".whyline").exists():
        return []
    return [name for name in _ls_ignored(root, run, "--", ".whyline") if (root / name).is_file()]


def _not_saved(root: Path, run: Run) -> list[str]:
    """Ignored files outside `.whyline`, such as .env: on GitHub nowhere, in the archive neither."""
    kept: list[str] = []
    for name in _ls_ignored(root, run, "--directory"):
        parts = Path(name).parts
        if not parts or parts[0] == ".whyline" or _REBUILT.intersection(parts):
            continue
        if name.endswith(".pyc") or any(part.endswith(".egg-info") for part in parts):
            continue
        kept.append(name)
    return kept


def _build_archive(root: Path, files: list[str], archive_path: Path) -> None:
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    # A link is saved as the file it points to; Reopen refuses links.
    with tarfile.open(archive_path, "w:gz", dereference=True) as tf:
        for rel in files:
            tf.add(root / rel, arcname=rel)
    archive_path.chmod(0o600)  # relay logs and settings are the user's own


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
    not_saved: list[str] | None = None,
) -> str:
    plat = platform or sys.platform
    warning = ""
    if not_saved:
        shown = ", ".join(not_saved[:_MAX_NOT_SAVED_SHOWN])
        more = len(not_saved) - _MAX_NOT_SAVED_SHOWN
        fate = ("They go to the Trash with the folder"
                if plat == "darwin" else "They will be deleted for good")
        warning = (f"Not on GitHub and not in the archive: {shown}"
                   f"{f' (+{more} more)' if more > 0 else ''}. "
                   f"{fate}; copy any you need first.\n")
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
        f"{warning}{next_step}"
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


def _delete_folder(root: Path) -> Path | None:
    """Delete `root` for good; returns where a part that could not be deleted is left.

    Renamed first: that works completely or changes nothing, so a folder another
    program holds open on Windows is refused whole instead of half deleted.
    """
    doomed = root.with_name(f"{root.name}.parked-{os.getpid()}")
    here = Path.cwd()
    if here == root or root in here.parents:
        os.chdir(root.parent)  # Windows can't rename the folder this program is in
    try:
        os.rename(root, doomed)
    except OSError:
        if here.exists():
            os.chdir(here)
        raise

    def writable_then_again(func, path, _why) -> None:
        os.chmod(path, stat.S_IWRITE)  # git's own files are read-only, which Windows refuses
        func(path)

    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(doomed, onexc=writable_then_again)
        else:
            shutil.rmtree(doomed, onerror=writable_then_again)
    except OSError:
        return doomed
    return None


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

    archive_path = parked_archive_path(key)
    # Built beside the last archive, which stays until the user says yes.
    staged = archive_path.with_name(archive_path.name + ".new")

    try:
        ignored_files = _ignored_whyline_files(resolved, run)
        not_saved = _not_saved(resolved, run)
        _build_archive(resolved, ignored_files, staged)
        _verify_archive(staged, ignored_files)
    except Exception as exc:  # noqa: BLE001 - whatever went wrong, nothing is parked
        _drop(staged)
        return ParkPlan(
            resolved=resolved,
            key=key,
            remote=remote,
            branch=branch,
            last_release=last_release,
            platform=plat,
            archive=archive_path,
            error=f"Archive check failed: {exc}",
        )

    dir_bytes = folder_size(resolved)
    archive_bytes = staged.stat().st_size
    summary = format_park_summary(
        resolved,
        dir_bytes=dir_bytes,
        archive_path=archive_path,
        archive_bytes=archive_bytes,
        file_count=len(ignored_files),
        platform=plat,
        not_saved=not_saved,
    )
    return ParkPlan(
        resolved=resolved,
        key=key,
        remote=remote,
        branch=branch,
        last_release=last_release,
        platform=plat,
        archive=archive_path,
        staged=staged,
        archive_bytes=archive_bytes,
        file_count=len(ignored_files),
        summary=summary,
    )


def _drop(path: Path | None) -> None:
    if path is not None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def cancel_park(plan: ParkPlan) -> None:
    """Remove the new archive when the user declines; the last one is untouched."""
    _drop(plan.staged)


def finish_park(
    plan: ParkPlan,
    answer: object,
    *,
    trash_dir: Path | None = None,
    projects_file: Path | None = None,
    cleanup_on_cancel: bool = True,
    run: Run = default_run,
) -> ParkResult:
    """Complete parking for a prepared plan if `answer` confirms it."""
    if plan.blockers:
        return ParkResult(parked=False, blockers=plan.blockers)
    if plan.error or plan.archive is None or plan.staged is None:
        return ParkResult(parked=False, archive=plan.archive, error=plan.error)

    if not _is_confirmed(answer, plan.resolved.name, plan.platform):
        if cleanup_on_cancel:
            cancel_park(plan)
        return ParkResult(parked=False, archive=plan.archive, cancelled=True)

    # The question may have waited a long time; look again at what could have changed.
    blockers = _local_blockers(plan.resolved, run)
    if blockers:
        _drop(plan.staged)
        return ParkResult(parked=False, blockers=blockers)

    destination: Path | None = None
    try:
        os.replace(plan.staged, plan.archive)
        if plan.platform == "darwin":
            destination = _move_to_trash(plan.resolved, trash_dir or (Path.home() / ".Trash"))
        else:
            destination = _delete_folder(plan.resolved)
    except OSError as exc:
        return ParkResult(parked=False, archive=plan.archive,
                          error=f"Could not remove {plan.resolved}: {exc}")

    try:
        entry = _mark_parked(
            key=plan.key,
            resolved=plan.resolved,
            remote=plan.remote,
            branch=plan.branch,
            last_release=plan.last_release,
            archive_path=plan.archive,
            projects_file=projects_file,
        )
    except OSError as exc:
        return ParkResult(
            parked=False, archive=plan.archive, destination=destination,
            error=f"The folder is parked{f' in {destination}' if destination else ''}, but "
                  f"the Projects list could not be saved: {exc}. Archive: {plan.archive}")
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
        run=run,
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


def _checked_members(tf: tarfile.TarFile, target: Path) -> list[tuple[tarfile.TarInfo, Path]]:
    whyline_root = target / ".whyline"
    return [(member, _safe_archive_target(whyline_root, member)) for member in tf.getmembers()]


def _check_archive(archive_path: Path, target: Path) -> None:
    """Refuse a damaged or unsafe archive before anything is cloned."""
    try:
        with tarfile.open(archive_path, "r:gz") as tf:
            _checked_members(tf, target)
    except (OSError, EOFError, tarfile.TarError) as exc:
        raise ValueError(f"The archive {archive_path} can't be read: {exc}") from exc


def _restore_archive(archive_path: Path, target: Path) -> None:
    with tarfile.open(archive_path, "r:gz") as tf:
        validated = _checked_members(tf, target)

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

    archive_path = Path(project.archive) if project.archive else parked_archive_path(project.key)
    has_archive = archive_path.is_file()
    if has_archive:
        _check_archive(archive_path, target)

    target.parent.mkdir(parents=True, exist_ok=True)

    def warn(text: str) -> None:
        if on_warning is not None:
            on_warning(text)
        else:
            print(text, file=sys.stderr)
        if on_progress is not None:
            on_progress(text)

    if on_progress is not None:
        on_progress(f"Cloning {project.remote} into {target}...")
    clone_res = run(["git", "clone", project.remote, str(target)], cwd=target.parent,
                    env=_git_env(), timeout=_CLONE_SECONDS)
    if getattr(clone_res, "returncode", 1) != 0:
        detail = (
            (getattr(clone_res, "stderr", "") or "").strip()
            or (getattr(clone_res, "stdout", "") or "").strip()
            or "git clone failed"
        )
        raise RuntimeError(f"git clone failed: {detail}")

    if not has_archive:
        if project.archive:
            warn(f"Warning: the archive {archive_path} is gone, so whyline's local files "
                 "for this project were not restored")
    else:
        if on_progress is not None:
            on_progress(f"Restoring .whyline files from {archive_path}...")
        _restore_archive(archive_path, target)

    if (target / "uv.lock").is_file():
        if on_progress is not None:
            on_progress("Running uv sync...")
        try:
            sync_res = run(["uv", "sync"], cwd=target, env=_git_env(), timeout=_CLONE_SECONDS)
            sync_rc = getattr(sync_res, "returncode", 1)
            sync_err = (
                (getattr(sync_res, "stderr", "") or "").strip()
                or (getattr(sync_res, "stdout", "") or "").strip()
            )
        except (OSError, subprocess.SubprocessError) as exc:
            sync_rc = 1
            sync_err = str(exc)
        if sync_rc != 0:
            warn(f"Warning: uv sync failed: {sync_err or f'exit code {sync_rc}'}")

    _mark_unparked(project, target, projects_file=projects_file)
    if on_progress is not None:
        on_progress(f"Reopened {project.key} at {target}.")
    return target
