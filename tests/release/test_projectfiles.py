"""Tests for SECURITY.md and CHANGELOG.md generation, commit step, CLI, and Set up UI."""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path
from unittest.mock import patch

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Button, Input, Static, TabbedContent, TextArea

from whyline.console.release_screens import ReleaseScreen
from whyline.release import cli as release_cli
from whyline.release import config as release_config
from whyline.release import plan as release_plan
from whyline.release import projectfiles


def _git(repo: Path, *args: str, env: dict[str, str] | None = None) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    return proc.stdout.strip()


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "git-secret@example.com")
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    _git(repo, "add", "pyproject.toml")
    _git(repo, "commit", "-m", "initial")
    return repo


# --- security_text -----------------------------------------------------------


def test_security_text_with_contact():
    text = projectfiles.security_text("security@example.com", private_reporting=False)
    assert "the latest release" in text
    assert "security@example.com" in text
    assert "What to Expect" in text
    assert "private vulnerability reporting" not in text


def test_security_text_with_private_reporting():
    text = projectfiles.security_text("security@example.com", private_reporting=True)
    assert "the latest release" in text
    assert "GitHub's private vulnerability reporting" in text
    assert "security@example.com" not in text
    assert "What to Expect" in text


# --- changelog ---------------------------------------------------------------


def test_changelog_order_removed_titles_and_missing_notes(tmp_path: Path):
    repo = _init_repo(tmp_path)
    cfg = release_config.ReleaseConfig()
    notes_dir = repo / "docs" / "releases"
    notes_dir.mkdir(parents=True)

    # Tag v0.1.0 with notes that include `# v0.1.0` title
    (notes_dir / "v0.1.0.md").write_text(
        "# v0.1.0\n\n## New\n- First feature\n", encoding="utf-8"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "v0.1.0")
    _git(repo, "tag", "v0.1.0")

    # Tag v0.2.0 with NO notes file
    (repo / "a.txt").write_text("x\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-m", "v0.2.0")
    _git(repo, "tag", "v0.2.0")

    # Tag v0.3.0 with notes that include `# v0.3.0` title
    (notes_dir / "v0.3.0.md").write_text(
        "# v0.3.0\n\n## Fixed\n- Fixed a bug\n", encoding="utf-8"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "v0.3.0")
    _git(repo, "tag", "v0.3.0")

    text = projectfiles.changelog(repo, cfg)
    lines = text.splitlines()
    assert lines[0] == projectfiles.CHANGELOG_MARKER
    assert "# Changelog" in text
    # Removed per-file `# v0.1.0` and `# v0.3.0` titles
    assert "# v0.1.0" not in lines
    assert "# v0.3.0" not in lines

    # Newest first: v0.3.0 before v0.2.0 before v0.1.0
    pos_3 = text.index("## v0.3.0 — ")
    pos_2 = text.index("## v0.2.0 — ")
    pos_1 = text.index("## v0.1.0 — ")
    assert pos_3 < pos_2 < pos_1

    # Missing notes file gets `No notes.`
    section_2 = text[pos_2:pos_1]
    assert "No notes." in section_2
    assert "Fixed a bug" in text[pos_3:pos_2]
    assert "First feature" in text[pos_1:]


def test_foreign_changelog_never_overwritten(tmp_path: Path):
    repo = _init_repo(tmp_path)
    cfg = release_config.ReleaseConfig()
    foreign_text = "# My Hand-Written Changelog\n\nKeep this!\n"
    (repo / "CHANGELOG.md").write_text(foreign_text, encoding="utf-8")

    target, is_foreign = projectfiles.changelog_target(repo)
    assert is_foreign is True
    assert target == repo / "CHANGELOG.whyline.md"

    written = projectfiles.write_changelog(repo, cfg, extra_version="0.2.0")
    assert written == repo / "CHANGELOG.whyline.md"
    assert (repo / "CHANGELOG.md").read_text(encoding="utf-8") == foreign_text
    assert written.read_text(encoding="utf-8").startswith(projectfiles.CHANGELOG_MARKER)


def test_whyline_marked_changelog_is_updated_in_place(tmp_path: Path):
    repo = _init_repo(tmp_path)
    cfg = release_config.ReleaseConfig()
    (repo / "CHANGELOG.md").write_text(
        f"{projectfiles.CHANGELOG_MARKER}\n\n# Changelog\n", encoding="utf-8"
    )
    target, is_foreign = projectfiles.changelog_target(repo)
    assert is_foreign is False
    assert target == repo / "CHANGELOG.md"


# --- config round-trip -------------------------------------------------------


def test_config_changelog_round_trip(tmp_path: Path):
    assert release_config.ReleaseConfig().changelog is False
    cfg = release_config.ReleaseConfig(changelog=True)
    release_config.save(tmp_path, cfg)
    loaded = release_config.load(tmp_path)
    assert loaded.changelog is True


# --- commit step -------------------------------------------------------------


def test_commit_step_includes_changelog_when_on(tmp_path: Path):
    repo = _init_repo(tmp_path)
    cfg = release_config.ReleaseConfig(changelog=True)
    notes_dir = repo / "docs" / "releases"
    notes_dir.mkdir(parents=True)
    (notes_dir / "v0.2.0.md").write_text(
        "# v0.2.0\n\n- Added changelog support\n", encoding="utf-8"
    )
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.2.0"\n', encoding="utf-8"
    )

    plan = release_plan.build(repo, cfg, "0.2.0")
    commit_step = next(s for s in plan.steps if s.id == "commit")
    commit_step.run(threading.Event())

    assert (repo / "CHANGELOG.md").is_file()
    cl_text = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    assert cl_text.startswith(projectfiles.CHANGELOG_MARKER)
    assert "## v0.2.0 — " in cl_text
    assert "Added changelog support" in cl_text
    assert "# v0.2.0" not in cl_text.splitlines()

    committed = _git(repo, "show", "--name-only", "--format=", "HEAD").splitlines()
    assert "pyproject.toml" in committed
    assert "CHANGELOG.md" in committed


def test_commit_step_skips_changelog_when_off(tmp_path: Path):
    repo = _init_repo(tmp_path)
    cfg = release_config.ReleaseConfig(changelog=False)
    notes_dir = repo / "docs" / "releases"
    notes_dir.mkdir(parents=True)
    (notes_dir / "v0.2.0.md").write_text("# v0.2.0\n\n- Change\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.2.0"\n', encoding="utf-8"
    )

    plan = release_plan.build(repo, cfg, "0.2.0")
    commit_step = next(s for s in plan.steps if s.id == "commit")
    commit_step.run(threading.Event())

    assert not (repo / "CHANGELOG.md").exists()
    committed = _git(repo, "show", "--name-only", "--format=", "HEAD").splitlines()
    assert "pyproject.toml" in committed
    assert "CHANGELOG.md" not in committed


# --- CLI ---------------------------------------------------------------------


def test_cli_setup_security_md_nothing_written_before_yes(tmp_path: Path, capsys):
    repo = _init_repo(tmp_path)
    with (
        patch.object(release_cli, "_root", return_value=repo),
        patch.object(release_cli, "_interactive", return_value=True),
        patch("builtins.input", return_value="n"),
    ):
        code = release_cli.main(["setup", "security-md", "--contact", "sec@example.com"])
    assert code == release_cli.EXIT_ERROR
    assert not (repo / "SECURITY.md").exists()
    out = capsys.readouterr().out
    assert "sec@example.com" in out


def test_cli_setup_security_md_writes_on_yes(tmp_path: Path, capsys):
    repo = _init_repo(tmp_path)
    with (
        patch.object(release_cli, "_root", return_value=repo),
        patch.object(release_cli, "_interactive", return_value=True),
        patch("builtins.input", return_value="y"),
    ):
        code = release_cli.main(["setup", "security-md", "--contact", "sec@example.com"])
    assert code == release_cli.EXIT_OK
    assert (repo / "SECURITY.md").is_file()
    assert "sec@example.com" in (repo / "SECURITY.md").read_text(encoding="utf-8")


def test_cli_setup_changelog_nothing_written_before_yes(tmp_path: Path, capsys):
    repo = _init_repo(tmp_path)
    with (
        patch.object(release_cli, "_root", return_value=repo),
        patch.object(release_cli, "_interactive", return_value=True),
        patch("builtins.input", return_value="n"),
    ):
        code = release_cli.main(["setup", "changelog"])
    assert code == release_cli.EXIT_ERROR
    assert not (repo / "CHANGELOG.md").exists()
    assert release_config.load(repo).changelog is False
    out = capsys.readouterr().out
    assert "# Changelog" in out


def test_cli_setup_changelog_writes_on_yes_and_respects_foreign(tmp_path: Path, capsys):
    repo = _init_repo(tmp_path)
    foreign = "# Hand-written\n"
    (repo / "CHANGELOG.md").write_text(foreign, encoding="utf-8")
    with (
        patch.object(release_cli, "_root", return_value=repo),
        patch.object(release_cli, "_interactive", return_value=True),
        patch("builtins.input", return_value="y"),
    ):
        code = release_cli.main(["setup", "changelog"])
    assert code == release_cli.EXIT_OK
    assert (repo / "CHANGELOG.md").read_text(encoding="utf-8") == foreign
    assert (repo / "CHANGELOG.whyline.md").is_file()
    assert release_config.load(repo).changelog is True


# --- Set up UI ---------------------------------------------------------------


class _HostApp(App):
    def __init__(self, screen: ReleaseScreen) -> None:
        super().__init__()
        self._screen = screen

    def compose(self) -> ComposeResult:
        yield Static("host")

    def on_mount(self) -> None:
        self.push_screen(self._screen)


@pytest.mark.asyncio
async def test_setup_ui_security_md_and_changelog(tmp_path: Path):
    repo = _init_repo(tmp_path)
    screen = ReleaseScreen(
        repo,
        start_release=lambda c: None,
        current_version="0.1.0",
        released=lambda v: True,
        steps=lambda v: [],
        source_text=lambda: "",
    )
    app = _HostApp(screen)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        screen.query_one(TabbedContent).active = "setup-tab"
        await pilot.pause()

        # Shows No SECURITY.md and No changelog
        assert str(screen.query_one("#rs-pf-text-security", Static).render()) == "No SECURITY.md"
        assert str(screen.query_one("#rs-pf-text-changelog", Static).render()) == "No changelog"

        # Contact box is empty (never taken from git config)
        contact_input = screen.query_one("#rs-pf-security-contact", Input)
        assert contact_input.value == ""

        # Open security box, type contact, create
        screen.query_one("#rs-pf-security-add", Button).press()
        await pilot.pause()
        contact_input.value = "team@example.com"
        await pilot.pause()
        assert "team@example.com" in screen.query_one("#rs-pf-security-preview", TextArea).text
        assert not (repo / "SECURITY.md").exists()

        screen.query_one("#rs-pf-security-create", Button).press()
        await pilot.pause()
        assert (repo / "SECURITY.md").is_file()
        assert "team@example.com" in (repo / "SECURITY.md").read_text(encoding="utf-8")

        # Open changelog box, create and keep it updated
        screen.query_one("#rs-pf-changelog-build", Button).press()
        await pilot.pause()
        assert "# Changelog" in screen.query_one("#rs-pf-changelog-preview", TextArea).text
        assert not (repo / "CHANGELOG.md").exists()

        screen.query_one("#rs-pf-changelog-create", Button).press()
        await pilot.pause()
        assert (repo / "CHANGELOG.md").is_file()
        assert release_config.load(repo).changelog is True


@pytest.mark.asyncio
async def test_setup_ui_foreign_changelog_offers_whyline_file(tmp_path: Path):
    repo = _init_repo(tmp_path)
    (repo / "CHANGELOG.md").write_text("# Foreign\n", encoding="utf-8")
    screen = ReleaseScreen(
        repo,
        start_release=lambda c: None,
        current_version="0.1.0",
        released=lambda v: True,
        steps=lambda v: [],
        source_text=lambda: "",
    )
    app = _HostApp(screen)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        screen.query_one(TabbedContent).active = "setup-tab"
        await pilot.pause()

        label = str(screen.query_one("#rs-pf-text-changelog", Static).render())
        assert "CHANGELOG.whyline.md" in label

        screen.query_one("#rs-pf-changelog-build", Button).press()
        await pilot.pause()
        screen.query_one("#rs-pf-changelog-create", Button).press()
        await pilot.pause()

        assert (repo / "CHANGELOG.md").read_text(encoding="utf-8") == "# Foreign\n"
        assert (repo / "CHANGELOG.whyline.md").is_file()
