"""The Done line and checklist in Docs, and the buttons that jump to where each line is fixed."""
from types import SimpleNamespace

import pytest
from textual.widgets import Button, Static

from whyline.console import docs_screen, tui
from whyline.console.docs_screen import DoneScreen
from whyline.sdlc import done

from .test_docs_screen import _on, _settle, library  # noqa: F401

pytestmark = [
    pytest.mark.skipif(not tui.TUI_AVAILABLE, reason="textual not installed"),
    pytest.mark.asyncio,
]


def _done_lines():
    return [
        done.Line("documents", "Documents", done.NOT_DONE, "The prd is in review."),
        done.Line("criteria", "Criteria", done.NOT_DONE, "1 of 2 passing"),
        done.Line("findings", "Findings", done.NOT_DONE, "Blocker findings in: spec."),
        done.Line("raaid", "RAAID", done.NOT_DONE, "R-1, R-2"),
        done.Line("ci", "CI", done.NOT_DONE, "The latest run failed."),
        done.Line("accepted", "Accepted", done.NOT_DONE, "Nobody has accepted it yet."),
        done.Line("record", "Build record", done.NOT_DONE, "The build record isn't written yet."),
    ]


def _with_done(tmp_path, lines=None):
    chosen = _done_lines() if lines is None else lines
    return _on(tmp_path, checklist=lambda root, docs, found: chosen)


def _text(screen, selector):
    return str(screen.query_one(selector, Static).render())


async def _open(pilot):
    pilot.app.screen.query_one("#docs-done-open", Button).press()
    await pilot.pause()


async def _jump(pilot, key):
    await _open(pilot)
    pilot.app.screen.query_one(f"#done-jump-{key}", Button).press()
    await _settle(pilot)


async def test_done_line_shows_the_summary_for_the_selected_set(tmp_path, library):
    async with _with_done(tmp_path).run_test() as pilot:
        await _settle(pilot)
        assert _text(pilot.app.screen, "#docs-done") == (
            "Done: 7 not done: Documents, Criteria, Findings, RAAID, CI, Accepted, Build record")


async def test_done_line_says_done_when_nothing_is_left(tmp_path, library):
    lines = [done.Line("documents", "Documents", done.DONE, "ok")]
    async with _with_done(tmp_path, lines).run_test() as pilot:
        await _settle(pilot)
        assert _text(pilot.app.screen, "#docs-done") == "Done: Done"


async def test_checklist_opens_with_a_jump_button_per_fixable_line(tmp_path, library):
    async with _with_done(tmp_path).run_test() as pilot:
        await _settle(pilot)
        await _open(pilot)
        top = pilot.app.screen
        assert isinstance(top, DoneScreen)
        jumps = {b.id: str(b.label) for b in top.query(Button) if b.id.startswith("done-jump-")}
        assert jumps == {
            "done-jump-documents": "Open the document", "done-jump-criteria": "Run checks",
            "done-jump-findings": "Show the finding", "done-jump-raaid": "Open the RAAID item",
            "done-jump-accepted": "Accept", "done-jump-record": "Build record",
        }  # CI has no fix in Docs


async def test_a_line_that_is_done_has_no_jump_button(tmp_path, library):
    lines = [done.Line("documents", "Documents", done.DONE, "ok"),
             done.Line("criteria", "Criteria", done.NOT_APPLICABLE, "none")]
    async with _with_done(tmp_path, lines).run_test() as pilot:
        await _settle(pilot)
        await _open(pilot)
        assert isinstance(pilot.app.screen, DoneScreen)
        assert not [b for b in pilot.app.screen.query(Button) if b.id.startswith("done-jump-")]


async def test_jump_to_a_document_and_to_a_finding(tmp_path, library):
    async with _with_done(tmp_path).run_test() as pilot:
        await _settle(pilot)
        screen = pilot.app.screen
        await _jump(pilot, "documents")
        assert screen.key == "prd" and pilot.app.screen is screen
        await _jump(pilot, "findings")
        assert screen.key == "spec"


async def test_jump_to_run_checks_accept_and_the_build_record(tmp_path, library, monkeypatch):
    calls = []
    fakes = {
        "whyline.sdlc.evidence": SimpleNamespace(run=lambda root, slug: calls.append(("checks", slug))),
        "whyline.sdlc.accept": SimpleNamespace(
            accept=lambda root, slug, approver: calls.append(("accept", slug))),
    }
    monkeypatch.setattr(docs_screen, "_optional", lambda name: fakes.get(name))
    monkeypatch.setattr(docs_screen.record_mod, "run_build_record",
                        lambda root, slug, progress=None: calls.append(("record", slug)) or "waiting")
    async with _with_done(tmp_path).run_test() as pilot:
        await _settle(pilot)
        for key in ("criteria", "accepted", "record"):
            await _jump(pilot, key)
        assert calls == [("checks", "job-search"), ("accept", "job-search"), ("record", "job-search")]


async def test_raaid_jump_starts_a_fix_run_and_opens_the_settings(tmp_path, library, monkeypatch):
    from whyline.console.raaid_tab import FixingScreen
    from whyline.raaid import cli as raaid_cli
    from whyline.raaid import settings as raaid_settings
    from whyline.raaid import store as raaid_store

    started = []
    monkeypatch.setattr(raaid_store, "load", lambda root: [
        SimpleNamespace(id="R-1", title="Open risk", status="open", kind="risk", severity="high"),
    ])
    monkeypatch.setattr(raaid_settings, "fix_available", lambda root: (True, ""))
    monkeypatch.setattr(raaid_cli, "start_fix", lambda root: started.append(root) or tmp_path / "runs.log")
    async with _with_done(tmp_path).run_test() as pilot:
        await _settle(pilot)
        await _jump(pilot, "raaid")
        modal = pilot.app.screen
        assert isinstance(modal, docs_screen.RaaidItemScreen)
        assert "Not found" not in _text(modal, "#raaid-item-R-1")
        modal.query_one("#raaid-fix-now", Button).press()
        await pilot.pause()
        assert len(started) == 1
        assert "Fix run started" in _text(modal, "#raaid-message")
        modal.query_one("#raaid-fixing", Button).press()
        await pilot.pause()
        assert isinstance(pilot.app.screen, FixingScreen)


async def test_jump_to_raaid_names_the_items_and_a_missing_step_says_so(tmp_path, library, monkeypatch):
    monkeypatch.setattr(docs_screen, "_optional", lambda name: None)
    async with _with_done(tmp_path).run_test() as pilot:
        await _settle(pilot)
        screen = pilot.app.screen
        await _jump(pilot, "raaid")
        assert "R-1, R-2" in _text(screen, "#docs-status")
        assert isinstance(pilot.app.screen, docs_screen.RaaidItemScreen)
        assert [i for i, _ in pilot.app.screen.items] == ["R-1", "R-2"]
        assert _text(pilot.app.screen, "#raaid-item-R-1")
        pilot.app.screen.query_one("#raaid-close", Button).press()
        await pilot.pause()
        assert pilot.app.screen is screen
        await _jump(pilot, "criteria")
        assert "isn't available yet" in _text(screen, "#docs-status")
        await _jump(pilot, "accepted")
        assert "isn't available yet" in _text(screen, "#docs-status")
