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


async def test_show_feature_shows_the_chosen_set_without_a_plan(tmp_path, monkeypatch):
    from textual.widgets import DataTable, Select
    from whyline.console import file_pane
    from whyline.console.raaid_tab import RaaidPanel
    from whyline.raaid import store as raaid_store

    raaid_store.add(tmp_path, "risk", "Search risk", set="search", by="agent")
    raaid_store.add(tmp_path, "risk", "Login risk", set="login", by="agent")
    monkeypatch.setattr(file_pane, "active_plan_file", lambda _root: None)
    panel = RaaidPanel(tmp_path, collector=lambda _: None)
    host = Host(header=panel)
    async with host.run_test(size=(120, 40)) as pilot:
        await _settle(host, pilot)
        panel.show_feature("login")
        await pilot.pause()
        scope = panel.query_one("#raaid-scope", Select)
        assert scope.value == "feature" and scope.disabled is False
        assert [i.title for i in panel._visible_items] == ["Login risk"]

        scope.value = "all"
        await pilot.pause()
        assert panel.query_one("#raaid-table", DataTable).row_count == 2
        assert scope.disabled is True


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


# ---- RAAID-11: Add, Edit, Close, Reopen, Copy, Fix it, Don't fix ---------------------


async def test_add_action_prefills_kind_and_task_and_calls_store_with_by_you(tmp_path, monkeypatch):
    from textual.widgets import Select
    from whyline.console import relay_ops
    from whyline.console.raaid_tab import AddItemScreen, RaaidPanel
    from whyline.raaid import store as raaid_store
    from whyline.raaid.store import Kind

    calls = []
    real_add = raaid_store.add

    def stub_add(root, kind, title, **kw):
        calls.append((kind, title, kw))
        return real_add(root, kind, title, **kw)

    monkeypatch.setattr(relay_ops, "current_task", lambda _root: "RAAID-11")
    monkeypatch.setattr(raaid_tab.raaid_store, "add", stub_add)

    panel = RaaidPanel(tmp_path, collector=lambda _: None)
    host = Host(header=panel)
    async with host.run_test(size=(120, 40)) as pilot:
        await _settle(host, pilot)
        await pilot.click("#raaid-kind-issue")
        await pilot.pause()
        await pilot.click("#raaid-add")
        await pilot.pause()

        screen = host.screen
        assert isinstance(screen, AddItemScreen)
        assert screen.query_one("#raaid-add-kind", Select).value == "issue"
        assert screen.query_one("#raaid-add-task", Input).value == "RAAID-11"
        assert screen.query_one("#raaid-add-severity-row").display is True

        # Switching to action hides severity; switching to risk shows risk severities
        screen.query_one("#raaid-add-kind", Select).value = "action"
        await pilot.pause()
        assert screen.query_one("#raaid-add-severity-row").display is False

        screen.query_one("#raaid-add-kind", Select).value = "risk"
        await pilot.pause()
        assert screen.query_one("#raaid-add-severity-row").display is True
        screen.query_one("#raaid-add-severity", Select).value = "high"

        screen.query_one("#raaid-add-title", Input).value = "Cache stampede"
        screen.query_one("#raaid-add-detail", Input).value = "Cold start thundering herd"
        await pilot.click("#raaid-form-save")
        await pilot.pause()

    assert len(calls) == 1
    kind, title, kw = calls[0]
    assert kind == Kind.RISK
    assert title == "Cache stampede"
    assert kw["detail"] == "Cold start thundering herd"
    assert kw["severity"] == "high"
    assert kw["task"] == "RAAID-11"
    assert kw["by"] == "you"


async def test_edit_action_calls_store_with_by_you(tmp_path, monkeypatch):
    from textual.widgets import Select
    from whyline.console.raaid_tab import EditItemScreen, RaaidPanel
    from whyline.raaid import store as raaid_store

    item = raaid_store.add(tmp_path, "risk", "Old title", detail="Old detail", severity="low", by="agent")
    calls = []
    real_edit = raaid_store.edit

    def stub_edit(root, item_id, **kw):
        calls.append((item_id, kw))
        return real_edit(root, item_id, **kw)

    monkeypatch.setattr(raaid_tab.raaid_store, "edit", stub_edit)

    panel = RaaidPanel(tmp_path, collector=lambda _: None)
    host = Host(header=panel)
    async with host.run_test(size=(120, 40)) as pilot:
        await _settle(host, pilot)
        await pilot.click("#raaid-edit")
        await pilot.pause()

        screen = host.screen
        assert isinstance(screen, EditItemScreen)
        screen.query_one("#raaid-edit-title", Input).value = "New title"
        screen.query_one("#raaid-edit-detail", Input).value = "New detail"
        screen.query_one("#raaid-edit-severity", Select).value = "high"
        await pilot.click("#raaid-form-save")
        await pilot.pause()

    assert len(calls) == 1
    assert calls[0] == (
        item.id,
        {"title": "New title", "detail": "New detail", "severity": "high", "by": "you"},
    )


async def test_close_requires_reason_and_offers_followup_prefilled(tmp_path, monkeypatch):
    from textual.widgets import Select
    from whyline.console.raaid_tab import AddItemScreen, CloseItemScreen, FollowUpScreen, RaaidPanel
    from whyline.raaid import store as raaid_store
    from whyline.raaid.store import CloseResult, Kind

    item = raaid_store.add(tmp_path, "risk", "Disk full", severity="high", by="agent")
    calls = []

    def stub_close(root, item_id, *, outcome, reason, by):
        calls.append((item_id, outcome, reason, by))
        return CloseResult(item=item, follow_up_kind=Kind.ISSUE)

    monkeypatch.setattr(raaid_tab.raaid_store, "close", stub_close)

    panel = RaaidPanel(tmp_path, collector=lambda _: None)
    host = Host(header=panel)
    async with host.run_test(size=(120, 40)) as pilot:
        await _settle(host, pilot)
        await pilot.click("#raaid-close")
        await pilot.pause()
        assert isinstance(host.screen, CloseItemScreen)

        # Empty reason is refused before calling store
        await pilot.click("#raaid-form-save")
        await pilot.pause()
        assert calls == []
        assert "required" in str(host.screen.query_one("#raaid-form-message", Static).render()).lower()

        host.screen.query_one("#raaid-close-outcome", Select).value = "Happened"
        host.screen.query_one("#raaid-close-reason", Input).value = "Prod disk hit 100%"
        host.screen.query_one("#raaid-form-save", Button).press()
        await pilot.pause()

        assert calls == [(item.id, "Happened", "Prod disk hit 100%", "you")]
        assert isinstance(host.screen, FollowUpScreen)
        assert str(host.screen.query_one("#raaid-followup-prompt").render()) == "Raise a follow-up issue?"

        await pilot.click("#raaid-followup-yes")
        await pilot.pause()
        assert isinstance(host.screen, AddItemScreen)
        assert host.screen.query_one("#raaid-add-kind", Select).value == "issue"
        assert host.screen.query_one("#raaid-add-title", Input).value == f"Follow-up to {item.id}: Disk full"


async def test_reopen_requires_reason_and_calls_store_with_by_you(tmp_path, monkeypatch):
    from whyline.console.raaid_tab import RaaidPanel, ReopenItemScreen
    from whyline.raaid import store as raaid_store

    item = raaid_store.add(tmp_path, "risk", "Closed risk", by="agent")
    raaid_store.close(tmp_path, item.id, outcome="Mitigated", reason="done", by="you")

    calls = []
    real_reopen = raaid_store.reopen

    def stub_reopen(root, item_id, *, reason, by):
        calls.append((item_id, reason, by))
        return real_reopen(root, item_id, reason=reason, by=by)

    monkeypatch.setattr(raaid_tab.raaid_store, "reopen", stub_reopen)

    panel = RaaidPanel(tmp_path, collector=lambda _: None)
    host = Host(header=panel)
    async with host.run_test(size=(120, 40)) as pilot:
        await _settle(host, pilot)
        await pilot.click("#raaid-status-closed")
        await pilot.pause()
        await pilot.click("#raaid-reopen")
        await pilot.pause()
        assert isinstance(host.screen, ReopenItemScreen)

        # Empty reason is refused
        await pilot.click("#raaid-form-save")
        await pilot.pause()
        assert calls == []
        assert "required" in str(host.screen.query_one("#raaid-form-message", Static).render()).lower()

        host.screen.query_one("#raaid-reopen-reason", Input).value = "Reappeared in staging"
        host.screen.query_one("#raaid-form-save", Button).press()
        await pilot.pause()

    assert calls == [(item.id, "Reappeared in staging", "you")]


async def test_copy_action_copies_id_title_and_detail(tmp_path):
    from whyline.console.raaid_tab import RaaidPanel
    from whyline.raaid import store as raaid_store

    item = raaid_store.add(tmp_path, "risk", "API timeout", detail="Retry logic missing", by="agent")

    copied = []
    panel = RaaidPanel(tmp_path, collector=lambda _: None)
    host = Host(header=panel)
    host.copy_to_clipboard = lambda text: copied.append(text)
    async with host.run_test(size=(120, 40)) as pilot:
        await _settle(host, pilot)
        await pilot.click("#raaid-copy")
        await pilot.pause()

    assert copied == [f"{item.id} · API timeout\nRetry logic missing"]


async def test_fix_it_and_dont_fix_call_store_and_show_tick_refusal(tmp_path, monkeypatch):
    from whyline.console.raaid_tab import RaaidPanel
    from whyline.raaid import store as raaid_store

    item = raaid_store.add(tmp_path, "issue", "Broken link", by="agent")
    tick_calls = []
    untick_calls = []
    real_tick = raaid_store.tick
    real_untick = raaid_store.untick

    def stub_tick(root, item_id, *, by):
        tick_calls.append((item_id, by))
        return real_tick(root, item_id, by=by)

    def stub_untick(root, item_id, *, by):
        untick_calls.append((item_id, by))
        return real_untick(root, item_id, by=by)

    monkeypatch.setattr(raaid_tab.raaid_store, "tick", stub_tick)
    monkeypatch.setattr(raaid_tab.raaid_store, "untick", stub_untick)

    panel = RaaidPanel(tmp_path, collector=lambda _: None)
    host = Host(header=panel)
    async with host.run_test(size=(120, 40)) as pilot:
        await _settle(host, pilot)
        await pilot.click("#raaid-kind-issue")
        await pilot.pause()

        # Fix it
        await pilot.click("#raaid-fix-it")
        await pilot.pause()
        assert tick_calls == [(item.id, "you")]

        # Don't fix
        await pilot.click("#raaid-dont-fix")
        await pilot.pause()
        assert untick_calls == [(item.id, "you")]

        # Tick refusal shown in panel status line
        def refuse_tick(_root, _item_id, *, by):
            raise ValueError("Cannot tick ISS-1: already fixing")

        monkeypatch.setattr(raaid_tab.raaid_store, "tick", refuse_tick)
        await pilot.click("#raaid-fix-it")
        await pilot.pause()
        assert str(panel.query_one("#raaid-status", Static).render()) == "Cannot tick ISS-1: already fixing"


async def test_button_visibility_for_each_kind_and_fix_status(tmp_path):
    from whyline.console.raaid_tab import RaaidPanel
    from whyline.raaid import store as raaid_store
    from whyline.raaid.store import Item, Kind

    raaid_store.add(tmp_path, "risk", "Placeholder", by="agent")
    panel = RaaidPanel(tmp_path, collector=lambda _: None)
    host = Host(header=panel)
    async with host.run_test(size=(120, 40)) as pilot:
        await _settle(host, pilot)

        def vis(item: Item) -> tuple[bool, bool, bool, bool]:
            panel._render_detail(item)
            return (
                panel.query_one("#raaid-close", Button).display,
                panel.query_one("#raaid-reopen", Button).display,
                panel.query_one("#raaid-fix-it", Button).display,
                panel.query_one("#raaid-dont-fix", Button).display,
            )

        # Open non-fixable kinds: risk, assumption, dependency
        for kind in (Kind.RISK, Kind.ASSUMPTION, Kind.DEPENDENCY):
            assert vis(Item(id="X-1", kind=kind, title="t", status="open", fix_status="none")) == (
                True, False, False, False
            )

        # Open fixable kinds: issue and action across all fix_statuses
        for kind in (Kind.ISSUE, Kind.ACTION):
            assert vis(Item(id="X-1", kind=kind, title="t", status="open", fix_status="none")) == (
                True, False, True, False
            )
            assert vis(Item(id="X-1", kind=kind, title="t", status="open", fix_status="fix_failed")) == (
                True, False, True, False
            )
            assert vis(Item(id="X-1", kind=kind, title="t", status="open", fix_status="to_fix")) == (
                True, False, False, True
            )
            for fs in ("planned", "fixing", "fix_ready"):
                assert vis(Item(id="X-1", kind=kind, title="t", status="open", fix_status=fs)) == (
                    True, False, False, False
                )

        # Closed items
        for kind in Kind:
            assert vis(Item(id="X-1", kind=kind, title="t", status="closed", fix_status="none")) == (
                False, True, False, False
            )


def _round_outcome(
    *,
    issues=("fix a", "fix b"),
    sent_back=True,
    summary="needs fixes",
    tests=(("uv run pytest", "1 failed"),),
):
    from whyline.console.relay_ops import RoundOutcome

    return RoundOutcome(
        at="2026-01-01T00:00:00Z",
        from_actor="codex",
        to_actor="claude",
        status="changes" if sent_back else "approved",
        summary=summary,
        issues=issues,
        tests=tests,
        sent_back=sent_back,
        derived=False,
        source="",
    )


async def test_review_rounds_section_only_on_issues_with_this_plan(tmp_path, monkeypatch):
    from textual.containers import Vertical
    from textual.widgets import Select
    from whyline.console import file_pane, relay_ops
    from whyline.console.raaid_tab import RaaidPanel

    plan = tmp_path / "plans" / "demo.plan.md"
    plan.parent.mkdir(parents=True)
    plan.write_text("- [ ] T1: First\n- [ ] T2: Second\n", encoding="utf-8")
    monkeypatch.setattr(file_pane, "active_plan_file", lambda _root: plan)
    monkeypatch.setattr(relay_ops, "current_task", lambda _root: "T2")
    monkeypatch.setattr(relay_ops, "task_rounds", lambda _root, _task: [_round_outcome()])

    panel = RaaidPanel(tmp_path, collector=lambda _: None)
    host = Host(header=panel)
    async with host.run_test(size=(120, 40)) as pilot:
        await _settle(host, pilot)
        rounds_box = panel.query_one("#raaid-rounds", Vertical)
        # Default is Risks + All -> hidden
        assert not rounds_box.display

        # Risks + This plan -> still hidden
        panel.query_one("#raaid-scope", Select).value = "plan"
        await pilot.pause()
        assert not rounds_box.display

        # Issues + This plan -> shown
        await pilot.click("#raaid-kind-issue")
        await pilot.pause()
        assert rounds_box.display

        # Issues + This feature -> hidden
        panel.query_one("#raaid-scope", Select).value = "feature"
        await pilot.pause()
        assert not rounds_box.display

        # Issues + All -> hidden
        panel.query_one("#raaid-scope", Select).value = "all"
        await pilot.pause()
        assert not rounds_box.display


async def test_review_rounds_task_select_and_copy_buttons(tmp_path, monkeypatch):
    from textual.widgets import Select, TextArea
    from whyline.console import file_pane, relay_ops
    from whyline.console.raaid_tab import RaaidPanel

    plan = tmp_path / "plans" / "demo.plan.md"
    plan.parent.mkdir(parents=True)
    plan.write_text("- [ ] T1: First\n- [ ] T2: Second\n", encoding="utf-8")
    monkeypatch.setattr(file_pane, "active_plan_file", lambda _root: plan)
    monkeypatch.setattr(relay_ops, "current_task", lambda _root: "T2")

    by_task = {
        "T1": [_round_outcome(issues=("first task issue",))],
        "T2": [_round_outcome(issues=("fix a", "fix b")), _round_outcome(issues=(), sent_back=False)],
    }
    monkeypatch.setattr(relay_ops, "task_rounds", lambda _root, task: by_task.get(task, []))

    panel = RaaidPanel(tmp_path, collector=lambda _: None)
    host = Host(header=panel)
    copied: list[str] = []
    async with host.run_test(size=(120, 40)) as pilot:
        monkeypatch.setattr(host, "copy_to_clipboard", lambda text: copied.append(text))
        await _settle(host, pilot)

        panel.show_issues()
        await pilot.pause()

        task_sel = panel.query_one("#raaid-rounds-task", Select)
        area = panel.query_one("#raaid-rounds-text", TextArea)
        # Defaults to relay's current task (T2)
        assert task_sel.value == "T2"
        assert "1. fix a" in area.text
        assert "2. fix b" in area.text
        assert "Round 2 · codex → claude · ✓ passed · 0 issues" in area.text

        # Copy all
        await pilot.click("#raaid-rounds-copy-all")
        await pilot.pause()
        assert copied == [area.text]

        # Move cursor to line 2 ("  2. fix b") and Copy selected issue
        area.move_cursor((2, 0))
        await pilot.click("#raaid-rounds-copy-one")
        await pilot.pause()
        assert copied[-1] == "fix b"

        # Switching task select changes the text
        task_sel.value = "T1"
        await pilot.pause()
        assert "1. first task issue" in area.text
        assert "fix a" not in area.text
