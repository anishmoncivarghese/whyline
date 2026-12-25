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


# ---- RAAID tab panel & planstatus ----------------------------------------------------


def _make_docset(root, slug: str, plan_rel: str) -> None:
    from whyline.sdlc import docset

    ds = docset.create(root, slug, "feature", "human", roles={})
    plan_doc = ds.document("plan")
    if plan_doc is not None:
        plan_doc["path"] = plan_rel
    else:
        ds.documents.append({"kind": "plan", "path": plan_rel, "status": "approved", "version": 1})
    docset.save(root, ds)


async def test_raaid_panel_empty_text(tmp_path):
    from whyline.console.raaid_tab import EMPTY_LOG_TEXT, RaaidPanel

    panel = RaaidPanel(tmp_path, collector=lambda _: None)
    host = Host(header=panel)
    async with host.run_test(size=(120, 40)) as pilot:
        await _settle(host, pilot)
        empty = panel.query_one("#raaid-empty", Static)
        assert empty.display is True
        assert str(empty.render()) == EMPTY_LOG_TEXT


async def test_raaid_panel_counts_and_status_switch(tmp_path):
    from textual.widgets import DataTable
    from whyline.console.raaid_tab import RaaidPanel
    from whyline.raaid import store as raaid_store

    r1 = raaid_store.add(tmp_path, "risk", "Open risk 1", severity="high", by="agent")
    raaid_store.add(tmp_path, "risk", "Open risk 2", severity="low", by="agent")
    raaid_store.close(tmp_path, r1.id, outcome="Mitigated", reason="fixed", by="you")

    i1 = raaid_store.add(tmp_path, "issue", "Open issue", severity="major", by="agent")
    i2 = raaid_store.add(tmp_path, "issue", "To-fix issue", severity="blocker", by="agent")
    raaid_store.tick(tmp_path, i2.id, by="you")
    i3 = raaid_store.add(tmp_path, "issue", "Closed issue", severity="nit", by="agent")
    raaid_store.close(tmp_path, i3.id, outcome="Fixed", reason="done", by="you")

    panel = RaaidPanel(tmp_path, collector=lambda _: None)
    host = Host(header=panel)
    async with host.run_test(size=(120, 40)) as pilot:
        await _settle(host, pilot)
        assert str(panel.query_one("#raaid-kind-risk", Button).label) == "Risks 1"
        assert str(panel.query_one("#raaid-kind-issue", Button).label) == "Issues 2"
        assert str(panel.query_one("#raaid-kind-action", Button).label) == "Actions 0"

        # Switch to Issues tab
        await pilot.click("#raaid-kind-issue")
        await pilot.pause()
        table = panel.query_one("#raaid-table", DataTable)
        assert table.row_count == 2  # Open: i1 and i2

        # Switch to To fix
        await pilot.click("#raaid-status-to-fix")
        await pilot.pause()
        assert table.row_count == 1
        assert table.get_row(i2.id)[0] == i2.id

        # Switch to Closed
        await pilot.click("#raaid-status-closed")
        await pilot.pause()
        assert table.row_count == 1
        assert table.get_row(i3.id)[0] == i3.id

        # Switch back to Open
        await pilot.click("#raaid-status-open")
        await pilot.pause()
        assert table.row_count == 2
        assert i1.id in [str(k.value) for k in table.rows]


async def test_raaid_panel_scope_disabled_without_plan_and_filters_with_plan(tmp_path, monkeypatch):
    from textual.widgets import DataTable, Select
    from whyline.console import file_pane
    from whyline.console.raaid_tab import RaaidPanel
    from whyline.raaid import store as raaid_store

    plan_path = tmp_path / "plans" / "feat-a.plan.md"
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    plan_path.write_text("# Plan A\n", encoding="utf-8")
    _make_docset(tmp_path, "feat-a", "plans/feat-a.plan.md")

    raaid_store.add(
        tmp_path, "risk", "Plan A risk", source_plan="plans/feat-a.plan.md", set="feat-a", by="agent"
    )
    raaid_store.add(
        tmp_path, "risk", "Feature A risk", set="feat-a", by="agent"
    )
    raaid_store.add(
        tmp_path, "risk", "Other risk", source_plan="plans/other.plan.md", set="other", by="agent"
    )

    # No active plan -> scope select disabled
    monkeypatch.setattr(file_pane, "active_plan_file", lambda _root: None)
    panel = RaaidPanel(tmp_path, collector=lambda _: None)
    host = Host(header=panel)
    async with host.run_test(size=(120, 40)) as pilot:
        await _settle(host, pilot)
        scope = panel.query_one("#raaid-scope", Select)
        assert scope.disabled is True
        assert scope.value == "all"
        assert panel.query_one("#raaid-table", DataTable).row_count == 3

        # Now activate plan -> scope enabled and filters work
        monkeypatch.setattr(file_pane, "active_plan_file", lambda _root: plan_path)
        panel.reload()
        await pilot.pause()
        assert scope.disabled is False

        scope.value = "plan"
        await pilot.pause()
        assert panel.query_one("#raaid-table", DataTable).row_count == 1

        scope.value = "feature"
        await pilot.pause()
        assert panel.query_one("#raaid-table", DataTable).row_count == 2

        scope.value = "all"
        await pilot.pause()
        assert panel.query_one("#raaid-table", DataTable).row_count == 3


async def test_raaid_panel_columns_with_and_without_fix_plan(tmp_path):
    from textual.widgets import DataTable
    from whyline.console.raaid_tab import RaaidPanel
    from whyline.raaid import store as raaid_store

    i_plain = raaid_store.add(
        tmp_path,
        "issue",
        "No fix plan yet",
        severity="major",
        source={"type": "docs", "path": "docs/a.md", "line": 4},
        by="alice",
    )
    i_planned = raaid_store.add(
        tmp_path,
        "issue",
        "Has fix plan",
        severity="blocker",
        source={"type": "github", "url": "https://github.com/org/repo/issues/9"},
        by="bob",
    )
    raaid_store.tick(tmp_path, i_planned.id, by="you")
    raaid_store.set_fix(
        tmp_path,
        i_planned.id,
        status="planned",
        plan="plans/fix-9.plan.md",
        reason="scheduled",
    )

    panel = RaaidPanel(tmp_path, collector=lambda _: None)
    host = Host(header=panel)
    async with host.run_test(size=(120, 40)) as pilot:
        await _settle(host, pilot)
        await pilot.click("#raaid-kind-issue")
        await pilot.pause()
        table = panel.query_one("#raaid-table", DataTable)

        row_plain = table.get_row(i_plain.id)
        assert row_plain[0] == i_plain.id
        assert row_plain[1] == "major"
        assert row_plain[2] == "Open"
        assert row_plain[3] == "No fix plan yet"
        assert row_plain[4] == "Docs"
        assert row_plain[5] == "alice"
        assert len(str(row_plain[6])) == 10  # YYYY-MM-DD
        assert row_plain[7] == ""
        assert row_plain[8] == ""

        row_planned = table.get_row(i_planned.id)
        assert row_planned[0] == i_planned.id
        assert row_planned[1] == "blocker"
        assert row_planned[2] == "Planned"
        assert row_planned[3] == "Has fix plan"
        assert row_planned[4] == "GitHub"
        assert row_planned[5] == "bob"
        assert row_planned[7] == "fix-9"
        assert row_planned[8] == "Planned"


async def test_planstatus_all_cases(tmp_path):
    from whyline.raaid import planstatus

    assert planstatus.status(tmp_path, "") == ""
    assert planstatus.status(tmp_path, "fix-1", relay=lambda _: (None, False)) == "Planned"

    # Running
    running_state = SimpleNamespace(plan="plans/fix-1.plan.md", paused_reason="")
    assert planstatus.status(tmp_path, "fix-1", relay=lambda _: (running_state, True)) == "Running"

    # Paused
    paused_state = SimpleNamespace(plan="plans/fix-1.plan.md", paused_reason="waiting")
    assert planstatus.status(tmp_path, "fix-1", relay=lambda _: (paused_state, False)) == "Paused"

    # Done
    done_plan = tmp_path / "plans" / "done" / "fix-1.plan.md"
    done_plan.parent.mkdir(parents=True, exist_ok=True)
    done_plan.write_text("# Done\n", encoding="utf-8")
    assert planstatus.status(tmp_path, "fix-1", relay=lambda _: (None, False)) == "Done"

    # Fix run states: Fix ready, Pull request, Failed, Merged
    fixrun.save(tmp_path, _state(tmp_path, plan="fix-2", stage="fix_ready"))
    assert planstatus.status(tmp_path, "fix-2", relay=lambda _: (None, False)) == "Fix ready"

    fixrun.save(tmp_path, _state(tmp_path, plan="fix-2", stage="failed"))
    assert planstatus.status(tmp_path, "fix-2", relay=lambda _: (None, False)) == "Failed"

    fixrun.save(tmp_path, _state(tmp_path, plan="fix-2", stage="done", pr={"number": 1}))
    assert planstatus.status(tmp_path, "fix-2", relay=lambda _: (None, False)) == "Merged"


async def test_raaid_panel_open_source_file_and_url(tmp_path):
    from whyline.console.raaid_tab import RaaidPanel
    from whyline.raaid import store as raaid_store

    opened_files = []
    opened_urls = []
    raaid_store.add(
        tmp_path,
        "risk",
        "File source risk",
        source={"type": "docs", "path": "docs/spec.md", "line": 42},
        by="agent",
    )
    raaid_store.add(
        tmp_path,
        "issue",
        "GitHub source issue",
        source={"type": "github", "url": "https://github.com/org/repo/issues/12"},
        by="agent",
    )

    panel = RaaidPanel(
        tmp_path,
        collector=lambda _: None,
        open_file=lambda path, line: opened_files.append((path, line)),
        open_url=lambda url: opened_urls.append(url),
    )
    host = Host(header=panel)
    async with host.run_test(size=(120, 40)) as pilot:
        await _settle(host, pilot)
        await pilot.click("#raaid-open-source")
        await pilot.pause()
        assert opened_files == [(tmp_path / "docs" / "spec.md", 42)]

        await pilot.click("#raaid-kind-issue")
        await pilot.pause()
        await pilot.click("#raaid-open-source")
        await pilot.pause()
        assert opened_urls == ["https://github.com/org/repo/issues/12"]


async def test_raaid_panel_reloads_on_log_change(tmp_path):
    from textual.widgets import DataTable
    from whyline.console.raaid_tab import RaaidPanel
    from whyline.raaid import store as raaid_store

    panel = RaaidPanel(tmp_path, collector=lambda _: None)
    host = Host(header=panel)
    async with host.run_test(size=(120, 40)) as pilot:
        await _settle(host, pilot)
        assert panel.query_one("#raaid-empty", Static).display is True

        raaid_store.add(tmp_path, "risk", "New risk added externally", by="agent")
        panel._check_mtime()
        await pilot.pause()
        assert panel.query_one("#raaid-empty", Static).display is False
        assert panel.query_one("#raaid-table", DataTable).row_count == 1
