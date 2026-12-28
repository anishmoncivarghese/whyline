"""Tests for Backlog and Accept in the Docs screen, Plan form prefill, and To backlog buttons."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Button, Input, OptionList, Select, SelectionList, Static, TextArea

from whyline.console.docs_screen import (
    ACCEPT_KEY,
    BACKLOG,
    DocsScreen,
    PlanBacklogResult,
    _ACCEPT_ACTIONS,
    _BACKLOG_ACTIONS,
)
from whyline.console.relay_screens import DocsStart, RelayPlanScreen
from whyline.sdlc import accept as accept_mod
from whyline.sdlc import backlog as backlog_mod
from whyline.sdlc import docset, owner as owner_mod, product

pytestmark = pytest.mark.asyncio

REFUSAL = "A relay is running in the documents checkout. Wait for it to finish."
ROLES = {"writer": "claude", "reviewer": "codex"}


class Host(App):
    def __init__(self, screen, root: Path | None = None) -> None:
        super().__init__()
        self._initial = screen
        self.results: list[object] = []
        self.session = SimpleNamespace(root=root or Path.cwd(), agent="claude")
        self._attach_session = SimpleNamespace(files=[])

    def compose(self) -> ComposeResult:
        yield Static("host")

    def on_mount(self) -> None:
        self.push_screen(self._initial, self.results.append)


def _labels(widget: OptionList) -> list[str]:
    return [str(widget.get_option_at_index(i).prompt) for i in range(widget.option_count)]


def _make_accept_set(tmp_path: Path) -> docset.DocSet:
    """Create a docset waiting at the accept stage (build-record approved, criteria present)."""
    found = docset.create(tmp_path, "Billing", "small", "human", roles=ROLES)
    spec_text = (
        "# Spec\n\n## Requirements\n\n"
        "- R1: Charge cards\n\n"
        "## Acceptance criteria\n\n"
        "- R1.A1: Returns receipt on success\n"
        "- R1.A2: Rejects expired cards\n"
    )
    docset.add_version(tmp_path, found, "spec", spec_text, author="claude", note="v1")
    docset.approve(tmp_path, found, "spec", approver="human")
    plan_text = "<!-- whyline-plan v1 -->\n- [x] B-1: Implement charge (covers R1)\n"
    docset.add_version(tmp_path, found, "plan", plan_text, author="claude", note="v1")
    docset.approve(tmp_path, found, "plan", approver="human")
    docset.add_version(tmp_path, found, "build-record", "# Build record\n\nBuilt.\n", author="claude", note="v1")
    docset.approve(tmp_path, found, "build-record", approver="human")
    return docset.load(tmp_path, found.slug)


async def test_backlog_groups_by_priority_and_crud_buttons_call_backlog_mod(tmp_path):
    backlog_mod.add(tmp_path, title="Fix login", outcome="Users can sign in", priority="Now", size="Small")
    backlog_mod.add(tmp_path, title="Export CSV", outcome="Download data", priority="Later", size="Feature")
    backlog_mod.add(tmp_path, title="Dark mode", outcome="Theme toggle", priority="Now", size="Small")

    screen = DocsScreen(tmp_path, docs=tmp_path, check=lambda root: None)
    async with Host(screen, tmp_path).run_test() as pilot:
        screen.select_entry(BACKLOG)
        await pilot.pause()

        middle = _labels(screen.query_one("#docs-middle", OptionList))
        assert middle[0] == "Now"
        assert middle[1].startswith("B1 · Fix login")
        assert middle[2].startswith("B3 · Dark mode")
        assert middle[3] == "Later"
        assert middle[4].startswith("B2 · Export CSV")

        # Up on B3 moves it before B1
        screen.select_document("B3")
        screen.query_one("#docs-bl-up", Button).press()
        await pilot.pause()
        ids = [r.id for r in backlog_mod.rows(tmp_path)]
        assert ids[:2] == ["B3", "B1"]

        # Down on B3 moves it back after B1
        screen.query_one("#docs-bl-down", Button).press()
        await pilot.pause()
        ids = [r.id for r in backlog_mod.rows(tmp_path)]
        assert ids[:2] == ["B1", "B3"]

        # Next button changes priority to Next
        screen.select_document("B2")
        screen.query_one("#docs-bl-next", Button).press()
        await pilot.pause()
        b2 = next(r for r in backlog_mod.rows(tmp_path) if r.id == "B2")
        assert b2.priority == "Next"

        # Add button opens form and calls backlog.add
        screen.query_one("#docs-bl-add", Button).press()
        await pilot.pause()
        form = pilot.app.screen
        form.query_one("#bl-title", Input).value = "New item"
        form.query_one("#bl-outcome", TextArea).load_text("Ship it")
        form.query_one("#bl-save", Button).press()
        await pilot.pause()
        assert any(r.title == "New item" for r in backlog_mod.rows(tmp_path))

        # Edit button opens form and calls backlog.update
        screen.select_document("B1")
        screen.query_one("#docs-bl-edit", Button).press()
        await pilot.pause()
        form = pilot.app.screen
        form.query_one("#bl-title", Input).value = "Fix OAuth login"
        form.query_one("#bl-save", Button).press()
        await pilot.pause()
        b1 = next(r for r in backlog_mod.rows(tmp_path) if r.id == "B1")
        assert b1.title == "Fix OAuth login"

        # Drop button opens form and calls backlog.drop
        screen.select_document("B3")
        screen.query_one("#docs-bl-drop", Button).press()
        await pilot.pause()
        drop_form = pilot.app.screen
        drop_form.query_one("#bl-drop-reason", Input).value = "duplicate"
        drop_form.query_one("#bl-drop-ok", Button).press()
        await pilot.pause()
        b3 = next(r for r in backlog_mod.rows(tmp_path) if r.id == "B3")
        assert b3.status == "dropped"
        assert "duplicate" in b3.outcome


async def test_backlog_groom_use_order_and_keep_mine(tmp_path):
    backlog_mod.add(tmp_path, title="First", outcome="A", priority="Now", size="Small")
    backlog_mod.add(tmp_path, title="Second", outcome="B", priority="Now", size="Small")

    proposal = owner_mod.Proposal(order=["B2", "B1"], reasons={"B2": "Higher impact", "B1": "Smaller"})
    applied: list[owner_mod.Proposal] = []
    fake_owner = SimpleNamespace(
        groom=lambda docs, agent: proposal,
        apply=lambda docs, prop: (applied.append(prop), owner_mod.apply(docs, prop))[1],
    )

    screen = DocsScreen(tmp_path, docs=tmp_path, check=lambda root: None, owner=fake_owner)
    async with Host(screen, tmp_path).run_test() as pilot:
        screen.select_entry(BACKLOG)
        await pilot.pause()

        # First: Keep mine -> does not apply
        screen.query_one("#docs-bl-groom", Button).press()
        await pilot.pause()
        await pilot.pause()
        modal = pilot.app.screen
        modal.query_one("#groom-keep", Button).press()
        await pilot.pause()
        assert applied == []
        assert [r.id for r in backlog_mod.rows(tmp_path)] == ["B1", "B2"]

        # Second: Use this order -> calls owner.apply
        screen.query_one("#docs-bl-groom", Button).press()
        await pilot.pause()
        await pilot.pause()
        modal = pilot.app.screen
        modal.query_one("#groom-apply", Button).press()
        await pilot.pause()
        assert len(applied) == 1
        assert [r.id for r in backlog_mod.rows(tmp_path)] == ["B2", "B1"]


async def test_plan_this_prefills_plan_form_and_marks_row_planned(tmp_path, monkeypatch):
    row = backlog_mod.add(
        tmp_path, title="Search filters", outcome="Filter by date and tag", priority="Now", size="Large"
    )
    screen = DocsScreen(tmp_path, docs=tmp_path, check=lambda root: None)
    async with Host(screen, tmp_path).run_test() as pilot:
        screen.select_entry(BACKLOG, row.id)
        await pilot.pause()
        screen.query_one("#docs-bl-plan", Button).press()
        await pilot.pause()
        (result,) = pilot.app.results
        assert result == PlanBacklogResult(
            row_id=row.id,
            title="Search filters",
            outcome="Filter by date and tag",
            size="Large",
            docs=tmp_path,
        )

    # RelayPlanScreen prefills name, description, and size
    plan_screen = RelayPlanScreen(
        tmp_path, {"claude": {"available": True}}, "claude", sdlc=True, prefill=result
    )
    async with Host(plan_screen, tmp_path).run_test() as pilot:
        assert plan_screen.query_one("#rp-name", Input).value == "Search filters"
        assert plan_screen.query_one("#rp-description", TextArea).text == "Filter by date and tag"
        assert plan_screen.query_one("#rp-size", Select).value == "large"

    # When _plan_chosen receives DocsStart, it marks the backlog row planned:<slug>
    from whyline.console.tui import WhylineConsoleApp

    started = []
    fake_app = SimpleNamespace(
        session=SimpleNamespace(root=tmp_path),
        _pending_backlog_plan=result,
        _run_docs_set=started.append,
        _end_run_flow=lambda msg: None,
    )
    WhylineConsoleApp._plan_chosen(fake_app, DocsStart(slug="search-filters", name="Search filters"))
    assert len(started) == 1
    updated = next(r for r in backlog_mod.rows(tmp_path) if r.id == row.id)
    assert updated.status == "planned:search-filters"


async def test_accept_table_read_again_and_decisions(tmp_path):
    found = _make_accept_set(tmp_path)
    decided_calls: list[tuple] = []

    def fake_decide(root, docs, ds, decision, **kwargs):
        decided_calls.append((decision, kwargs))
        return SimpleNamespace(state=decision, message=f"Decision: {decision}")

    fake_accept = SimpleNamespace(
        table=accept_mod.table,
        format_table=accept_mod.format_table,
        decide=fake_decide,
    )
    fake_owner = SimpleNamespace(
        read=lambda root, docs, ds, agent: {
            "R1.A1": owner_mod.Reading("met", "Covered by B-1"),
            "R1.A2": owner_mod.Reading("not met", "No expiry test"),
        }
    )

    screen = DocsScreen(
        tmp_path,
        docs=tmp_path,
        set_slug=found.slug,
        check=lambda root: None,
        owner=fake_owner,
        accept=fake_accept,
    )
    async with Host(screen, tmp_path).run_test() as pilot:
        assert screen.key == ACCEPT_KEY
        assert "R1.A1" in screen.shown_text
        assert "R1.A2" in screen.shown_text

        # Read again populates readings in the table
        screen.query_one("#docs-accept-read", Button).press()
        await pilot.pause()
        await pilot.pause()
        assert "met — Covered by B-1" in screen.shown_text
        assert "not met — No expiry test" in screen.shown_text

        # Run checks button is present on Accept view
        assert screen.query_one("#docs-accept-checks", Button).label.plain == "Run checks"

        # Accept calls accept.decide(..., "accept", ...)
        screen.query_one("#docs-accept-ok", Button).press()
        await pilot.pause()
        await pilot.pause()
        assert decided_calls[-1][0] == "accept"

        # Accept with follow-ups calls accept.decide(..., "follow_ups", follow_ups=[...])
        screen.query_one("#docs-accept-followups", Button).press()
        await pilot.pause()
        fu_form = pilot.app.screen
        fu_form.query_one("#fu-text", TextArea).load_text("Add retry\nLog declines")
        fu_form.query_one("#fu-ok", Button).press()
        await pilot.pause()
        await pilot.pause()
        assert decided_calls[-1][0] == "follow_ups"
        assert decided_calls[-1][1]["follow_ups"] == ["Add retry", "Log declines"]

        # Send back requires a criterion AND a reason
        screen.query_one("#docs-accept-sendback", Button).press()
        await pilot.pause()
        sb_form = pilot.app.screen
        # Neither criterion nor reason -> stays open with error
        sb_form.query_one("#sb-ok", Button).press()
        await pilot.pause()
        assert pilot.app.screen is sb_form
        assert "criterion" in str(sb_form.query_one("#sb-error", Static).render()).lower()

        # Criterion selected, no reason -> stays open with error
        sb_form.query_one("#sb-criteria", SelectionList).select("R1.A2")
        sb_form.query_one("#sb-ok", Button).press()
        await pilot.pause()
        assert pilot.app.screen is sb_form
        assert "reason" in str(sb_form.query_one("#sb-error", Static).render()).lower()

        # Both provided -> dismisses and calls accept.decide(..., "send_back", ...)
        sb_form.query_one("#sb-reason", TextArea).load_text("Expired cards must be rejected")
        sb_form.query_one("#sb-ok", Button).press()
        await pilot.pause()
        await pilot.pause()
        assert decided_calls[-1][0] == "send_back"
        assert decided_calls[-1][1]["criteria"] == ["R1.A2"]
        assert decided_calls[-1][1]["reason"] == "Expired cards must be rejected"


async def test_backlog_and_accept_actions_off_during_relay(tmp_path):
    backlog_mod.add(tmp_path, title="Item", outcome="Do it", priority="Now", size="Small")
    found = _make_accept_set(tmp_path)

    screen = DocsScreen(tmp_path, docs=tmp_path, check=lambda root: REFUSAL)
    async with Host(screen, tmp_path).run_test() as pilot:
        screen.select_entry(BACKLOG, "B1")
        await pilot.pause()
        for bid, _ in _BACKLOG_ACTIONS:
            btn = screen.query_one(f"#{bid}", Button)
            assert not btn.display
            assert btn.disabled

        screen.select_entry(f"set:{found.slug}", ACCEPT_KEY)
        await pilot.pause()
        for bid, _ in _ACCEPT_ACTIONS:
            btn = screen.query_one(f"#{bid}", Button)
            assert not btn.display
            assert btn.disabled


async def test_ideas_and_raaid_to_backlog_buttons(tmp_path, monkeypatch):
    from whyline.console.ideas_screen import IdeasScreen
    from whyline.console.raaid_tab import RaaidPanel
    from whyline.raaid import store as raaid_store

    # IdeasScreen._to_backlog calls backlog.from_idea
    calls_idea: list[tuple] = []
    monkeypatch.setattr(
        backlog_mod,
        "from_idea",
        lambda docs, idea, **kw: (calls_idea.append((docs, idea)), backlog_mod.Row("B1", "t", "o"))[1],
    )
    shown: list[str] = []
    fake_ideas = SimpleNamespace(
        _selected=lambda: SimpleNamespace(id=7, title="My idea", original_text="Details"),
        app=SimpleNamespace(session=SimpleNamespace(root=tmp_path)),
        _show=shown.append,
    )
    IdeasScreen._to_backlog(fake_ideas)
    assert len(calls_idea) == 1
    assert calls_idea[0][1].id == 7
    assert "B1" in shown[-1]

    # RaaidPanel._to_backlog calls backlog.from_raaid on an action
    calls_raaid: list[tuple] = []
    monkeypatch.setattr(
        backlog_mod,
        "from_raaid",
        lambda docs, item, **kw: (calls_raaid.append((docs, item)), backlog_mod.Row("B2", "t", "o"))[1],
    )
    statuses: list[str] = []
    action_item = SimpleNamespace(id="A-1", kind=raaid_store.Kind.ACTION, title="Follow up", detail="Do it")
    fake_panel = SimpleNamespace(
        _root=tmp_path,
        _selected_item=lambda: action_item,
        _set_status=statuses.append,
    )
    RaaidPanel._to_backlog(fake_panel)
    assert len(calls_raaid) == 1
    assert calls_raaid[0][1].id == "A-1"
    assert "B2" in statuses[-1]


async def test_square_brackets_never_crash_the_forms(tmp_path):
    """Criteria, titles and errors are the user's text, not markup."""
    from whyline.console.docs_screen import BacklogDropForm, ConfirmForm, SendBackForm

    text = "Given [x] and [/foo] and [a...] then"
    line = SimpleNamespace(criterion_id="R1.A1", text=text)
    for form in (SendBackForm([line]), BacklogDropForm("B1", text), ConfirmForm(text)):
        app = Host(form, tmp_path)
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app.screen is form
    screen = DocsScreen(tmp_path, docs=tmp_path, check=lambda root: None)
    async with Host(screen, tmp_path).run_test() as pilot:
        for name in ("docs-status", "docs-also", "docs-reason", "docs-done", "docs-findings"):
            screen.query_one(f"#{name}", Static).update(text)
        await pilot.pause()


async def test_product_owner_is_chosen_in_the_console(tmp_path, monkeypatch):
    from whyline.console.docs_screen import ProductOwnerForm
    from whyline.relaychat import agent_choice

    monkeypatch.setattr(agent_choice, "choices", lambda repo: ["claude", "codex"])
    screen = DocsScreen(tmp_path, docs=tmp_path, check=lambda root: None)
    app = Host(screen, tmp_path)
    async with app.run_test() as pilot:
        screen.select_entry(BACKLOG)
        await pilot.pause()
        for choice in ("codex", ""):
            screen.query_one("#docs-bl-owner", Button).press()
            await pilot.pause()
            assert isinstance(app.screen, ProductOwnerForm)
            app.screen.query_one("#po-agent", Select).value = choice
            app.screen.query_one("#po-save", Button).press()
            await pilot.pause()
            assert docset.default_product_owner(tmp_path) == choice
