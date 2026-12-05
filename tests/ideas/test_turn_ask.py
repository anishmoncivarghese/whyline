import json

import pytest

from whyline.ideas import bot, router, store, turn

CHAT = 11


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("WHYLINE_IDEAS_HOME", str(tmp_path / "ideas"))
    return store.connect()


def _inbound(conn, update_id, text):
    conn.execute(
        "INSERT INTO inbound (update_id, chat_id, at, kind, text, message_id) "
        "VALUES (?, ?, ?, 'message', ?, ?)",
        (update_id, CHAT, "2026-10-20T10:00:00Z", text, update_id + 100),
    )
    return conn.execute(
        "SELECT * FROM inbound WHERE update_id = ?", (update_id,)
    ).fetchone()


def _decide(monkeypatch, routed, seen=None):
    def decide(conn_, prompt, **kwargs):
        if seen is not None:
            seen.append(prompt)
        return routed

    monkeypatch.setattr(router, "decide", decide)


def _unclear(monkeypatch):
    _decide(monkeypatch, router.Routed(route="unclear", agent="claude"))


def _buttons(conn):
    reply = conn.execute(
        "SELECT * FROM outbox WHERE buttons_json LIKE '%turn:ask:%' ORDER BY id DESC"
    ).fetchone()
    cells = {
        b["text"]: b["callback_data"]
        for row in json.loads(reply["buttons_json"])
        for b in row
    }
    return reply, cells


def _tap(conn, data, update_id):
    conn.execute(
        "INSERT INTO inbound (update_id, chat_id, at, kind, callback_data) "
        "VALUES (?, ?, '2026-10-20T10:00:00Z', 'callback_query', ?)",
        (update_id, CHAT, data),
    )
    bot.handle(
        conn,
        conn.execute("SELECT * FROM inbound WHERE update_id = ?", (update_id,)).fetchone(),
    )


def _ask(conn, monkeypatch, text="hmm that thing\nsecond line"):
    _unclear(monkeypatch)
    bot.handle(conn, _inbound(conn, 1, text))
    made = conn.execute("SELECT * FROM turns").fetchone()
    assert turn.run(made["id"], conn=conn, flush=lambda _c: 0) == 0
    return _buttons(conn)


def _run_queued(conn):
    queued = conn.execute("SELECT * FROM turns WHERE state = 'queued'").fetchone()
    assert turn.run(queued["id"], conn=conn, flush=lambda _c: 0) == 0


def _last_text(conn):
    return conn.execute("SELECT text FROM outbox ORDER BY id DESC").fetchone()[0]


def test_unclear_asks_and_waits(conn, monkeypatch):
    reply, cells = _ask(conn, monkeypatch)
    assert reply["text"] == "What should I do with this?\n\nhmm that thing"
    assert list(cells) == ["Save as idea", "Do it", "Just answer"]
    assert all(len(d.encode()) <= bot.CALLBACK_DATA_LIMIT for d in cells.values())
    assert store.list_ideas(conn) == []
    assert conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0
    assert router.examples(conn) == []


def test_save_as_idea_captures_and_teaches(conn, monkeypatch):
    _, cells = _ask(conn, monkeypatch)
    _tap(conn, cells["Save as idea"], 2)
    (idea,) = store.list_ideas(conn)
    assert idea.original_text.startswith("hmm that thing")
    assert router.examples(conn) == [("hmm that thing\nsecond line", "idea")]


def test_just_answer_replies_and_teaches(conn, monkeypatch):
    _, cells = _ask(conn, monkeypatch)
    _tap(conn, cells["Just answer"], 2)
    seen = []
    _decide(
        monkeypatch,
        router.Routed(route="question", confidence=0.9, reply="Noon.", agent="claude"),
        seen,
    )
    _run_queued(conn)
    assert "the user says this is a question" in seen[0]
    assert _last_text(conn) == "Noon."
    assert router.examples(conn)[0][1] == "question"


def test_do_it_still_unclear_says_so_and_teaches_nothing(conn, monkeypatch):
    _, cells = _ask(conn, monkeypatch)
    _tap(conn, cells["Do it"], 2)
    seen = []
    _decide(monkeypatch, router.Routed(route="unclear", agent="claude"), seen)
    _run_queued(conn)
    assert "the user says this is a task" in seen[0]
    assert _last_text(conn) == "I couldn't turn that into something I can do. Try: help"
    assert router.examples(conn) == []


def test_a_stale_or_repeated_tap_is_out_of_date(conn, monkeypatch):
    _, cells = _ask(conn, monkeypatch)
    _tap(conn, cells["Save as idea"], 2)
    _tap(conn, cells["Do it"], 3)
    assert _last_text(conn) == "This card is out of date."
    assert len(store.list_ideas(conn)) == 1
    assert conn.execute("SELECT COUNT(*) FROM turns WHERE state = 'queued'").fetchone()[0] == 0


def test_examples_keep_the_newest_twenty_and_cut_text(conn):
    for i in range(25):
        router.add_example(conn, f"m{i}" + "x" * 400, "idea")
    found = router.examples(conn)
    assert len(found) == 20
    assert found[0][0].startswith("m24") and found[-1][0].startswith("m5")
    assert all(len(text) <= 300 for text, _ in found)
    assert conn.execute("SELECT COUNT(*) FROM route_examples").fetchone()[0] == 20


def test_examples_appear_in_the_next_prompt(conn, monkeypatch):
    router.add_example(conn, "buy milk maybe", "idea")
    seen = []
    _decide(monkeypatch, router.Routed(route="idea", confidence=0.9, agent="claude"), seen)
    bot.handle(conn, _inbound(conn, 5, "something"))
    made = conn.execute("SELECT * FROM turns").fetchone()
    turn.run(made["id"], conn=conn, flush=lambda _c: 0)
    assert "idea: buy milk maybe" in seen[0]


def test_do_it_that_becomes_a_task_is_handled_and_taught(conn, monkeypatch):
    _, cells = _ask(conn, monkeypatch)
    _tap(conn, cells["Do it"], 2)
    seen = []
    _decide(
        monkeypatch,
        router.Routed(route="task", confidence=0.9, action="status", agent="claude"),
        seen,
    )
    _run_queued(conn)
    assert "the user says this is a task" in seen[0]
    assert _last_text(conn) != "I couldn't turn that into something I can do. Try: help"
    assert router.examples(conn) == [("hmm that thing\nsecond line", "task")]
