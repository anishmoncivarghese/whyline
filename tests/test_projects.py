"""Tests for whyline.projects and `whyline project list`."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from whyline import cli, paths, projects
from whyline.console import repl
from whyline.console.session import ConsoleSession


def _init_repo(
    root: Path,
    *,
    remote: str | None = None,
    tags: tuple[str, ...] = (),
    branch: str = "main",
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", branch], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)
    (root / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=root, check=True)
    if remote:
        subprocess.run(["git", "remote", "add", "origin", remote], cwd=root, check=True)
    for tag in tags:
        subprocess.run(["git", "tag", tag], cwd=root, check=True)
    return root


def test_record_and_refresh_preserves_parked_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paths, "global_whyline_dir", lambda: tmp_path / ".whyline")
    repo = _init_repo(
        tmp_path / "app",
        remote="https://github.com/acme/app.git",
        tags=("v0.1.0", "v0.10.0", "v0.2.0", "non-release"),
    )

    first = projects.record(repo)
    assert first.key == "acme/app"
    assert first.path == str(repo.resolve())
    assert first.remote == "https://github.com/acme/app.git"
    assert first.branch == "main"
    assert first.last_release == "v0.10.0"
    assert first.parked is False
    assert projects.get("acme/app") == first

    # Simulate parked metadata written by GIT-15 and verify refresh keeps it.
    registry = projects.projects_path()
    data = json.loads(registry.read_text(encoding="utf-8"))
    data[0]["parked"] = True
    data[0]["parked_at"] = "2026-12-27T00:00:00Z"
    data[0]["archive"] = "/tmp/app.tar.gz"
    registry.write_text(json.dumps(data), encoding="utf-8")

    subprocess.run(["git", "checkout", "-q", "-b", "feature/next"], cwd=repo, check=True)
    subprocess.run(["git", "tag", "v1.0.0"], cwd=repo, check=True)

    refreshed = projects.record(repo)
    assert refreshed.key == "acme/app"
    assert refreshed.branch == "feature/next"
    assert refreshed.last_release == "v1.0.0"
    assert refreshed.parked is True
    assert refreshed.parked_at == "2026-12-27T00:00:00Z"
    assert refreshed.archive == "/tmp/app.tar.gz"
    assert len(projects.list_projects()) == 1


def test_key_with_and_without_github_remote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paths, "global_whyline_dir", lambda: tmp_path / ".whyline")
    gh_ssh = _init_repo(tmp_path / "ssh-repo", remote="git@github.com:octo/widget.git")
    local_only = _init_repo(tmp_path / "local-repo")
    gitlab = _init_repo(tmp_path / "gl-repo", remote="https://gitlab.com/org/proj.git")

    p_ssh = projects.record(gh_ssh)
    p_local = projects.record(local_only)
    p_gl = projects.record(gitlab)

    assert p_ssh.key == "octo/widget"
    assert p_local.key == str(local_only.resolve())
    assert p_gl.key == str(gitlab.resolve())
    assert [p.key for p in projects.list_projects()] == [
        "octo/widget",
        str(local_only.resolve()),
        str(gitlab.resolve()),
    ]


def test_atomic_write_uses_replace_and_leaves_no_temp_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    global_dir = tmp_path / ".whyline"
    monkeypatch.setattr(paths, "global_whyline_dir", lambda: global_dir)
    repo = _init_repo(tmp_path / "atomic-repo")

    calls: list[tuple[Path, Path]] = []
    real_replace = os.replace

    def spy_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        calls.append((Path(src), Path(dst)))
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy_replace)
    projects.record(repo)

    assert len(calls) == 1
    src, dst = calls[0]
    assert dst == global_dir / "projects.json"
    assert src.parent == global_dir
    assert list(global_dir.glob(".projects-*.tmp")) == []

    # If os.replace fails, the existing file stays intact and temp file is cleaned up.
    before = dst.read_text(encoding="utf-8")

    def boom_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom_replace)
    with pytest.raises(OSError, match="disk full"):
        projects.record(repo)

    assert dst.read_text(encoding="utf-8") == before
    assert list(global_dir.glob(".projects-*.tmp")) == []


def test_switch_repo_records_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paths, "global_whyline_dir", lambda: tmp_path / ".whyline")
    repo_a = _init_repo(tmp_path / "repo-a")
    repo_b = _init_repo(tmp_path / "repo-b", remote="https://github.com/team/repo-b.git", tags=("v2.0.0",))
    monkeypatch.chdir(repo_a)
    session = ConsoleSession(root=repo_a)

    event = repl.switch_repo(session, repo_b)
    assert event.kind == "output"
    found = projects.get("team/repo-b")
    assert found is not None
    assert found.path == str(repo_b.resolve())
    assert found.last_release == "v2.0.0"


def test_cli_project_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(paths, "global_whyline_dir", lambda: tmp_path / ".whyline")

    assert cli.main(["project", "list"]) == cli.EXIT_OK
    assert "No projects recorded yet." in capsys.readouterr().out

    repo = _init_repo(
        tmp_path / "demo",
        remote="https://github.com/acme/demo.git",
        tags=("v1.2.3",),
    )
    projects.record(repo)

    assert cli.main(["project", "list"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert str(repo.resolve()) in out
    assert "acme/demo" in out
    assert "v1.2.3" in out
    assert "active" in out
