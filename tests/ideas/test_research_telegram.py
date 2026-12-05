"""Research from Telegram: the command, the edited status, the end, the buttons."""

import json
from datetime import datetime, timedelta

import pytest

from whyline.agents import telegram
from whyline.ideas import actions, bot, intent, requests, store, worker
from whyline.research import cli, followup, jobs, report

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
    root = tmp_path / "research"
    monkeypatch.setattr(jobs, "home", lambda: root)


@pytest.fixture
def started(monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "start", lambda job_id: calls.append(job_id))
    return calls


@pytest.fixture
def created(monkeypatch):
    """Record each ``jobs.create`` call; the packs are dropped so no pack is needed."""
    seen = []
    real = jobs.create

    def create(question, **kwargs):
        seen.append({"question": question, **kwargs})
        return real(question, **{**kwargs, "packs": ()})

    monkeypatch.setattr(jobs, "create", create)
    return seen


def _message(text, *, update_id=1, message_id=5):
    return {
        "update_id": update_id, "chat_id": CHAT, "message_id": message_id,
        "text": text, "callback_data": None, "callback_id": None,
        "kind": "message", "handled": 0,
    }


def _press(data, *, update_id=2):
    return {
        "update_id": update_id, "chat_id": CHAT, "message_id": 5, "text": "",
        "callback_data": data, "callback_id": "cb", "kind": "callback_query",
        "handled": 0,
    }


def _outbox(conn, kind=None):
    if kind is None:
        return conn.execute("SELECT * FROM outbox ORDER BY id").fetchall()
    return conn.execute("SELECT * FROM outbox WHERE kind = ? ORDER BY id", (kind,)).fetchall()


def _labels(row):
    return [c["text"] for line in json.loads(row["buttons_json"]) for c in line]


def _button(row, label):
    for line in json.loads(row["buttons_json"]):
        for cell in line:
            if cell["text"] == label:
                return cell["callback_data"]
    raise AssertionError(f"no button {label}")


def _record(conn, key="1"):
    return json.loads(bot._kv(conn, "telegram_research"))[key]


def _finish(job_id, report="## Answer\nHeat moves. [1]\n\n## Sources\n1. Doc — https://x.test/a\n"):
    job = jobs.load(job_id)
    job.state = "done"
    jobs.save(job)
    (job.path / "report.md").write_text(report, encoding="utf-8")
    (job.path / "report.pdf").write_bytes(b"%PDF-1.4")
    return job


def _start(conn, text="research how do heat pumps work?"):
    bot.handle(conn, _message(text))
    return _record(conn)


# -- the command ---------------------------------------------------------------


def test_the_registry_has_research():
    action = actions.REGISTRY["research"]
    assert (action.verb, action.writes, action.cost) == ("research", False, "long")
    assert (action.default_approval, action.min_approval) == ("none", "none")
    assert action.summary == "Research a question"


@pytest.mark.parametrize(
    ("args", "depth", "packs", "question"),
    [
        (("how", "do", "tides", "work"), "quick", (), "how do tides work"),
        (("quick", "tides"), "quick", (), "tides"),
        (("deep", "tides"), "deep", (), "tides"),
        (("pack:docs", "tides"), "quick", ("docs",), "tides"),
        (("deep", "pack:a", "pack:b", "tides", "quick"), "deep", ("a", "b"), "tides quick"),
        (("pack:a", "pack:a", "tides"), "quick", ("a",), "tides"),
        (("pack:", "tides"), "quick", (), "pack: tides"),
    ],
)
def test_the_command_words(args, depth, packs, question):
    parsed = intent.parse_research(args)
    assert (parsed.depth, parsed.packs, parsed.question) == (depth, packs, question)


def test_research_routes_as_a_command_and_never_by_fuzzy_match():
    routed = intent.route("/research deep pack:docs why?", None, open_question=None)
    assert (routed.kind, routed.name, routed.args) == ("command", "research", ("deep", "pack:docs", "why?"))
    assert intent.route("Researching a better ledger app", None, open_question=None).kind == "free"


def test_the_command_starts_a_quick_job_and_one_status_message(conn, started, created):
    record = _start(conn)

    assert created == [{"question": "how do heat pumps work?", "depth": "quick", "packs": [], "idea_id": None}]
    job = jobs.load(record["job_id"])
    assert (job.depth, job.question) == ("quick", "how do heat pumps work?")
    assert started == [job.id]
    rows = _outbox(conn, "message")
    assert len(rows) == 1 and rows[0]["text"].startswith("Researching (quick)")


def test_deep_and_pack_words_reach_jobs_create(conn, started, created):
    _start(conn, "research deep pack:docs pack:law is it legal?")
    assert created[0]["depth"] == "deep"
    assert created[0]["packs"] == ["docs", "law"]
    assert created[0]["question"] == "is it legal?"


def test_research_without_a_question_asks_for_one(conn, started, created):
    bot.handle(conn, _message("research quick"))
    assert [r["text"] for r in _outbox(conn)] == ["research needs a question."]
    assert started == []


def test_help_lists_research(conn):
    assert "research: Research a question." in bot.help_text(conn)


# -- the edited status message -------------------------------------------------


def test_the_status_message_is_edited_at_most_every_ten_seconds(conn, started):
    record = _start(conn)
    base = datetime.fromtimestamp(record["edited"])
    outbox_id = record["outbox_id"]

    def shown():
        return conn.execute("SELECT text FROM outbox WHERE id = ?", (outbox_id,)).fetchone()["text"]

    def step(state, seconds):
        job = jobs.load(record["job_id"])
        job.state = state
        jobs.save(job)
        bot.research_tick(conn, now=base + timedelta(seconds=seconds))
        return shown()

    first = shown()
    assert step("running", 5) == first
    running = step("running", 10)
    assert running != first and "State: running" in running
    assert step("writing", 12) == running
    assert step("writing", 19) == running
    assert "State: writing" in step("writing", 20)
    assert len(_outbox(conn, "message")) == 1


# -- the end -------------------------------------------------------------------


def test_the_end_sends_the_reply_the_documents_and_three_buttons(conn, started):
    record = _start(conn)
    job = _finish(record["job_id"])

    bot.research_tick(conn, now=datetime.now())

    messages = _outbox(conn, "message")
    reply = messages[-1]
    assert reply["text"] == report.chat_text((job.path / "report.md").read_text(encoding="utf-8"))
    assert "Heat moves. [1]" in reply["text"] and "https://x.test/a" in reply["text"]
    assert _labels(reply) == ["Ask about it", "Brainstorm it", "Deeper"]
    assert all(len(label) < 14 for label in _labels(reply))
    assert [r["document_path"] for r in _outbox(conn, "document")] == [
        str(job.path / "report.md"), str(job.path / "report.pdf"),
    ]
    assert _record(conn)["state"] == "done"
    count = len(_outbox(conn))
    bot.research_tick(conn, now=datetime.now())
    assert len(_outbox(conn)) == count


def test_a_missing_pdf_is_just_not_sent(conn, started):
    record = _start(conn)
    job = _finish(record["job_id"])
    (job.path / "report.pdf").unlink()
    bot.research_tick(conn, now=datetime.now())
    assert [r["document_path"] for r in _outbox(conn, "document")] == [str(job.path / "report.md")]


def test_ask_about_it_takes_the_next_message_as_the_follow_up(conn, started):
    record = _start(conn)
    _finish(record["job_id"])
    bot.research_tick(conn, now=datetime.now())
    reply = _outbox(conn, "message")[-1]

    bot.handle(conn, _press(_button(reply, "Ask about it")))
    assert _outbox(conn, "message")[-1]["text"] == "What do you want to ask about it?"
    assert bot._open_for(conn, CHAT)["kind"] == "research_ask"

    bot.handle(conn, _message("which source says so?", update_id=3, message_id=7))
    row = conn.execute("SELECT * FROM requests ORDER BY id DESC").fetchone()
    assert (row["action"], row["state"]) == ("research", "queued")
    assert json.loads(row["args_json"]) == {
        "job_id": record["job_id"], "question": "which source says so?",
    }
    assert bot._open_for(conn, CHAT) is None


def test_the_follow_up_request_answers_in_chat(conn, started, monkeypatch):
    record = _start(conn)
    _finish(record["job_id"])
    created = requests.create(
        conn, channel="telegram", actor=str(CHAT), chat_id=CHAT, action="research",
        args={"job_id": record["job_id"], "question": "why?"}, proposed_by="keyword",
    )
    monkeypatch.setattr(followup, "ask", lambda job_id, question: f"Because {question} [1]")
    monkeypatch.setattr(bot.telegram, "token_get", lambda **_kw: None)
    conn.execute("UPDATE requests SET state = 'running' WHERE id = ?", (created.id,))
    row = conn.execute("SELECT * FROM requests WHERE id = ?", (created.id,)).fetchone()

    assert worker._run_research_request(conn, row) == 0
    assert _outbox(conn, "message")[-1]["text"] == "Because why? [1]"

    def refuse(job_id, question):
        raise ValueError("This job has no report to ask about yet.")

    monkeypatch.setattr(followup, "ask", refuse)
    again = requests.create(
        conn, channel="telegram", actor=str(CHAT), chat_id=CHAT, action="research",
        args={"job_id": record["job_id"], "question": "why?"}, proposed_by="keyword",
    )
    conn.execute("UPDATE requests SET state = 'running' WHERE id = ?", (again.id,))
    row = conn.execute("SELECT * FROM requests WHERE id = ?", (again.id,)).fetchone()
    assert worker._run_research_request(conn, row) == 1
    assert _outbox(conn, "message")[-1]["text"] == (
        "Research failed: This job has no report to ask about yet."
    )


def test_brainstorm_it_captures_an_idea_links_the_job_and_opens_the_card(conn, started, monkeypatch):
    conn.execute("INSERT INTO kv (key, value) VALUES ('default_agents', ?)", (json.dumps(["claude"]),))
    monkeypatch.setattr(bot.capabilities, "can_run_unattended", lambda name: name == "claude")
    record = _start(conn)
    _finish(record["job_id"])
    bot.research_tick(conn, now=datetime.now())
    reply = _outbox(conn, "message")[-1]

    bot.handle(conn, _press(_button(reply, "Brainstorm it")))

    idea = store.list_ideas(conn)[0]
    assert idea.original_text == "how do heat pumps work?"
    assert jobs.load(record["job_id"]).idea_id == idea.id
    assert store.get(conn, idea.id).status == "brainstorm_configuring"
    assert "Start brainstorm will use" in _outbox(conn, "message")[-1]["text"]
    assert jobs.for_idea(idea.id).id == record["job_id"]


def test_deeper_starts_a_standard_job_on_the_same_question(conn, started, created):
    record = _start(conn, "research quick pack:docs what is a heat pump?")
    _finish(record["job_id"])
    bot.research_tick(conn, now=datetime.now())
    reply = _outbox(conn, "message")[-1]

    bot.handle(conn, _press(_button(reply, "Deeper")))

    assert created[-1]["depth"] == "standard"
    assert created[-1]["question"] == "what is a heat pump?"
    assert created[-1]["packs"] == ["docs"]
    assert len(started) == 2 and started[1] != started[0]
    assert jobs.load(started[1]).depth == "standard"


def test_an_old_research_button_is_out_of_date(conn, started):
    bot.handle(conn, _press("rs_deeper:99:0"))
    assert _outbox(conn)[-1]["text"] == bot.OUT_OF_DATE


# -- the idea card -------------------------------------------------------------


def test_the_idea_card_research_button_starts_a_quick_job_for_the_idea(conn, started, created):
    bot.handle(conn, _message("idea: A quiet ledger for receipts"))
    idea = store.list_ideas(conn)[0]
    card = _outbox(conn, "message")[0]
    assert _labels(card) == ["Brainstorm", "Research", "Quick score", "Cancel"]
    assert json.loads(card["buttons_json"])[0][1]["text"] == "Research"

    bot.handle(conn, _press(_button(card, "Research")))

    assert created == [{
        "question": "A quiet ledger for receipts", "depth": "quick", "packs": [], "idea_id": idea.id,
    }]
    assert jobs.load(started[0]).idea_id == idea.id
    bot.handle(conn, _press(_button(card, "Research"), update_id=3))
    assert _outbox(conn, "message")[-1]["text"] == "Already researching."
    assert len(started) == 1


def test_the_idea_card_shows_researched_when_a_job_is_done(conn, started):
    bot.handle(conn, _message("idea: A quiet ledger for receipts"))
    idea = store.list_ideas(conn)[0]
    card = _outbox(conn, "message")[0]
    bot.handle(conn, _press(_button(card, "Research")))
    _finish(started[0])
    bot.research_tick(conn, now=datetime.now())

    keyboard = bot._keyboard(bot.buttons_for("captured"), idea.id, idea.revision)
    labels = [c["text"] for line in keyboard for c in line]
    assert labels == ["Brainstorm", "Researched", "Quick score", "Cancel"]
    assert bot._keyboard(bot.buttons_for("scored"), idea.id, idea.revision)[0][1]["text"] == "Researched"

    before = len(_outbox(conn, "document"))
    bot.handle(conn, _press(card_data(keyboard), update_id=4))
    assert len(_outbox(conn, "document")) == before + 2


def card_data(keyboard):
    return keyboard[0][1]["callback_data"]


def test_the_idea_research_button_refuses_a_busy_idea(conn, started):
    bot.handle(conn, _message("idea: A quiet ledger for receipts"))
    idea = store.list_ideas(conn)[0]
    conn.execute("UPDATE ideas SET status = 'dropped' WHERE id = ?", (idea.id,))
    bot.handle(conn, _press(f"research:{idea.id}:{store.get(conn, idea.id).revision}"))
    assert _outbox(conn)[-1]["text"] == "This idea can't be researched from dropped."
    assert started == []


# -- failure -------------------------------------------------------------------


def test_a_failed_job_replies_with_the_reason_and_try_again(conn, started, created):
    record = _start(conn)
    job = jobs.load(record["job_id"])
    job.state, job.error = "failed", "No agent can search the web here."
    jobs.save(job)

    bot.research_tick(conn, now=datetime.now())

    reply = _outbox(conn, "message")[-1]
    assert reply["text"] == "Research failed: No agent can search the web here."
    assert _labels(reply) == ["Try again"]
    assert _record(conn)["state"] == "failed"

    bot.handle(conn, _press(_button(reply, "Try again")))
    assert created[-1]["question"] == "how do heat pumps work?"
    assert created[-1]["depth"] == "quick"
    assert len(started) == 2


def test_a_job_that_cannot_be_created_fails_the_same_way(conn, started):
    bot.handle(conn, _message("research hi"))
    reply = _outbox(conn, "message")[-1]
    assert reply["text"].startswith("Research failed: The question must be")
    assert _labels(reply) == ["Try again"]
    assert started == []


def test_a_child_that_died_fails_the_research(conn, started):
    record = _start(conn)
    job = jobs.load(record["job_id"])
    job.state, job.pid = "running", 4242
    jobs.save(job)

    bot.research_tick(conn, now=datetime.now(), pid_alive=lambda pid: False)

    assert _outbox(conn, "message")[-1]["text"] == "Research failed: the research stopped"


def test_a_watched_job_keeps_the_tick_polling_until_it_ends(conn, started):
    assert worker._job_live(conn) is False
    record = _start(conn)
    assert worker._job_live(conn) is True
    _finish(record["job_id"])
    bot.research_tick(conn, now=datetime.now())
    assert worker._job_live(conn) is False


def test_help_explains_plain_messages(conn):
    assert (
        'Just write what you want. Start with "idea:" to save an idea, or "?" to ask a question.'
        in bot.help_text(conn)
    )
