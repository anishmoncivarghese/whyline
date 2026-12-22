"""Retrospective and Plan rules in Docs: only the buttons write."""
import pytest
from textual.widgets import Button

from whyline.console import tui
from whyline.console.docs_screen import RetroScreen, RulesScreen
from whyline.sdlc import docset, retro

from .test_docs_screen import _on, _settle, library  # noqa: F401

pytestmark = [
    pytest.mark.skipif(not tui.TUI_AVAILABLE, reason="textual not installed"),
    pytest.mark.asyncio,
]


def _writer(root, docs, found, *, agent, run_fn=None):
    result = retro.Retro(went_well=["Small tasks"], cost_rounds=["Vague spec"],
                         rules=["Name every file", "Run the tests first"])
    result.path = retro.path_for(docs, found.slug)
    docset._write(result.path, retro.render(found, result))
    return result


def _labelled(screen, label):
    return [b for b in screen.query(Button) if str(b.label) == label]


async def test_retro_button_only_on_an_accepted_set(tmp_path, library):
    async with _on(tmp_path).run_test() as pilot:
        await _settle(pilot)
        assert not pilot.app.screen.query_one("#docs-retro", Button).display
    library.state = "built"
    docset.save(tmp_path, library)
    async with _on(tmp_path).run_test() as pilot:
        await _settle(pilot)
        assert pilot.app.screen.query_one("#docs-retro", Button).display


async def test_retro_button_on_an_accepted_set(tmp_path, library, monkeypatch):
    monkeypatch.setattr(docset.DocSet, "accepted", {"by": "anish"}, raising=False)
    async with _on(tmp_path).run_test() as pilot:
        await _settle(pilot)
        assert pilot.app.screen.query_one("#docs-retro", Button).display


async def test_write_then_add_skip_and_raaid(tmp_path, library, monkeypatch):
    monkeypatch.setattr(retro, "raaid_installed", lambda: True)
    raised = []
    monkeypatch.setattr(retro, "make_action", lambda root, text, slug: raised.append(text) or "ACT-1")
    library.state = "built"
    docset.save(tmp_path, library)
    async with _on(tmp_path, retro_writer=_writer).run_test() as pilot:
        await _settle(pilot)
        pilot.app.screen.query_one("#docs-retro", Button).press()
        await pilot.pause()
        top = pilot.app.screen
        assert isinstance(top, RetroScreen)
        top.query_one(".retro-write", Button).press()
        await _settle(pilot)
        assert retro.rules(tmp_path) == []  # writing the retrospective adds nothing
        assert len(_labelled(top, "Add to the plan rules")) == 2
        assert len(_labelled(top, "Make it a RAAID action")) == 2
        assert len(_labelled(top, "Skip")) == 2
        _labelled(top, "Add to the plan rules")[0].press()
        await pilot.pause()
        assert [r.split(" (from")[0] for r in retro.rules(tmp_path)] == ["Name every file"]
        _labelled(top, "Skip")[0].press()
        await pilot.pause()
        assert len(retro.rules(tmp_path)) == 1 and not raised
        assert not _labelled(top, "Add to the plan rules")


async def test_raaid_button_hidden_when_raaid_is_missing(tmp_path, library, monkeypatch):
    monkeypatch.setattr(retro, "raaid_installed", lambda: False)
    async with _on(tmp_path).run_test() as pilot:
        await _settle(pilot)
        _writer(tmp_path, tmp_path, docset.load(tmp_path, library.slug), agent="claude")
        pilot.app.push_screen(RetroScreen(tmp_path, tmp_path, library.slug))
        await pilot.pause()
        assert not _labelled(pilot.app.screen, "Make it a RAAID action")
        assert _labelled(pilot.app.screen, "Skip")


async def test_plan_rules_list_and_remove(tmp_path, library):
    retro.add_rule(tmp_path, "First rule", from_slug="a")
    retro.add_rule(tmp_path, "Second rule", from_slug="a")
    async with _on(tmp_path).run_test() as pilot:
        await _settle(pilot)
        pilot.app.screen.query_one("#docs-rules", Button).press()
        await pilot.pause()
        top = pilot.app.screen
        assert isinstance(top, RulesScreen)
        assert len(_labelled(top, "Remove")) == 2
        _labelled(top, "Remove")[0].press()
        await pilot.pause()
        assert [r.split(" (from")[0] for r in retro.rules(tmp_path)] == ["Second rule"]
        assert len(_labelled(top, "Remove")) == 1
