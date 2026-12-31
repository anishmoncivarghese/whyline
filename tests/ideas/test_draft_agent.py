"""DRF-5: `new agent <description>` from Telegram, pending drafts, and worker."""

from __future__ import annotations

import json
import os
import stat
import time
from pathlib import Path

import pytest

from whyline.agents import definitions as d, draft as agent_draft
from whyline.ideas import actions, bot, intent, store, worker


@pytest.fixture
def env(tmp_path, monkeypatch):
    ideas_home = tmp_path / "ideas"
    agents_home = tmp_path / "agents"
    monkeypatch.setenv("WHYLINE_IDEAS_HOME", str(ideas_home))
    monkeypatch.setenv("WHYLINE_AGENTS_HOME", str(agents_home))
    conn = store.connect()
    try:
        yield conn, ideas_home, agents_home
    finally:
        conn.close()


def _sample_draft(
    name: str = "morning-brief",
    *,
    missing: tuple[str, ...] = ("No calendar tool is connected.",),
) -> agent_draft.Draft:
    defn = d.AgentDef(
        name=name,
        kind="personal",
        path=Path(f"/tmp/{name}.toml"),
        root=None,
        instructions="1. Read unread emails.\n2. Summarise them.",
        runner="claude",
        description="Summarise unread emails every morning",
        starters=("Summarise today's inbox",),
        skills=("whyline:email-triage",),
        knowledge=("pack:inbox-rules",),
        tools={"gmail.list_messages": "allowed", "gmail.send_email": "ask"},
        trigger=d.Trigger(kind="daily", at="08:00"),
    )
    return agent_draft.Draft(
        defn=defn,
        missing=missing,
        drafted=("name", "description", "instructions", "trigger"),
        notes=(),
        delivery="telegram: 12345",
    )


def _inbound(chat_id: int, text: str = "", callback_data: str | None = None) -> dict:
    return {
        "id": 1,
        "chat_id": chat_id,
        "text": text,
        "callback_data": callback_data,
        "handled": 0,
    }


def test_intent_routes_new_agent_command():
    routed = intent.route("new agent summarise my unread emails", None, open_question=None)
    assert routed.kind == "command"
    assert routed.name == "new"
    assert routed.args == ("agent", "summarise my unread emails")

    slash = intent.route("/new agent daily digest", None, open_question=None)
    assert slash.kind == "command"
    assert slash.name == "new"
    assert slash.args == ("agent", "daily digest")

    empty = intent.route("new agent", None, open_question=None)
    assert empty.kind == "command"
    assert empty.name == "new"
    assert empty.args == ("agent",)

    plain_new = intent.route("new", None, open_question=None)
    assert plain_new.kind == "command"
    assert plain_new.name == "new"
    assert plain_new.args == ()

    prose = intent.route("new feature idea for the app", None, open_question=None)
    assert prose.kind == "free"


def test_draft_agent_registered():
    spec = actions.REGISTRY["draft_agent"]
    assert spec.verb == "new agent"
    assert spec.writes is False
    assert spec.cost == "turn"
    assert spec.default_approval == "none"
    assert spec.min_approval == "none"


def test_format_draft_summary_includes_all_sections():
    summary = bot.format_draft_summary(_sample_draft())
    assert "morning-brief" in summary
    assert "Summarise unread emails every morning" in summary
    assert "08:00" in summary
    assert "telegram: 12345" in summary
    assert "whyline:email-triage" in summary
    assert "gmail.list_messages" in summary
    assert "gmail.send_email (asks first)" in summary
    assert "pack:inbox-rules" in summary
    assert "What's missing:" in summary
    assert "No calendar tool is connected." in summary

    no_missing = bot.format_draft_summary(_sample_draft(missing=()))
    assert "What's missing" not in no_missing


def test_bot_queues_draft_request_and_answers_working(env, monkeypatch):
    conn, ideas_home, agents_home = env
    called = []
    monkeypatch.setattr(agent_draft, "create", lambda *a, **kw: called.append((a, kw)))

    bot.handle(conn, _inbound(42, "new agent summarise my emails"))

    assert called == []
    req = conn.execute("SELECT * FROM requests").fetchone()
    assert req is not None
    assert req["action"] == "draft_agent"
    assert req["state"] == "queued"
    assert json.loads(req["args_json"]) == {"description": "summarise my emails"}

    out = conn.execute("SELECT text FROM outbox").fetchall()
    assert [row["text"] for row in out] == ["Working on it…"]
    assert not list(agents_home.rglob("*.toml")) if agents_home.exists() else True


def test_worker_runs_draft_saves_pending_0600_and_writes_no_agent(env, monkeypatch):
    conn, ideas_home, agents_home = env
    monkeypatch.setattr(agent_draft, "create", lambda desc, kind="personal", **kw: _sample_draft())
    monkeypatch.setattr(worker, "_flush", lambda _conn: None)

    bot.handle(conn, _inbound(42, "new agent summarise my emails"))
    req = conn.execute("SELECT id FROM requests").fetchone()
    conn.execute("UPDATE requests SET state = 'running' WHERE id = ?", (req["id"],))
    conn.commit()

    rc = worker.request(int(req["id"]))
    assert rc == 0

    # Pending draft file written with 0600 under drafts/
    draft_files = list((ideas_home / "drafts").glob("*.json"))
    assert len(draft_files) == 1
    if os.name != "nt":  # Windows has no owner-only file mode
        assert stat.S_IMODE(draft_files[0].stat().st_mode) == 0o600

    # No agent file written from Telegram
    assert not list(agents_home.rglob("*.toml")) if agents_home.exists() else True

    # Outbox has summary + Open in console & Discard buttons
    out = conn.execute("SELECT text, buttons_json FROM outbox ORDER BY id").fetchall()
    assert len(out) == 2
    summary_text = out[1]["text"]
    assert "morning-brief" in summary_text
    assert "gmail.send_email (asks first)" in summary_text
    assert "What's missing:" in summary_text
    buttons = json.loads(out[1]["buttons_json"])
    assert buttons[0][0]["text"] == "Open in console"
    assert buttons[0][1]["text"] == "Discard"

    # Tapping Discard removes the pending draft file
    discard_cb = buttons[0][1]["callback_data"]
    bot.handle(conn, _inbound(42, "", callback_data=discard_cb))
    assert list((ideas_home / "drafts").glob("*.json")) == []
    last_out = conn.execute("SELECT text FROM outbox ORDER BY id DESC LIMIT 1").fetchone()
    assert last_out["text"] == "Draft discarded."


def test_pending_drafts_capped_at_ten(env):
    _conn, ideas_home, _agents_home = env
    saved_ids = []
    for i in range(12):
        draft_id, path = bot.save_pending_draft(_sample_draft(name=f"agent-{i}"))
        # Give deterministic increasing mtimes so oldest are unambiguous
        ts = 1_700_000_000 + i
        os.utime(path, (ts, ts))
        saved_ids.append(draft_id)

    remaining = sorted(p.stem for p in (ideas_home / "drafts").glob("*.json"))
    assert len(remaining) == 10
    assert saved_ids[0] not in remaining
    assert saved_ids[1] not in remaining
    for kept in saved_ids[2:]:
        assert kept in remaining
