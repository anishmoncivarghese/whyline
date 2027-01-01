"""Console tests for ProjectsScreen and the Projects button in the repository picker."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from textual.app import App
from textual.widgets import Button, Static, Input

from whyline import paths, projects
from whyline.console.projects_screen import (
    ParkProjectScreen,
    ProjectsScreen,
    ReopenProjectScreen,
)
from whyline.console.tui import WhylineConsoleApp


class _Host(App):
    pass


def _init_repo(root: Path, *, remote: str | None = None, tags: tuple[str, ...] = ()) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)
    (root / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=root, check=True)
    if remote:
        subprocess.run(["git", "remote", "add", "origin", remote], cwd=root, check=True)
    for tag in tags:
        subprocess.run(["git", "tag", tag], cwd=root, check=True)
    return root


@pytest.mark.asyncio
async def test_projects_screen_renders_rows_and_opens_selected_project(tmp_path: Path) -> None:
    items = [
        projects.Project(
            key="acme/alpha",
            path=str(tmp_path / "alpha"),
            remote="https://github.com/acme/alpha.git",
            branch="main",
            last_release="v1.4.0",
            parked=False,
        ),
        projects.Project(
            key=str(tmp_path / "beta"),
            path=str(tmp_path / "beta"),
            remote="",
            branch="main",
            last_release="",
            parked=True,
            parked_at="2026-12-27T00:00:00Z",
        ),
    ]
    chosen: list[projects.Project | None] = []

    app = _Host()
    async with app.run_test(size=(140, 40)) as pilot:
        screen = ProjectsScreen(items)
        app.push_screen(screen, chosen.append)
        await pilot.pause()

        row0 = str(screen.query_one("#project-row-0 .project-info", Static).render())
        assert str(tmp_path / "alpha") in row0
        assert "acme/alpha" in row0
        assert "v1.4.0" in row0
        assert "Active" in row0

        row1 = str(screen.query_one("#project-row-1 .project-info", Static).render())
        assert str(tmp_path / "beta") in row1
        assert "Parked" in row1

        await pilot.click("#project-open-0")
        await pilot.pause()

    assert chosen == [items[0]]


@pytest.mark.asyncio
async def test_projects_screen_empty_state() -> None:
    app = _Host()
    async with app.run_test(size=(140, 40)) as pilot:
        screen = ProjectsScreen([])
        app.push_screen(screen)
        await pilot.pause()

        empty = str(screen.query_one("#projects-empty", Static).render())
        assert "No projects recorded yet." in empty


@pytest.mark.asyncio
async def test_console_start_records_project_and_picker_opens_projects_screen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from whyline import account

    monkeypatch.setattr(
        account,
        "agent_status",
        lambda root: {"claude": {"available": True, "label": "pro", "hint": None}},
    )
    monkeypatch.setattr(projects, "projects_path", lambda: tmp_path / ".whyline" / "projects.json")
    repo = _init_repo(
        tmp_path / "myproj",
        remote="https://github.com/acme/myproj.git",
        tags=("v0.5.0",),
    )

    app = WhylineConsoleApp(root=repo)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()

        recorded = projects.get("acme/myproj")
        assert recorded is not None
        assert recorded.last_release == "v0.5.0"

        btn = app.query_one("#cb-projects", Button)
        assert btn.display
        assert str(btn.label) == "Projects"
        await pilot.click("#cb-projects")
        await pilot.pause()

        assert isinstance(app.screen, ProjectsScreen)


@pytest.mark.asyncio
async def test_projects_screen_park_shows_blockers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = projects.Project(
        key="acme/blocked",
        path=str(tmp_path / "blocked"),
        remote="https://github.com/acme/blocked.git",
    )
    monkeypatch.setattr(
        projects,
        "park_check",
        lambda _root, **_kw: [projects.Blocker("dirty", "Uncommitted changes: README.md")],
    )

    app = _Host()
    async with app.run_test(size=(140, 40)) as pilot:
        screen = ProjectsScreen([item])
        app.push_screen(screen)
        await pilot.pause()

        await pilot.click("#project-park-0")
        await pilot.pause()

        await app.workers.wait_for_complete()
        await pilot.pause()

        assert isinstance(app.screen, ParkProjectScreen)
        body = str(app.screen.query_one("#park-body", Static).render())
        assert "Uncommitted changes: README.md" in body
        assert len(app.screen.query("#park-confirm")) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["darwin", "linux"])
async def test_projects_screen_park_summary_and_confirm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    from types import SimpleNamespace

    from whyline.console import projects_screen

    monkeypatch.setattr(projects_screen, "sys", SimpleNamespace(platform=platform))
    repo = _init_repo(tmp_path / "clean-ui", remote="https://github.com/acme/clean-ui.git")
    (repo / ".gitignore").write_text(".whyline/local.log\n.whyline/cache.json\n", encoding="utf-8")
    subprocess.run(["git", "add", ".gitignore"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "ignore local whyline files"], cwd=repo, check=True)
    (repo / ".whyline").mkdir(parents=True, exist_ok=True)
    (repo / ".whyline" / "local.log").write_text("local log payload\n" * 20, encoding="utf-8")
    (repo / ".whyline" / "cache.json").write_text('{"cached": true}\n', encoding="utf-8")

    global_dir = tmp_path / "global-whyline"
    trash_dir = tmp_path / "trash"
    monkeypatch.setattr(paths, "global_whyline_dir", lambda: global_dir)
    monkeypatch.setattr(projects, "park_check", lambda _root, **_kw: [])
    monkeypatch.setattr(projects, "_local_blockers", lambda _root, _run: [])
    orig_move_to_trash = projects._move_to_trash
    monkeypatch.setattr(
        projects,
        "_move_to_trash",
        lambda root, _trash: orig_move_to_trash(root, trash_dir),
    )

    item = projects.record(repo)

    app = _Host()
    async with app.run_test(size=(140, 40)) as pilot:
        screen = ProjectsScreen([item])
        app.push_screen(screen)
        await pilot.pause()

        await pilot.click("#project-park-0")
        await pilot.pause()

        assert isinstance(app.screen, ParkProjectScreen)
        await app.workers.wait_for_complete()
        await pilot.pause()
        archive_path = projects.parked_archive_path(item.key)
        assert not archive_path.exists()  # only a yes replaces the last archive
        archive_bytes = app.screen._plan.staged.stat().st_size
        assert archive_bytes > 0

        body = str(app.screen.query_one("#park-body", Static).render())
        assert str(repo.resolve()) in body
        assert projects.format_size(archive_bytes) in body
        assert "2 local files" in body
        assert "(0 B, 0 local files)" not in body

        if platform != "darwin":  # no Trash there, so the name must be typed first
            await pilot.click("#park-confirm")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert "Type clean-ui" in str(app.screen.query_one("#park-error", Static).render())
            assert repo.exists()
            app.screen.query_one("#park-confirm-input", Input).value = "clean-ui"
            confirm = app.screen.query_one("#park-confirm", Button)
            for _ in range(40):  # a button ignores clicks while it still shows the last one
                if not confirm.has_class("-active"):
                    break
                await pilot.pause(0.05)
        await pilot.click("#park-confirm")
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert isinstance(app.screen, ProjectsScreen)
        assert archive_path.is_file()
        assert not repo.exists()
        assert (trash_dir / "clean-ui").is_dir() is (platform == "darwin")
        assert screen.query_one("#project-park-0", Button).disabled is True
        updated = projects.get(item.key)
        assert updated is not None and updated.parked is True


@pytest.mark.asyncio
async def test_projects_screen_reopen_opens_reopened_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    global_dir = tmp_path / "global-whyline"
    monkeypatch.setattr(paths, "global_whyline_dir", lambda: global_dir)

    bare = tmp_path / "reopen-ui-origin.git"
    bare.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main"], cwd=bare, check=True)
    seed = _init_repo(tmp_path / "seed", remote=str(bare))
    subprocess.run(["git", "push", "-q", "-u", "origin", "main"], cwd=seed, check=True)

    old_folder = tmp_path / "reopen-ui"
    item = projects.Project(
        key="acme/reopen-ui",
        path=str(old_folder),
        remote=str(bare),
        branch="main",
        last_release="v0.9.0",
        parked=True,
        parked_at="2026-12-27T00:00:00Z",
    )
    projects._atomic_write_json(projects.projects_path(), [projects.asdict(item)])

    chosen: list[projects.Project | None] = []
    app = _Host()
    async with app.run_test(size=(140, 40)) as pilot:
        screen = ProjectsScreen([item])
        app.push_screen(screen, chosen.append)
        await pilot.pause()

        assert screen.query_one("#project-reopen-0", Button).disabled is False
        await pilot.click("#project-reopen-0")
        await pilot.pause()

        assert isinstance(app.screen, ReopenProjectScreen)
        await pilot.click("#reopen-confirm")
        for _ in range(600):  # a real git clone; slow on Windows runners
            if chosen:
                break
            await pilot.pause(0.05)

    assert len(chosen) == 1
    assert chosen[0] is not None
    assert chosen[0].key == "acme/reopen-ui"
    assert chosen[0].path == str(old_folder.resolve())
    assert chosen[0].parked is False
    assert (old_folder / "README.md").is_file()


@pytest.mark.asyncio
async def test_the_open_project_cannot_be_parked(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(projects, "prepare_park", lambda *a, **k: pytest.fail("checked it anyway"))
    item = projects.Project(key="acme/here", path=str(tmp_path / "here"))
    app = _Host()
    app.session = SimpleNamespace(root=tmp_path / "here")
    async with app.run_test(size=(140, 40)) as pilot:
        app.push_screen(ParkProjectScreen(item))
        await pilot.pause()
        body = str(app.screen.query_one("#park-body", Static).render())
        assert "open another project first" in body
        assert len(app.screen.query("#park-confirm")) == 0


@pytest.mark.asyncio
async def test_cancelling_while_checking_leaves_no_archive(tmp_path: Path, monkeypatch) -> None:
    import threading

    go = threading.Event()
    staged = tmp_path / "x.tar.gz.new"

    def slow(_path, **_kw):
        go.wait(10)
        staged.write_bytes(b"x")
        return projects.ParkPlan(resolved=tmp_path, archive=tmp_path / "x.tar.gz", staged=staged)

    monkeypatch.setattr(projects, "prepare_park", slow)
    app = _Host()
    async with app.run_test(size=(140, 40)) as pilot:
        app.push_screen(ParkProjectScreen(projects.Project(key="a/b", path=str(tmp_path / "b"))))
        await pilot.pause()
        await pilot.click("#park-cancel")
        go.set()
        await pilot.pause()
        for thread in threading.enumerate():
            if thread is not threading.current_thread() and "textual" in thread.name.lower():
                thread.join(0.1)
        for _ in range(50):
            if not staged.exists():
                break
            await pilot.pause(0.05)
        assert not staged.exists()
