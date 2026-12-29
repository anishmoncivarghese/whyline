"""Tests for release rehearsal in a detached temporary worktree."""

from __future__ import annotations

import os
import subprocess
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from whyline.release import engine, rehearse, state
from whyline.release.config import ReleaseConfig, Targets
from whyline.release.engine import AlreadyReleasing
from whyline.security.settings import SecuritySettings


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _init_repo(tmp_path: Path) -> tuple[Path, Path]:
    """Create a real bare origin and a working clone with a pyproject.toml."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(origin)], check=True, capture_output=True)

    repo = tmp_path / "repo"
    subprocess.run(["git", "clone", str(origin), str(repo)], check=True, capture_output=True)
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")

    (repo / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    _git(repo, "add", "pyproject.toml")
    _git(repo, "commit", "-m", "feat: initial release")
    _git(repo, "push", "-u", "origin", "main")

    # Add a second commit not yet pushed to origin/main
    (repo / "hello.py").write_text('print("hello")\n', encoding="utf-8")
    _git(repo, "add", "hello.py")
    _git(repo, "commit", "-m", "feat: add greeting")
    return repo, origin


def _fake_run(args, cwd=None, **kwargs):
    """Run real git commands; fake gh commands so tests never touch the network."""
    if args[0] == "git":
        proc = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
        return SimpleNamespace(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)
    if args[0] == "gh":
        # Non-protected branch, no existing release
        return SimpleNamespace(returncode=1, stdout="", stderr="not found")
    proc = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    return SimpleNamespace(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


def _snapshot(repo: Path) -> tuple[str, str, str, bool]:
    status = _git(repo, "status", "--porcelain")
    refs = _git(repo, "for-each-ref")
    worktrees = _git(repo, "worktree", "list", "--porcelain")
    has_state = state.path(repo).exists()
    return status, refs, worktrees, has_state


def _base_cfg(**overrides) -> ReleaseConfig:
    defaults = dict(
        mode="ask",
        branch="main",
        bring_in_main=False,
        notes="docs/releases/v{version}.md",
        notes_review=False,
        checks=("true",),
        security=SecuritySettings(secrets="off", code="off", contents="off", audit="off"),
    )
    defaults.update(overrides)
    return ReleaseConfig(**defaults)


def _fake_agent(_prompt: str) -> str:
    return "<notes>\n## New\n- Add greeting\n</notes>"


def test_rehearse_leaves_no_trace(tmp_path):
    repo, _origin = _init_repo(tmp_path)
    before = _snapshot(repo)

    # 1. Success
    res = rehearse.run(
        repo,
        _base_cfg(),
        "0.2.0",
        run=_fake_run,
        fetch=lambda _r, _b: None,
        ask_agent=_fake_agent,
        ready_check=lambda: [],
    )
    assert res.ok is True
    assert _snapshot(repo) == before

    # 2. Failure (failing check)
    res_fail = rehearse.run(
        repo,
        _base_cfg(checks=("false",)),
        "0.2.0",
        run=_fake_run,
        fetch=lambda _r, _b: None,
        ask_agent=_fake_agent,
        ready_check=lambda: [],
    )
    assert res_fail.ok is False
    assert _snapshot(repo) == before

    # 3. Cancel
    cancel = threading.Event()
    cancel.set()
    res_cancel = rehearse.run(
        repo,
        _base_cfg(),
        "0.2.0",
        run=_fake_run,
        fetch=lambda _r, _b: None,
        ask_agent=_fake_agent,
        cancel_event=cancel,
        ready_check=lambda: [],
    )
    assert res_cancel.ok is False
    assert _snapshot(repo) == before


def test_rehearse_stops_before_irreversible(tmp_path):
    repo, _origin = _init_repo(tmp_path)
    seen_commands: list[list[str]] = []

    def tracking_run(args, cwd=None, **kwargs):
        seen_commands.append(list(args))
        return _fake_run(args, cwd=cwd, **kwargs)

    res = rehearse.run(
        repo,
        _base_cfg(),
        "0.2.0",
        run=tracking_run,
        fetch=lambda _r, _b: None,
        ask_agent=_fake_agent,
        ready_check=lambda: [],
    )
    assert res.ok is True
    assert res.stopped_at == "Push to main"
    assert res.failed is None
    assert res.version == "0.2.0"
    assert "feat: add greeting" in res.commits
    assert "Add greeting" in res.notes.text
    # No push or tag command was ever executed
    assert not any(cmd[:2] == ["git", "push"] for cmd in seen_commands)
    assert not any(cmd[:2] == ["git", "tag"] for cmd in seen_commands)


def test_rehearse_failing_check_reported_as_failed(tmp_path):
    repo, _origin = _init_repo(tmp_path)

    res = rehearse.run(
        repo,
        _base_cfg(checks=("echo bad && exit 1",)),
        "0.2.0",
        run=_fake_run,
        fetch=lambda _r, _b: None,
        ask_agent=_fake_agent,
        ready_check=lambda: [],
    )
    assert res.ok is False
    assert res.failed is not None
    assert res.failed.title == "Run checks"
    assert "Check failed" in res.failed.reason
    assert len(res.checks) == 1
    assert res.checks[0].ok is False
    assert res.checks[0].command == "echo bad && exit 1"


def test_rehearse_would_lines_direct_flow(tmp_path, monkeypatch):
    from whyline.release import targets

    repo, _origin = _init_repo(tmp_path)
    cfg = _base_cfg(targets=Targets(github=True, pypi=True))
    monkeypatch.setattr(targets.REGISTRY["pypi"], "ready_items", lambda *a, **k: [])

    res = rehearse.run(
        repo,
        cfg,
        "0.3.74",
        run=_fake_run,
        fetch=lambda _r, _b: None,
        ask_agent=_fake_agent,
        ready_check=lambda: [],
    )
    assert res.ok is True
    # 1 unpushed commit + 1 release commit made in the rehearsal worktree = 2 commits
    assert "Push 2 commits to origin/main" in res.would
    assert "Tag v0.3.74" in res.would
    assert "Create the GitHub release" in res.would
    assert "Publish to PyPI" in res.would


def test_rehearse_refused_during_running_release(tmp_path):
    repo, _origin = _init_repo(tmp_path)
    state.save(repo, state.State("0.2.0", ["ready"], running=True, pid=os.getpid()))

    with pytest.raises(AlreadyReleasing):
        rehearse.run(
            repo,
            _base_cfg(),
            "0.2.0",
            run=_fake_run,
            fetch=lambda _r, _b: None,
            ask_agent=_fake_agent,
            ready_check=lambda: [],
        )


def test_rehearse_collects_artifacts(tmp_path):
    repo, _origin = _init_repo(tmp_path)

    def build_artifact(command, cwd, on_line):
        dist = cwd / "dist"
        dist.mkdir(exist_ok=True)
        whl = dist / "demo-0.2.0-py3-none-any.whl"
        with zipfile.ZipFile(whl, "w") as zf:
            zf.writestr("demo/__init__.py", "")
            zf.writestr("demo/app.py", "x = 1\n")
        return 0, ["built"]

    res = rehearse.run(
        repo,
        _base_cfg(checks=("build",)),
        "0.2.0",
        run=_fake_run,
        fetch=lambda _r, _b: None,
        ask_agent=_fake_agent,
        run_shell=build_artifact,
        ready_check=lambda: [],
    )
    assert res.ok is True
    assert len(res.artifacts) == 1
    assert res.artifacts[0].name == "demo-0.2.0-py3-none-any.whl"
    assert res.artifacts[0].size > 0
    assert res.artifacts[0].file_count == 2
