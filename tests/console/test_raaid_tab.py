from types import SimpleNamespace

import pytest
from textual.app import App
from textual.widgets import Button, Input, Static, Switch

from whyline.console import raaid_fix_screen, raaid_tab, tui
from whyline.console.raaid_fix_screen import RaaidFixScreen
from whyline.raaid import changes, fixrun
from whyline.raaid import settings as raaid_settings

pytestmark = [
    pytest.mark.skipif(not tui.TUI_AVAILABLE, reason="textual not installed"),
    pytest.mark.asyncio,
]


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setattr(raaid_settings, "repos_path", lambda: tmp_path / "home" / "repos.json")


class Host(App):
    def __init__(self, screen=None, header=None):
        super().__init__()
        self._first, self._header = screen, header
        self.result = "unset"

    def compose(self):
        if self._header is not None:
            yield self._header

    def on_mount(self):
        if self._first is not None:
            self.push_screen(self._first, lambda r: setattr(self, "result", r))


def _state(root, **kw):
    state = fixrun.RunState(run_id="r1", stage="fix_ready", items=["I-1"], plan="fix-1.plan.md",
                            head_sha="abc123", base_sha="base", worktree=str(root / "wt"))
    for key, value in kw.items():
        setattr(state, key, value)
    return state


async def test_sources_form_saves_through_settings(tmp_path):
    host = Host(raaid_tab.SourcesScreen(tmp_path))
    async with host.run_test(size=(100, 60)) as pilot:
        await pilot.pause()
        screen = host.screen
        screen.query_one("#raaid-on", Switch).value = True
        screen.query_one("#raaid-labels", Input).value = "bug, risk"
        screen.query_one("#raaid-at", Input).value = "08:30"
        await pilot.click("#raaid-form-save")
        await pilot.pause()
    saved = raaid_settings.load(tmp_path).github
    assert (saved.on, saved.labels, saved.at) == (True, ("bug", "risk"), "08:30")
    assert host.result == "saved"


async def test_sources_form_shows_a_refusal(tmp_path):
    host = Host(raaid_tab.SourcesScreen(tmp_path))
    async with host.run_test(size=(100, 60)) as pilot:
        await pilot.pause()
        host.screen.query_one("#raaid-at", Input).value = "25:99"
        await pilot.click("#raaid-form-save")
        await pilot.pause()
        assert "24-hour" in str(host.screen.query_one("#raaid-form-message", Static).render())
    assert not raaid_settings.path(tmp_path).exists()


async def test_fixing_form_saves(tmp_path):
    host = Host(raaid_tab.FixingScreen(tmp_path, available=(True, "")))
    async with host.run_test(size=(100, 60)) as pilot:
        await pilot.pause()
        screen = host.screen
        screen.query_one("#raaid-on", Switch).value = True
        screen.query_one("#raaid-max_items", Input).value = "3"
        screen.query_one("#raaid-never", Input).value = "a/**, b/**"
        await pilot.click("#raaid-form-save")
        await pilot.pause()
    fix = raaid_settings.load(tmp_path).fix
    assert (fix.on, fix.max_items, fix.never_touch) == (True, 3, ("a/**", "b/**"))


async def test_fixing_kept_off_with_the_reason(tmp_path):
    host = Host(raaid_tab.FixingScreen(tmp_path, available=(False, "Fixing needs this repository on GitHub")))
    async with host.run_test(size=(100, 60)) as pilot:
        await pilot.pause()
        screen = host.screen
        switch = screen.query_one("#raaid-on", Switch)
        assert switch.disabled and switch.value is False
        assert "on GitHub" in str(screen.query_one("#raaid-fix-reason", Static).render())
        assert screen.query_one("#raaid-fix-now", Button).disabled
        await pilot.click("#raaid-form-save")
        await pilot.pause()
    assert raaid_settings.load(tmp_path).fix.on is False


async def test_fix_now_starts_the_run(tmp_path):
    started = []
    host = Host(raaid_tab.FixingScreen(tmp_path, available=(True, ""),
                                       start=lambda root: started.append(root) or tmp_path / "runs.log"))
    async with host.run_test(size=(100, 60)) as pilot:
        await pilot.pause()
        await pilot.click("#raaid-fix-now")
        await pilot.pause()
    assert started == [tmp_path]
    assert host.result[0] == "started"


async def test_fix_now_default_is_the_cli_start():
    from whyline.raaid import cli

    screen = raaid_tab.FixingScreen(".", available=(True, ""))
    assert screen._start is cli.start_fix


async def test_header_shows_the_fix_line_and_review(tmp_path):
    header = raaid_tab.RaaidHeader(tmp_path)
    host = Host(header=header)
    async with host.run_test(size=(100, 60)) as pilot:
        await pilot.pause()
        assert str(header.query_one("#raaid-fixline", Static).render()) == ""
        fixrun.save(tmp_path, _state(tmp_path, stage="fixing"))
        header.refresh_state()
        await pilot.pause()
        assert str(header.query_one("#raaid-fixline", Static).render()) == "Fixing: fixing · fix-1.plan.md"
        assert not header.query_one("#raaid-review").has_class("-ready")
        fixrun.save(tmp_path, _state(tmp_path))
        header.refresh_state()
        assert header.query_one("#raaid-review").has_class("-ready")
        fixrun.save(tmp_path, _state(tmp_path, stage="done"))
        header.refresh_state()
        assert str(header.query_one("#raaid-fixline", Static).render()) == ""


async def test_header_buttons_open_the_forms(tmp_path):
    header = raaid_tab.RaaidHeader(tmp_path)
    host = Host(header=header)
    async with host.run_test(size=(100, 60)) as pilot:
        await pilot.pause()
        await pilot.click("#raaid-sources")
        await pilot.pause()
        assert isinstance(host.screen, raaid_tab.SourcesScreen)


# ---- the review screen ---------------------------------------------------------------


@pytest.fixture
def review(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(raaid_fix_screen.changes, "summary", lambda *a: "2 files changed")
    monkeypatch.setattr(raaid_fix_screen.changes, "approve",
                        lambda root, sha, by: calls.append(("approve", sha, by))
                        or SimpleNamespace(state="pushed", pr={"number": 7}, reason=""))
    monkeypatch.setattr(raaid_fix_screen.changes, "revise",
                        lambda root, text, by: calls.append(("revise", text, by))
                        or _state(tmp_path, head_sha="def456"))
    monkeypatch.setattr(raaid_fix_screen.changes, "discard",
                        lambda root, by: calls.append(("discard", by)))
    return calls


async def _settle(host, pilot):
    await host.workers.wait_for_complete()
    await pilot.pause()


async def test_review_shows_the_summary_and_approves_the_shown_sha(tmp_path, review):
    host = Host(RaaidFixScreen(tmp_path, _state(tmp_path)))
    async with host.run_test(size=(100, 60)) as pilot:
        await pilot.pause()
        assert "2 files changed" in str(host.screen.query_one("#raaid-fix-summary", Static).render())
        await pilot.click("#raaid-fix-approve")
        await _settle(host, pilot)
    assert review == [("approve", "abc123", "console")]
    assert host.result[0] == "done"


async def test_review_ask_for_changes_sends_one_line(tmp_path, review):
    host = Host(RaaidFixScreen(tmp_path, _state(tmp_path)))
    async with host.run_test(size=(100, 60)) as pilot:
        await pilot.pause()
        await pilot.click("#raaid-fix-ask")
        await pilot.pause()
        host.screen.query_one("#raaid-fix-feedback", Input).value = "rename the helper"
        host.screen.query_one("#raaid-fix-send", Button).press()
        await _settle(host, pilot)
    assert review == [("revise", "rename the helper", "console")]


async def test_review_discard_confirms_first(tmp_path, review):
    host = Host(RaaidFixScreen(tmp_path, _state(tmp_path)))
    async with host.run_test(size=(100, 60)) as pilot:
        await pilot.pause()
        await pilot.click("#raaid-fix-discard")
        await pilot.pause()
        assert review == []
        await pilot.click("#raaid-fix-no")
        await pilot.pause()
        assert review == []
        await pilot.click("#raaid-fix-discard")
        await pilot.pause()
        await pilot.click("#raaid-fix-yes")
        await _settle(host, pilot)
    assert review == [("discard", "console")]


async def test_review_open_worktree_returns_its_path(tmp_path, review):
    host = Host(RaaidFixScreen(tmp_path, _state(tmp_path)))
    async with host.run_test(size=(100, 60)) as pilot:
        await pilot.pause()
        await pilot.click("#raaid-fix-open")
        await pilot.pause()
    assert host.result == ("worktree", str(tmp_path / "wt"))
    assert review == []
