"""Tests for whyline.gitflow."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from whyline.gitflow import Fresh, default_branch, freshen, may_start, on_github
from whyline.release.ready import Result

_READ_ONLY_GIT = frozenset({
    "remote",
    "symbolic-ref",
    "rev-parse",
    "rev-list",
    "status",
})


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo_with_origin(tmp_path: Path) -> tuple[Path, Path]:
    """Create a bare origin and a local clone on `main`, both at one commit."""
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", "-b", "main", str(origin))

    local = tmp_path / "local"
    _git(tmp_path, "clone", str(origin), str(local))
    _git(local, "config", "user.name", "Test")
    _git(local, "config", "user.email", "test@example.com")
    (local / "README.md").write_text("hello\n", encoding="utf-8")
    _git(local, "add", "README.md")
    _git(local, "commit", "-m", "init")
    _git(local, "push", "-u", "origin", "main")
    return local, origin


def _push_remote_commit(tmp_path: Path, origin: Path, filename: str, message: str) -> str:
    other = tmp_path / f"other-{filename}"
    _git(tmp_path, "clone", str(origin), str(other))
    _git(other, "config", "user.name", "Other")
    _git(other, "config", "user.email", "other@example.com")
    (other / filename).write_text(f"{message}\n", encoding="utf-8")
    _git(other, "add", filename)
    _git(other, "commit", "-m", message)
    _git(other, "push", "origin", "main")
    return _git(other, "rev-parse", "HEAD")


def _assert_only_safe_git_commands(calls: list[list[str]]) -> None:
    for args in calls:
        assert args[0] == "git"
        sub = args[1]
        if sub in _READ_ONLY_GIT:
            continue
        if sub == "fetch":
            continue
        if sub == "merge":
            assert "--ff-only" in args, f"non-ff merge attempted: {args}"
            continue
        pytest.fail(f"unexpected mutating git command: {args}")


def test_stale_main_is_updated_or_refused(tmp_path: Path) -> None:
    local, origin = _init_repo_with_origin(tmp_path)
    new_sha = _push_remote_commit(tmp_path, origin, "remote1.txt", "remote 1")

    # Dirty tree behind origin -> refused (behind_dirty)
    (local / "README.md").write_text("dirty\n", encoding="utf-8")
    dirty_res = freshen(local)
    assert dirty_res.state == "behind_dirty"
    assert "README.md" in dirty_res.detail
    assert not may_start(dirty_res)

    # Clean tree behind origin -> fast-forwarded (updated)
    _git(local, "checkout", "--", "README.md")
    updated = freshen(local)
    assert updated.state == "updated"
    assert "1 commit" in updated.detail
    assert may_start(updated)
    assert _git(local, "rev-parse", "HEAD") == new_sha

    # Now equal -> current
    current = freshen(local)
    assert current.state == "current"
    assert may_start(current)


def test_offline_start_goes_on(tmp_path: Path) -> None:
    local, _ = _init_repo_with_origin(tmp_path)

    def fail_fetch(root: Path, branch: str) -> None:
        raise RuntimeError("Could not resolve host: github.com")

    res = freshen(local, fetch=fail_fetch)
    assert res.state == "offline"
    assert res.detail == "Couldn't reach GitHub; starting from your local main"
    assert may_start(res)


class FakeGit:
    """Fake git runner recording all commands and returning scripted results."""

    def __init__(self, responses: dict[tuple[str, ...], Result]) -> None:
        self.responses = responses
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], *, cwd: Path | str | None = None) -> Result:
        self.calls.append(list(args))
        key = tuple(args[1:])  # strip leading "git"
        if key in self.responses:
            return self.responses[key]
        # Prefix match for convenience
        for k, v in self.responses.items():
            if key[: len(k)] == k:
                return v
        return Result(0, "")


def test_each_state_with_fake_run(tmp_path: Path) -> None:
    # 1. no_remote
    fake = FakeGit({("remote", "get-url", "origin"): Result(2, "", "No such remote")})
    res = freshen(tmp_path, run=fake)
    assert res.state == "no_remote"
    assert may_start(res)
    _assert_only_safe_git_commands(fake.calls)

    # 2. offline (via failed fetch in run)
    fake = FakeGit({
        ("remote", "get-url", "origin"): Result(0, "https://github.com/o/r.git\n"),
        ("symbolic-ref", "--short", "refs/remotes/origin/HEAD"): Result(0, "origin/main\n"),
        ("rev-parse", "--abbrev-ref", "HEAD"): Result(0, "main\n"),
        ("fetch", "origin", "main"): Result(128, "", "fatal: unable to access"),
    })
    res = freshen(tmp_path, run=fake)
    assert res.state == "offline"
    assert res.detail == "Couldn't reach GitHub; starting from your local main"
    assert may_start(res)
    _assert_only_safe_git_commands(fake.calls)

    # 3. off_main (behind)
    fake = FakeGit({
        ("remote", "get-url", "origin"): Result(0, "https://github.com/o/r.git\n"),
        ("symbolic-ref", "--short", "refs/remotes/origin/HEAD"): Result(0, "origin/main\n"),
        ("rev-parse", "--abbrev-ref", "HEAD"): Result(0, "feat/x\n"),
        ("fetch", "origin", "main"): Result(0, ""),
        ("rev-list", "--left-right", "--count", "HEAD...origin/main"): Result(0, "1\t3\n"),
    })
    res = freshen(tmp_path, run=fake)
    assert res.state == "off_main"
    assert res.detail == "You're on feat/x, 3 commits behind origin/main"
    assert not may_start(res)
    _assert_only_safe_git_commands(fake.calls)

    # 3b. off_main (up to date)
    fake = FakeGit({
        ("remote", "get-url", "origin"): Result(0, "https://github.com/o/r.git\n"),
        ("symbolic-ref", "--short", "refs/remotes/origin/HEAD"): Result(0, "origin/main\n"),
        ("rev-parse", "--abbrev-ref", "HEAD"): Result(0, "feat/y\n"),
        ("fetch", "origin", "main"): Result(0, ""),
        ("rev-list", "--left-right", "--count", "HEAD...origin/main"): Result(0, "2\t0\n"),
    })
    res = freshen(tmp_path, run=fake)
    assert res.state == "off_main"
    assert res.detail == "You're on feat/y, up to date with origin/main"
    assert not may_start(res)
    _assert_only_safe_git_commands(fake.calls)

    # 4. current
    fake = FakeGit({
        ("remote", "get-url", "origin"): Result(0, "https://github.com/o/r.git\n"),
        ("symbolic-ref", "--short", "refs/remotes/origin/HEAD"): Result(0, "origin/main\n"),
        ("rev-parse", "--abbrev-ref", "HEAD"): Result(0, "main\n"),
        ("fetch", "origin", "main"): Result(0, ""),
        ("rev-list", "--left-right", "--count", "HEAD...origin/main"): Result(0, "0\t0\n"),
    })
    res = freshen(tmp_path, run=fake)
    assert res.state == "current"
    assert may_start(res)
    _assert_only_safe_git_commands(fake.calls)

    # 5. updated
    fake = FakeGit({
        ("remote", "get-url", "origin"): Result(0, "https://github.com/o/r.git\n"),
        ("symbolic-ref", "--short", "refs/remotes/origin/HEAD"): Result(0, "origin/main\n"),
        ("rev-parse", "--abbrev-ref", "HEAD"): Result(0, "main\n"),
        ("fetch", "origin", "main"): Result(0, ""),
        ("rev-list", "--left-right", "--count", "HEAD...origin/main"): Result(0, "0\t4\n"),
        ("status", "--porcelain"): Result(0, ""),
        ("merge", "--ff-only", "origin/main"): Result(0, "Fast-forward\n"),
    })
    res = freshen(tmp_path, run=fake)
    assert res.state == "updated"
    assert res.detail == "Brought in 4 commits from GitHub"
    assert may_start(res)
    assert ["git", "fetch", "origin", "main"] in fake.calls
    assert ["git", "merge", "--ff-only", "origin/main"] in fake.calls
    _assert_only_safe_git_commands(fake.calls)

    # 6. behind_dirty (names up to 5 changed files)
    porcelain = "\n".join(f" M file{i}.py" for i in range(1, 8)) + "\n"
    fake = FakeGit({
        ("remote", "get-url", "origin"): Result(0, "https://github.com/o/r.git\n"),
        ("symbolic-ref", "--short", "refs/remotes/origin/HEAD"): Result(0, "origin/main\n"),
        ("rev-parse", "--abbrev-ref", "HEAD"): Result(0, "main\n"),
        ("fetch", "origin", "main"): Result(0, ""),
        ("rev-list", "--left-right", "--count", "HEAD...origin/main"): Result(0, "0\t2\n"),
        ("status", "--porcelain"): Result(0, porcelain),
    })
    res = freshen(tmp_path, run=fake)
    assert res.state == "behind_dirty"
    for i in range(1, 6):
        assert f"file{i}.py" in res.detail
    assert "file6.py" not in res.detail
    assert "+2 more" in res.detail
    assert not may_start(res)
    assert not any(c[1] == "merge" for c in fake.calls)
    _assert_only_safe_git_commands(fake.calls)

    # 7. diverged
    fake = FakeGit({
        ("remote", "get-url", "origin"): Result(0, "https://github.com/o/r.git\n"),
        ("symbolic-ref", "--short", "refs/remotes/origin/HEAD"): Result(0, "origin/main\n"),
        ("rev-parse", "--abbrev-ref", "HEAD"): Result(0, "main\n"),
        ("fetch", "origin", "main"): Result(0, ""),
        ("rev-list", "--left-right", "--count", "HEAD...origin/main"): Result(0, "2\t1\n"),
    })
    res = freshen(tmp_path, run=fake)
    assert res.state == "diverged"
    assert res.detail == "2 local commits aren't on GitHub"
    assert not may_start(res)
    assert not any(c[1] == "merge" for c in fake.calls)
    _assert_only_safe_git_commands(fake.calls)


def test_default_branch_precedence(tmp_path: Path) -> None:
    # 1. Falls back to "main" when neither release.toml nor origin/HEAD exists
    fake_none = FakeGit({
        ("symbolic-ref", "--short", "refs/remotes/origin/HEAD"): Result(1, ""),
    })
    assert default_branch(tmp_path, run=fake_none) == "main"

    # 2. Uses origin/HEAD when no release.toml exists
    fake_head = FakeGit({
        ("symbolic-ref", "--short", "refs/remotes/origin/HEAD"): Result(0, "origin/master\n"),
    })
    assert default_branch(tmp_path, run=fake_head) == "master"

    # 3. Prefers ReleaseConfig.branch when .whyline/release.toml exists
    (tmp_path / ".whyline").mkdir()
    (tmp_path / ".whyline" / "release.toml").write_text(
        '[release]\nbranch = "trunk"\n',
        encoding="utf-8",
    )
    assert default_branch(tmp_path, run=fake_head) == "trunk"


def test_on_github(tmp_path: Path) -> None:
    # GitHub HTTPS remote with origin/main present -> ""
    fake_ok = FakeGit({
        ("remote", "get-url", "origin"): Result(0, "https://github.com/org/repo.git\n"),
        ("symbolic-ref", "--short", "refs/remotes/origin/HEAD"): Result(0, "origin/main\n"),
        ("rev-parse", "--verify", "refs/remotes/origin/main"): Result(0, "abc123\n"),
    })
    assert on_github(tmp_path, run=fake_ok) == ""

    # GitHub SSH remote with origin/main missing -> not published
    fake_unpushed = FakeGit({
        ("remote", "get-url", "origin"): Result(0, "git@github.com:org/repo.git\n"),
        ("symbolic-ref", "--short", "refs/remotes/origin/HEAD"): Result(1, ""),
        ("rev-parse", "--verify", "refs/remotes/origin/main"): Result(1, "", "Needed a single revision"),
    })
    assert on_github(tmp_path, run=fake_unpushed) == "Not on GitHub yet; publish it first"

    # Non-GitHub remote
    fake_gitlab = FakeGit({
        ("remote", "get-url", "origin"): Result(0, "https://gitlab.com/org/repo.git\n"),
    })
    assert on_github(tmp_path, run=fake_gitlab) == "origin isn't on GitHub"

    # No remote
    fake_no_remote = FakeGit({
        ("remote", "get-url", "origin"): Result(2, "", "No such remote"),
    })
    assert on_github(tmp_path, run=fake_no_remote) == "Not on GitHub yet; publish it first"


def test_may_start_all_states() -> None:
    assert may_start(Fresh("current"))
    assert may_start(Fresh("updated"))
    assert may_start(Fresh("offline"))
    assert may_start(Fresh("no_remote"))
    assert not may_start(Fresh("behind_dirty"))
    assert not may_start(Fresh("diverged"))
    assert not may_start(Fresh("off_main"))
