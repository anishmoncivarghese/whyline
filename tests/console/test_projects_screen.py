"""Console tests for ProjectsScreen and the Projects button in the repository picker."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from textual.app import App
from textual.widgets import Button, Static

from whyline import paths, projects
from whyline.console.projects_screen import ProjectsScreen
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
