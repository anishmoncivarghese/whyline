"""Global registry of Whyline projects (~/.whyline/projects.json)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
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
