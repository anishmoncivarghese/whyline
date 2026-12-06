"""RT-8: research as a route, and research before a brainstorm."""

import json
from datetime import datetime

import pytest

from whyline import cli as main_cli
from whyline.ideas import bot, brainstorm, router, store, turn
from whyline.research import cli as research_cli
from whyline.research import jobs

CHAT = 11


@pytest.fixture
def ideas_home(tmp_path, monkeypatch):
    home = tmp_path / "ideas"
    monkeypatch.setenv("WHYLINE_IDEAS_HOME", str(home))
    return home


@pytest.fixture
def conn(ideas_home):
    return store.connect()


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    from whyline import account

    home = tmp_path / "whyline-account"
    home.mkdir()
    monkeypatch.setattr(account.paths, "global_whyline_dir", lambda: home)
    monkeypatch.setattr(jobs, "home", lambda: tmp_path / "research")
    # Opening a brainstorm needs an unattended agent; CI has none installed.
    monkeypatch.setattr(brainstorm, "_detected_agents", lambda: ["claude"])


@pytest.fixture
def started(monkeypatch):
    calls = []
    monkeypatch.setattr(research_cli, "start", lambda job_id: calls.append(job_id))
    return calls


def _decide(monkeypatch, routed):
    monkeypatch.setattr(router, "decide", lambda *a, **k: routed)


def _inbound(conn, update_id, text, kind="message", data=None):
    conn.execute(
        "INSERT INTO inbound (update_id, chat_id, at, kind, text, callback_data, message_id) "
        "VALUES (?, ?, '2026-10-20T10:00:00Z', ?, ?, ?, ?)",
        (update_id, CHAT, kind, text, data, update_id + 100),
    )
    return conn.execute("SELECT * FROM inbound WHERE update_id = ?", (update_id,)).fetchone()


def _say(conn, monkeypatch, routed, text="a hostel in Lisbon, what would it cost?"):
    _decide(monkeypatch, routed)
    bot.handle(conn, _inbound(conn, 1, text))
    made = conn.execute("SELECT * FROM turns").fetchone()
    assert turn.run(made["id"], conn=conn, flush=lambda _c: 0) == 0


def _last(conn):
    return conn.execute("SELECT * FROM outbox ORDER BY id DESC").fetchone()


def _cells(row):
    return {c["text"]: c["callback_data"] for line in json.loads(row["buttons_json"]) for c in line}


def _tap(conn, data, update_id=2):
    bot.handle(conn, _inbound(conn, update_id, "", kind="callback_query", data=data))


def _brainstorm(facts=True):
    return router.Routed(route="brainstorm", confidence=0.9, agent="claude", needs_facts=facts)


def test_needs_facts_asks_first(conn, monkeypatch, started):
    _say(conn, monkeypatch, _brainstorm())
    reply = _last(conn)
    assert reply["text"] == "This may need some facts first."
    cells = _cells(reply)
    assert list(cells) == ["Research", "Brainstorm", "Both"]
    assert all(len(d.encode()) <= bot.CALLBACK_DATA_LIMIT for d in cells.values())
    assert store.list_ideas(conn) == []
    assert started == []
    assert router.examples(conn) == []


def test_research_button_researches_and_teaches(conn, monkeypatch, started):
    _say(conn, monkeypatch, _brainstorm())
    _tap(conn, _cells(_last(conn))["Research"])
    assert len(started) == 1
    assert store.list_ideas(conn) == []
    assert jobs.load(started[0]).idea_id is None
    assert router.examples(conn)[0][1] == "research"


def test_brainstorm_button_captures_opens_and_teaches(conn, monkeypatch, started):
    _say(conn, monkeypatch, _brainstorm())
    _tap(conn, _cells(_last(conn))["Brainstorm"])
    (idea,) = store.list_ideas(conn)
    assert store.get(conn, idea.id).status == "brainstorm_configuring"
    assert started == []
    assert router.examples(conn)[0][1] == "brainstorm"


def test_both_button_attaches_the_job_and_teaches_research(conn, monkeypatch, started):
    _say(conn, monkeypatch, _brainstorm())
    _tap(conn, _cells(_last(conn))["Both"])
    (idea,) = store.list_ideas(conn)
    assert jobs.load(started[0]).idea_id == idea.id
    assert router.examples(conn)[0][1] == "research"
    assert store.get(conn, idea.id).status == "captured"


def test_a_facts_button_works_once(conn, monkeypatch, started):
    _say(conn, monkeypatch, _brainstorm())
    cells = _cells(_last(conn))
    _tap(conn, cells["Research"])
    _tap(conn, cells["Both"], update_id=3)
    assert _last(conn)["text"] == "This card is out of date."
    assert len(started) == 1


def test_facts_both_setting_researches_then_opens_the_brainstorm(conn, monkeypatch, started):
    router.set_facts(conn, "both")
    _say(conn, monkeypatch, _brainstorm())
    (idea,) = store.list_ideas(conn)
    job = jobs.load(started[0])
    assert job.idea_id == idea.id
    assert job.depth == "quick"
    assert store.get(conn, idea.id).status == "captured"
    job.state = "done"
    jobs.save(job)
    (job.path / "report.md").write_text("## Answer\nIt costs. [1]\n", encoding="utf-8")
    bot.research_tick(conn, now=datetime.now())
    assert store.get(conn, idea.id).status == "brainstorm_configuring"


def test_facts_brainstorm_setting_acts_as_before(conn, monkeypatch, started):
    router.set_facts(conn, "brainstorm")
    _say(conn, monkeypatch, _brainstorm())
    (idea,) = store.list_ideas(conn)
    assert store.get(conn, idea.id).status == "brainstorm_configuring"
    assert started == []


def test_a_brainstorm_without_needs_facts_is_untouched(conn, monkeypatch, started):
    _say(conn, monkeypatch, _brainstorm(facts=False))
    (idea,) = store.list_ideas(conn)
    assert store.get(conn, idea.id).status == "brainstorm_configuring"


def test_facts_default_and_validation(conn):
    assert router.facts(conn) == "ask"
    with pytest.raises(ValueError):
        router.set_facts(conn, "never")


def test_validate_keeps_needs_facts_only_on_brainstorm(conn):
    allowed = router.assistant.allowlist(conn)
    assert router.validate(_brainstorm(), allowed).needs_facts
    other = router.validate(router.Routed(route="idea", confidence=0.9, needs_facts=True), allowed)
    assert not other.needs_facts


def test_parse_reads_needs_facts_and_research_fields(conn):
    text = (
        "```inbox-proposal\n"
        '{"route":"research","fields":{"depth":"deep"},"confidence":0.8,"needs_facts":true}\n'
        "```"
    )
    parsed = router.parse(text)
    assert parsed.needs_facts
    allowed = router.assistant.allowlist(conn)
    assert router.validate(parsed, allowed).fields == {"question": "", "depth": "deep"}
    odd = router.Routed(route="research", confidence=0.8, fields={"depth": "forever"})
    assert router.validate(odd, allowed).fields["depth"] == "quick"


def test_the_prompt_lists_research():
    assert "research" in router.ROUTES
    assert "a question about the outside world that needs looking up, with sources" in router._ROUTE_LINES["research"]


def test_auto_research_is_off_by_default(conn):
    assert router.auto_research(conn) is False
    router.set_auto_research(conn, True)
    assert router.auto_research(conn) is True
    router.set_auto_research(conn, False)
    assert router.auto_research(conn) is False


def _research(confidence, question="how much is rent in Lisbon?"):
    return router.Routed(
        route="research", confidence=confidence, agent="claude",
        fields={"question": question, "depth": "quick"}, reply="That needs looking up.",
    )


def test_low_confidence_research_answers_with_research_this(conn, monkeypatch, started):
    _say(conn, monkeypatch, _research(0.8))
    reply = _last(conn)
    assert reply["text"].startswith("That needs looking up.")
    assert list(_cells(reply)) == ["Research this"]
    assert started == []
    _tap(conn, _cells(reply)["Research this"])
    assert len(started) == 1
    assert jobs.load(started[0]).question == "how much is rent in Lisbon?"
    assert router.examples(conn)[0][1] == "research"


def test_auto_research_on_starts_the_job_at_low_confidence(conn, monkeypatch, started):
    router.set_auto_research(conn, True)
    _say(conn, monkeypatch, _research(0.75))
    assert len(started) == 1
    assert jobs.load(started[0]).depth == "quick"


def test_confident_research_starts_the_job(conn, monkeypatch, started):
    _say(conn, monkeypatch, _research(0.95))
    assert len(started) == 1


def test_research_question_defaults_to_the_text(conn, monkeypatch, started):
    _say(conn, monkeypatch, _research(0.95, question=""), text="what is a heat pump?")
    assert jobs.load(started[0]).question == "what is a heat pump?"


def test_a_message_starting_with_research_never_reaches_the_router(conn, monkeypatch, started):
    def boom(*args, **kwargs):
        raise AssertionError("router called")

    monkeypatch.setattr(router, "decide", boom)
    bot.handle(conn, _inbound(conn, 1, "research how do heat pumps work?"))
    assert len(started) == 1


def test_cli_calls_the_setters(monkeypatch):
    calls = []
    monkeypatch.setattr(router, "set_facts", lambda c, v: calls.append(("facts", v)))
    monkeypatch.setattr(router, "set_auto_research", lambda c, v: calls.append(("auto", v)))
    assert main_cli.main(["idea", "router", "facts", "both"]) == 0
    assert main_cli.main(["idea", "router", "auto-research", "on"]) == 0
    assert main_cli.main(["idea", "router", "auto-research", "off"]) == 0
    assert calls == [("facts", "both"), ("auto", True), ("auto", False)]


def test_cli_saves_real_settings(conn):
    assert main_cli.main(["idea", "router", "facts", "brainstorm"]) == 0
    assert main_cli.main(["idea", "router", "auto-research", "on"]) == 0
    assert router.facts(conn) == "brainstorm"
    assert router.auto_research(conn) is True
