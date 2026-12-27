"""Global registry of Whyline projects (~/.whyline/projects.json)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlparse

from whyline import paths

_SCP_GITHUB_RE = re.compile(r"^[^@]+@github\.com:([^/]+)/([^/]+?)(?:\.git)?/?$", re.IGNORECASE)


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
