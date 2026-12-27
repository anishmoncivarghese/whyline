"""Tests for whyline.projects and `whyline project list`."""

from __future__ import annotations

import json
import os
import subprocess
import tarfile
from pathlib import Path

import pytest

from whyline import cli, paths, projects, worktrees
from whyline.console import repl
from whyline.console.session import ConsoleSession
from whyline.release import state as release_state
from whyline.release.ready import Result, default_run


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


def _init_repo_with_bare_origin(
    tmp_path: Path,
    name: str = "app",
) -> tuple[Path, Path]:
    bare = tmp_path / f"{name}-origin.git"
    bare.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main"], cwd=bare, check=True)
    repo = _init_repo(tmp_path / name, remote=str(bare))
    subprocess.run(["git", "push", "-q", "-u", "origin", "main"], cwd=repo, check=True)
    return repo, bare


def _gh_run(
    prs: list[dict[str, object]] | None = None,
    *,
    gh_returncode: int = 0,
    github_url: str | None = "https://github.com/acme/app.git",
):
    def _run(args, *, cwd=None, env=None, timeout=30.0):
        if args and args[0] == "gh":
            return Result(gh_returncode, json.dumps(prs or []), "" if gh_returncode == 0 else "network error")
        if github_url is not None and args == ["git", "remote", "get-url", "origin"]:
            return Result(0, github_url + "\n", "")
        return default_run(args, cwd=cwd, env=env, timeout=timeout)

    return _run


def test_park_check_clean_pushed_project_is_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paths, "global_whyline_dir", lambda: tmp_path / ".whyline")
    repo, _ = _init_repo_with_bare_origin(tmp_path, "clean")

    # Non-relay open PRs do not block parking.
    run = _gh_run([{"number": 7, "headRefName": "feature/ui", "title": "UI"}])
    assert projects.park_check(repo, run=run) == []


def test_park_check_finds_every_blocker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from whyline_relay import running as relay_running, state as relay_state

    monkeypatch.setattr(paths, "global_whyline_dir", lambda: tmp_path / ".whyline")

    # 1. Unpushed local branch (with commit count)
    repo, _ = _init_repo_with_bare_origin(tmp_path, "unpushed")
    subprocess.run(["git", "checkout", "-q", "-b", "feature/wip"], cwd=repo, check=True)
    for i in range(2):
        (repo / f"f{i}.txt").write_text(f"{i}\n", encoding="utf-8")
        subprocess.run(["git", "add", f"f{i}.txt"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-q", "-m", f"c{i}"], cwd=repo, check=True)
    blockers = projects.park_check(repo, run=_gh_run())
    assert len(blockers) == 1
    assert blockers[0].kind == "unpushed-branch"
    assert "feature/wip" in blockers[0].detail
    assert "2" in blockers[0].detail

    # 2. Stashes
    repo, _ = _init_repo_with_bare_origin(tmp_path, "stashed")
    (repo / "README.md").write_text("dirty\n", encoding="utf-8")
    subprocess.run(["git", "stash", "push", "-q", "-m", "wip"], cwd=repo, check=True)
    blockers = projects.park_check(repo, run=_gh_run())
    assert len(blockers) == 1
    assert blockers[0].kind == "stash"
    assert "1" in blockers[0].detail

    # 3. Changed or untracked files git doesn't ignore (up to 5 named, then count)
    repo, _ = _init_repo_with_bare_origin(tmp_path, "dirty")
    (repo / ".gitignore").write_text("ignored.tmp\n", encoding="utf-8")
    subprocess.run(["git", "add", ".gitignore"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "gitignore"], cwd=repo, check=True)
    subprocess.run(["git", "push", "-q", "origin", "main"], cwd=repo, check=True)
    (repo / "ignored.tmp").write_text("skip\n", encoding="utf-8")
    for i in range(6):
        (repo / f"u{i}.txt").write_text("x\n", encoding="utf-8")
    blockers = projects.park_check(repo, run=_gh_run())
    assert len(blockers) == 1
    assert blockers[0].kind == "dirty"
    assert "ignored.tmp" not in blockers[0].detail
    assert "u0.txt" in blockers[0].detail
    assert "u4.txt" in blockers[0].detail
    assert "u5.txt" not in blockers[0].detail
    assert "6" in blockers[0].detail

    # 4. Existing relay worktree from worktrees.list_all
    repo, _ = _init_repo_with_bare_origin(tmp_path, "wt")
    wt_path = worktrees.make(repo, "relay", "plan-one")
    assert wt_path.exists()
    blockers = projects.park_check(repo, run=_gh_run())
    assert any(b.kind == "worktree" and "relay/plan-one" in b.detail for b in blockers)

    # 5a. Relay running
    repo, _ = _init_repo_with_bare_origin(tmp_path, "relay-run")
    relay_running.start_turn(repo, "claude", "TASK-1", 1)
    try:
        blockers = projects.park_check(repo, run=_gh_run())
        assert any(b.kind == "relay-running" and "TASK-1" in b.detail for b in blockers)
    finally:
        relay_running.clear(repo)

    # 5b. Relay paused
    repo, _ = _init_repo_with_bare_origin(tmp_path, "relay-pause")
    relay_state.save(
        repo,
        relay_state.RelayState(
            plan="plan.md",
            branch="main",
            task_id="TASK-2",
            round=1,
            base_commit="abc",
            paused_reason="blocked",
            log_path="",
        ),
    )
    blockers = projects.park_check(repo, run=_gh_run())
    assert any(b.kind == "relay-paused" and "TASK-2" in b.detail for b in blockers)

    # 5c. Release not finished
    repo, _ = _init_repo_with_bare_origin(tmp_path, "release-wip")
    release_state.save(
        repo,
        release_state.State(version="v1.0.0", step_ids=["tag", "push"], done=["tag"]),
    )
    blockers = projects.park_check(repo, run=_gh_run())
    assert len(blockers) == 1
    assert blockers[0].kind == "release"
    assert "v1.0.0" in blockers[0].detail

    # 6. Open PR from relay/* branch
    repo, _ = _init_repo_with_bare_origin(tmp_path, "open-pr")
    run = _gh_run(
        [
            {"number": 42, "headRefName": "relay/my-plan", "title": "Plan"},
            {"number": 43, "headRefName": "feature/other", "title": "Other"},
        ]
    )
    blockers = projects.park_check(repo, run=run)
    assert len(blockers) == 1
    assert blockers[0].kind == "open-pr"
    assert "42" in blockers[0].detail
    assert "relay/my-plan" in blockers[0].detail

    # 7. No origin on GitHub
    repo = _init_repo(tmp_path / "no-gh")
    blockers = projects.park_check(repo, run=_gh_run(github_url=None))
    assert any(
        b.kind == "origin" and b.detail == "Not on GitHub; parking would lose it"
        for b in blockers
    )

    # 8. Offline (fetch fails)
    repo, _ = _init_repo_with_bare_origin(tmp_path, "offline")

    def failing_fetch(_root: Path) -> None:
        raise RuntimeError("could not resolve host")

    blockers = projects.park_check(repo, run=_gh_run(), fetch=failing_fetch)
    assert blockers == [
        projects.Blocker("offline", "Couldn't reach GitHub to check; try again online")
    ]


def test_park_asks_and_saves_local_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    global_dir = tmp_path / ".whyline"
    trash_dir = tmp_path / "Trash"
    monkeypatch.setattr(paths, "global_whyline_dir", lambda: global_dir)

    repo, _ = _init_repo_with_bare_origin(tmp_path, "park-me")
    (repo / ".gitignore").write_text(".whyline/local.json\n.whyline/logs/\n", encoding="utf-8")
    (repo / ".whyline").mkdir(parents=True, exist_ok=True)
    (repo / ".whyline" / "tracked.json").write_text('{"shared": true}\n', encoding="utf-8")
    subprocess.run(["git", "add", ".gitignore", ".whyline/tracked.json"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "add whyline tracked"], cwd=repo, check=True)
    subprocess.run(["git", "push", "-q", "origin", "main"], cwd=repo, check=True)

    # Ignored local files under .whyline/
    (repo / ".whyline" / "local.json").write_text('{"secret": 1}\n', encoding="utf-8")
    (repo / ".whyline" / "logs").mkdir(parents=True, exist_ok=True)
    (repo / ".whyline" / "logs" / "run.log").write_text("line 1\n", encoding="utf-8")

    # Pre-create a clashing name in Trash to verify timestamp suffix handling.
    (trash_dir / "park-me").mkdir(parents=True, exist_ok=True)

    run = _gh_run()
    prompts: list[str] = []

    # 1. Saying no changes nothing.
    no_res = projects.park(
        repo,
        confirm=lambda p: (prompts.append(p), False)[1],
        run=run,
        platform="darwin",
        trash_dir=trash_dir,
    )
    assert no_res.parked is False
    assert no_res.cancelled is True
    assert repo.exists()
    assert no_res.archive is not None and not no_res.archive.exists()
    assert projects.get("acme/app") is None
    assert len(prompts) == 1
    assert str(repo.resolve()) in prompts[0]
    assert "Trash" in prompts[0]

    # 2. Saying yes archives ignored .whyline files, moves to Trash, marks parked.
    yes_res = projects.park(
        repo,
        confirm=lambda p: True,
        run=run,
        platform="darwin",
        trash_dir=trash_dir,
    )
    assert yes_res.parked is True
    assert not repo.exists()
    assert yes_res.destination is not None
    assert yes_res.destination.parent == trash_dir
    assert yes_res.destination.name.startswith("park-me-")
    assert (yes_res.destination / "README.md").exists()

    assert yes_res.archive is not None and yes_res.archive.exists()
    with tarfile.open(yes_res.archive, "r:gz") as tf:
        names = set(tf.getnames())
    assert ".whyline/local.json" in names
    assert ".whyline/logs/run.log" in names
    assert ".whyline/tracked.json" not in names

    saved = projects.get("acme/app")
    assert saved is not None
    assert saved.parked is True
    assert saved.parked_at != ""
    assert saved.archive == str(yes_res.archive)


def test_park_refuses_with_blockers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paths, "global_whyline_dir", lambda: tmp_path / ".whyline")
    repo, _ = _init_repo_with_bare_origin(tmp_path, "blocked")
    (repo / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")

    called = False

    def _confirm(_prompt: str) -> bool:
        nonlocal called
        called = True
        return True

    res = projects.park(repo, confirm=_confirm, run=_gh_run(), platform="darwin")
    assert res.parked is False
    assert res.blockers
    assert any(b.kind == "dirty" for b in res.blockers)
    assert called is False
    assert repo.exists()


def test_park_off_macos_requires_typed_folder_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paths, "global_whyline_dir", lambda: tmp_path / ".whyline")
    repo, _ = _init_repo_with_bare_origin(tmp_path, "linux-proj")
    run = _gh_run()

    # Boolean True or wrong name must not delete.
    res_bool = projects.park(repo, confirm=lambda _p: True, run=run, platform="linux")
    assert res_bool.parked is False
    assert res_bool.cancelled is True
    assert repo.exists()

    res_wrong = projects.park(repo, confirm=lambda _p: "wrong-name", run=run, platform="linux")
    assert res_wrong.parked is False
    assert res_wrong.cancelled is True
    assert repo.exists()

    # Exact folder name deletes and marks parked.
    res_ok = projects.park(repo, confirm=lambda _p: "linux-proj", run=run, platform="linux")
    assert res_ok.parked is True
    assert res_ok.destination is None
    assert not repo.exists()
    saved = projects.get("acme/app")
    assert saved is not None and saved.parked is True


def test_park_stops_before_move_when_archive_check_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paths, "global_whyline_dir", lambda: tmp_path / ".whyline")
    repo, _ = _init_repo_with_bare_origin(tmp_path, "bad-archive")

    def _bad_verify(_archive: Path, _expected: list[str]) -> None:
        raise ValueError("corrupt tar.gz")

    monkeypatch.setattr(projects, "_verify_archive", _bad_verify)

    confirm_called = False

    def _confirm(_prompt: str) -> bool:
        nonlocal confirm_called
        confirm_called = True
        return True

    res = projects.park(
        repo,
        confirm=_confirm,
        run=_gh_run(),
        platform="darwin",
        trash_dir=tmp_path / "Trash",
    )
    assert res.parked is False
    assert "corrupt tar.gz" in res.error
    assert confirm_called is False
    assert repo.exists()
    assert projects.get("acme/app") is None


def test_cli_project_park_has_no_yes_flag_and_asks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(paths, "global_whyline_dir", lambda: tmp_path / ".whyline")
    repo = _init_repo(tmp_path / "cli-park")

    with pytest.raises(SystemExit) as exc:
        cli.main(["project", "park", "--yes", str(repo)])
    assert exc.value.code != 0

    called: list[Path] = []

    def _fake_park(root: Path, *, confirm):
        called.append(Path(root))
        ans = confirm("Folder summary")
        return projects.ParkResult(parked=False, cancelled=(ans != "y"))

    monkeypatch.setattr(projects, "park", _fake_park)
    monkeypatch.setattr("builtins.input", lambda _prompt="": "n")

    rc = cli.main(["project", "park", str(repo)])
    assert rc == cli.EXIT_OK
    assert called == [repo.resolve()]
    assert "Cancelled." in capsys.readouterr().out


def _setup_parked_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    name: str = "reopen-app",
    with_uv_lock: bool = False,
) -> tuple[projects.Project, Path, Path]:
    global_dir = tmp_path / ".whyline"
    monkeypatch.setattr(paths, "global_whyline_dir", lambda: global_dir)

    repo, bare = _init_repo_with_bare_origin(tmp_path, name)
    if with_uv_lock:
        (repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "uv.lock"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "add uv.lock"], cwd=repo, check=True)
        subprocess.run(["git", "push", "-q", "origin", "main"], cwd=repo, check=True)

    archive_path = projects.parked_archive_path(f"acme/{name}")
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    local_file = tmp_path / "local.json"
    local_file.write_text('{"restored": true}\n', encoding="utf-8")
    with tarfile.open(archive_path, "w:gz") as tf:
        tf.add(local_file, arcname=".whyline/local.json")

    old_path = tmp_path / f"{name}-old"
    entry = projects.Project(
        key=f"acme/{name}",
        path=str(old_path),
        remote=str(bare),
        branch="main",
        last_release="v1.0.0",
        parked=True,
        parked_at="2026-12-27T00:00:00Z",
        archive=str(archive_path),
    )
    projects._atomic_write_json(projects.projects_path(), [projects.asdict(entry)])
    return entry, bare, archive_path


def test_reopen_clones_and_restores_into_empty_folder_and_keeps_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry, _bare, archive_path = _setup_parked_project(tmp_path, monkeypatch, name="empty-dest")
    dest = tmp_path / "empty-target"
    dest.mkdir()

    uv_calls: list[list[str]] = []

    def _run(args, *, cwd=None, env=None, timeout=30.0):
        if args and args[0] == "uv":
            uv_calls.append(list(args))
            return Result(0, "", "")
        return default_run(args, cwd=cwd, env=env, timeout=timeout)

    result = projects.reopen(entry.key, dest=dest, run=_run)
    assert result == dest.resolve()
    assert (dest / "README.md").is_file()
    assert (dest / ".whyline" / "local.json").read_text(encoding="utf-8") == '{"restored": true}\n'
    assert uv_calls == []
    # Archive is kept until the next successful park.
    assert archive_path.is_file()

    updated = projects.get(entry.key)
    assert updated is not None
    assert updated.parked is False
    assert updated.parked_at == ""
    assert updated.path == str(dest.resolve())
    assert updated.archive == str(archive_path)


def test_reopen_refuses_non_empty_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry, _bare, _archive = _setup_parked_project(tmp_path, monkeypatch, name="nonempty")
    dest = tmp_path / "occupied"
    dest.mkdir()
    (dest / "existing.txt").write_text("keep me\n", encoding="utf-8")

    with pytest.raises(ValueError, match="not empty"):
        projects.reopen(entry.key, dest=dest)

    assert (dest / "existing.txt").read_text(encoding="utf-8") == "keep me\n"
    saved = projects.get(entry.key)
    assert saved is not None and saved.parked is True


@pytest.mark.parametrize("bad_name", ["/etc/evil.txt", ".whyline/../../escape.txt"])
def test_reopen_refuses_unsafe_archive_member(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_name: str
) -> None:
    entry, _bare, archive_path = _setup_parked_project(tmp_path, monkeypatch, name="unsafe")
    payload = tmp_path / "payload.txt"
    payload.write_text("bad\n", encoding="utf-8")
    with tarfile.open(archive_path, "w:gz") as tf:
        info = tarfile.TarInfo(name=bad_name)
        info.size = payload.stat().st_size
        with open(payload, "rb") as fh:
            tf.addfile(info, fh)

    dest = tmp_path / "unsafe-dest"
    with pytest.raises(ValueError, match="Unsafe archive member"):
        projects.reopen(entry.key, dest=dest)

    assert not (dest / ".whyline" / "local.json").exists()
    saved = projects.get(entry.key)
    assert saved is not None and saved.parked is True


def test_reopen_runs_uv_sync_only_with_uv_lock_and_reports_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    entry, _bare, _archive = _setup_parked_project(
        tmp_path, monkeypatch, name="with-lock", with_uv_lock=True
    )
    uv_calls: list[list[str]] = []

    def _run(args, *, cwd=None, env=None, timeout=30.0):
        if args and args[0] == "uv":
            uv_calls.append(list(args))
            return Result(1, "", "network unreachable")
        return default_run(args, cwd=cwd, env=env, timeout=timeout)

    dest = tmp_path / "synced-dest"
    result = projects.reopen(entry.key, dest=dest, run=_run)
    assert result == dest.resolve()
    assert uv_calls == [["uv", "sync"]]
    err = capsys.readouterr().err
    assert "uv sync failed" in err
    assert "network unreachable" in err
    saved = projects.get(entry.key)
    assert saved is not None and saved.parked is False


def test_cli_project_reopen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    entry, _bare, _archive = _setup_parked_project(tmp_path, monkeypatch, name="cli-reopen")
    dest = tmp_path / "cli-target"

    rc = cli.main(["project", "reopen", entry.key, "--to", str(dest)])
    assert rc == cli.EXIT_OK
    out = capsys.readouterr().out
    assert str(dest.resolve()) in out
    assert (dest / ".whyline" / "local.json").is_file()


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


def _kinds(blockers: list[projects.Blocker]) -> set[str]:
    return {b.kind for b in blockers}


@pytest.mark.parametrize("broken", ["for-each-ref", "rev-list", "stash", "status", "worktree"])
def test_a_check_that_cannot_run_blocks_parking(tmp_path: Path, broken: str) -> None:
    repo, _ = _init_repo_with_bare_origin(tmp_path)
    ok = _gh_run()

    def run(args, *, cwd=None, env=None, timeout=30.0):
        if args[:2] == ["git", broken]:
            return Result(128, "", "fatal: index file corrupt")
        return ok(args, cwd=cwd, env=env, timeout=timeout)

    blockers = projects.park_check(repo, run=run)
    assert "unchecked" in _kinds(blockers)
    assert any("index file corrupt" in b.detail for b in blockers)


def test_park_check_sees_work_no_branch_on_github_holds(tmp_path: Path) -> None:
    # Commits on a detached checkout
    repo, _ = _init_repo_with_bare_origin(tmp_path, "detached")
    _git(repo, "checkout", "-q", "--detach")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "loose")
    assert _kinds(projects.park_check(repo, run=_gh_run())) == {"unpushed-commits"}
    # A tag only this computer has
    _git(repo, "tag", "keep")
    _git(repo, "checkout", "-q", "main")
    assert _kinds(projects.park_check(repo, run=_gh_run())) == {"unpushed-commits"}

    # A branch that was pushed, then deleted on GitHub
    repo, bare = _init_repo_with_bare_origin(tmp_path, "gone")
    _git(repo, "checkout", "-q", "-b", "work")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "work")
    _git(repo, "push", "-q", "-u", "origin", "work")
    assert projects.park_check(repo, run=_gh_run()) == []
    _git(bare, "branch", "-D", "work")
    assert _kinds(projects.park_check(repo, run=_gh_run())) == {"unpushed-branch"}

    # Pushed only to some other remote
    repo, _ = _init_repo_with_bare_origin(tmp_path, "fork")
    other = tmp_path / "other.git"
    _git(tmp_path, "init", "-q", "--bare", str(other))
    _git(repo, "remote", "add", "other", str(other))
    _git(repo, "commit", "-q", "--allow-empty", "-m", "elsewhere")
    _git(repo, "push", "-q", "other", "main")
    assert _kinds(projects.park_check(repo, run=_gh_run())) == {"unpushed-branch"}


def test_only_a_projects_own_top_folder_can_be_parked(tmp_path: Path) -> None:
    repo, _ = _init_repo_with_bare_origin(tmp_path)
    (repo / "src").mkdir()
    inside = projects.park_check(repo / "src", run=_gh_run())
    assert _kinds(inside) == {"not-a-project"} and str(repo.resolve()) in inside[0].detail
    assert _kinds(projects.park_check(tmp_path, run=_gh_run())) == {"not-a-project"}

    # A worktree anywhere breaks when the project folder goes, and can't be parked itself
    side = tmp_path / "side"
    _git(repo, "worktree", "add", "-q", str(side), "-b", "side")
    assert _kinds(projects.park_check(repo, run=_gh_run())) == {"worktree"}
    assert _kinds(projects.park_check(side, run=_gh_run())) == {"not-a-project"}


def test_park_saves_odd_names_and_names_what_it_does_not_save(tmp_path: Path) -> None:
    repo, _ = _init_repo_with_bare_origin(tmp_path)
    (repo / ".gitignore").write_text(".env\n.venv/\n.whyline/\n", encoding="utf-8")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-q", "-m", "ignore")
    _git(repo, "push", "-q", "origin", "main")
    (repo / ".env").write_text("KEY=1", encoding="utf-8")
    (repo / ".venv").mkdir()
    (repo / ".venv" / "big").write_text("x", encoding="utf-8")
    (repo / ".whyline").mkdir()
    (repo / ".whyline" / "résumé notes.json").write_text("{}", encoding="utf-8")

    plan = projects.prepare_park(repo, run=_gh_run(), platform="linux")
    assert plan.error == "" and plan.blockers == []
    assert plan.file_count == 1
    with tarfile.open(plan.staged) as tf:
        assert len(tf.getnames()) == 1 and "sum" in tf.getnames()[0]
    assert "not in the archive: .env." in plan.summary
    assert "deleted for good" in plan.summary
    assert ".venv" not in plan.summary


def test_a_failed_listing_never_parks_an_empty_archive(tmp_path: Path) -> None:
    repo, _ = _init_repo_with_bare_origin(tmp_path)
    (repo / ".whyline").mkdir()
    ok = _gh_run()

    def run(args, *, cwd=None, env=None, timeout=30.0):
        if args[:2] == ["git", "ls-files"]:
            return Result(1, "", "boom")
        return ok(args, cwd=cwd, env=env, timeout=timeout)

    result = projects.park(repo, confirm=lambda _s: pytest.fail("asked"), run=run, platform="darwin")
    assert result.parked is False and "boom" in result.error
    assert repo.exists()


def test_declining_keeps_the_last_archive_and_names_never_clash(tmp_path: Path) -> None:
    assert projects.parked_archive_path("a/b-c") != projects.parked_archive_path("a-b/c")
    repo, _ = _init_repo_with_bare_origin(tmp_path)
    last = projects.parked_archive_path("acme/app")
    last.parent.mkdir(parents=True)
    last.write_bytes(b"the last archive")
    result = projects.park(repo, confirm=lambda _s: False, run=_gh_run(), platform="darwin")
    assert result.cancelled is True
    assert last.read_bytes() == b"the last archive"
    assert list(last.parent.iterdir()) == [last]


def test_work_done_while_the_question_waits_stops_the_park(tmp_path: Path) -> None:
    repo, _ = _init_repo_with_bare_origin(tmp_path)

    def confirm(_summary: str) -> bool:
        (repo / "new.txt").write_text("just written", encoding="utf-8")
        return True

    result = projects.park(repo, confirm=confirm, run=_gh_run(), platform="darwin",
                           trash_dir=tmp_path / "trash")
    assert result.parked is False
    assert _kinds(result.blockers) == {"dirty"}
    assert (repo / "new.txt").exists()


def test_reopen_checks_the_archive_before_cloning_and_says_when_it_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry, _bare, archive = _setup_parked_project(tmp_path, monkeypatch, name="damaged")
    archive.write_bytes(b"not an archive")
    dest = tmp_path / "new-home"
    with pytest.raises(ValueError, match="can't be read"):
        projects.reopen(entry.key, dest=dest)
    assert not dest.exists()  # so the user can try again

    archive.unlink()
    warnings: list[str] = []
    projects.reopen(entry.key, dest=dest, on_warning=warnings.append)
    assert (dest / "README.md").is_file()
    assert len(warnings) == 1 and "were not restored" in warnings[0]


def test_a_folder_in_use_is_refused_whole_and_a_leftover_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, _ = _init_repo_with_bare_origin(tmp_path)
    with monkeypatch.context() as patch:
        def busy(*_a):
            raise PermissionError(13, "in use by another program")
        patch.setattr(projects.os, "rename", busy)
        result = projects.park(repo, confirm=lambda _s: "app", run=_gh_run(), platform="linux")
    assert result.parked is False and "in use" in result.error
    assert (repo / "README.md").is_file() and (repo / ".git").is_dir()

    with monkeypatch.context() as patch:
        def stuck(*_a, **_k):
            raise PermissionError(13, "locked")
        patch.setattr(projects.shutil, "rmtree", stuck)
        result = projects.park(repo, confirm=lambda _s: "app", run=_gh_run(), platform="linux")
    assert result.parked is True
    assert not repo.exists()
    assert result.destination is not None and result.destination.is_dir()


def test_park_works_from_inside_the_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, _ = _init_repo_with_bare_origin(tmp_path)
    monkeypatch.chdir(repo)
    result = projects.park(repo, confirm=lambda _s: "app", run=_gh_run(), platform="linux")
    assert result.parked is True and result.destination is None
    assert not repo.exists()
