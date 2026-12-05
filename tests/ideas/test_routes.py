from datetime import datetime, timedelta, timezone

import pytest

from whyline import cli
from whyline.ideas import bot, router, store, turn

CHAT = 11


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("WHYLINE_IDEAS_HOME", str(tmp_path / "ideas"))
    return store.connect()


def _queue(conn, update_id, text="what time is it"):
    conn.execute(
        "INSERT INTO inbound (update_id, chat_id, at, kind, text, message_id) "
        "VALUES (?, ?, ?, 'message', ?, ?)",
        (update_id, CHAT, "2026-10-20T10:00:00Z", text, update_id + 100),
    )
    bot.handle(conn, conn.execute("SELECT * FROM inbound WHERE update_id = ?", (update_id,)).fetchone())
    return conn.execute("SELECT * FROM turns WHERE update_id = ?", (update_id,)).fetchone()


def _row(conn, text="hello", route="question"):
    router.record(
        conn, text, router.Routed(route=route, agent="claude", confidence=0.9),
        chat_id=CHAT, turn_id=None, seconds=1.234,
    )
    return router.history(conn)[0]


def test_one_row_per_turn(conn, monkeypatch):
    monkeypatch.setattr(
        router, "decide",
        lambda *a, **k: router.Routed(route="question", reply="noon", agent="claude", confidence=0.9),
    )
    made = _queue(conn, 1, "x" * 400)
    assert turn.run(made["id"], conn=conn, flush=lambda c: None) == 0
    rows = router.history(conn)
    assert len(rows) == 1
    assert rows[0]["route"] == "question"
    assert rows[0]["agent"] == "claude"
    assert rows[0]["turn_id"] == made["id"]
    assert len(rows[0]["text"]) == 300


def test_rows_older_than_30_days_go_when_a_row_is_written(conn):
    old = (datetime.now(timezone.utc) - timedelta(days=31)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    conn.execute(
        "INSERT INTO routes (text, route, created) VALUES ('old', 'idea', ?)", (old,)
    )
    _row(conn, "new")
    assert [r["text"] for r in router.history(conn)] == ["new"]


def test_route_command_does_not_record_or_act(conn, monkeypatch, capsys):
    monkeypatch.setattr(
        router, "decide",
        lambda *a, **k: router.Routed(route="idea", agent="grok", confidence=0.8),
    )
    assert cli.main(["idea", "route", "buy milk"]) == 0
    out = capsys.readouterr().out
    assert "route: idea" in out and "grok" in out and "0.80" in out
    assert router.history(conn) == []
    assert store.list_ideas(conn) == []
    assert router.examples(conn) == []


def test_refile_idea_captures_and_teaches(conn):
    row = _row(conn, "call mum")
    router.refile(conn, row["id"], "idea")
    assert router.examples(conn) == [("call mum", "idea")]
    assert [i.original_text for i in store.list_ideas(conn)] == ["call mum"]


def test_refile_refuses_other_routes(conn):
    row = _row(conn)
    for bad in ("chat", "unclear", "brainstorm", "nope"):
        with pytest.raises(router.RefileError):
            router.refile(conn, row["id"], bad)
    assert router.examples(conn) == []


def test_cli_routes_lists_and_refiles(conn, capsys):
    row = _row(conn, "what is up")
    assert cli.main(["idea", "routes"]) == 0
    assert "what is up" in capsys.readouterr().out
    assert cli.main(["idea", "routes", "refile", str(row["id"]), "task"]) == 0
    assert router.examples(conn) == [("what is up", "task")]
    assert cli.main(["idea", "routes", "refile", str(row["id"]), "chat"]) == 1
