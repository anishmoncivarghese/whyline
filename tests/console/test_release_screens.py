import time
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
from textual.app import App
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Checkbox, Input, Select, Static, TabbedContent, TextArea

from whyline.console import tui
from whyline.console.release_screens import (
    NotesReviewScreen,
    ReleaseChoice,
    ReleaseScreen,
    next_versions,
)
from whyline.release import config as release_config
from whyline.release import notes as release_notes
from whyline.release.config import ReleaseConfig
from whyline.release.ready import ReadyItem

pytestmark = [
    pytest.mark.skipif(not tui.TUI_AVAILABLE, reason="textual not installed"),
    pytest.mark.asyncio,
]

GOOD = [ReadyItem("git", True, "git is installed"), ReadyItem("clean", True, "Working tree is clean")]
BAD = [ReadyItem("git", True, "git is installed"),
       ReadyItem("clean", False, "Working tree has changes", "Commit or stash them")]
STEPS = [("Check ready", False), ("Publish to PyPI", True)]


class Host(App):
    def __init__(self, screen):
        super().__init__()
        self._screen = screen
        self.results = []

    def on_mount(self):
        self.push_screen(self._screen, self.results.append)


def _screen(items=GOOD, started=None, cfg=None, current="0.3.64"):
    started = [] if started is None else started
    return ReleaseScreen(
        "/tmp/none",
        start_release=started.append,
        config=cfg or ReleaseConfig(),
        current_version=current,
        ready_check=lambda version: items,
        steps=lambda version: STEPS,
    )


async def _wait_check(pilot):
    for _ in range(100):
        await pilot.pause()
        if not pilot.app.screen.query_one("#release-check", Button).disabled:
            return


def _text(app, widget_id):
    return str(app.screen.query_one(widget_id, Static).renderable)


async def test_next_versions():
    assert next_versions("0.3.64") == {
        "current": "0.3.64", "patch": "0.3.65", "minor": "0.4.0", "major": "1.0.0"}
    assert next_versions("1.0.0rc1") == {"current": "1.0.0rc1"}


async def test_version_choices_show_next_versions():
    app = Host(_screen())
    async with app.run_test() as pilot:
        await pilot.pause()
        text = _text(app, "#release-versions")
        assert "0.3.64" in text and "0.3.65" in text
        labels = [str(label) for label, _ in app.screen.query_one("#release-kind", Select)._options]
        assert any("0.3.65" in label for label in labels)
        assert any("0.4.0" in label for label in labels)
        assert any("1.0.0" in label for label in labels)
        assert "custom" in labels


async def test_mode_defaults_to_config():
    app = Host(_screen(cfg=ReleaseConfig(mode="auto")))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.screen.query_one("#release-mode", Select).value == "auto"


async def test_check_lists_items_and_enables_start_when_all_pass():
    app = Host(_screen(GOOD))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.screen.query_one("#release-start", Button).disabled
        app.screen.query_one("#release-check", Button).press()
        await _wait_check(pilot)
        text = _text(app, "#release-check-result")
        assert "✓ git is installed" in text and "✓ Working tree is clean" in text
        assert not app.screen.query_one("#release-start", Button).disabled


async def test_start_disabled_with_a_failed_item():
    app = Host(_screen(BAD))
    async with app.run_test() as pilot:
        await pilot.pause()
        app.screen.query_one("#release-check", Button).press()
        await _wait_check(pilot)
        text = _text(app, "#release-check-result")
        assert "✗ Working tree has changes" in text and "Commit or stash them" in text
        assert app.screen.query_one("#release-start", Button).disabled


async def test_planned_steps_mark_irreversible_ones():
    app = Host(_screen())
    async with app.run_test() as pilot:
        await pilot.pause()
        lines = _text(app, "#release-steps").splitlines()
        publish = next(line for line in lines if "Publish to PyPI" in line)
        check = next(line for line in lines if "Check ready" in line)
        assert "⚠" in publish
        assert "⚠" not in check


async def test_start_passes_chosen_version_and_mode():
    started = []
    app = Host(_screen(GOOD, started))
    async with app.run_test() as pilot:
        await pilot.pause()
        app.screen.query_one("#release-kind", Select).value = "minor"
        app.screen.query_one("#release-mode", Select).value = "step"
        await pilot.pause()
        app.screen.query_one("#release-check", Button).press()
        await _wait_check(pilot)
        app.screen.query_one("#release-start", Button).press()
        await pilot.pause()
        assert started == [ReleaseChoice("0.4.0", "step")]
        assert not isinstance(app.screen, ReleaseScreen)


async def test_changing_the_version_needs_a_new_check():
    app = Host(_screen(GOOD))
    async with app.run_test() as pilot:
        await pilot.pause()
        app.screen.query_one("#release-check", Button).press()
        await _wait_check(pilot)
        app.screen.query_one("#release-kind", Select).value = "custom"
        await pilot.pause()
        app.screen.query_one("#release-custom", Input).value = "2.0.0"
        await pilot.pause()
        assert app.screen.query_one("#release-start", Button).disabled


# -- the Set up tab -----------------------------------------------------------


def _setup_screen(root, **kwargs):
    return ReleaseScreen(root, start_release=lambda choice: None,
                         current_version="0.3.64", steps=lambda v: STEPS, **kwargs)


def _proc(code=0, out="", err=""):
    return SimpleNamespace(returncode=code, stdout=out, stderr=err)


def _gh_run(calls, *, installed=True, auth=True, origin=""):
    def run(args, **kwargs):
        calls.append(list(args))
        if args[:3] == ["git", "remote", "get-url"]:
            return _proc(0, origin) if origin else _proc(2, "", "no origin")
        if args[:2] == ["gh", "--version"]:
            if not installed:
                raise FileNotFoundError("gh")
            return _proc(0, "gh 2.0")
        if args[:3] == ["gh", "auth", "status"]:
            return _proc(0 if auth else 1)
        if args[:2] == ["gh", "api"]:
            return _proc(0, "octocat")
        if args[:3] == ["gh", "repo", "create"]:
            return _proc(0, "https://github.com/octocat/x")
        return _proc(0)
    return run


async def _until(pilot, done):
    for _ in range(300):
        await pilot.pause()
        if done():
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


def _q(app, selector, kind):
    return app.screen.query_one(selector, kind)


def _shown(app, selector):
    return not app.screen.query_one(selector).has_class("-hidden")


def _targets_cfg(**ticked):
    return release_config.Targets(**{"github": False, **ticked})


def _open_set_up(app):
    app.screen.query_one(TabbedContent).active = "setup-tab"


async def test_saved_target_result_shows_after_reopening(tmp_path):
    from whyline.release import state
    release_config.save(tmp_path, ReleaseConfig(targets=_targets_cfg(pypi=True, npm=True)))
    state.save_target(tmp_path, "pypi", state.TargetStatus(True, "", "2026-11-10T09:00:00+00:00"))
    state.save_target(tmp_path, "npm", state.TargetStatus(False, "No npm publishing workflow", "x"))
    app = Host(_setup_screen(tmp_path, target_check=lambda key, cfg, version: []))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert _text(app, "#rs-s-pypi") == "✓ Ready · checked 2026-11-10"
        assert _text(app, "#rs-s-npm") == "✗ No npm publishing workflow"


async def test_ticked_target_never_checked_says_so(tmp_path):
    release_config.save(tmp_path, ReleaseConfig(targets=_targets_cfg(pypi=True)))
    app = Host(_setup_screen(tmp_path, target_check=lambda key, cfg, version: []))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert _text(app, "#rs-s-pypi") == "Not checked yet"


async def test_unticked_target_has_no_status(tmp_path):
    from whyline.release import state
    release_config.save(tmp_path, ReleaseConfig(targets=_targets_cfg(pypi=True)))
    state.save_target(tmp_path, "npm", state.TargetStatus(True, "", "2026-11-10T09:00:00+00:00"))
    app = Host(_setup_screen(tmp_path, target_check=lambda key, cfg, version: []))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert _text(app, "#rs-s-npm") == ""
        assert _text(app, "#rs-s-docker") == ""


async def test_opening_set_up_checks_ticked_targets_and_updates_rows(tmp_path):
    from whyline.release import state
    release_config.save(tmp_path, ReleaseConfig(targets=_targets_cfg(pypi=True, npm=True)))
    asked = []

    def check(key, cfg, version):
        asked.append(key)
        if key == "pypi":
            return [ReadyItem("pypi-workflow", True, "PyPI workflow found")]
        return [ReadyItem("npm-workflow", True, "fine"),
                ReadyItem("npm-name", False, "npm package name is private"),
                ReadyItem("npm-version", False, "later failure")]

    app = Host(_setup_screen(tmp_path, target_check=check))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert asked == []
        _open_set_up(app)
        await _until(pilot, lambda: _text(app, "#rs-s-npm").startswith("✗"))
        await _until(pilot, lambda: _text(app, "#rs-s-pypi").startswith("✓ Ready · checked "))
        assert _text(app, "#rs-s-npm") == "✗ npm package name is private"
        assert sorted(asked) == ["npm", "pypi"]
        assert _text(app, "#rs-s-docker") == ""
    saved = state.load_targets(tmp_path)
    assert saved["pypi"].ok and not saved["npm"].ok
    assert saved["npm"].text == "npm package name is private"


async def test_rows_without_a_status_are_one_line_high(tmp_path):
    release_config.save(tmp_path, ReleaseConfig(targets=_targets_cfg(pypi=True)))
    app = Host(_setup_screen(tmp_path, target_check=lambda key, cfg, version: []))
    async with app.run_test(size=(120, 50)) as pilot:
        await pilot.pause()
        _open_set_up(app)
        await pilot.pause()
        rows = list(app.screen.query(".rs-row"))
        assert len(rows) == 6
        blank = [row for row in rows
                 if not _text(app, "#" + next(s.id for s in row.query(Static)
                                              if (s.id or "").startswith("rs-s-")))]
        assert len(blank) == 5
        assert all(row.region.height == 1 for row in blank)
        tabs = app.screen.query_one(TabbedContent).query_one("Tabs")
        pane = app.screen.query_one("#setup-tab")
        assert pane.content_region.y <= tabs.region.bottom


async def test_target_setup_panels_leave_the_saved_rows_unchanged(tmp_path):
    from whyline.release import state
    from whyline.release.setup_github import GitHubStatus
    release_config.save(tmp_path, ReleaseConfig(
        targets=_targets_cfg(pypi=True, npm=True, docker=True, homebrew=True, github=True)))
    state.save_target(tmp_path, "pypi", state.TargetStatus(True, "", "2026-11-10T09:00:00+00:00"))
    state.save_target(tmp_path, "npm", state.TargetStatus(False, "No npm workflow", "x"))
    app = Host(_setup_screen(tmp_path, target_check=lambda key, cfg, version: []))
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        keys = ("pypi", "npm", "docker", "homebrew", "github")
        before = {k: _text(app, f"#rs-s-{k}") for k in keys}
        screen._show_pypi(["x"], True)
        screen._show_npm(["x"], False)
        screen._show_docker(["x"], True)
        screen._show_brew(["tap (found)"], "brew install x")
        screen._show_github(GitHubStatus(True, True, "me", "git@x", True))
        await pilot.pause()
        assert {k: _text(app, f"#rs-s-{k}") for k in keys} == before
        assert before["pypi"] == "✓ Ready · checked 2026-11-10"
        assert before["npm"] == "✗ No npm workflow"


async def test_main_check_replaces_the_saved_target_result(tmp_path):
    from whyline.release import state
    release_config.save(tmp_path, ReleaseConfig(targets=_targets_cfg(pypi=True)))
    state.save_target(tmp_path, "pypi", state.TargetStatus(True, "", "2020-01-01T00:00:00+00:00"))
    screen = _setup_screen(tmp_path, target_check=lambda key, cfg, version: [
        ReadyItem("pypi-name", False, "PyPI name is taken")])
    app = Host(screen)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.click("#release-check")
        await _until(pilot, lambda: not state.load_targets(tmp_path)["pypi"].ok)
        assert state.load_targets(tmp_path)["pypi"].text == "PyPI name is taken"
        assert _text(app, "#rs-s-pypi") == "✗ PyPI name is taken"


async def test_security_tab_content_sits_under_the_tab_bar(tmp_path):
    from whyline.console.release_screens import ReleaseSecurityScreen
    app = Host(ReleaseSecurityScreen(tmp_path, config=ReleaseConfig(), scan_on_open=False))
    async with app.run_test(size=(120, 50)) as pilot:
        await pilot.pause()
        tabs = app.screen.query_one(TabbedContent).query_one("Tabs")
        pane = app.screen.query_one("#sec-tab-findings")
        assert pane.content_region.y <= tabs.region.bottom


async def test_set_up_prefills_from_detection_when_no_file(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "1"\n')
    (tmp_path / "uv.lock").write_text("")
    app = Host(_setup_screen(tmp_path))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert "Suggested; press Save to keep" in _text(app, "#rs-source")
        assert _q(app, "#rs-t-github", Checkbox).value
        assert _q(app, "#rs-t-pypi", Checkbox).value
        assert not _q(app, "#rs-t-npm", Checkbox).value
        assert _q(app, "#rs-checks", TextArea).text == "uv run pytest -q"


async def test_set_up_loads_the_saved_file(tmp_path):
    release_config.save(tmp_path, ReleaseConfig(mode="auto", branch="dev"))
    app = Host(_setup_screen(tmp_path))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert _text(app, "#rs-source") == ""
        assert _q(app, "#rs-mode", Select).value == "auto"
        assert _q(app, "#rs-branch", Input).value == "dev"


async def test_save_round_trips_through_config_save(tmp_path):
    app = Host(_setup_screen(tmp_path))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#rs-mode", Select).value = "step"
        _q(app, "#rs-branch", Input).value = "trunk"
        _q(app, "#rs-after-plan", Checkbox).value = True
        _q(app, "#rs-checks", TextArea).text = "make test\n\n make lint \n"
        _q(app, "#rs-ci-ignore", TextArea).text = "docs"
        _q(app, "#rs-notes", Input).value = "notes/{version}.md"
        _q(app, "#rs-after", TextArea).text = "echo done"
        await pilot.pause()
        _q(app, "#rs-save", Button).press()
        await pilot.pause()
    assert release_config.load(tmp_path) == ReleaseConfig(
        mode="step", branch="trunk", start_after_plan=True,
        checks=("make test", "make lint"), ci_ignore=("docs",),
        notes="notes/{version}.md", after=("echo done",))
    assert tomllib.loads((tmp_path / ".whyline" / "release.toml").read_text(encoding="utf-8"))


async def test_notes_review_setup_uses_enabled_agents_and_saves_once(tmp_path, monkeypatch):
    saves = []
    real_save = release_config.save
    monkeypatch.setattr(release_config, "save",
                        lambda root, cfg: saves.append(cfg) or real_save(root, cfg))
    app = Host(_setup_screen(tmp_path, enabled_agents=("claude", "codex")))
    async with app.run_test() as pilot:
        await pilot.pause()
        reviewer = _q(app, "#rs-notes-reviewer", Select)
        assert [str(label) for label, _ in reviewer._options] == [
            "claude", "codex", "Any other agent"]
        _q(app, "#rs-notes-review", Checkbox).value = False
        reviewer.value = "codex"
        await pilot.pause()
        _q(app, "#rs-save", Button).press()
        await pilot.pause()
    assert len(saves) == 1
    assert saves[0].notes_review is False and saves[0].notes_reviewer == "codex"


async def test_ticking_a_target_ticks_github_and_says_why(tmp_path):
    release_config.save(tmp_path, ReleaseConfig(targets=release_config.Targets(github=False)))
    app = Host(_setup_screen(tmp_path))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert not _q(app, "#rs-t-github", Checkbox).value
        _q(app, "#rs-t-pypi", Checkbox).value = True
        await pilot.pause()
        assert _q(app, "#rs-t-github", Checkbox).value
        assert "GitHub is ticked" in _text(app, "#rs-why")
        _q(app, "#rs-save", Button).press()
        await pilot.pause()
    targets = release_config.load(tmp_path).targets
    assert targets.github and targets.pypi


async def test_custom_set_up_opens_its_panel(tmp_path):
    app = Host(_setup_screen(tmp_path))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert not _shown(app, "#rs-custom")
        _q(app, "#rs-setup-custom", Button).press()
        await pilot.pause()
        assert _shown(app, "#rs-custom")
        assert "No custom targets yet" in _text(app, "#rs-custom-list")


async def test_closing_without_changes_does_not_ask(tmp_path):
    app = Host(_setup_screen(tmp_path))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#release-close", Button).press()
        await pilot.pause()
        assert app.results == [None]


async def test_leaving_with_unsaved_changes_asks(tmp_path):
    app = Host(_setup_screen(tmp_path))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#rs-branch", Input).value = "dev"
        await pilot.pause()
        _q(app, "#release-close", Button).press()
        await pilot.pause()
        assert isinstance(app.screen, ReleaseScreen) and app.results == []
        assert _q(app, "#rs-confirm", Horizontal).display
        _q(app, "#rs-confirm-keep", Button).press()
        await pilot.pause()
        assert not _q(app, "#rs-confirm", Horizontal).display
        _q(app, "#release-close", Button).press()
        await pilot.pause()
        _q(app, "#rs-confirm-discard", Button).press()
        await pilot.pause()
        assert app.results == [None]
    assert not (tmp_path / ".whyline" / "release.toml").exists()


async def test_unsaved_guard_save_and_leave(tmp_path):
    app = Host(_setup_screen(tmp_path))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#rs-branch", Input).value = "dev"
        await pilot.pause()
        _q(app, "#release-close", Button).press()
        await pilot.pause()
        _q(app, "#rs-confirm-save", Button).press()
        await pilot.pause()
        assert app.results == [None]
    assert release_config.load(tmp_path).branch == "dev"


async def test_sign_in_shows_the_one_time_code(tmp_path):
    go = []

    def streaming(args, stdin, on_line):
        assert args[:3] == ["gh", "auth", "login"]
        on_line("! First copy your one-time code: ABCD-1234")
        for _ in range(500):
            if go:
                break
            time.sleep(0.01)
        return 1

    app = Host(_setup_screen(tmp_path, gh_run=_gh_run([], auth=False),
                             gh_run_streaming=streaming))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#rs-setup-github", Button).press()
        await _until(pilot, lambda: _shown(app, "#rs-gh-signin"))
        _q(app, "#rs-gh-signin", Button).press()
        await _until(pilot, lambda: _shown(app, "#rs-gh-code"))
        assert "ABCD-1234" in _text(app, "#rs-gh-code")
        go.append(True)
        await _until(pilot, lambda: not _shown(app, "#rs-gh-code"))
        assert "Sign in failed" in _text(app, "#rs-gh-status")


async def test_missing_gh_shows_brew_hint_with_copy(tmp_path):
    app = Host(_setup_screen(tmp_path, gh_run=_gh_run([], installed=False)))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#rs-setup-github", Button).press()
        await _until(pilot, lambda: _shown(app, "#rs-gh-copy"))
        assert "brew install gh" in _text(app, "#rs-gh-install")
        copied = []
        app.copy_to_clipboard = copied.append
        _q(app, "#rs-gh-copy", Button).press()
        await pilot.pause()
        assert copied == ["brew install gh"]


async def test_create_choices_reach_create_repo(tmp_path):
    calls = []
    app = Host(_setup_screen(tmp_path, gh_run=_gh_run(calls)))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#rs-setup-github", Button).press()
        await _until(pilot, lambda: _shown(app, "#rs-gh-create-box"))
        assert _q(app, "#rs-gh-name", Input).value == tmp_path.name
        assert _q(app, "#rs-gh-visibility", Select).value == "private"
        _q(app, "#rs-gh-name", Input).value = "my-repo"
        _q(app, "#rs-gh-visibility", Select).value = "public"
        _q(app, "#rs-gh-description", Input).value = "A thing"
        await pilot.pause()
        _q(app, "#rs-gh-create", Button).press()
        await _until(pilot, lambda: any(c[:3] == ["gh", "repo", "create"] for c in calls))
    create = next(c for c in calls if c[:3] == ["gh", "repo", "create"])
    assert create[3] == "my-repo"
    assert "--public" in create and "--private" not in create
    assert create[create.index("--description") + 1] == "A thing"


async def test_ask_agent_shows_the_reply(tmp_path):
    prompts = []

    def chat(root, *, agent, prompt):
        prompts.append((agent, prompt))
        return SimpleNamespace(kind="output", text="[claude] Run gh auth login.")

    app = Host(_setup_screen(tmp_path, gh_run=_gh_run([], auth=False), chat_turn=chat,
                             agent="claude"))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#rs-setup-github", Button).press()
        await _until(pilot, lambda: _shown(app, "#rs-gh-signin"))
        _q(app, "#rs-gh-ask", Button).press()
        await _until(pilot, lambda: "Run gh auth login" in _text(app, "#rs-gh-reply"))
    assert prompts[0][0] == "claude"
    assert "signed in: False" in prompts[0][1]
    assert "do not run commands" in prompts[0][1]


async def test_refused_foreign_hook_shows_line_with_copy(tmp_path):
    import subprocess

    from whyline.security import hook

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    path = tmp_path / ".git" / "hooks" / "pre-commit"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\necho mine\n")
    app = Host(_setup_screen(tmp_path))
    copied = []
    async with app.run_test() as pilot:
        await pilot.pause()
        app.copy_to_clipboard = copied.append
        assert hook.COMMAND in _text(app, "#rs-sec-hook-line")
        assert "-hidden" not in _q(app, "#rs-sec-hook-copy", Button).classes
        _q(app, "#rs-sec-pre-commit", Checkbox).value = True
        await pilot.pause()
        _q(app, "#rs-save", Button).press()
        await pilot.pause()
        assert hook.COMMAND in _text(app, "#rs-sec-hook-line")
        assert "-hidden" not in _q(app, "#rs-sec-hook-copy", Button).classes
        _q(app, "#rs-sec-hook-copy", Button).press()
        await pilot.pause()
    assert copied == [hook.COMMAND]
    assert path.read_text(encoding="utf-8") == "#!/bin/sh\necho mine\n"


async def test_protection_rows_and_turn_on(tmp_path):
    calls = []
    state = {"on": False}
    base = _gh_run(calls, origin="git@github.com:o/r.git")

    def run(args, **kwargs):
        if args[:3] == ["gh", "api", "repos/o/r"] and "--jq" in args:
            status = "enabled" if state["on"] else "disabled"
            return _proc(0, '{"secret_scanning":{"status":"' + status + '"},'
                            '"secret_scanning_push_protection":{"status":"disabled"}}')
        if args[:3] == ["gh", "api", "repos/o/r/vulnerability-alerts"]:
            return _proc(0)
        if args[:4] == ["gh", "api", "-X", "PATCH"]:
            calls.append(list(args))
            state["on"] = True
            return _proc(0)
        return base(args, **kwargs)

    app = Host(_setup_screen(tmp_path, gh_run=run))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#rs-setup-github", Button).press()
        await _until(pilot, lambda: "Dependabot alerts: on" in
                     _text(app, "#rs-gh-prot-dependabot_alerts"))
        assert "second net" in _text(app, "#rs-gh-prot-note")
        assert "Secret scanning: off" in _text(app, "#rs-gh-prot-secret_scanning")
        assert _shown(app, "#rs-gh-prot-on-secret_scanning")
        assert not _shown(app, "#rs-gh-prot-on-dependabot_alerts")
        _q(app, "#rs-gh-prot-on-secret_scanning", Button).press()
        await _until(pilot, lambda: "Secret scanning: on" in
                     _text(app, "#rs-gh-prot-secret_scanning"))
    assert calls[-1][-1] == "security_and_analysis[secret_scanning][status]=enabled"


async def test_protect_asks_and_undoes(tmp_path, monkeypatch):
    from whyline import delivery

    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(delivery, "deliver_as", lambda root, **k: "pr")
    calls = []
    state = {"protected": False}
    base = _gh_run(calls, origin="git@github.com:o/r.git")

    def run(args, **kwargs):
        if args[:3] == ["gh", "api", "repos/o/r"] and "--jq" in args:
            return _proc(0, '{"secret_scanning":{"status":"enabled"},'
                            '"secret_scanning_push_protection":{"status":"enabled"}}')
        if args[:3] == ["gh", "api", "repos/o/r/vulnerability-alerts"]:
            return _proc(0)
        if args == ["gh", "api", "repos/o/r/branches/main/protection"]:
            if state["protected"]:
                return _proc(0, '{"enforce_admins":{"enabled":true}}')
            return _proc(1, "", "gh: Branch not protected (HTTP 404)")
        if args[:3] == ["gh", "api", "repos/o/r/actions/runs?branch=main&status=success&per_page=1"]:
            return _proc(0, '{"workflow_runs":[{"id":99}]}')
        if args[:3] == ["gh", "api", "repos/o/r/actions/runs/99/jobs"]:
            return _proc(0, '{"jobs":[{"name":"pytest"}]}')
        if args[:4] == ["gh", "api", "-X", "PUT"] and "branches/main/protection" in args[4]:
            calls.append(list(args))
            state["protected"] = True
            return _proc(0, "{}")
        if args[:4] == ["gh", "api", "-X", "DELETE"] and "branches/main/protection" in args[4]:
            calls.append(list(args))
            state["protected"] = False
            return _proc(0, "")
        return base(args, **kwargs)

    app = Host(_setup_screen(tmp_path, gh_run=run))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#rs-setup-github", Button).press()
        await _until(pilot, lambda: "main is not protected" in
                     _text(app, "#rs-gh-branch-status"))
        assert _shown(app, "#rs-gh-branch-box")
        assert _shown(app, "#rs-gh-branch-protect")
        assert not _shown(app, "#rs-gh-branch-undo")
        assert "small pull request" in _text(app, "#rs-gh-branch-note")

        _q(app, "#rs-gh-branch-protect", Button).press()
        await _until(pilot, lambda: _shown(app, "#rs-gh-branch-confirm"))
        preview = _text(app, "#rs-gh-branch-preview")
        assert "pytest" in preview
        assert "0 approvals" in preview

        _q(app, "#rs-gh-branch-confirm-yes", Button).press()
        await _until(pilot, lambda: "main is protected" in
                     _text(app, "#rs-gh-branch-status"))
        assert _shown(app, "#rs-gh-branch-undo")
        assert not _shown(app, "#rs-gh-branch-protect")

        _q(app, "#rs-gh-branch-undo", Button).press()
        await _until(pilot, lambda: "main is not protected" in
                     _text(app, "#rs-gh-branch-status"))
        assert _shown(app, "#rs-gh-branch-protect")
        assert not _shown(app, "#rs-gh-branch-undo")


async def test_protect_hidden_for_straight_to_main(tmp_path, monkeypatch):
    from whyline import delivery

    monkeypatch.setattr(delivery, "deliver_as", lambda root, **k: "main")
    calls = []
    base = _gh_run(calls, origin="git@github.com:o/r.git")

    def run(args, **kwargs):
        if args[:3] == ["gh", "api", "repos/o/r"] and "--jq" in args:
            return _proc(0, '{"secret_scanning":{"status":"enabled"},'
                            '"secret_scanning_push_protection":{"status":"enabled"}}')
        if args[:3] == ["gh", "api", "repos/o/r/vulnerability-alerts"]:
            return _proc(0)
        return base(args, **kwargs)

    app = Host(_setup_screen(tmp_path, gh_run=run))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#rs-setup-github", Button).press()
        await _until(pilot, lambda: "Dependabot alerts: on" in
                     _text(app, "#rs-gh-prot-dependabot_alerts"))
        assert not _shown(app, "#rs-gh-branch-box")


def _pypi_screen(tmp_path, statuses, opened=None, **kwargs):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "1.0.0"\n')

    def get(url):
        return statuses["project"]

    return _setup_screen(
        tmp_path, gh_run=_gh_run([], origin="git@github.com:octo/demo.git"),
        pypi_get=get, open_url=(opened.append if opened is not None else (lambda url: None)),
        **kwargs)


async def test_pypi_panel_lists_values_and_adds_workflow(tmp_path):
    app = Host(_pypi_screen(tmp_path, {"project": 404}))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#rs-setup-pypi", Button).press()
        await _until(pilot, lambda: "Owner" in _text(app, "#rs-pypi-status"))
        text = _text(app, "#rs-pypi-status")
        assert "Workflow: none yet" in text and "Project demo: not on PyPI yet" in text
        assert "Owner: octo" in text and "Repository: demo" in text
        assert "Workflow file name: release-pypi.yml" in text
        assert "Environment: pypi" in text and "Add a pending publisher" in text
        assert _shown(app, "#rs-pypi-add") and _shown(app, "#rs-pypi-open")
        _q(app, "#rs-pypi-add", Button).press()
        await _until(pilot, lambda: not _shown(app, "#rs-pypi-add"))
        assert "Workflow: .github/workflows/release-pypi.yml" in _text(app, "#rs-pypi-status")
        assert "Add a pending publisher" in _text(app, "#rs-pypi-status")
    assert (tmp_path / ".github" / "workflows" / "release-pypi.yml").is_file()


async def test_pypi_open_and_ask(tmp_path):
    opened, prompts = [], []

    def chat(root, *, agent, prompt):
        prompts.append(prompt)
        return SimpleNamespace(kind="output", text="Add a pending publisher.")

    app = Host(_pypi_screen(tmp_path, {"project": 200}, opened, chat_turn=chat, agent="claude"))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#rs-setup-pypi", Button).press()
        await _until(pilot, lambda: "Owner" in _text(app, "#rs-pypi-status"))
        assert "Project demo: on PyPI" in _text(app, "#rs-pypi-status")
        assert "pending publisher" not in _text(app, "#rs-pypi-status")
        _q(app, "#rs-pypi-open", Button).press()
        await pilot.pause()
        _q(app, "#rs-pypi-ask", Button).press()
        await _until(pilot, lambda: "pending publisher" in _text(app, "#rs-pypi-reply"))
    assert opened == ["https://pypi.org/manage/account/publishing/"]
    assert "Owner: octo" in prompts[0] and "do not run commands" in prompts[0]


def _npm_screen(tmp_path, status, opened=None, **kwargs):
    (tmp_path / "package.json").write_text('{"name": "@octo/demo", "version": "1.0.0"}')
    return _setup_screen(
        tmp_path, gh_run=_gh_run([], origin="git@github.com:octo/demo.git"),
        npm_get=lambda url: status,
        open_url=(opened.append if opened is not None else (lambda url: None)), **kwargs)


async def test_npm_panel_lists_values_and_adds_workflow(tmp_path):
    app = Host(_npm_screen(tmp_path, 404))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#rs-setup-npm", Button).press()
        await _until(pilot, lambda: "Owner" in _text(app, "#rs-npm-status"))
        text = _text(app, "#rs-npm-status")
        assert "Workflow: none yet" in text and "Package @octo/demo: not on npm yet" in text
        assert "Owner: octo" in text and "Repository: demo" in text
        assert "Workflow file name: release-npm.yml" in text and "npm login" in text
        assert _shown(app, "#rs-npm-add") and _shown(app, "#rs-npm-open")
        _q(app, "#rs-npm-add", Button).press()
        await _until(pilot, lambda: not _shown(app, "#rs-npm-add"))
        assert "Workflow: .github/workflows/release-npm.yml" in _text(app, "#rs-npm-status")
    assert (tmp_path / ".github" / "workflows" / "release-npm.yml").is_file()


async def test_npm_open_and_ask(tmp_path):
    opened, prompts = [], []

    def chat(root, *, agent, prompt):
        prompts.append(prompt)
        return SimpleNamespace(kind="output", text="Add the trusted publisher.")

    app = Host(_npm_screen(tmp_path, 200, opened, chat_turn=chat, agent="claude"))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#rs-setup-npm", Button).press()
        await _until(pilot, lambda: "Owner" in _text(app, "#rs-npm-status"))
        assert "Package @octo/demo: on npm" in _text(app, "#rs-npm-status")
        assert "npm login" not in _text(app, "#rs-npm-status")
        _q(app, "#rs-npm-open", Button).press()
        await pilot.pause()
        _q(app, "#rs-npm-ask", Button).press()
        await _until(pilot, lambda: "trusted publisher" in _text(app, "#rs-npm-reply"))
    assert opened == ["https://www.npmjs.com/"]
    assert "Owner: octo" in prompts[0] and "do not run commands" in prompts[0]


def _docker_screen(tmp_path, calls, **kwargs):
    def run(args, **kw):
        calls.append((list(args), kw))
        if args[:3] == ["git", "remote", "get-url"]:
            return _proc(0, "git@github.com:Octo/Demo.git")
        if args[:3] == ["gh", "secret", "list"]:
            return _proc(0, "[]")
        return _proc(0)
    return _setup_screen(tmp_path, gh_run=run, docker_run=run, **kwargs)


async def test_docker_panel_adds_workflow_with_chosen_registries(tmp_path):
    calls = []
    app = Host(_docker_screen(tmp_path, calls))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#rs-setup-docker", Button).press()
        await _until(pilot, lambda: "Image: octo/demo" in _text(app, "#rs-docker-status"))
        assert "Dockerfile: none yet" in _text(app, "#rs-docker-status")
        _q(app, "#rs-docker-hub", Checkbox).value = True
        _q(app, "#rs-docker-image", Input).value = "Me/Thing"
        await pilot.pause()
        _q(app, "#rs-docker-add", Button).press()
        await _until(pilot, lambda: not _shown(app, "#rs-docker-add"))
    text = (tmp_path / ".github" / "workflows" / "release-docker.yml").read_text(encoding="utf-8")
    assert "secrets.DOCKERHUB_TOKEN" in text and "ghcr.io/me/thing" in text


async def test_docker_draft_is_written_only_on_save(tmp_path):
    prompts = []

    def ask(prompt):
        prompts.append(prompt)
        return "FROM python:3.13-slim\nUSER app"

    app = Host(_docker_screen(tmp_path, [], docker_ask=ask))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#rs-setup-docker", Button).press()
        await pilot.pause()
        _q(app, "#rs-docker-draft", Button).press()
        await _until(pilot, lambda: _shown(app, "#rs-docker-save"))
        view = _q(app, "#rs-docker-draft-view", TextArea)
        assert view.read_only and "USER app" in view.text
        assert not (tmp_path / "Dockerfile").exists()
        _q(app, "#rs-docker-discard", Button).press()
        await pilot.pause()
        assert not _shown(app, "#rs-docker-save") and not (tmp_path / "Dockerfile").exists()
        _q(app, "#rs-docker-draft", Button).press()
        await _until(pilot, lambda: _shown(app, "#rs-docker-save"))
        _q(app, "#rs-docker-save", Button).press()
        await pilot.pause()
    assert (tmp_path / "Dockerfile").read_text(encoding="utf-8") == "FROM python:3.13-slim\nUSER app\n"
    assert Path("Dockerfile") in release_config.pending(tmp_path)
    assert len(prompts) == 2


async def test_docker_secrets_use_stdin_and_the_field_is_cleared(tmp_path):
    sentinel = "tok-SENTINEL-77"
    calls = []
    app = Host(_docker_screen(tmp_path, calls))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#rs-setup-docker", Button).press()
        await pilot.pause()
        token = _q(app, "#rs-docker-token", Input)
        assert token.password
        _q(app, "#rs-docker-user", Input).value = "octo"
        token.value = sentinel
        _q(app, "#rs-docker-store", Button).press()
        await _until(pilot, lambda: "Stored" in _text(app, "#rs-docker-reply"))
        assert token.value == ""
        assert sentinel not in _text(app, "#rs-docker-reply")
    sets = [c for c in calls if c[0][:3] == ["gh", "secret", "set"]]
    assert [c[1]["input"] for c in sets] == ["octo", sentinel]
    assert sentinel not in repr([c[0] for c in calls])


async def test_docker_ask_agent(tmp_path):
    prompts = []

    def chat(root, *, agent, prompt):
        prompts.append(prompt)
        return SimpleNamespace(kind="output", text="Draft a Dockerfile first.")

    app = Host(_docker_screen(tmp_path, [], chat_turn=chat, agent="claude"))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#rs-setup-docker", Button).press()
        await _until(pilot, lambda: "Dockerfile:" in _text(app, "#rs-docker-status"))
        _q(app, "#rs-docker-ask", Button).press()
        await _until(pilot, lambda: "Draft a Dockerfile" in _text(app, "#rs-docker-reply"))
    assert "Dockerfile: none yet" in prompts[0] and "do not run commands" in prompts[0]


def _brew_screen(tmp_path, calls, **kwargs):
    def run(args, **kw):
        calls.append(list(args))
        if args[:3] == ["git", "remote", "get-url"]:
            return _proc(0, "git@github.com:Octo/Demo.git")
        if args[:2] == ["gh", "api"] and ".permissions.push" in args:
            return _proc(0, "true")
        if args[:2] == ["gh", "api"]:
            return _proc(1, "", "Not Found")
        if args[:3] == ["gh", "repo", "clone"]:
            (Path(args[4]) / ".git").mkdir(parents=True)
        return _proc(0)
    return _setup_screen(tmp_path, gh_run=run, **kwargs)


async def test_homebrew_panel_create_tap_and_install_lines(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\n')
    calls, copied = [], []
    app = Host(_brew_screen(tmp_path, calls))
    app.copy_to_clipboard = copied.append
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#rs-setup-homebrew", Button).press()
        await _until(pilot, lambda: "brew tap Octo/tap" in _text(app, "#rs-brew-install"))
        assert "brew install demo" in _text(app, "#rs-brew-install")
        _q(app, "#rs-brew-copy", Button).press()
        await pilot.pause()
        _q(app, "#rs-brew-create", Button).press()
        await _until(pilot, lambda: "Created" in _text(app, "#rs-brew-reply"))
    assert ["gh", "repo", "create", "Octo/homebrew-tap", "--public"] in calls
    assert copied == ["brew tap Octo/tap\nbrew install demo"]


async def test_homebrew_draft_is_pushed_only_on_push_to_tap(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\n')
    calls, prompts = [], []

    def ask(prompt):
        prompts.append(prompt)
        return "class Demo < Formula\nend"

    app = Host(_brew_screen(tmp_path, calls, homebrew_ask=ask))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#rs-setup-homebrew", Button).press()
        await pilot.pause()
        _q(app, "#rs-brew-draft", Button).press()
        await _until(pilot, lambda: _shown(app, "#rs-brew-push"))
        assert "class Demo" in _q(app, "#rs-brew-draft-view", TextArea).text
        assert not any(c[:2] == ["git", "push"] for c in calls)
        _q(app, "#rs-brew-push", Button).press()
        await _until(pilot, lambda: "Pushed" in _text(app, "#rs-brew-reply"))
    assert ["git", "push", "-u", "origin", "HEAD"] in calls and ["git", "add", "Formula/demo.rb"] in calls
    assert "Language::Python::Virtualenv" in prompts[0]


async def test_homebrew_ask_agent(tmp_path):
    prompts = []

    def chat(root, *, agent, prompt):
        prompts.append(prompt)
        return SimpleNamespace(kind="output", text="Create the tap first.")

    app = Host(_brew_screen(tmp_path, [], chat_turn=chat, agent="claude"))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#rs-setup-homebrew", Button).press()
        await _until(pilot, lambda: "Tap:" in _text(app, "#rs-brew-status"))
        _q(app, "#rs-brew-ask", Button).press()
        await _until(pilot, lambda: "Create the tap" in _text(app, "#rs-brew-reply"))
    assert "do not run commands" in prompts[0]


async def _custom_add(pilot, app, name, command, verify=""):
    _q(app, "#rs-custom-name", Input).value = name
    _q(app, "#rs-custom-run", Input).value = command
    _q(app, "#rs-custom-verify", Input).value = verify
    await pilot.pause()
    _q(app, "#rs-custom-add", Button).press()
    await pilot.pause()


async def test_custom_editor_round_trips_through_config_save(tmp_path):
    release_config.save(tmp_path, ReleaseConfig())
    app = Host(_setup_screen(tmp_path))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#rs-setup-custom", Button).press()
        await pilot.pause()
        assert _shown(app, "#rs-custom")
        await _custom_add(pilot, app, "ship", "./ship.sh", "./check.sh")
        await _custom_add(pilot, app, "other", "echo hi")
        assert release_config.load(tmp_path).targets.custom == (
            release_config.CustomTarget("ship", "./ship.sh", "./check.sh"),
            release_config.CustomTarget("other", "echo hi", ""))
        assert "ship: ./ship.sh" in _text(app, "#rs-custom-list")
        assert _q(app, "#rs-t-custom", Checkbox).value

        _q(app, "#rs-custom-pick", Select).value = "ship"
        await pilot.pause()
        assert _q(app, "#rs-custom-run", Input).value == "./ship.sh"
        _q(app, "#rs-custom-run", Input).value = "./publish.sh"
        _q(app, "#rs-custom-verify", Input).value = ""
        await pilot.pause()
        _q(app, "#rs-custom-edit", Button).press()
        await pilot.pause()
        assert release_config.load(tmp_path).targets.custom[0] == (
            release_config.CustomTarget("ship", "./publish.sh", ""))

        _q(app, "#rs-custom-pick", Select).value = "other"
        await pilot.pause()
        _q(app, "#rs-custom-remove", Button).press()
        await pilot.pause()
    assert [e.name for e in release_config.load(tmp_path).targets.custom] == ["ship"]


async def test_custom_editor_refuses_a_duplicate_name(tmp_path):
    release_config.save(tmp_path, ReleaseConfig())
    app = Host(_setup_screen(tmp_path))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#rs-setup-custom", Button).press()
        await pilot.pause()
        await _custom_add(pilot, app, "ship", "a")
        await _custom_add(pilot, app, "ship", "b")
        assert "already an entry called ship" in _text(app, "#rs-custom-msg")
    assert release_config.load(tmp_path).targets.custom == (
        release_config.CustomTarget("ship", "a", ""),)


@pytest.mark.parametrize("size", [(120, 40), (80, 24)])
async def test_close_and_start_stay_on_screen_on_the_set_up_tab(tmp_path, size):
    """The Set up form is taller than the window; it scrolls, and the action row
    (Check, Security…, Start, Close) stays visible below it."""
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "1"\n')
    app = Host(_setup_screen(tmp_path))
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        app.screen.query_one(TabbedContent).active = "setup-tab"
        await pilot.pause()
        screen = app.screen.region
        for button_id in ("#release-close", "#release-start", "#release-check"):
            region = _q(app, button_id, Button).region
            assert region.height > 0, button_id
            assert screen.contains_region(region), (button_id, region, screen)
        box = _q(app, "#release-box", Vertical).region
        assert box.contains_region(_q(app, "#release-close", Button).region)


# -- Bring in main --------------------------------------------------------------


async def test_source_line_on_a_branch_and_on_main(tmp_path):
    from pathlib import Path

    from whyline.release.source import Source, confirmation

    branch = Source("feat", False, 3, 2, (Path("plans/a.plan.md"),))
    for src, expected in ((branch, ["Releasing feat · 3 commits",
                                    "main has 2 commits this branch doesn't",
                                    "Moves to plans/done: a.plan.md"]),
                          (Source("main", True, 0, 0), ["Releasing main"])):
        screen = ReleaseScreen(tmp_path, start_release=lambda c: None, config=ReleaseConfig(),
                               current_version="0.3.64", steps=lambda v: STEPS,
                               source_text=lambda src=src: confirmation(src, tmp_path))
        app = Host(screen)
        async with app.run_test() as pilot:
            for _ in range(20):
                await pilot.pause()
            text = _text(app, "#release-source")
            assert all(part in text for part in expected)


async def test_bring_in_checkbox_round_trips(tmp_path):
    app = Host(_setup_screen(tmp_path))
    async with app.run_test() as pilot:
        await pilot.pause()
        box = _q(app, "#rs-bring-in", Checkbox)
        assert box.value is True
        box.value = False
        await pilot.pause()
        _q(app, "#rs-save", Button).press()
        await pilot.pause()
    assert release_config.load(tmp_path).bring_in_main is False
    app = Host(_setup_screen(tmp_path))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert _q(app, "#rs-bring-in", Checkbox).value is False


def test_overlapping_target_saves_keep_every_entry(tmp_path):
    import threading

    from whyline.release import state

    (tmp_path / ".git").mkdir()
    keys = [f"t{i}" for i in range(40)]
    errors = []

    def save(key):
        try:
            state.save_target(tmp_path, key, state.TargetStatus(True, "", "2026-11-10"))
        except Exception as exc:  # pragma: no cover - the failure being guarded
            errors.append(exc)

    threads = [threading.Thread(target=save, args=(k,)) for k in keys]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert set(state.load_targets(tmp_path)) == set(keys)
    assert not list(state.targets_path(tmp_path).parent.glob("*.tmp"))


def _unreleased_screen(released):
    return ReleaseScreen(
        "/tmp/none", start_release=[].append, config=ReleaseConfig(),
        current_version="0.3.69", released=lambda v: released,
        ready_check=lambda version: GOOD, steps=lambda version: STEPS)


async def test_unreleased_current_version_is_the_default():
    app = Host(_unreleased_screen(False))
    async with app.run_test() as pilot:
        await _until(pilot, lambda: app.screen.query("#release-kind"))
        select = app.screen.query_one("#release-kind", Select)
        assert select.value == "current"
        assert _text(app, "#release-versions").startswith(
            "Current version: 0.3.69 (not released yet)")
        assert app.screen.chosen_version() == "0.3.69"


async def test_released_current_version_keeps_patch():
    app = Host(_unreleased_screen(True))
    async with app.run_test() as pilot:
        await _until(pilot, lambda: app.screen.query("#release-kind"))
        assert app.screen.query_one("#release-kind", Select).value == "patch"
        assert app.screen.chosen_version() == "0.3.70"


# -- Release notes confirmation -----------------------------------------------


def _checked_notes(text, *, before=None, removed=(), summary="Written [by] claude."):
    return release_notes.Checked(
        text, "claude", "codex", tuple(removed), before if before is not None else text,
        False, summary,
    )


async def test_notes_window_shows_summary_before_notes_and_before_after_plain(tmp_path):
    path = tmp_path / "v1.2.3.md"
    path.write_text("# v1.2.3\n\n- Kept [literal]\n")
    checked = _checked_notes(
        path.read_text(encoding="utf-8"),
        before="# v1.2.3\n\n- Please [review] this\n- Kept [literal]\n",
        removed=("- Please [review] this",),
    )
    app = Host(NotesReviewScreen(path, checked))
    async with app.run_test() as pilot:
        await pilot.pause()
        summary = app.screen.query_one("#release-notes-summary", Static)
        assert str(summary.renderable) == "Written [by] claude."
        assert summary.region.y < app.screen.query_one("#release-notes-text").region.y
        assert all(static._render_markup is False for static in app.screen.query(Static))
        _q(app, "#release-notes-removed", Button).press()
        await pilot.pause()
        before = _q(app, "#release-notes-before", TextArea).text
        after = _q(app, "#release-notes-after", TextArea).text
        assert "✗ - Please [review] this" in before
        assert "- Kept [literal]" in before and "- Kept [literal]" in after


async def test_notes_window_commit_list_button_replaces_text(tmp_path):
    path = tmp_path / "v1.2.3.md"
    path.write_text("agent draft\n")
    fallback = "# v1.2.3\n\n- Commit [list]\n"
    app = Host(NotesReviewScreen(path, _checked_notes("agent draft\n"),
                                 fallback_text=fallback))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#release-notes-commits", Button).press()
        await pilot.pause()
        assert _q(app, "#release-notes-text", TextArea).text == fallback
    assert path.read_text(encoding="utf-8") == fallback


async def test_notes_window_lints_edited_text_and_offers_both_problem_choices(tmp_path):
    path = tmp_path / "v1.2.3.md"
    bad = "# v1.2.3\n\n- I fixed [the thing]\n"
    path.write_text(bad)
    app = Host(NotesReviewScreen(path, _checked_notes(bad)))
    async with app.run_test() as pilot:
        await pilot.pause()
        _q(app, "#release-notes-use", Button).press()
        await pilot.pause()
        assert "line 3: first person" in _text(app, "#release-notes-problems")
        assert _shown(app, "#release-notes-approve-anyway")
        assert _shown(app, "#release-notes-remove")
        _q(app, "#release-notes-remove", Button).press()
        await pilot.pause()
    assert app.results == ["use"]
    assert "I fixed" not in path.read_text(encoding="utf-8")


GH_TIMEOUT = ("Command '['gh', 'run', 'list', '--workflow', 'release.yml', '--branch', "
              "'v0.3.71', '--json', 'status,conclusion,url,databaseId']' timed out after 30.0 seconds")


async def test_failed_reason_with_brackets_is_shown_as_plain_text():
    from whyline.console.release_screens import ReleaseFailedScreen
    app = Host(ReleaseFailedScreen(GH_TIMEOUT))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert "['gh', 'run', 'list'" in _text(app, "#release-failed-reason")


def _failure(cause, **kw):
    from whyline.release import ci_failure
    return ci_failure.Failure(cause=cause, run_id="9", job="macos-test", url="https://gh/run/9",
                              **kw)


def _ids(app):
    return [b.id for b in app.screen.query(Button)]


async def test_failed_screen_without_failure_is_unchanged():
    from whyline.console.release_screens import ReleaseFailedScreen
    app = Host(ReleaseFailedScreen("boom", open_pr=True))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert _ids(app) == ["release-resume", "release-open-pr", "release-failed-close"]


async def test_failed_screen_with_failure_shows_text_and_buttons():
    from whyline.console.release_screens import ReleaseFailedScreen
    failure = _failure("other", excerpt="[red]x[/red]")
    app = Host(ReleaseFailedScreen("boom", failure=failure))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert _ids(app) == ["release-rerun", "release-ask", "release-open-run",
                             "release-failed-close"]
        assert "[red]x[/red]" in _text(app, "#release-failed-reason")
        assert app.screen.query_one("#release-ask", Button).variant == "primary"


async def test_rerun_is_primary_for_no_runner_and_timeout():
    from whyline.console.release_screens import ReleaseFailedScreen
    for cause in ("no-runner", "timeout", "tests", "publish"):
        app = Host(ReleaseFailedScreen("boom", failure=_failure(cause)))
        async with app.run_test() as pilot:
            await pilot.pause()
            primary = app.screen.query_one("#release-rerun", Button).variant == "primary"
            assert primary == (cause in ("no-runner", "timeout"))


async def test_rerun_asks_only_for_tests():
    from whyline.console.release_screens import RERUN, ReleaseFailedScreen, RerunTestsScreen
    app = Host(ReleaseFailedScreen("boom", failure=_failure("no-runner")))
    async with app.run_test() as pilot:
        await pilot.pause()
        app.screen.query_one("#release-rerun").press()
        await pilot.pause()
        assert app.results == [RERUN]
    app = Host(ReleaseFailedScreen("boom", failure=_failure("tests")))
    async with app.run_test() as pilot:
        await pilot.pause()
        app.screen.query_one("#release-rerun").press()
        await pilot.pause()
        assert isinstance(app.screen, RerunTestsScreen)
        assert "Rerunning won't fix a real failure. Rerun anyway?" in _text(
            app, "#release-rerun-question")
        app.screen.query_one("#release-rerun-no").press()
        await pilot.pause()
        assert isinstance(app.screen, ReleaseFailedScreen)
        app.screen.query_one("#release-rerun").press()
        await pilot.pause()
        app.screen.query_one("#release-rerun-yes").press()
        await pilot.pause()
        assert app.results == [RERUN]


async def test_open_run_uses_the_opener_and_stays_open():
    from whyline.console.release_screens import ReleaseFailedScreen
    opened = []
    screen = ReleaseFailedScreen("boom", failure=_failure("other"), open_url=opened.append)
    app = Host(screen)
    async with app.run_test() as pilot:
        await pilot.pause()
        screen.query_one("#release-open-run").press()
        await pilot.pause()
        assert opened == ["https://gh/run/9"]
        assert app.screen is screen


async def test_long_failure_text_scrolls():
    from textual.containers import VerticalScroll

    from whyline.console.release_screens import ReleaseFailedScreen
    failure = _failure("other", excerpt="\n".join(f"line {i}" for i in range(80)))
    app = Host(ReleaseFailedScreen("boom", failure=failure))
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.pause()
        scroll = app.screen.query_one("#release-failed-scroll", VerticalScroll)
        assert scroll.max_scroll_y > 0
        assert app.screen.query_one("#release-failed-close").region.bottom <= 40


async def test_check_result_with_brackets_is_shown_as_plain_text():
    items = [ReadyItem("check", False, f"could not check: {GH_TIMEOUT}")]
    app = Host(_screen(items=items))
    async with app.run_test() as pilot:
        await pilot.click("#release-check")
        await _wait_check(pilot)
        assert "['gh', 'run', 'list'" in _text(app, "#release-check-result")


def _notes_screen(tmp_path, started, with_notes=True, released=False):
    if with_notes:
        (tmp_path / "docs/releases").mkdir(parents=True)
        (tmp_path / "docs/releases/v0.3.64.md").write_text("# v0.3.64\n")
    return ReleaseScreen(
        tmp_path, start_release=started.append, config=ReleaseConfig(),
        current_version="0.3.64", ready_check=lambda version: GOOD,
        steps=lambda version: STEPS, released=lambda version: released,
    )


async def _start_minor(pilot):
    app = pilot.app
    app.screen.query_one("#release-kind", Select).value = "minor"
    await pilot.pause()
    app.screen.query_one("#release-check", Button).press()
    await _wait_check(pilot)
    app.screen.query_one("#release-start", Button).press()
    await pilot.pause()


async def test_a_bump_with_unreleased_notes_asks_and_yes_uses_the_current_version(tmp_path):
    from whyline.console.release_screens import UnreleasedVersionScreen

    started = []
    app = Host(_notes_screen(tmp_path, started))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _start_minor(pilot)
        assert isinstance(app.screen, UnreleasedVersionScreen)
        text = str(app.screen.query_one("#release-unreleased-ask").renderable)
        assert text == ("v0.3.64 has notes and was never released. "
                        "Release v0.3.64 instead?")
        assert app.screen.focused.id == "release-unreleased-yes"
        app.screen.query_one("#release-unreleased-yes", Button).press()
        await pilot.pause()
        assert started == [ReleaseChoice("0.3.64", "ask")]


async def test_answering_no_keeps_the_bump(tmp_path):
    started = []
    app = Host(_notes_screen(tmp_path, started))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _start_minor(pilot)
        app.screen.query_one("#release-unreleased-no", Button).press()
        await pilot.pause()
        assert started == [ReleaseChoice("0.4.0", "ask")]


async def test_no_question_without_notes_or_when_released(tmp_path):
    for kwargs in ({"with_notes": False}, {"released": True}):
        started = []
        app = Host(_notes_screen(_fresh(tmp_path, kwargs), started, **kwargs))
        async with app.run_test() as pilot:
            await pilot.pause()
            await _start_minor(pilot)
            assert started == [ReleaseChoice("0.4.0", "ask")]


def _fresh(tmp_path, kwargs):
    folder = tmp_path / "-".join(kwargs)
    folder.mkdir()
    return folder


async def test_rerun_is_not_primary_when_on_no_runner_is_off():
    from whyline.console.release_screens import ReleaseFailedScreen
    app = Host(ReleaseFailedScreen("boom", failure=_failure("no-runner"), on_no_runner="off"))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.screen.query_one("#release-rerun", Button).variant == "default"
        assert app.screen.query_one("#release-ask", Button).variant == "primary"


async def test_setup_shows_and_saves_when_github_has_no_runner(tmp_path):
    app = Host(_setup_screen(tmp_path))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert _q(app, "#rs-no-runner", Select).value == "ask"
        _q(app, "#rs-no-runner", Select).value = "rerun once"
        await pilot.pause()
        _q(app, "#rs-save", Button).press()
        await pilot.pause()
    assert release_config.load(tmp_path).on_no_runner == "rerun once"


def _make_rehearsal(*, ok: bool = True):
    from whyline.release import rehearse

    if not ok:
        return rehearse.Rehearsal(
            ok=False,
            stopped_at="Push",
            failed=rehearse.FailedStep(title="Checks", reason="pytest [failed]"),
            version="3.1.0",
            commits=(),
            notes=rehearse.RehearsalNotes(),
            checks=(),
            security=rehearse.SecurityCounts(),
            artifacts=(),
            would=(),
        )
    return rehearse.Rehearsal(
        ok=True,
        stopped_at="Push",
        failed=None,
        version="3.1.0",
        commits=("feat: [bracket] commit",),
        notes=rehearse.RehearsalNotes(text="Release notes body", summary="Short summary"),
        checks=(rehearse.CheckResult("pytest", True, ""),),
        security=rehearse.SecurityCounts(blocking=0, warning=2, total=3, high=0, medium=2, low=1),
        artifacts=(rehearse.ArtifactInfo("app-3.1.0.tar.gz", 1024, 5),),
        would=("Push 1 commit to origin/main", "Tag v3.1.0"),
    )


async def test_rehearsal_result_screen_sections_markup_false_and_release_now():
    from textual.app import App
    from textual.widgets import Button, Static

    from whyline.console.release_screens import RehearsalResultScreen

    released: list[str] = []
    result = _make_rehearsal(ok=True)

    app = App()
    async with app.run_test() as pilot:
        screen = RehearsalResultScreen(result, release_now=released.append)
        app.push_screen(screen)
        await pilot.pause()
        static = screen.query_one("#rehearsal-text", Static)
        assert static._render_markup is False
        text = str(static.render())
        assert "Would do:" in text
        assert "Push 1 commit to origin/main" in text
        assert "Version: v3.1.0" in text
        assert "feat: [bracket] commit" in text
        assert "Summary: Short summary" in text
        assert "Release notes body" in text
        assert "✓ pytest" in text
        assert "blocking: 0, warning: 2, total: 3" in text
        assert "app-3.1.0.tar.gz (1024 bytes, 5 files)" in text
        assert text.index("Would do:") < text.index("Version: v3.1.0")
        assert screen.query_one("#rehearsal-release-now", Button)
        assert screen.query_one("#rehearsal-close", Button)
        await pilot.click("#rehearsal-release-now")
        await pilot.pause()

    assert released == ["3.1.0"]


async def test_rehearsal_result_screen_failure_view():
    from textual.app import App
    from textual.widgets import Button, Static

    from whyline.console.release_screens import RehearsalResultScreen

    result = _make_rehearsal(ok=False)

    app = App()
    async with app.run_test() as pilot:
        screen = RehearsalResultScreen(result, release_now=lambda _v: None)
        app.push_screen(screen)
        await pilot.pause()
        static = screen.query_one("#rehearsal-text", Static)
        assert static._render_markup is False
        text = str(static.render())
        assert "Rehearsal failed at Checks" in text
        assert "pytest [failed]" in text
        assert list(screen.query("#rehearsal-release-now")) == []
        assert screen.query_one("#rehearsal-close", Button)
        await pilot.click("#rehearsal-close")
        await pilot.pause()


async def test_release_screen_rehearse_button_calls_start_rehearse(tmp_path):
    from textual.app import App

    rehearsed: list[ReleaseChoice] = []

    app = App()
    async with app.run_test() as pilot:
        screen = ReleaseScreen(
            tmp_path,
            start_release=lambda _c: None,
            start_rehearse=rehearsed.append,
            config=release_config.ReleaseConfig(mode="ask"),
            current_version="1.2.3",
            released=lambda _v: True,
            steps=lambda _v: [],
            source_text=lambda: "",
        )
        app.push_screen(screen)
        await pilot.pause()
        await pilot.click("#release-rehearse")
        await pilot.pause()

    assert rehearsed == [ReleaseChoice("1.2.4", "ask")]


async def test_tui_rehearse_button_calls_rehearse_run_and_release_now(tmp_path, monkeypatch):
    from whyline.console.release_screens import RehearsalResultScreen, ReleaseChoice
    from whyline.console.tui import WhylineConsoleApp
    from whyline.release import rehearse as release_rehearse
    from whyline.release import version as release_version

    (tmp_path / ".git").mkdir()
    release_config.save(tmp_path, release_config.ReleaseConfig(mode="ask"))
    monkeypatch.setattr(release_version, "starting", lambda *a, **k: "1.2.3")
    monkeypatch.setattr(release_version, "released", lambda *a, **k: True)

    called: list[str] = []
    started_release: list[ReleaseChoice] = []

    def fake_rehearse(root, cfg, version, **kwargs):
        called.append(version)
        return _make_rehearsal(ok=True)

    monkeypatch.setattr(release_rehearse, "run", fake_rehearse)

    app = WhylineConsoleApp(root=tmp_path)
    app._start_release = started_release.append
    async with app.run_test(size=(160, 40)) as pilot:
        await pilot.pause()
        app.session.mode = "relay"
        app._sync_mode_indicator()
        await pilot.pause()
        btn = app._main("#relay-rehearse", Button)
        assert not btn.disabled
        btn.press()
        for _ in range(50):
            await pilot.pause(0.05)
            if isinstance(app.screen, RehearsalResultScreen):
                break
        assert isinstance(app.screen, RehearsalResultScreen)
        await pilot.click("#rehearsal-release-now")
        await pilot.pause()

    assert called == ["1.2.4"]
    assert started_release == [ReleaseChoice("3.1.0", "ask")]


def _recover_status(*, github_exists: bool = True, pypi_exists: bool = True, npm_exists: bool = True):
    from whyline.release import recover

    return recover.Status(
        version="1.2.3",
        github=recover.GitHubStatus(
            exists=github_exists,
            prerelease=False,
            has_notice=False,
            url="https://github.com/org/repo/releases/tag/v1.2.3" if github_exists else "",
        ),
        pypi=recover.PyPIStatus(
            configured=pypi_exists,
            name="demo-pkg" if pypi_exists else "",
            exists=pypi_exists,
            yanked=False,
        ),
        npm=recover.NpmStatus(
            configured=npm_exists,
            name="demo-pkg" if npm_exists else "",
            exists=npm_exists,
            deprecated=False,
        ),
    )


def _recover_patch_base():
    from whyline.release import recover

    return recover.PatchBase(
        version="1.2.3",
        bad_tag="v1.2.3",
        previous_tag="v1.2.2",
        branch_contains_bad_tag=True,
        next_patch="1.2.4",
        notes_hint="Fixes a problem in v1.2.3: ",
    )


async def test_recover_actions_ask_first(tmp_path):
    from whyline.console.release_screens import ReleaseRecoverScreen
    from whyline.release import recover

    calls: list[str] = []
    app = App()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = ReleaseRecoverScreen(
            tmp_path,
            "1.2.3",
            config=release_config.ReleaseConfig(mode="ask"),
            load_status=lambda *a, **k: _recover_status(),
            do_warn=lambda *a, **k: calls.append("warn") or "ok",
            get_yank_steps=lambda name, v, reason: recover.Steps(
                name=name,
                version=v,
                reason=reason,
                url=f"https://pypi.org/manage/project/{name}/release/{v}/",
                steps=("Open page", "Click Yank"),
            ),
            do_wait_yanked=lambda *a, **k: calls.append("yank") or True,
            do_deprecate_npm=lambda *a, **k: calls.append("npm") or "ok",
            load_patch_base=lambda *a, **k: _recover_patch_base(),
            start_patch=lambda v, hint: calls.append(f"patch:{v}"),
        )
        app.push_screen(screen)
        await pilot.pause()

        # No reason typed: nothing to confirm yet.
        screen.query_one("#recover-warn-btn", Button).press()
        await pilot.pause()
        assert screen.query_one("#recover-warn-confirm").has_class("-hidden")
        assert "Type a reason" in str(screen.query_one("#recover-result", Static).render())
        for box in ("#recover-warn-reason", "#recover-pypi-reason", "#recover-npm-reason"):
            screen.query_one(box, Input).value = "crash"

        screen.query_one("#recover-warn-btn", Button).press()
        await pilot.pause()
        assert not screen.query_one("#recover-warn-confirm").has_class("-hidden")

        screen.query_one("#recover-pypi-btn", Button).press()
        await pilot.pause()
        assert not screen.query_one("#recover-pypi-confirm").has_class("-hidden")

        screen.query_one("#recover-npm-btn", Button).press()
        await pilot.pause()
        assert not screen.query_one("#recover-npm-confirm").has_class("-hidden")

        screen.query_one("#recover-patch-btn", Button).press()
        await pilot.pause()
        assert not screen.query_one("#recover-patch-confirm").has_class("-hidden")

        assert calls == []


async def test_recover_screen_actions_call_functions_and_open_url(tmp_path):
    from whyline.console.release_screens import ReleaseRecoverScreen
    from whyline.release import recover

    calls: list[tuple] = []
    opened: list[str] = []
    app = App()
    cfg = release_config.ReleaseConfig(
        mode="ask",
        targets=release_config.Targets(github=True, pypi=True, npm=True, docker=True, homebrew=True),
    )
    async with app.run_test(size=(120, 40)) as pilot:
        screen = ReleaseRecoverScreen(
            tmp_path,
            "1.2.3",
            config=cfg,
            load_status=lambda *a, **k: _recover_status(),
            do_warn=lambda r, v, reason, prerelease=False, cfg=None: calls.append(
                ("warn", v, reason, prerelease)
            ) or f"Warned v{v}",
            get_yank_steps=lambda name, v, reason: recover.Steps(
                name=name,
                version=v,
                reason=reason,
                url=f"https://pypi.org/manage/project/{name}/release/{v}/",
                steps=("Open page", "Click Yank"),
            ),
            do_wait_yanked=lambda name, v, **kw: calls.append(
                ("wait_yanked", name, v, kw.get("reason"))
            ) or True,
            do_deprecate_npm=lambda name, v, reason, **kw: calls.append(
                ("deprecate_npm", name, v, reason)
            ) or f"Deprecated {name}@{v}",
            load_patch_base=lambda *a, **k: _recover_patch_base(),
            open_url=opened.append,
        )
        app.push_screen(screen)
        await pilot.pause()

        assert "Docker recovery steps" in str(
            screen.query_one("#recover-docker-steps", Static).render()
        )
        assert "Homebrew recovery steps" in str(
            screen.query_one("#recover-homebrew-steps", Static).render()
        )

        # Warn
        screen.query_one("#recover-warn-reason", Input).value = "crash on boot"
        screen.query_one("#recover-warn-prerelease", Checkbox).value = True
        screen.query_one("#recover-warn-btn", Button).press()
        await pilot.pause()
        screen.query_one("#recover-warn-confirm-yes", Button).press()
        await pilot.pause()
        await pilot.app.workers.wait_for_complete()
        await pilot.pause()

        # PyPI yank: open page + confirm wait
        screen.query_one("#recover-pypi-reason", Input).value = "bad wheel"
        screen.query_one("#recover-pypi-btn", Button).press()
        await pilot.pause()
        screen.query_one("#recover-pypi-open", Button).press()
        await pilot.pause()
        screen.query_one("#recover-pypi-confirm-yes", Button).press()
        for _ in range(20):
            await pilot.pause(0.05)
            if any(c[0] == "wait_yanked" for c in calls):
                break

        # npm deprecate
        screen.query_one("#recover-npm-reason", Input).value = "bad tar"
        screen.query_one("#recover-npm-btn", Button).press()
        await pilot.pause()
        screen.query_one("#recover-npm-confirm-yes", Button).press()
        await pilot.pause()
        await pilot.app.workers.wait_for_complete()
        await pilot.pause()

    assert opened == ["https://pypi.org/manage/project/demo-pkg/release/1.2.3/"]
    assert calls == [
        ("warn", "1.2.3", "crash on boot", True),
        ("wait_yanked", "demo-pkg", "1.2.3", "bad wheel"),
        ("deprecate_npm", "demo-pkg", "1.2.3", "bad tar"),
    ]


async def test_recover_screen_no_github_release_shows_only_what_applies(tmp_path):
    from whyline.console.release_screens import ReleaseRecoverScreen

    app = App()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = ReleaseRecoverScreen(
            tmp_path,
            "1.2.3",
            config=release_config.ReleaseConfig(mode="ask"),
            load_status=lambda *a, **k: _recover_status(
                github_exists=False, pypi_exists=False, npm_exists=False
            ),
            load_patch_base=lambda *a, **k: _recover_patch_base(),
        )
        app.push_screen(screen)
        await pilot.pause()

        assert list(screen.query("#recover-warn-section")) == []
        assert list(screen.query("#recover-pypi-section")) == []
        assert list(screen.query("#recover-npm-section")) == []
        assert list(screen.query("#recover-patch-section")) != []


async def test_release_screen_recent_releases_and_patch_starts_with_hint(tmp_path):
    from whyline.console.release_screens import ReleaseChoice, ReleaseRecoverScreen

    started: list[ReleaseChoice] = []
    app = App()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = ReleaseScreen(
            tmp_path,
            start_release=started.append,
            config=release_config.ReleaseConfig(mode="ask"),
            current_version="1.2.3",
            released=lambda _v: True,
            steps=lambda _v: [],
            source_text=lambda: "",
            recent_releases=lambda: ["1.2.3", "1.2.2"],
            recover_status=lambda *a, **k: _recover_status(
                github_exists=True, pypi_exists=False, npm_exists=False
            ),
            recover_patch_base=lambda *a, **k: _recover_patch_base(),
        )
        app.push_screen(screen)
        await pilot.pause()

        btn = screen.query_one("#release-recover-0", Button)
        assert "Release went wrong" in str(btn.label)
        btn.press()
        await pilot.pause()
        await pilot.app.workers.wait_for_complete()
        await pilot.pause()
        assert isinstance(app.screen, ReleaseRecoverScreen)

        recover_screen = app.screen
        recover_screen.query_one("#recover-warn-reason", Input).value = "broken login"
        recover_screen.query_one("#recover-patch-btn", Button).press()
        await pilot.pause()
        recover_screen.query_one("#recover-patch-confirm-yes", Button).press()
        await pilot.pause()

    assert started == [
        ReleaseChoice("1.2.4", "ask", notes_hint="Fixes a problem in v1.2.3: broken login")
    ]


async def test_nothing_written_before_yes(tmp_path: Path):
    sha = "a5ac7e51b41094c92402da3b24376905380afc29"
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True, exist_ok=True)
    wf = wf_dir / "ci.yml"
    original_wf = (
        "name: CI\n"
        "on: [push]\n"
        "jobs:\n"
        "  test:\n"
        "    steps:\n"
        "      - uses: actions/checkout@v4\n"
    )
    wf.write_text(original_wf, encoding="utf-8")
    dep = tmp_path / ".github" / "dependabot.yml"

    def fake_run(cmd, **_kwargs):
        return SimpleNamespace(returncode=0, stdout=f"{sha}\n", stderr="")

    screen = ReleaseScreen(
        tmp_path,
        start_release=lambda _c: None,
        config=ReleaseConfig(),
        current_version="0.1.0",
        ready_check=lambda _v: GOOD,
        steps=lambda _v: STEPS,
        pins_run=fake_run,
    )
    app = Host(screen)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert "1 action is not pinned" in _text(app, "#rs-wf-text-pin")
        assert "ci.yml has no permissions set" in _text(app, "#rs-wf-text-perm-0")
        assert "No Dependabot file" in _text(app, "#rs-wf-text-dependabot")

        # 1. Pin: preview + Cancel writes nothing
        app.screen.query_one("#rs-wf-pin", Button).press()
        await pilot.pause()
        await pilot.app.workers.wait_for_complete()
        await pilot.pause()
        assert sha in app.screen.query_one("#rs-wf-diff-view", TextArea).text
        assert wf.read_text(encoding="utf-8") == original_wf
        app.screen.query_one("#rs-wf-cancel", Button).press()
        await pilot.pause()
        assert wf.read_text(encoding="utf-8") == original_wf

        # 2. Permissions: preview + Cancel writes nothing
        app.screen.query_one("#rs-wf-perm-0", Button).press()
        await pilot.pause()
        assert "contents: read" in app.screen.query_one("#rs-wf-diff-view", TextArea).text
        assert wf.read_text(encoding="utf-8") == original_wf
        app.screen.query_one("#rs-wf-cancel", Button).press()
        await pilot.pause()
        assert wf.read_text(encoding="utf-8") == original_wf

        # 3. Dependabot: preview + Cancel writes nothing
        app.screen.query_one("#rs-wf-dependabot", Button).press()
        await pilot.pause()
        assert "github-actions" in app.screen.query_one("#rs-wf-diff-view", TextArea).text
        assert not dep.exists()
        app.screen.query_one("#rs-wf-cancel", Button).press()
        await pilot.pause()
        assert not dep.exists()

        # Now Apply each and verify done line + uncommitted message
        app.screen.query_one("#rs-wf-pin", Button).press()
        await pilot.pause()
        await pilot.app.workers.wait_for_complete()
        await pilot.pause()
        app.screen.query_one("#rs-wf-apply", Button).press()
        await pilot.pause()
        assert sha in wf.read_text(encoding="utf-8")
        assert "done" in _text(app, "#rs-wf-text-pin")
        assert "Changed .github/workflows/ci.yml; commit it with your next change." in _text(app, "#rs-wf-msg")

        app.screen.query_one("#rs-wf-perm-0", Button).press()
        await pilot.pause()
        app.screen.query_one("#rs-wf-apply", Button).press()
        await pilot.pause()
        assert "permissions:\n  contents: read\njobs:\n" in wf.read_text(encoding="utf-8")
        assert "done" in _text(app, "#rs-wf-text-perm-0")

        app.screen.query_one("#rs-wf-dependabot", Button).press()
        await pilot.pause()
        app.screen.query_one("#rs-wf-apply", Button).press()
        await pilot.pause()
        assert dep.is_file()
        assert "done" in _text(app, "#rs-wf-text-dependabot")
        assert "Changed .github/dependabot.yml; commit it with your next change." in _text(app, "#rs-wf-msg")


async def test_failing_suggestion_is_warn(tmp_path):
    (tmp_path / "ruff.toml").write_text("line-length = 100\n", encoding="utf-8")
    (tmp_path / "tsconfig.json").write_text("{}\n", encoding="utf-8")

    def fake_try(cmd: str) -> tuple[int, str]:
        if "ruff" in cmd:
            lines = "\n".join(f"err line {i}" for i in range(1, 31))
            return 1, lines
        return 0, "all good"

    screen = ReleaseScreen(
        tmp_path,
        start_release=lambda _: None,
        current_version="1.0.0",
        released=lambda _: True,
        try_check=fake_try,
    )
    app = Host(screen)
    async with app.run_test() as pilot:
        await pilot.pause()
        # Try ruff (fails) -> shows last 20 lines, then Add -> warn_checks with exact message
        app.screen.query_one("#rs-suggest-try-0", Button).press()
        await pilot.pause()
        await pilot.app.workers.wait_for_complete()
        await pilot.pause()
        out = _text(app, "#rs-suggest-output")
        assert "err line 30" in out
        assert "err line 11" in out
        assert "err line 10\n" not in out

        app.screen.query_one("#rs-suggest-add-0", Button).press()
        await pilot.pause()
        assert (
            _text(app, "#rs-suggest-msg")
            == "It fails today, so it's added as a warning. Move it to Checks once it passes."
        )
        assert "uv run ruff check ." in app.screen.query_one("#rs-warn-checks", TextArea).text
        assert "uv run ruff check ." not in app.screen.query_one("#rs-checks", TextArea).text

        # Try tsc (passes) -> Add -> checks
        app.screen.query_one("#rs-suggest-try-1", Button).press()
        await pilot.pause()
        await pilot.app.workers.wait_for_complete()
        await pilot.pause()
        app.screen.query_one("#rs-suggest-add-1", Button).press()
        await pilot.pause()
        assert "npx tsc --noEmit" in app.screen.query_one("#rs-checks", TextArea).text
        assert "npx tsc --noEmit" not in app.screen.query_one("#rs-warn-checks", TextArea).text

        # Save persists both checks and warn_checks
        app.screen.query_one("#rs-save", Button).press()
        await pilot.pause()
        saved = release_config.load(tmp_path)
        assert "npx tsc --noEmit" in saved.checks
        assert "uv run ruff check ." in saved.warn_checks
