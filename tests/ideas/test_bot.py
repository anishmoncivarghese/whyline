"""Cards, buttons, and the retrying outbox."""

import json
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from whyline.agents import telegram
from whyline.ideas import (
    actions,
    analyse,
    assistant,
    bot,
    brainstorm,
    documents,
    paths,
    report,
    requests,
    setup,
    store,
    telegram_in,
    worker,
)
from whyline_relay.agents import AgentCancelled

CHAT = 11
TOKEN = "123:secret"


@pytest.fixture
def ideas_home(tmp_path, monkeypatch):
    home = tmp_path / "ideas"
    monkeypatch.setenv("WHYLINE_IDEAS_HOME", str(home))
    return home


@pytest.fixture
def conn(ideas_home):
    return store.connect()


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setattr(telegram, "token_get", lambda **_kwargs: TOKEN)
    return TOKEN


HINT = "Enable {agent} in Settings or choose another provider."


@pytest.fixture(autouse=True)
def _isolate_global_account(monkeypatch, tmp_path):
    from whyline import account

    home = tmp_path / "whyline-account"
    home.mkdir()
    monkeypatch.setattr(account.paths, "global_whyline_dir", lambda: home)


def _set_enabled(enabled):
    from whyline import account

    account.save_global({
        name: {"enabled": name in set(enabled), "available": True}
        for name in account.AGENT_ORDER
    })


def _http(calls, *, fail=False):
    def http(method, token, fields, files):
        calls.append((method, fields, files))
        if fail:
            raise OSError("down")
        return {"ok": True, "result": {"message_id": 1}}

    return http


def _message(text, *, update_id=1, message_id=5):
    return {
        "update_id": update_id,
        "chat_id": CHAT,
        "message_id": message_id,
        "text": text,
        "callback_data": None,
        "callback_id": None,
        "kind": "message",
        "handled": 0,
    }


def _router_unclear_first(run_fn):
    """Answer the router's prompt with ``unclear`` unless ``run_fn`` gave a route.

    Older tests script ``run_fn`` with an assistant proposal. The router asks
    first, finds no route in it, and the turn falls back to ``propose``.
    """
    unclear = SimpleNamespace(
        exit_code=0,
        output='```inbox-proposal\n{"route":"unclear","confidence":0}\n```',
    )

    def wrapped(command, prompt, *args, **kwargs):
        if str(prompt).startswith("Decide where one chat message goes"):
            got = run_fn(command, prompt, *args, **kwargs)
            return got if '"route"' in str(getattr(got, "output", "")) else unclear
        return run_fn(command, prompt, *args, **kwargs)

    return wrapped


def _handle_free(conn, message, *, run_fn=None):
    """``bot.handle`` then the detached turn, run in-process.

    Free text only queues a turn; the worker starts ``idea turn`` for it.
    """
    from whyline.ideas import turn

    if run_fn is not None:
        run_fn = _router_unclear_first(run_fn)
    conn.execute(
        "INSERT OR IGNORE INTO inbound (update_id, chat_id, at, kind, text, "
        "message_id) VALUES (?, ?, ?, ?, ?, ?)",
        (
            message["update_id"],
            message["chat_id"],
            "2026-10-20T10:00:00Z",
            message.get("kind", "message"),
            message.get("text", ""),
            message.get("message_id"),
        ),
    )
    bot.handle(conn, message, run_fn=run_fn)
    for row in conn.execute(
        "SELECT id FROM turns WHERE state = 'queued' ORDER BY id"
    ).fetchall():
        turn.run(row["id"], run_fn=run_fn, conn=conn)

def _press(data, callback_id, *, update_id=2):
    return {
        "update_id": update_id,
        "chat_id": CHAT,
        "message_id": 5,
        "text": "",
        "callback_data": data,
        "callback_id": callback_id,
        "kind": "callback_query",
        "handled": 0,
    }


def _outbox(conn, kind=None):
    if kind is None:
        return conn.execute("SELECT * FROM outbox ORDER BY id").fetchall()
    return conn.execute(
        "SELECT * FROM outbox WHERE kind = ? ORDER BY id", (kind,)
    ).fetchall()


def _jobs(conn):
    found = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'jobs'"
    ).fetchone()
    if found is None:
        return []
    return conn.execute("SELECT * FROM jobs ORDER BY id").fetchall()


def _allow_claude(conn, monkeypatch):
    conn.execute(
        "INSERT INTO kv (key, value) VALUES ('default_agents', ?)",
        (json.dumps(["claude"]),),
    )
    monkeypatch.setattr(
        bot.capabilities, "can_run_unattended", lambda name: name == "claude"
    )


def _button(row, label):
    keyboard = json.loads(row["buttons_json"])
    for line in keyboard:
        for cell in line:
            if cell["text"] == label:
                return cell
    raise AssertionError(f"no button {label}")


def _capture(conn):
    bot.handle(conn, _message("idea:   A quiet ledger  \nfor receipts"))
    return store.list_ideas(conn)[0]


def test_a_message_produces_one_idea_and_a_card_with_brainstorm_first(conn, token):
    calls = []
    idea = _capture(conn)

    assert idea.source == "telegram"
    assert idea.source_ref == f"{CHAT}:5"
    assert [item.id for item in store.list_ideas(conn)] == [idea.id]
    cards = _outbox(conn, "message")
    assert len(cards) == 1
    assert cards[0]["text"] == "A quiet ledger"
    keyboard = json.loads(cards[0]["buttons_json"])
    assert keyboard[0][0]["text"] == "Brainstorm"
    assert keyboard[0][0]["callback_data"] == f"brainstorm:{idea.id}:0"
    labels = [cell["text"] for row in keyboard for cell in row]
    assert labels == ["Brainstorm", "Research", "Quick score", "Cancel"]

    assert bot.flush_outbox(conn, http=_http(calls)) == 1
    assert calls[0][0] == "sendMessage"
    assert calls[0][1]["text"] == "A quiet ledger"
    sent = calls[0][1]["reply_markup"]["inline_keyboard"]
    assert sent[0][0]["text"] == "Brainstorm"
    assert bot.flush_outbox(conn, http=_http(calls)) == 0
    assert len(calls) == 1


def test_pressing_quick_score_twice_queues_one_job(conn, token, monkeypatch):
    _allow_claude(conn, monkeypatch)
    idea = _capture(conn)
    data = _button(_outbox(conn, "message")[0], "Quick score")["callback_data"]

    bot.handle(conn, _press(data, "cb-1", update_id=2))
    bot.handle(conn, _press(data, "cb-2", update_id=3))

    jobs = _jobs(conn)
    assert len(jobs) == 1
    assert jobs[0]["idea_id"] == idea.id
    assert jobs[0]["kind"] == "score"
    assert jobs[0]["state"] == "queued"
    texts = [row["text"] for row in _outbox(conn, "message")]
    started = (
        "Quick score started with claude. "
        "Usually 2-5 minutes; I'll message you when it's done."
    )
    assert texts.count(started) == 1
    again = store.get(conn, idea.id)
    assert again.status == "captured"
    assert again.revision == 0


def test_a_stale_button_changes_nothing(conn, token):
    idea = _capture(conn)
    data = _button(_outbox(conn, "message")[0], "Quick score")["callback_data"]
    action, idea_s, revision = data.split(":")
    stale = f"{action}:{idea_s}:{int(revision) + 1}"
    before = (
        idea.status,
        idea.revision,
        idea.original_text,
        len(_jobs(conn)),
    )

    bot.handle(conn, _press(stale, "cb-stale"))

    after = store.get(conn, idea.id)
    assert (after.status, after.revision, after.original_text, len(_jobs(conn))) == before
    assert [row["text"] for row in _outbox(conn, "message")].count(bot.OUT_OF_DATE) == 1
    assert _outbox(conn, "callback") == []


def test_excel_sends_a_document(conn, token, monkeypatch):
    idea = _capture(conn)
    calls = []
    http = _http(calls)
    during = {}
    real_export = bot.xlsx.export

    def wrapped(db):
        during["texts"] = [
            fields.get("text")
            for method, fields, _files in calls
            if method == "sendMessage"
        ]
        return real_export(db)

    monkeypatch.setattr(bot.xlsx, "export", wrapped)
    bot.handle(conn, _press(f"excel:{idea.id}:0", "cb-xl", update_id=8), http=http)
    sent = bot.flush_outbox(conn, http=http)

    documents_sent = [
        (method, fields, files) for method, fields, files in calls if method == "sendDocument"
    ]
    assert sent >= 1
    assert len(documents_sent) == 1
    path = Path(documents_sent[0][2]["document"])
    assert path.suffix == ".xlsx"
    assert path.is_file()
    assert path == paths.workbook() or path.name.startswith("ideas-")
    assert "▶ Excel" in during["texts"]
    assert "Rebuilding your workbook…" in during["texts"]
    assert "Workbook sent ↓" not in during["texts"]
    edits = [
        fields.get("text") for method, fields, _files in calls if method == "editMessageText"
    ]
    assert "Workbook sent ↓" in edits


def test_a_report_sends_word_and_pdf_when_both_export(conn, token, monkeypatch):
    idea = _capture(conn)
    md = paths.reports_dir() / "1-v1.md"
    md.write_text("# Report\n", encoding="utf-8")
    store.add_analysis(
        conn, idea.id, agent="claude", report_path=str(md),
        usefulness=7, complexity_mvp=3, complexity_full=6,
        verdict="YES", confidence="medium",
    )
    docx = paths.documents_dir() / "1-v1.docx"
    pdf = paths.documents_dir() / "1-v1.pdf"
    seen = []

    def fake_export(md_path, **_kwargs):
        seen.append(Path(md_path))
        return documents.Exported(docx=docx, pdf=pdf, notes=[])

    monkeypatch.setattr(bot.documents, "export", fake_export)
    calls = []
    http = _http(calls)

    bot.handle(conn, _press(f"report:{idea.id}:0", "cb-rp", update_id=9), http=http)
    bot.flush_outbox(conn, http=http)

    assert seen == [md]
    sent = [files["document"] for method, _fields, files in calls if method == "sendDocument"]
    assert sent == [str(docx), str(pdf)]


def test_a_report_sends_word_with_the_note_when_pdf_is_missing(conn, token, monkeypatch):
    idea = _capture(conn)
    md = paths.reports_dir() / "1-v1.md"
    md.write_text("# Report\n", encoding="utf-8")
    store.add_analysis(conn, idea.id, agent="claude", report_path=str(md))
    docx = paths.documents_dir() / "1-v1.docx"

    def fake_export(_md_path, **_kwargs):
        return documents.Exported(docx=docx, pdf=None, notes=[documents.PDF_NOTE])

    monkeypatch.setattr(bot.documents, "export", fake_export)
    calls = []
    http = _http(calls)

    bot.handle(conn, _press(f"report:{idea.id}:0", "cb-w", update_id=10), http=http)
    bot.flush_outbox(conn, http=http)

    sent = [(fields, files) for method, fields, files in calls if method == "sendDocument"]
    assert len(sent) == 1
    assert sent[0][1]["document"] == str(docx)
    assert sent[0][0]["caption"] == documents.PDF_NOTE


def test_a_report_sends_markdown_when_both_exports_fail(conn, token, monkeypatch):
    idea = _capture(conn)
    md = paths.reports_dir() / "1-v1.md"
    md.write_text("# Report\n", encoding="utf-8")
    store.add_analysis(conn, idea.id, agent="claude", report_path=str(md))

    def fake_export(_md_path, **_kwargs):
        return documents.Exported(docx=None, pdf=None, notes=[documents.BOTH_FAILED_NOTE])

    monkeypatch.setattr(bot.documents, "export", fake_export)
    calls = []
    http = _http(calls)

    bot.handle(conn, _press(f"report:{idea.id}:0", "cb-md", update_id=11), http=http)
    bot.flush_outbox(conn, http=http)

    sent = [(fields, files) for method, fields, files in calls if method == "sendDocument"]
    assert len(sent) == 1
    assert sent[0][1]["document"] == str(md)
    assert sent[0][0]["caption"] == documents.BOTH_FAILED_NOTE


def test_a_failed_outbox_send_is_retried_later_and_not_duplicated(conn, token, monkeypatch):
    clock = {"now": "2026-10-20T12:00:00.000Z"}
    monkeypatch.setattr(bot, "_now", lambda: clock["now"])
    _capture(conn)
    calls = []
    failing = _http(calls, fail=True)

    assert bot.flush_outbox(conn, http=failing) == 0
    row = _outbox(conn, "message")[0]
    assert row["attempts"] == 1
    assert row["sent_at"] is None
    assert row["next_try_at"] == "2026-10-20T12:01:00.000Z"
    failed_calls = len(calls)

    assert bot.flush_outbox(conn, http=failing) == 0
    assert len(calls) == failed_calls

    clock["now"] = "2026-10-20T12:01:00.000Z"
    ok = _http(calls, fail=False)
    assert bot.flush_outbox(conn, http=ok) == 1
    assert _outbox(conn, "message")[0]["sent_at"] == "2026-10-20T12:01:00.000Z"
    sent_calls = len(calls)

    assert bot.flush_outbox(conn, http=ok) == 0
    assert len(calls) == sent_calls
    assert len(_outbox(conn, "message")) == 1


def test_eight_failures_give_up_with_an_event_note(conn, token, monkeypatch):
    clock = {"i": 0}

    def now():
        stamp = f"2026-01-01T{clock['i'] * 2:02d}:00:00.000Z"
        clock["i"] += 1
        return stamp

    monkeypatch.setattr(bot, "_now", now)
    idea = _capture(conn)
    calls = []
    http = _http(calls, fail=True)

    for _ in range(8):
        assert bot.flush_outbox(conn, http=http) == 0

    row = _outbox(conn, "message")[0]
    assert row["attempts"] == 8
    assert row["sent_at"] is None
    notes = conn.execute(
        "SELECT note, actor, from_status, to_status FROM events WHERE idea_id = ?",
        (idea.id,),
    ).fetchall()
    assert len(notes) == 1
    assert notes[0]["actor"] == "outbox"
    assert notes[0]["from_status"] == "captured"
    assert notes[0]["to_status"] == "captured"
    assert "gave up after 8 attempts" in notes[0]["note"]
    used = len(calls)
    assert bot.flush_outbox(conn, http=http) == 0
    assert len(calls) == used


def test_a_landed_score_sends_the_summary_and_its_buttons(conn, token):
    idea = store.add(
        conn, "A quiet ledger", source="telegram", source_ref=f"{CHAT}:5"
    )
    parsed = report.Report(
        title="Quiet ledger",
        problem="Notes get lost.",
        users="One person.",
        usefulness=7,
        complexity_mvp=3,
        complexity_full=6,
        verdict="YES",
        confidence="medium",
        existing=(
            report.Existing("Alpha", "https://a.example", "narrower"),
            report.Existing("Beta", "https://b.example", "no ledger"),
            report.Existing("Gamma", "https://c.example", "hosted"),
            report.Existing("Delta", "https://d.example", "unrelated"),
        ),
        sources=(report.Source("https://a.example", "Alpha"),),
        deploy="On this Mac.",
        risks=("Small audience.",),
        next_step="Write the capture card.",
    )
    md = paths.reports_dir() / "1-v1.md"
    md.write_text(report.render_markdown(parsed, idea.original_text), encoding="utf-8")
    store.add_analysis(
        conn, idea.id, agent="claude", report_path=str(md),
        usefulness=7, complexity_mvp=3, complexity_full=6,
        verdict="YES", confidence="medium",
    )
    conn.execute("UPDATE ideas SET title = ? WHERE id = ?", ("Quiet ledger", idea.id))

    bot.send_score(conn, idea.id)

    card = _outbox(conn, "message")[0]
    assert "Quiet ledger" in card["text"]
    assert "Usefulness: 7/9" in card["text"]
    assert "MVP complexity: 3/9" in card["text"]
    assert "Full complexity: 6/9" in card["text"]
    assert "Verdict: YES" in card["text"]
    assert "Confidence: medium" in card["text"]
    assert "- Alpha" in card["text"]
    assert "- Beta" in card["text"]
    assert "- Gamma" in card["text"]
    assert "Delta" not in card["text"]
    keyboard = json.loads(card["buttons_json"])
    assert [cell["text"] for cell in keyboard[0]] == ["Brainstorm", "Research"]
    assert all(len(line) <= 3 for line in keyboard)
    labels = [cell["text"] for line in keyboard for cell in line]
    assert labels == ["Brainstorm", "Research", "Full report", "Refine", "Excel", "Drop"]


def test_help_lists_commands_and_the_settings_template(conn, token):
    bot.handle(conn, _message("/help", message_id=9))
    text = _outbox(conn, "message")[0]["text"]
    for command in (
        "/new", "/list", "/status", "/excel", "/brainstorm",
        "/plan", "/stop", "/drop", "/help",
    ):
        assert command in text
    assert "models: claude, codex, grok" in text
    assert "passes: 1" in text
    assert "final: claude" in text
    assert "backup: codex" in text
    assert "timeout: 30" in text
    assert "plan_reviewer: codex" in text


def test_list_shows_the_ten_newest_ideas_with_status(conn, token):
    for index in range(12):
        store.add(conn, f"idea {index}", source="cli")
    bot.handle(conn, _message("/list", message_id=4))
    lines = _outbox(conn, "message")[0]["text"].splitlines()
    assert len(lines) == 10
    assert lines[0].startswith("12  captured  idea 11")
    assert lines[-1].startswith("3  captured  idea 2")
    assert all("captured" in line for line in lines)


def _latest_request(conn):
    return conn.execute("SELECT * FROM requests ORDER BY id DESC LIMIT 1").fetchone()


def test_status_agents_lists_last_run_and_pause_state_without_a_model(
    conn, token, monkeypatch,
):
    found = [
        SimpleNamespace(
            defn=SimpleNamespace(name="morning-brief"),
            status="active",
            last_outcome="succeeded",
            last_run="2026-10-25 07:00",
        ),
        SimpleNamespace(
            defn=SimpleNamespace(name="inbox-watch"),
            status="paused",
            last_outcome="failed",
            last_run="2026-10-24 09:30",
        ),
    ]
    monkeypatch.setattr(bot.service, "rows", lambda root: found if root is None else [])
    monkeypatch.setattr(
        bot.assistant,
        "propose",
        lambda *_args, **_kwargs: pytest.fail("status called the model"),
    )
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_args, **_kwargs: pytest.fail("status ran a subprocess"),
    )

    bot.handle(
        conn,
        _message("status agents"),
        run_fn=lambda *_args, **_kwargs: pytest.fail("status ran a provider"),
    )

    text = _outbox(conn, "message")[-1]["text"]
    assert "morning-brief — succeeded — 2026-10-25 07:00 — not paused" in text
    assert "inbox-watch — failed — 2026-10-24 09:30 — paused" in text
    req = _latest_request(conn)
    assert (req["action"], req["state"]) == ("status", "done")


def test_status_agent_lists_three_runs_and_only_the_reason_first_line(
    conn, token, monkeypatch,
):
    runs = [
        SimpleNamespace(
            started=f"2026-10-{day:02d}T08:15:00",
            outcome=outcome,
            reason=f"reason {day}\nprivate detail",
        )
        for day, outcome in ((26, "failed"), (25, "succeeded"), (24, "cancelled"))
    ]
    seen = []

    def history(name, root, n):
        seen.append((name, root, n))
        return runs

    monkeypatch.setattr(bot.service, "history", history)
    bot.handle(conn, _message("status morning-brief"))

    text = _outbox(conn, "message")[-1]["text"]
    assert seen == [("morning-brief", None, 3)]
    assert text.splitlines() == [
        "2026-10-26 08:15 — failed — reason 26",
        "2026-10-25 08:15 — succeeded — reason 25",
        "2026-10-24 08:15 — cancelled — reason 24",
    ]
    assert "private detail" not in text
    assert (_latest_request(conn)["action"], _latest_request(conn)["state"]) == (
        "status",
        "done",
    )


def test_status_unknown_agent_is_explicit(conn, token, monkeypatch):
    def missing(_name, _root, _n):
        raise bot.service.AgentNotFound("missing")

    monkeypatch.setattr(bot.service, "history", missing)
    bot.handle(conn, _message("status nowhere"))

    assert _outbox(conn, "message")[-1]["text"] == "No saved agent named nowhere."
    assert _latest_request(conn)["state"] == "done"


def test_status_relay_lists_only_allowed_repos_with_state_files(
    conn, token, monkeypatch, tmp_path,
):
    from whyline_relay import state as relay_state

    active = tmp_path / "active"
    idle = tmp_path / "idle"
    relay_state.path(active).parent.mkdir(parents=True)
    relay_state.path(active).write_text(
        json.dumps({
            "plan": "plans/ship.plan.md",
            "branch": "relay/ship",
            "task_id": "SHIP-2",
            "round": 1,
            "base_commit": "abc",
            "paused_reason": "waiting for approval",
            "log_path": "relay.log",
            "stage": "review",
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        bot.setup,
        "list_repos",
        lambda _conn: {"active": str(active), "idle": str(idle)},
    )

    bot.handle(conn, _message("status relay"))

    text = _outbox(conn, "message")[-1]["text"]
    assert text == (
        "active — plan: plans/ship.plan.md; task: SHIP-2; stage: review; "
        "paused: waiting for approval"
    )
    assert "idle" not in text
    assert _latest_request(conn)["state"] == "done"


def _live_status_repo(tmp_path, monkeypatch):
    from whyline_relay import state as relay_state

    active = tmp_path / "active"
    relay_state.path(active).parent.mkdir(parents=True)
    relay_state.path(active).write_text(
        json.dumps({
            "plan": "plans/ship.plan.md",
            "branch": "relay/ship",
            "task_id": "SHIP-2",
            "round": 1,
            "base_commit": "abc",
            "paused_reason": "",
            "log_path": "relay.log",
            "stage": "review",
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(bot.setup, "list_repos", lambda _c: {"active": str(active)})
    return active


_BASE_LINE = (
    "active — plan: plans/ship.plan.md; task: SHIP-2; stage: review; "
    "paused: not paused"
)


def test_status_relay_includes_live_summary_when_running(
    conn, token, monkeypatch, tmp_path
):
    from whyline.console import relay_ops

    _live_status_repo(tmp_path, monkeypatch)
    live = relay_ops.LiveStatus(
        task="SHIP-2", agent="claude", role="implementer", stage="draft",
        visit=1, round=1, max_rounds=24, started=None, position=2, total=10,
        done=1,
    )
    monkeypatch.setattr(relay_ops, "live_status", lambda _root: live)
    monkeypatch.setattr(relay_ops, "format_live", lambda _s, _n: "SHIP-2 live")

    bot.handle(conn, _message("status relay"))

    assert _outbox(conn, "message")[-1]["text"] == _BASE_LINE + " · now: SHIP-2 live"


def test_status_relay_unchanged_when_nothing_runs(conn, token, monkeypatch, tmp_path):
    from whyline.console import relay_ops

    _live_status_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(relay_ops, "live_status", lambda _root: None)

    bot.handle(conn, _message("status relay"))

    assert _outbox(conn, "message")[-1]["text"] == _BASE_LINE


def test_status_relay_unchanged_when_live_status_raises(
    conn, token, monkeypatch, tmp_path
):
    from whyline.console import relay_ops

    _live_status_repo(tmp_path, monkeypatch)

    def boom(_root):
        raise RuntimeError("bad marker")

    monkeypatch.setattr(relay_ops, "live_status", boom)

    bot.handle(conn, _message("status relay"))

    assert _outbox(conn, "message")[-1]["text"] == _BASE_LINE


def test_status_agents_truncates_to_one_telegram_message(conn, token, monkeypatch):
    found = [
        SimpleNamespace(
            defn=SimpleNamespace(name=f"agent-{index}-" + "x" * 90),
            status="active",
            last_outcome="succeeded",
            last_run="2026-10-26 08:15",
        )
        for index in range(80)
    ]
    monkeypatch.setattr(bot.service, "rows", lambda _root: found)

    bot.handle(conn, _message("status agents"))

    messages = _outbox(conn, "message")
    assert len(messages) == 1
    text = messages[0]["text"]
    assert len(text) < 4096
    suffix = text.splitlines()[-1]
    assert suffix.startswith("…and ") and suffix.endswith(" more")
    omitted = int(suffix.removeprefix("…and ").removesuffix(" more"))
    assert omitted == len(found) - (len(text.splitlines()) - 1)


def test_bare_status_keeps_idea_status_and_records_the_request(conn, token):
    idea = _capture(conn)

    bot.handle(conn, _message("status", update_id=2, message_id=6))

    card = _outbox(conn, "message")[-1]
    assert "Plan: A quiet ledger" in card["text"]
    labels = [cell["text"] for line in json.loads(card["buttons_json"]) for cell in line]
    assert labels == ["Stop", "Refresh"]
    assert store.get(conn, idea.id).status == "captured"
    req = _latest_request(conn)
    assert (req["action"], req["state"]) == ("status", "done")


def test_run_exact_saved_name_queues_and_extra_words_are_refused(
    conn, token, monkeypatch,
):
    defn = SimpleNamespace(
        name="morning-brief", agent_id="personal:morning-brief", timeout_minutes=15
    )
    monkeypatch.setattr(
        bot.service, "rows", lambda root: [SimpleNamespace(defn=defn)]
    )
    monkeypatch.setattr(bot.deliveries, "get", lambda _agent_id: None)

    bot.handle(conn, _message("run morning-brief"))

    req = _latest_request(conn)
    assert (req["action"], req["state"], req["approval"]) == (
        "run_agent", "queued", "none"
    )
    assert json.loads(req["args_json"]) == {"agent": "morning-brief"}

    bot.handle(conn, _message("run morning-brief now", update_id=2))
    req2 = _latest_request(conn)
    assert (req2["action"], req2["state"], req2["approval"]) == (
        "run_agent", "queued", "none"
    )
    assert json.loads(req2["args_json"]) == {
        "agent": "morning-brief",
        "request": "now",
    }
    assert conn.execute("SELECT count(*) FROM requests").fetchone()[0] == 2


def test_run_with_a_telegram_file_is_refused(conn, token, monkeypatch):
    defn = SimpleNamespace(
        name="nightly", agent_id="personal:nightly", timeout_minutes=15
    )
    monkeypatch.setattr(
        bot.service, "rows", lambda root: [SimpleNamespace(defn=defn)]
    )
    monkeypatch.setattr(bot.deliveries, "get", lambda _agent_id: None)
    telegram_in._ingest(
        conn,
        {
            "update_id": 1,
            "message": {
                "message_id": 5,
                "date": 1,
                "chat": {"id": CHAT, "type": "private"},
                "caption": "run nightly",
                "document": {"file_id": "attached"},
            },
        },
        {CHAT},
    )
    inbound = conn.execute(
        "SELECT * FROM inbound WHERE update_id = 1"
    ).fetchone()

    assert inbound["kind"] == "message_attachment"
    bot.handle(conn, inbound)

    assert _outbox(conn, "message")[-1]["text"] == (
        "run takes only a saved agent's name."
    )
    assert conn.execute("SELECT count(*) FROM requests").fetchone()[0] == 0


def test_run_with_a_command_delivery_needs_a_tap(conn, token, monkeypatch):
    defn = SimpleNamespace(name="nightly", agent_id="personal:nightly", timeout_minutes=15)
    monkeypatch.setattr(
        bot.service, "rows", lambda root: [SimpleNamespace(defn=defn)]
    )
    monkeypatch.setattr(
        bot.deliveries, "get", lambda _agent_id: SimpleNamespace(command="notify.sh")
    )

    bot.handle(conn, _message("run nightly"))

    req = _latest_request(conn)
    assert (req["state"], req["approval"]) == ("waiting_tap", "tap")
    assert _button(_outbox(conn, "message")[-1], "Confirm")


def test_run_unknown_saved_name_is_refused(conn, token, monkeypatch):
    monkeypatch.setattr(bot.service, "rows", lambda _root: [])

    bot.handle(conn, _message("run nowhere"))

    assert _outbox(conn, "message")[-1]["text"] == "No saved agent named nowhere."
    assert conn.execute("SELECT count(*) FROM requests").fetchone()[0] == 0


def test_ask_unknown_repo_lists_allowed_names_without_a_request(
    conn, token, monkeypatch,
):
    monkeypatch.setattr(
        bot.setup,
        "list_repos",
        lambda _conn: {"app": "/repos/app", "api": "/repos/api"},
    )

    bot.handle(conn, _message("ask nowhere what changed"))

    assert _outbox(conn, "message")[-1]["text"] == (
        "Unknown repo nowhere. Allowed repos: app, api."
    )
    assert conn.execute("SELECT count(*) FROM requests").fetchone()[0] == 0


def test_ask_single_repo_shorthand_queues_the_question(conn, token, monkeypatch):
    monkeypatch.setattr(
        bot.setup, "list_repos", lambda _conn: {"app": "/repos/app"}
    )

    bot.handle(conn, _message("ask where is config loaded"))

    req = _latest_request(conn)
    assert (req["action"], req["state"], req["approval"]) == (
        "ask_repo",
        "queued",
        "none",
    )
    assert json.loads(req["args_json"]) == {
        "repo": "app",
        "question": "where is config loaded",
    }


def test_settings_open_the_matching_confirm_card(conn, token):
    _capture(conn)
    bot.handle(conn, _message("models: claude\ntimeout: 30", update_id=6, message_id=6))
    card = _outbox(conn, "message")[-1]
    assert card["text"].startswith("Start brainstorm will use:")
    assert "To change any of these, reply with lines like:" in card["text"]
    assert "models: claude" in card["text"]
    assert "timeout: 30" in card["text"]
    labels = [cell["text"] for cell in json.loads(card["buttons_json"])[0]]
    assert labels == ["Confirm", "Edit", "Cancel"]

    bot.handle(conn, _message("models: banana", update_id=7, message_id=7))
    refusal = _outbox(conn, "message")[-1]
    assert refusal["text"] == "unknown agent banana"
    assert refusal["buttons_json"] is None


def test_refine_stores_the_reply_as_extra_context(conn, token, monkeypatch):
    _allow_claude(conn, monkeypatch)
    idea = _capture(conn)
    store.transition(
        conn, idea.id, "scoring", expected_revision=0, actor="t"
    )
    store.transition(
        conn, idea.id, "scored", expected_revision=1, actor="t"
    )
    idea = store.get(conn, idea.id)

    bot.handle(conn, _press(f"refine:{idea.id}:{idea.revision}", "cb-rf", update_id=12))
    assert "▶ Refine" in [row["text"] for row in _outbox(conn, "message")]
    assert _outbox(conn, "message")[-1]["text"] == "What should I add?"

    bot.handle(conn, _message("mention the ledger", update_id=13, message_id=13))

    updated = store.get(conn, idea.id)
    assert "mention the ledger" in updated.original_text
    notes = conn.execute(
        "SELECT note FROM events WHERE idea_id = ? AND actor = 'telegram'",
        (idea.id,),
    ).fetchall()
    assert [row["note"] for row in notes] == ["mention the ledger"]
    assert len(_jobs(conn)) == 1


def _flat(row):
    return [
        cell["text"]
        for line in json.loads(row["buttons_json"])
        for cell in line
    ]


def _button_rows(conn):
    return [
        row for row in _outbox(conn, "message")
        if row["buttons_json"]
    ]


def test_quick_score_buttons_are_brainstorm_and_cancel(conn, token, monkeypatch):
    _allow_claude(conn, monkeypatch)
    idea = _capture(conn)
    data = _button(_outbox(conn, "message")[0], "Quick score")["callback_data"]

    bot.handle(conn, _press(data, "cb-score", update_id=2))

    card = _button_rows(conn)[-1]
    assert _flat(card) == ["Brainstorm", "Cancel"]
    started = (
        "Quick score started with claude. "
        "Usually 2-5 minutes; I'll message you when it's done."
    )
    assert started in [row["text"] for row in _outbox(conn, "message")]
    assert store.get(conn, idea.id).status == "captured"


def test_cancel_during_scoring_stops_the_job_and_restores_captured(conn, token, monkeypatch):
    _allow_claude(conn, monkeypatch)
    idea = _capture(conn)
    data = _button(_outbox(conn, "message")[0], "Quick score")["callback_data"]
    bot.handle(conn, _press(data, "cb-score", update_id=2))
    cancel = _button(_button_rows(conn)[-1], "Cancel")["callback_data"]

    bot.handle(conn, _press(cancel, "cb-stop", update_id=3))

    job = _jobs(conn)[0]
    assert job["state"] == "cancelled"
    fresh = store.get(conn, idea.id)
    assert fresh.status == "captured"
    assert _flat(_button_rows(conn)[-1]) == [
        "Brainstorm", "Research", "Quick score", "Cancel",
    ]


def _tap_while_scoring(conn, idea, callback_id, label, action):
    """Run the score until it has entered scoring, then tap ``label``."""
    seen = {}

    def run_fn(command, prompt, **kwargs):
        fresh = store.get(conn, idea.id)
        assert fresh.status == "scoring"
        assert fresh.revision > idea.revision
        data = _button(_button_rows(conn)[-1], label)["callback_data"]
        assert data == f"{action}:{fresh.id}:{fresh.revision}"
        seen["data"] = data
        seen["revision"] = fresh.revision
        bot.handle(conn, _press(data, callback_id, update_id=4))
        raise AgentCancelled("stopped")

    with pytest.raises(AgentCancelled):
        analyse.analyse(conn, idea.id, agents=["claude"], run_fn=run_fn)
    return seen


def test_cancel_after_scoring_starts_uses_the_new_revision(conn, token, monkeypatch):
    _allow_claude(conn, monkeypatch)
    idea = _capture(conn)
    data = _button(_outbox(conn, "message")[0], "Quick score")["callback_data"]
    bot.handle(conn, _press(data, "cb-score", update_id=2))
    queued = _button(_button_rows(conn)[-1], "Cancel")["callback_data"]

    tapped = _tap_while_scoring(conn, idea, "cb-stop", "Cancel", "cancel")

    assert tapped["data"] != queued
    assert tapped["data"] == f"cancel:{idea.id}:{tapped['revision']}"
    job = _jobs(conn)[0]
    assert job["state"] == "cancelled"
    fresh = store.get(conn, idea.id)
    assert fresh.status == "captured"
    assert fresh.revision == tapped["revision"] + 1
    assert _flat(_button_rows(conn)[-1]) == [
        "Brainstorm", "Research", "Quick score", "Cancel",
    ]
    assert _button(_button_rows(conn)[-1], "Cancel")["callback_data"].endswith(
        f":{fresh.revision}"
    )


def test_brainstorm_during_scoring_opens_the_settings_card(conn, token, monkeypatch):
    _allow_claude(conn, monkeypatch)
    idea = _capture(conn)
    data = _button(_outbox(conn, "message")[0], "Quick score")["callback_data"]
    bot.handle(conn, _press(data, "cb-score", update_id=2))

    _tap_while_scoring(conn, idea, "cb-brain", "Brainstorm", "brainstorm")

    job = _jobs(conn)[0]
    assert job["state"] == "cancelled"
    fresh = store.get(conn, idea.id)
    assert fresh.status == "brainstorm_configuring"
    card = _button_rows(conn)[-1]
    assert card["text"].startswith("Start brainstorm will use:")
    assert _flat(card) == ["Start", "Edit", "Cancel"]
    assert _button(card, "Start")["callback_data"] == f"start_brainstorm:{fresh.id}:{fresh.revision}"
    assert "can't be brainstormed from scoring" not in [
        row["text"] for row in _outbox(conn, "message")
    ]


def test_brainstorm_during_a_rescore_returns_to_scored(conn, token, monkeypatch):
    _allow_claude(conn, monkeypatch)
    idea = _capture(conn)
    idea = store.transition(
        conn, idea.id, "scoring", expected_revision=idea.revision, actor="t"
    )
    idea = store.transition(
        conn, idea.id, "scored", expected_revision=idea.revision, actor="t"
    )
    bot.handle(conn, _press(f"score:{idea.id}:{idea.revision}", "cb-score", update_id=3))

    _tap_while_scoring(conn, idea, "cb-brain", "Brainstorm", "brainstorm")

    fresh = store.get(conn, idea.id)
    assert fresh.status == "brainstorm_configuring"
    rows = conn.execute(
        "SELECT from_status, to_status FROM events WHERE idea_id = ? ORDER BY id",
        (idea.id,),
    ).fetchall()
    assert (rows[-2]["from_status"], rows[-2]["to_status"]) == ("scoring", "scored")
    assert (rows[-1]["from_status"], rows[-1]["to_status"]) == (
        "scored",
        "brainstorm_configuring",
    )


def test_brainstorm_while_a_score_is_still_queued_stops_that_score(conn, token, monkeypatch):
    _allow_claude(conn, monkeypatch)
    idea = _capture(conn)
    data = _button(_outbox(conn, "message")[0], "Quick score")["callback_data"]
    bot.handle(conn, _press(data, "cb-score", update_id=2))
    assert store.get(conn, idea.id).status == "captured"
    brain = _button(_button_rows(conn)[-1], "Brainstorm")["callback_data"]

    bot.handle(conn, _press(brain, "cb-brain", update_id=3))

    assert _jobs(conn)[0]["state"] == "cancelled"
    fresh = store.get(conn, idea.id)
    assert fresh.status == "brainstorm_configuring"
    assert _button_rows(conn)[-1]["text"].startswith("Start brainstorm will use:")


def test_a_failed_score_puts_captured_buttons_on_the_new_revision(conn, token, monkeypatch):
    _allow_claude(conn, monkeypatch)
    idea = _capture(conn)
    data = _button(_outbox(conn, "message")[0], "Quick score")["callback_data"]
    bot.handle(conn, _press(data, "cb-score", update_id=2))

    def run_fn(command, prompt, **kwargs):
        return SimpleNamespace(exit_code=1, output="rate limit")

    with pytest.raises(analyse.AnalyseError):
        analyse.analyse(conn, idea.id, agents=["claude"], run_fn=run_fn)

    fresh = store.get(conn, idea.id)
    assert fresh.status == "captured"
    assert fresh.revision > idea.revision
    assert _flat(_button_rows(conn)[-1]) == [
        "Brainstorm", "Research", "Quick score", "Cancel",
    ]
    assert _button(_button_rows(conn)[-1], "Quick score")["callback_data"] == (
        f"score:{fresh.id}:{fresh.revision}"
    )


def test_cancel_after_brainstorm_starts_uses_the_new_revision(conn, token, monkeypatch):
    _allow_claude(conn, monkeypatch)
    idea = _capture(conn)
    opened = _button(_outbox(conn, "message")[0], "Brainstorm")["callback_data"]
    bot.handle(conn, _press(opened, "cb-open", update_id=2))
    start = _button(_button_rows(conn)[-1], "Start")["callback_data"]
    bot.handle(conn, _press(start, "cb-start", update_id=3))
    before = store.get(conn, idea.id)
    assert before.status == "brainstorm_configuring"
    queued = _button(_button_rows(conn)[-1], "Cancel")["callback_data"]
    assert queued == f"cancel:{idea.id}:{before.revision}"

    entered = brainstorm._begin(conn, before)

    assert entered.status == "brainstorming"
    assert entered.revision == before.revision + 1
    cancel = _button(_button_rows(conn)[-1], "Cancel")["callback_data"]
    assert cancel == f"cancel:{idea.id}:{entered.revision}"
    assert cancel != queued

    bot.handle(conn, _press(cancel, "cb-stop", update_id=4))

    job = _jobs(conn)[0]
    assert job["state"] == "cancelled"
    fresh = store.get(conn, idea.id)
    assert fresh.status == "captured"
    assert _flat(_button_rows(conn)[-1]) == [
        "Brainstorm", "Research", "Quick score", "Cancel",
    ]
    assert _button(_button_rows(conn)[-1], "Cancel")["callback_data"].endswith(
        f":{fresh.revision}"
    )


def test_every_status_has_the_buttons_for_that_moment():
    expected = {
        "captured": ["Brainstorm", "Research", "Quick score", "Cancel"],
        "scoring": ["Brainstorm", "Cancel"],
        "scored": ["Brainstorm", "Research", "Full report", "Refine", "Excel", "Drop"],
        "brainstorm_configuring": ["Start", "Edit", "Cancel"],
        "brainstorming": ["Cancel"],
        "brainstormed": ["Spec and plan", "Again", "Drop"],
        "dropped": ["Reopen"],
    }
    for status, labels in expected.items():
        assert [label for label, _action in bot.buttons_for(status)] == labels
        rows = bot._keyboard(bot.buttons_for(status), 1, 0)
        assert rows
        assert all(len(row) <= 3 for row in rows)
        assert all(len(cell["text"]) <= 14 for row in rows for cell in row)
    scored = bot._keyboard(bot.buttons_for("scored"), 1, 0)
    assert [cell["text"] for cell in scored[0]] == ["Brainstorm", "Research"]
    assert [cell["text"] for cell in scored[1]] == ["Full report", "Refine", "Excel"]
    assert [cell["text"] for cell in scored[2]] == ["Drop"]


def test_an_older_card_loses_its_buttons_when_a_newer_one_is_sent(conn, token, monkeypatch):
    _allow_claude(conn, monkeypatch)
    _capture(conn)
    data = _button(_outbox(conn, "message")[0], "Brainstorm")["callback_data"]

    bot.handle(conn, _press(data, "cb-open", update_id=2))

    rows = _outbox(conn, "message")
    assert rows[0]["text"] == "Moved to the newer card ↓"
    assert rows[0]["buttons_json"] is None
    assert rows[-1]["buttons_json"]
    assert rows[-1]["text"].startswith("Start brainstorm will use:")


def test_a_failing_edit_does_not_raise(conn, token):
    idea = _capture(conn)
    bot.flush_outbox(conn, http=_http([]))

    def http(method, _token, _fields, _files):
        return {
            "ok": False,
            "error_code": 400,
            "description": "Bad Request: message is too old",
        }

    bot._retire_older(conn, idea.id, http=http)

    row = _outbox(conn, "message")[0]
    assert row["text"] == "Moved to the newer card ↓"
    assert row["buttons_json"] is None


def test_brainstorm_settings_edit_the_same_card(conn, token, monkeypatch):
    conn.execute(
        "INSERT INTO kv (key, value) VALUES ('default_agents', ?)",
        (json.dumps(["claude", "codex", "grok"]),),
    )
    monkeypatch.setattr(bot.capabilities, "can_run_unattended", lambda _name: True)
    _capture(conn)
    data = _button(_outbox(conn, "message")[0], "Brainstorm")["callback_data"]
    bot.handle(conn, _press(data, "cb-open", update_id=2))
    card = _button_rows(conn)[-1]
    assert card["text"].startswith("Start brainstorm will use:")
    assert "To change any of these, reply with lines like:" in card["text"]
    assert "timeout: 15" in card["text"]
    before = len(_outbox(conn))

    bot.handle(conn, _message("timeout: 30", update_id=3, message_id=8))

    assert len(_outbox(conn)) == before
    edited = _button_rows(conn)[-1]
    assert edited["id"] == card["id"]
    assert "timeout: 30" in edited["text"]
    assert "timeout: 15" not in edited["text"]
    assert "Reply `key: value` to change a setting" in edited["text"]
    assert "To change any of these, reply with lines like:" not in edited["text"]


def test_changing_models_does_not_keep_the_old_final_writer(conn, token, monkeypatch):
    conn.execute(
        "INSERT INTO kv (key, value) VALUES ('default_agents', ?)",
        (json.dumps(["claude", "codex", "grok"]),),
    )
    monkeypatch.setattr(bot.capabilities, "can_run_unattended", lambda _name: True)
    _capture(conn)
    data = _button(_outbox(conn, "message")[0], "Brainstorm")["callback_data"]
    bot.handle(conn, _press(data, "cb-open", update_id=2))

    bot.handle(conn, _message("models: codex, grok", update_id=3, message_id=8))

    card = _button_rows(conn)[-1]
    assert "models: codex, grok" in card["text"]
    assert "final: codex" in card["text"]
    assert "claude is no longer a model" in card["text"]
    stored = json.loads(
        conn.execute("SELECT value FROM kv WHERE key = 'telegram_card'").fetchone()[0]
    )
    fields = stored[str(CHAT)]["fields"]
    assert fields["models"] == ["codex", "grok"]
    assert fields["final"] == "codex"

    bot.handle(
        conn,
        _message("models: codex, grok\nfinal: claude", update_id=4, message_id=9),
    )
    card = _button_rows(conn)[-1]
    assert "final: claude (added; it is not one of the models)" in card["text"]
    stored = json.loads(
        conn.execute("SELECT value FROM kv WHERE key = 'telegram_card'").fetchone()[0]
    )
    fields = stored[str(CHAT)]["fields"]
    assert fields["models"] == ["codex", "grok", "claude"]
    assert fields["final"] == "claude"


def test_the_write_up_phase_edits_one_status_line(conn, token):
    idea = store.add(conn, "A quiet ledger", source="telegram", source_ref=f"{CHAT}:5")
    from whyline.ideas import brainstorm

    emit = brainstorm._progress(conn, CHAT, idea.id)
    emit("Researching independently: claude, codex, grok")
    assert _outbox(conn, "message")[0]["text"] == "Researching: claude …, codex, grok"
    emit("Review pass 1 of 1")
    assert _outbox(conn, "message")[0]["text"] == "Review pass 1 of 1: …"
    emit("Final synthesis by codex")
    rows = _outbox(conn, "message")
    assert len(rows) == 1
    assert rows[0]["text"] == "Writing the final synthesis with codex…"


def test_full_report_echoes_and_the_status_ends_sent(conn, token, monkeypatch):
    idea = _capture(conn)
    md = paths.reports_dir() / "1-v1.md"
    md.write_text("# Report\n", encoding="utf-8")
    store.add_analysis(conn, idea.id, agent="claude", report_path=str(md))
    docx = paths.documents_dir() / "1-v1.docx"
    pdf = paths.documents_dir() / "1-v1.pdf"
    calls = []
    http = _http(calls)
    during = {}

    def fake_export(_md_path, **_kwargs):
        during["texts"] = [
            fields.get("text")
            for method, fields, _files in calls
            if method == "sendMessage"
        ]
        return documents.Exported(docx=docx, pdf=pdf, notes=[])

    monkeypatch.setattr(bot.documents, "export", fake_export)
    bot.handle(conn, _press(f"report:{idea.id}:0", "cb-rp2", update_id=20), http=http)
    bot.flush_outbox(conn, http=http)

    texts = [row["text"] for row in _outbox(conn, "message")]
    assert "▶ Full report" in texts
    assert "Report sent ↓" in texts
    docs = [row["document_path"] for row in _outbox(conn, "document")]
    assert docs == [str(docx), str(pdf)]
    assert "▶ Full report" in during["texts"]
    assert "Preparing your report as Word and PDF…" in during["texts"]
    assert "Report sent ↓" not in during["texts"]
    edits = [
        fields.get("text") for method, fields, _files in calls if method == "editMessageText"
    ]
    assert "Report sent ↓" in edits


def test_full_report_names_a_preparation_failure(conn, token, monkeypatch):
    idea = _capture(conn)
    md = paths.reports_dir() / "1-v1.md"
    md.write_text("# Report\n", encoding="utf-8")
    store.add_analysis(conn, idea.id, agent="claude", report_path=str(md))
    calls = []
    http = _http(calls)
    during = {}

    def fake_export(_md_path, **_kwargs):
        during["texts"] = [
            fields.get("text")
            for method, fields, _files in calls
            if method == "sendMessage"
        ]
        raise OSError("disk full")

    monkeypatch.setattr(bot.documents, "export", fake_export)
    bot.handle(conn, _press(f"report:{idea.id}:0", "cb-bad", update_id=21), http=http)

    texts = [row["text"] for row in _outbox(conn, "message")]
    assert "▶ Full report" in texts
    assert "Couldn't prepare the report: disk full" in texts
    assert "Preparing your report as Word and PDF…" in during["texts"]
    edits = [
        fields.get("text") for method, fields, _files in calls if method == "editMessageText"
    ]
    assert "Couldn't prepare the report: disk full" in edits


def test_a_failed_document_send_is_said_in_the_chat(conn, token, monkeypatch):
    idea = _capture(conn)
    md = paths.reports_dir() / "1-v1.md"
    md.write_text("# Report\n", encoding="utf-8")
    store.add_analysis(conn, idea.id, agent="claude", report_path=str(md))
    docx = paths.documents_dir() / "1-v1.docx"
    pdf = paths.documents_dir() / "1-v1.pdf"

    def fake_export(_md_path, **_kwargs):
        return documents.Exported(docx=docx, pdf=pdf, notes=[])

    monkeypatch.setattr(bot.documents, "export", fake_export)

    def http(method, _token, _fields, _files):
        if method == "sendDocument":
            return {"ok": False, "error_code": 400, "description": "upload failed"}
        return {"ok": True, "result": {"message_id": 4}}

    bot.handle(conn, _press(f"report:{idea.id}:0", "cb-send", update_id=22), http=http)

    clock = {"i": 0}

    def now():
        stamp = f"2026-01-01T{clock['i'] * 2:02d}:00:00.000Z"
        clock["i"] += 1
        return stamp

    monkeypatch.setattr(bot, "_now", now)
    bot.flush_outbox(conn, http=http)
    status = [
        row["text"] for row in _outbox(conn, "message")
        if "upload failed" in row["text"] or "Couldn't send the report" in row["text"]
    ]
    assert status
    assert "Couldn't send the report: upload failed" in status[-1]


def test_a_failed_synthesis_send_says_it_will_retry_then_where_it_is_saved(
    conn, token, monkeypatch
):
    idea = store.add(conn, "Ship it", source="telegram", source_ref=f"{CHAT}:9")
    saved = paths.home() / "brainstorms" / f"{idea.id}.md"
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text("synthesis\n", encoding="utf-8")
    store.set_paths(conn, idea.id, brainstorm_path=str(saved))
    bot.begin_progress(conn, CHAT, idea.id, "Synthesis written; sending it ↓")
    doc = paths.documents_dir() / "synth.docx"
    doc.write_text("x", encoding="utf-8")
    outbox_id = bot._enqueue(
        conn, CHAT, "document", "Brainstorm", document_path=str(doc), idea_id=idea.id,
    )
    bot.mark_delivery(conn, outbox_id, "synthesis")
    clock = {"i": 0}

    def now():
        stamp = f"2026-01-01T{clock['i'] * 2:02d}:00:00.000Z"
        clock["i"] += 1
        return stamp

    monkeypatch.setattr(bot, "_now", now)

    def http(method, _token, _fields, _files):
        if method == "sendDocument":
            return {"ok": False, "error_code": 400, "description": "upload failed"}
        return {"ok": True, "result": {"message_id": 8}}

    bot.flush_outbox(conn, http=http)
    status = conn.execute(
        "SELECT text FROM outbox WHERE kind = 'message'"
    ).fetchone()["text"]
    assert status == (
        "The synthesis is ready but sending it failed: upload failed; I'll retry"
    )
    for _ in range(7):
        bot.flush_outbox(conn, http=http)
    status = conn.execute(
        "SELECT text FROM outbox WHERE kind = 'message'"
    ).fetchone()["text"]
    assert status == (
        f"Couldn't send the synthesis; it is saved at {saved} on the Mac"
    )


def test_away_text_names_the_gap_the_count_and_the_day_limit():
    start = datetime(2026, 10, 20, 13, 50)
    end = datetime(2026, 10, 20, 15, 10)
    assert bot.away_text(start, end, 0) == (
        "I was offline from 13:50 to 15:10 (Mac asleep or off)."
    )
    assert bot.away_text(start, end, 1) == (
        "I was offline from 13:50 to 15:10 (Mac asleep or off). "
        "Catching up on 1 message."
    )
    assert bot.away_text(start, end, 2) == (
        "I was offline from 13:50 to 15:10 (Mac asleep or off). "
        "Catching up on 2 messages."
    )
    later = start + timedelta(hours=30)
    day = (
        "Telegram keeps undelivered messages for about a day, "
        "so anything older may be lost; please resend it."
    )
    assert bot.away_text(start, later, 2) == (
        "I was offline from 13:50 to 19:50 (Mac asleep or off). "
        f"Catching up on 2 messages. {day}"
    )


def test_an_offline_notice_goes_to_each_allowed_chat_and_leaves_the_card(conn):
    conn.execute(
        "INSERT INTO kv (key, value) VALUES (?, ?)",
        (telegram_in.ALLOW_KEY, json.dumps([11, 22])),
    )
    buttons = json.dumps([[{"text": "Drop", "callback_data": "drop:1:1"}]])
    conn.execute(
        """
        INSERT INTO outbox (chat_id, kind, text, buttons_json, attempts)
        VALUES (11, 'message', 'card', ?, 0)
        """,
        (buttons,),
    )
    text = bot.away_text(
        datetime(2026, 10, 20, 13, 50),
        datetime(2026, 10, 20, 15, 10),
        2,
    )

    assert bot.tell_allowed(conn, text) == 2

    rows = conn.execute(
        "SELECT chat_id, text, buttons_json FROM outbox ORDER BY id"
    ).fetchall()
    assert rows[0]["text"] == "card"
    assert rows[0]["buttons_json"] == buttons
    assert [(row["chat_id"], row["text"], row["buttons_json"]) for row in rows[1:]] == [
        (11, text, None),
        (22, text, None),
    ]


def test_score_agents_skips_disabled_and_keeps_the_enabled_backup(conn):
    _set_enabled({"codex"})
    conn.execute(
        "INSERT INTO kv (key, value) VALUES ('default_agents', ?)",
        (json.dumps(["claude", "codex"]),),
    )
    assert bot.score_agents(conn) == ["codex"]


def test_quick_score_refuses_a_disabled_provider_before_a_job(conn, token):
    _set_enabled({"codex"})
    conn.execute(
        "INSERT INTO kv (key, value) VALUES ('default_agents', ?)",
        (json.dumps(["claude"]),),
    )
    idea = _capture(conn)
    data = _button(_outbox(conn, "message")[0], "Quick score")["callback_data"]

    bot.handle(conn, _press(data, "cb-1", update_id=2))

    assert _jobs(conn) == []
    texts = [row["text"] for row in _outbox(conn, "message")]
    assert HINT.format(agent="claude") in texts[-1]
    assert idea.status == store.get(conn, idea.id).status


def test_start_brainstorm_refuses_a_mixed_saved_chain_before_enqueue(
    conn, token, monkeypatch,
):
    _set_enabled({"claude", "grok", "codex"})
    from whyline import account

    monkeypatch.setattr(
        account,
        "detect",
        lambda: {
            "claude": {"available": True},
            "codex": {"available": True},
            "grok": {"available": True},
            "antigravity": {"available": True},
        },
    )
    idea = _capture(conn)
    bot.handle(
        conn,
        _press(
            _button(_outbox(conn, "message")[0], "Brainstorm")["callback_data"],
            "cb-b",
            update_id=2,
        ),
    )
    bot.handle(
        conn,
        _message("models: claude, grok\nfinal: claude\nbackup: codex", update_id=3, message_id=6),
    )
    card = json.loads(
        conn.execute("SELECT value FROM kv WHERE key = 'telegram_card'").fetchone()[0]
    )
    fields = card[str(CHAT)]["fields"]
    assert fields["models"] == ["claude", "grok"]
    assert fields["final"] == "claude"

    _set_enabled({"grok", "codex"})
    start = _button(_outbox(conn, "message")[-1], "Start")
    bot.handle(conn, _press(start["callback_data"], "cb-start", update_id=4))

    assert _jobs(conn) == []
    texts = [row["text"] for row in _outbox(conn, "message")]
    assert HINT.format(agent="claude") in texts[-1]
    assert store.get(conn, idea.id).status == "brainstorm_configuring"


def _waiting(conn, **overrides):
    kwargs = {
        "channel": "telegram",
        "actor": str(CHAT),
        "chat_id": CHAT,
        "action": "brainstorm",
        "args": {"idea_id": 1},
        "proposed_by": "keyword",
    }
    kwargs.update(overrides)
    return requests.create(conn, **kwargs)


def _request_row(conn, request_id):
    return conn.execute(
        "SELECT * FROM requests WHERE id = ?", (request_id,)
    ).fetchone()


def test_waiting_tap_sends_a_card_under_64_bytes(conn, token):
    req = _waiting(conn)
    bot.offer_request(conn, req)

    card = _outbox(conn, "message")[-1]
    assert card["text"] == "Brainstorm an idea\nidea_id: 1"
    keyboard = json.loads(card["buttons_json"])
    assert [cell["text"] for cell in keyboard[0]] == ["Confirm", "Cancel"]
    confirm_data = _button(card, "Confirm")["callback_data"]
    cancel_data = _button(card, "Cancel")["callback_data"]
    assert confirm_data.startswith(f"req:ok:{req.id}:")
    assert cancel_data.startswith(f"req:no:{req.id}:")
    confirm_code = confirm_data.split(":")[-1]
    cancel_code = cancel_data.split(":")[-1]
    assert confirm_code == cancel_code
    assert len(confirm_code) == 8
    assert confirm_data == f"req:ok:{req.id}:{confirm_code}"
    assert cancel_data == f"req:no:{req.id}:{cancel_code}"
    assert len(confirm_data.encode("utf-8")) <= bot.CALLBACK_DATA_LIMIT
    assert len(cancel_data.encode("utf-8")) <= bot.CALLBACK_DATA_LIMIT
    assert _request_row(conn, req.id)["state"] == "waiting_tap"


def test_request_confirm_queues(conn, token):
    req = _waiting(conn)
    bot.offer_request(conn, req)
    data = _button(_outbox(conn, "message")[-1], "Confirm")["callback_data"]

    bot.handle(conn, _press(data, "cb-ok"))

    row = _request_row(conn, req.id)
    assert row["state"] == "queued"
    assert row["confirmed_at"]
    assert row["finished_at"] is None
    assert row["error"] is None


def test_request_cancel_cancels(conn, token):
    req = _waiting(conn)
    bot.offer_request(conn, req)
    data = _button(_outbox(conn, "message")[-1], "Cancel")["callback_data"]

    bot.handle(conn, _press(data, "cb-no"))

    row = _request_row(conn, req.id)
    assert row["state"] == "cancelled"
    assert row["confirmed_at"] is None


def test_a_second_request_tap_is_out_of_date(conn, token):
    req = _waiting(conn)
    bot.offer_request(conn, req)
    data = _button(_outbox(conn, "message")[-1], "Confirm")["callback_data"]
    bot.handle(conn, _press(data, "cb-ok", update_id=2))
    queued = _request_row(conn, req.id)
    assert queued["state"] == "queued"

    bot.handle(conn, _press(data, "cb-again", update_id=3))

    again = _request_row(conn, req.id)
    assert again["state"] == "queued"
    assert again["confirmed_at"] == queued["confirmed_at"]
    assert [row["text"] for row in _outbox(conn, "message")].count(
        "This card is out of date."
    ) == 1


def test_another_chat_request_tap_is_refused(conn, token):
    req = _waiting(conn)
    bot.offer_request(conn, req)
    data = _button(_outbox(conn, "message")[-1], "Confirm")["callback_data"]
    foreign = _press(data, "cb-foreign")
    foreign["chat_id"] = 22

    bot.handle(conn, foreign)

    row = _request_row(conn, req.id)
    assert row["state"] == "waiting_tap"
    assert row["confirmed_at"] is None
    texts = [item["text"] for item in _outbox(conn, "message") if item["chat_id"] == 22]
    assert texts == ["This card is out of date."]


def test_an_expired_request_tap_is_out_of_date(conn, token):
    req = _waiting(conn)
    bot.offer_request(conn, req)
    card = _outbox(conn, "message")[-1]
    data = _button(card, "Confirm")["callback_data"]
    code = data.split(":")[-1]
    raw = conn.execute(
        "SELECT value FROM kv WHERE key = ?", (f"confirm:{code}",)
    ).fetchone()[0]
    payload = json.loads(raw)
    payload["expires_at"] = "2020-01-01T00:00:00.000Z"
    conn.execute(
        "UPDATE kv SET value = ? WHERE key = ?",
        (json.dumps(payload), f"confirm:{code}"),
    )

    bot.handle(conn, _press(data, "cb-exp"))

    row = _request_row(conn, req.id)
    assert row["state"] == "waiting_tap"
    assert row["confirmed_at"] is None
    assert _outbox(conn, "message")[-1]["text"] == "This card is out of date."


def test_idea_buttons_still_use_action_id_revision(conn, token, monkeypatch):
    _allow_claude(conn, monkeypatch)
    idea = _capture(conn)
    card = _outbox(conn, "message")[0]
    data = _button(card, "Brainstorm")["callback_data"]
    assert data == f"brainstorm:{idea.id}:{idea.revision}"
    assert not data.startswith("req:")

    bot.handle(conn, _press(data, "cb-brain"))

    assert store.get(conn, idea.id).status == "brainstorm_configuring"
    labels = _flat(_button_rows(conn)[-1])
    assert labels == ["Start", "Edit", "Cancel"]


def _proposal_block(kind, fields=None, summary="Proposal summary"):
    payload = {
        "kind": kind,
        "fields": {} if fields is None else fields,
        "summary": summary,
    }
    return f"notes\n```inbox-proposal\n{json.dumps(payload)}\n```\n"


@pytest.mark.parametrize(
    ("kind", "fields", "expected_action", "summary_contains"),
    [
        ("status", {}, "status", "Show status"),
        (
            "run_agent",
            {"agent": "morning-brief"},
            "run_agent",
            "agent: morning-brief",
        ),
        (
            "ask_repo",
            {"repo": "app", "question": "where is config?"},
            "ask_repo",
            "repo: app",
        ),
        (
            "remind",
            {"when": "tomorrow 9am", "text": "review code"},
            "remind",
            "when: tomorrow 9am",
        ),
        (
            "remember",
            {"fact": "use typescript for web"},
            "remember",
            "fact: use typescript for web",
        ),
        (
            "do_task",
            {"task": "TASK-1"},
            "do_task",
            "task: TASK-1",
        ),
    ],
)
def test_bot_free_proposal_new_actions_wait_tap(
    conn, token, monkeypatch, tmp_path, kind, fields, expected_action, summary_contains
):
    _set_enabled(["claude", "grok"])
    conn.execute("INSERT INTO kv (key, value) VALUES ('assistant', 'claude')")
    monkeypatch.setattr(bot.capabilities, "can_run_unattended", lambda name: True)
    repo = tmp_path / "app"
    repo.mkdir()
    (repo / "plan.md").write_text("- [ ] TASK-1: Write tests\n", encoding="utf-8")
    monkeypatch.setattr(setup, "list_repos", lambda _c: {"app": str(repo)})
    mock_agent = SimpleNamespace(defn=SimpleNamespace(name="morning-brief"))
    monkeypatch.setattr(bot.service, "rows", lambda _root: [mock_agent])

    idea = _capture(conn)
    block = _proposal_block(kind=kind, fields=fields, summary=f"Execute {kind}")
    run_fn = lambda *args, **kwargs: SimpleNamespace(exit_code=0, output=block)

    _handle_free(conn, _message("use grok to implement", update_id=2, message_id=6), run_fn=run_fn)

    req_rows = conn.execute("SELECT * FROM requests ORDER BY id").fetchall()
    assert len(req_rows) == 1
    req = req_rows[0]
    assert req["action"] == expected_action
    assert req["proposed_by"] == "assistant"
    assert req["state"] == "waiting_tap"
    assert req["approval"] == "tap"

    card = _button_rows(conn)[-1]
    assert summary_contains in card["text"]
    labels = _flat(card)
    assert labels == ["Confirm", "Cancel"]


@pytest.mark.parametrize(
    ("kind", "fields", "expected_error"),
    [
        (
            "run_agent",
            {"agent": "nowhere"},
            "unknown agent nowhere",
        ),
        (
            "ask_repo",
            {"repo": "nowhere", "question": "q"},
            "unknown repo nowhere",
        ),
        (
            "do_task",
            {"task": "NO-TASK"},
            "unknown task NO-TASK",
        ),
        (
            "remind",
            {"when": "invalid-time", "text": "t"},
            "unknown time invalid-time",
        ),
    ],
)
def test_bot_free_proposal_unknown_rejected(
    conn, token, monkeypatch, tmp_path, kind, fields, expected_error
):
    _set_enabled(["claude", "grok"])
    conn.execute("INSERT INTO kv (key, value) VALUES ('assistant', 'claude')")
    monkeypatch.setattr(bot.capabilities, "can_run_unattended", lambda name: True)
    repo = tmp_path / "app"
    repo.mkdir()
    (repo / "plan.md").write_text("- [ ] TASK-1: Write tests\n", encoding="utf-8")
    monkeypatch.setattr(setup, "list_repos", lambda _c: {"app": str(repo)})
    mock_agent = SimpleNamespace(defn=SimpleNamespace(name="morning-brief"))
    monkeypatch.setattr(bot.service, "rows", lambda _root: [mock_agent])

    idea = _capture(conn)
    block = _proposal_block(kind=kind, fields=fields, summary=f"Execute {kind}")
    run_fn = lambda *args, **kwargs: SimpleNamespace(exit_code=0, output=block)

    _handle_free(conn, _message("use grok to implement", update_id=2, message_id=6), run_fn=run_fn)

    assert conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0
    last_msg = _outbox(conn, "message")[-1]
    assert expected_error in last_msg["text"]


def test_bot_free_proposal_disabled_action_refused(conn, token, monkeypatch):
    _set_enabled(["claude", "grok"])
    conn.execute("INSERT INTO kv (key, value) VALUES ('assistant', 'claude')")
    monkeypatch.setattr(bot.capabilities, "can_run_unattended", lambda name: True)
    mock_agent = SimpleNamespace(defn=SimpleNamespace(name="morning-brief"))
    monkeypatch.setattr(bot.service, "rows", lambda _root: [mock_agent])
    actions.set_policy(conn, "run_agent", enabled=False)

    idea = _capture(conn)
    block = _proposal_block(kind="run_agent", fields={"agent": "morning-brief"}, summary="Run morning brief")
    run_fn = lambda *args, **kwargs: SimpleNamespace(exit_code=0, output=block)

    _handle_free(conn, _message("use grok to implement", update_id=2, message_id=6), run_fn=run_fn)

    req_rows = conn.execute("SELECT * FROM requests ORDER BY id").fetchall()
    assert len(req_rows) == 1
    assert req_rows[0]["state"] == "refused"
    last_msg = _outbox(conn, "message")[-1]
    assert "run is turned off in the console" in last_msg["text"]


def test_bot_free_proposal_existing_idea_unchanged(conn, token, monkeypatch):
    _set_enabled(["claude", "grok"])
    conn.execute("INSERT INTO kv (key, value) VALUES ('assistant', 'claude')")
    monkeypatch.setattr(bot.capabilities, "can_run_unattended", lambda name: True)

    idea = _capture(conn)
    block = _proposal_block(kind="plan_setup", fields={"implementer": "grok", "timeout": 60}, summary="Setup plan")
    run_fn = lambda *args, **kwargs: SimpleNamespace(exit_code=0, output=block)

    _handle_free(conn, _message("use grok to implement", update_id=2, message_id=6), run_fn=run_fn)

    assert conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0
    last_card = _button_rows(conn)[-1]
    assert "Set up" in last_card["text"]
    assert "Confirm" in _flat(last_card)


def test_bot_free_legacy_mock_without_chat_id_handles_unrequested_status(
    conn, token, monkeypatch
):
    idea = _capture(conn)

    def fake_propose(conn, text, idea=None, context=None, run_fn=None):
        return assistant.Proposal(
            kind="status",
            fields={"idea_id": idea.id if idea else None},
            summary="Status",
        )

    monkeypatch.setattr(assistant, "propose", fake_propose)

    _handle_free(conn, _message("use claude to check status", update_id=2, message_id=6))

    assert conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0
    cards = _button_rows(conn)
    assert len(cards) >= 1
    labels = _flat(cards[-1])
    assert "Refresh" in labels or "Stop" in labels


def test_bot_free_proposal_do_task_cross_repo_rejected(
    conn, token, monkeypatch, tmp_path
):
    _set_enabled(["claude", "grok"])
    conn.execute("INSERT INTO kv (key, value) VALUES ('assistant', 'claude')")
    monkeypatch.setattr(bot.capabilities, "can_run_unattended", lambda name: True)
    repo_app = tmp_path / "app"
    repo_app.mkdir()
    (repo_app / "plan.md").write_text("- [ ] TASK-1: Write tests\n", encoding="utf-8")
    repo_docs = tmp_path / "docs"
    repo_docs.mkdir()
    (repo_docs / "plan.md").write_text("- [ ] DOCS-1: Write docs\n", encoding="utf-8")
    monkeypatch.setattr(
        setup,
        "list_repos",
        lambda _c: {"app": str(repo_app), "docs": str(repo_docs)},
    )

    idea = _capture(conn)
    block = _proposal_block(
        kind="do_task",
        fields={"repo": "docs", "task": "TASK-1"},
        summary="Execute do_task in docs",
    )
    run_fn = lambda *args, **kwargs: SimpleNamespace(exit_code=0, output=block)

    _handle_free(conn, _message("use grok to implement", update_id=2, message_id=6), run_fn=run_fn)

    assert conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0
    last_msg = _outbox(conn, "message")[-1]
    assert "unknown task TASK-1" in last_msg["text"]


def test_bot_free_proposal_do_task_missing_repo_rejected(
    conn, token, monkeypatch, tmp_path
):
    _set_enabled(["claude", "grok"])
    conn.execute("INSERT INTO kv (key, value) VALUES ('assistant', 'claude')")
    monkeypatch.setattr(bot.capabilities, "can_run_unattended", lambda name: True)
    repo_app = tmp_path / "app"
    repo_app.mkdir()
    (repo_app / "plan.md").write_text("- [ ] TASK-1: Write tests\n", encoding="utf-8")
    repo_docs = tmp_path / "docs"
    repo_docs.mkdir()
    (repo_docs / "plan.md").write_text("- [ ] DOCS-1: Write docs\n", encoding="utf-8")
    monkeypatch.setattr(
        setup,
        "list_repos",
        lambda _c: {"app": str(repo_app), "docs": str(repo_docs)},
    )

    idea = _capture(conn)
    block = _proposal_block(
        kind="do_task",
        fields={"task": "TASK-1"},
        summary="Execute do_task without repo",
    )
    run_fn = lambda *args, **kwargs: SimpleNamespace(exit_code=0, output=block)

    _handle_free(conn, _message("use grok to implement", update_id=2, message_id=6), run_fn=run_fn)

    assert conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0
    last_msg = _outbox(conn, "message")[-1]
    assert "do_task needs a repo" in last_msg["text"]


def test_bot_free_proposal_do_task_configured_active_plan_rejects_inactive(
    conn, token, monkeypatch, tmp_path
):
    _set_enabled(["claude", "grok"])
    conn.execute("INSERT INTO kv (key, value) VALUES ('assistant', 'claude')")
    monkeypatch.setattr(bot.capabilities, "can_run_unattended", lambda name: True)
    repo = tmp_path / "app"
    repo.mkdir()
    plans_dir = repo / "plans"
    plans_dir.mkdir()
    (plans_dir / "active.plan.md").write_text("- [ ] ACTIVE-1: Active task\n", encoding="utf-8")
    (plans_dir / "old.plan.md").write_text("- [ ] OLD-1: Old stale task\n", encoding="utf-8")
    cfg = repo / ".whyline" / "relay" / "config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text('plan = "plans/active.plan.md"\n', encoding="utf-8")

    monkeypatch.setattr(setup, "list_repos", lambda _c: {"app": str(repo)})

    idea = _capture(conn)
    block_old = _proposal_block(
        kind="do_task",
        fields={"task": "OLD-1"},
        summary="Execute old task",
    )
    run_fn_old = lambda *args, **kwargs: SimpleNamespace(exit_code=0, output=block_old)
    _handle_free(conn, _message("use grok to implement", update_id=2, message_id=6), run_fn=run_fn_old)

    assert conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0
    last_msg = _outbox(conn, "message")[-1]
    assert "unknown task OLD-1" in last_msg["text"]

    block_active = _proposal_block(
        kind="do_task",
        fields={"task": "ACTIVE-1"},
        summary="Execute active task",
    )
    run_fn_active = lambda *args, **kwargs: SimpleNamespace(exit_code=0, output=block_active)
    _handle_free(conn, _message("use grok to implement", update_id=3, message_id=7), run_fn=run_fn_active)

    req_rows = conn.execute("SELECT * FROM requests ORDER BY id").fetchall()
    assert len(req_rows) == 1
    assert req_rows[0]["action"] == "do_task"
    assert req_rows[0]["state"] == "waiting_tap"


def test_do_valid_task_id_waits_for_tap(conn, token, tmp_path, monkeypatch):
    repo = tmp_path / "app"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=repo, check=True)
    wl_relay = repo / ".whyline" / "relay"
    wl_relay.mkdir(parents=True)
    (wl_relay / "config.toml").write_text('plan = "plan.md"\n[roles]\nimplementer = "grok"\nreviewer = "codex"\n', encoding="utf-8")
    (repo / "plan.md").write_text("- [ ] TASK-1: Build the rocket\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "initial"], cwd=repo, check=True)

    monkeypatch.setattr(setup, "list_repos", lambda _c: {"app": str(repo)})

    spawned = []
    monkeypatch.setattr(bot.requests, "confirm", lambda *a, **kw: None)

    bot.handle(conn, _message("do TASK-1"))

    req_rows = conn.execute("SELECT * FROM requests ORDER BY id").fetchall()
    assert len(req_rows) == 1
    req = req_rows[0]
    assert req["action"] == "do_task"
    assert req["state"] == "waiting_tap"
    args = json.loads(req["args_json"])
    assert args["repo"] == "app"
    assert args["task"] == "TASK-1"

    card = _outbox(conn, "message")[-1]
    text = card["text"]
    assert "repo: app" in text
    assert "branch:" in text
    assert "plan: plan.md" in text
    assert "task: TASK-1" in text
    assert "Build the rocket" in text
    assert "Set up roles:" in text
    assert "grok" in text
    assert "codex" in text

    buttons = json.loads(card["buttons_json"])
    labels = [btn["text"] for btn in buttons[0]]
    assert labels == ["Confirm", "Cancel"]
    assert spawned == []


def test_do_with_repo_and_task_id(conn, token, tmp_path, monkeypatch):
    repo_app = tmp_path / "app"
    repo_app.mkdir(parents=True)
    (repo_app / ".whyline" / "relay").mkdir(parents=True)
    (repo_app / ".whyline" / "relay" / "config.toml").write_text('plan = "plan.md"\n[roles]\nimplementer = "claude"\nreviewer = "codex"\n', encoding="utf-8")
    (repo_app / "plan.md").write_text("- [ ] TASK-1: Write tests\n", encoding="utf-8")

    repo_docs = tmp_path / "docs"
    repo_docs.mkdir(parents=True)
    (repo_docs / ".whyline" / "relay").mkdir(parents=True)
    (repo_docs / ".whyline" / "relay" / "config.toml").write_text('plan = "docs.plan.md"\n[roles]\nimplementer = "codex"\nreviewer = "claude"\n', encoding="utf-8")
    (repo_docs / "docs.plan.md").write_text("- [ ] DOCS-1: Write documentation\n", encoding="utf-8")

    monkeypatch.setattr(
        setup,
        "list_repos",
        lambda _c: {"app": str(repo_app), "docs": str(repo_docs)},
    )

    bot.handle(conn, _message("do docs DOCS-1"))

    req_rows = conn.execute("SELECT * FROM requests ORDER BY id").fetchall()
    assert len(req_rows) == 1
    assert req_rows[0]["action"] == "do_task"
    assert req_rows[0]["state"] == "waiting_tap"
    args = json.loads(req_rows[0]["args_json"])
    assert args["repo"] == "docs"
    assert args["task"] == "DOCS-1"

    card = _outbox(conn, "message")[-1]
    assert "repo: docs" in card["text"]
    assert "DOCS-1" in card["text"]
    assert "Write documentation" in card["text"]


def test_do_no_relay_starts_before_confirm(conn, token, tmp_path, monkeypatch):
    repo = tmp_path / "app"
    repo.mkdir(parents=True)
    (repo / ".whyline" / "relay").mkdir(parents=True)
    (repo / ".whyline" / "relay" / "config.toml").write_text('plan = "plan.md"\n[roles]\nimplementer = "grok"\nreviewer = "codex"\n', encoding="utf-8")
    (repo / "plan.md").write_text("- [ ] TASK-1: Build rocket\n", encoding="utf-8")

    monkeypatch.setattr(setup, "list_repos", lambda _c: {"app": str(repo)})

    called = []
    from whyline.ideas import run as ideas_run
    monkeypatch.setattr(ideas_run, "start_task", lambda *a, **kw: called.append(True))

    bot.handle(conn, _message("do TASK-1"))

    # Waiting tap, launcher/start_task was not called
    assert called == []
    req_rows = conn.execute("SELECT * FROM requests ORDER BY id").fetchall()
    assert len(req_rows) == 1
    assert req_rows[0]["state"] == "waiting_tap"


def test_do_confirm_starts_task(conn, token, tmp_path, monkeypatch):
    repo = tmp_path / "app"
    repo.mkdir(parents=True)
    (repo / ".whyline" / "relay").mkdir(parents=True)
    (repo / ".whyline" / "relay" / "config.toml").write_text('plan = "plan.md"\n[roles]\nimplementer = "grok"\nreviewer = "codex"\n', encoding="utf-8")
    (repo / "plan.md").write_text("- [ ] TASK-1: Build rocket\n", encoding="utf-8")

    monkeypatch.setattr(setup, "list_repos", lambda _c: {"app": str(repo)})

    started_tasks = []
    from whyline.ideas import run as ideas_run
    monkeypatch.setattr(
        ideas_run,
        "start_task",
        lambda _conn, r_name, t_id, **kw: started_tasks.append((r_name, t_id)) or ideas_run.StartResult(True, None),
    )

    bot.handle(conn, _message("do TASK-1"))

    card = _outbox(conn, "message")[-1]
    data = _button(card, "Confirm")["callback_data"]

    # Tap confirm
    bot.handle(conn, _press(data, "cb-ok"))

    req = conn.execute("SELECT * FROM requests ORDER BY id").fetchone()
    assert req["state"] == "queued"

    # Worker claims and runs the request
    worker._start_one_request(conn, datetime.now(), spawn=lambda req_id: worker.request(req_id))
    assert started_tasks == [("app", "TASK-1")]

    finished_req = conn.execute("SELECT * FROM requests WHERE id = ?", (req["id"],)).fetchone()
    assert finished_req["state"] == "done"


def test_do_confirm_preserves_saved_plan_and_custom_branch(
    conn, token, tmp_path, monkeypatch
):
    from whyline_relay import state as relay_state

    repo = tmp_path / "app"
    repo.mkdir(parents=True)
    (repo / ".whyline" / "relay").mkdir(parents=True)
    (repo / ".whyline" / "relay" / "config.toml").write_text(
        'plan = "configured.plan.md"\n[roles]\nimplementer = "grok"\nreviewer = "codex"\n',
        encoding="utf-8",
    )
    (repo / "configured.plan.md").write_text(
        "- [ ] CONFIG-1: Configured task\n", encoding="utf-8"
    )
    (repo / "active.plan.md").write_text(
        "- [ ] ACTIVE-1: Resume the active task\n", encoding="utf-8"
    )
    relay_state.save(
        repo,
        relay_state.RelayState(
            plan="active.plan.md",
            branch="custom/paused-run",
            task_id="ACTIVE-1",
            round=1,
            base_commit="",
            paused_reason="paused",
            log_path="",
        ),
    )
    monkeypatch.setattr(setup, "list_repos", lambda _c: {"app": str(repo)})

    started_tasks = []
    from whyline.ideas import run as ideas_run

    def fake_start(_conn, repo_name, task_id, **kwargs):
        started_tasks.append((repo_name, task_id, kwargs["plan"], kwargs["branch"]))
        return ideas_run.StartResult(True, None)

    monkeypatch.setattr(ideas_run, "start_task", fake_start)

    bot.handle(conn, _message("do ACTIVE-1"))

    req = conn.execute("SELECT * FROM requests ORDER BY id").fetchone()
    args = json.loads(req["args_json"])
    assert args["plan"] == "active.plan.md"
    assert args["branch"] == "custom/paused-run"
    card = _outbox(conn, "message")[-1]
    assert "plan: active.plan.md" in card["text"]
    assert "branch: custom/paused-run" in card["text"]

    bot.handle(conn, _press(_button(card, "Confirm")["callback_data"], "cb-active"))
    worker._start_one_request(
        conn, datetime.now(), spawn=lambda req_id: worker.request(req_id)
    )

    assert started_tasks == [
        ("app", "ACTIVE-1", "active.plan.md", "custom/paused-run")
    ]


def test_do_dirty_repo_or_running_relay_refuses_with_reason(conn, token, tmp_path, monkeypatch):
    repo = tmp_path / "app"
    repo.mkdir(parents=True)
    (repo / ".whyline" / "relay").mkdir(parents=True)
    (repo / ".whyline" / "relay" / "config.toml").write_text('plan = "plan.md"\n[roles]\nimplementer = "grok"\nreviewer = "codex"\n', encoding="utf-8")
    (repo / "plan.md").write_text("- [ ] TASK-1: Build rocket\n", encoding="utf-8")

    monkeypatch.setattr(setup, "list_repos", lambda _c: {"app": str(repo)})

    from whyline.ideas import run as ideas_run
    monkeypatch.setattr(
        ideas_run,
        "start_task",
        lambda _conn, r_name, t_id, **kw: ideas_run.StartResult(False, "Waiting: a relay is running in app"),
    )

    bot.handle(conn, _message("do TASK-1"))
    card = _outbox(conn, "message")[-1]
    data = _button(card, "Confirm")["callback_data"]

    bot.handle(conn, _press(data, "cb-ok"))

    req = conn.execute("SELECT * FROM requests ORDER BY id").fetchone()
    assert req["state"] == "queued"

    worker._start_one_request(conn, datetime.now(), spawn=lambda req_id: worker.request(req_id))

    finished_req = conn.execute("SELECT * FROM requests WHERE id = ?", (req["id"],)).fetchone()
    assert finished_req["state"] == "failed"
    assert "Waiting: a relay is running in app" in finished_req["error"]

    messages = [m["text"] for m in _outbox(conn, "message")]
    assert any("Waiting: a relay is running in app" in m for m in messages)


@pytest.mark.parametrize("text", ["do NO-TASK", "do app NO-TASK"])
def test_do_unknown_id_is_refused(conn, token, tmp_path, monkeypatch, text):
    repo = tmp_path / "app"
    repo.mkdir(parents=True)
    (repo / ".whyline" / "relay").mkdir(parents=True)
    (repo / ".whyline" / "relay" / "config.toml").write_text('plan = "plan.md"\n[roles]\nimplementer = "grok"\nreviewer = "codex"\n', encoding="utf-8")
    (repo / "plan.md").write_text("- [ ] TASK-1: Build rocket\n", encoding="utf-8")

    monkeypatch.setattr(setup, "list_repos", lambda _c: {"app": str(repo)})

    bot.handle(conn, _message(text))

    assert conn.execute("SELECT count(*) FROM requests").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM ideas").fetchone()[0] == 0

    last_msg = _outbox(conn, "message")[-1]["text"]
    assert "unknown task NO-TASK" in last_msg


def test_do_lowercase_hyphenated_free_text_becomes_an_idea(
    conn, token, tmp_path, monkeypatch
):
    repo = tmp_path / "app"
    repo.mkdir(parents=True)
    (repo / ".whyline" / "relay").mkdir(parents=True)
    (repo / ".whyline" / "relay" / "config.toml").write_text(
        'plan = "plan.md"\n', encoding="utf-8"
    )
    (repo / "plan.md").write_text(
        "- [ ] TASK-1: Build rocket\n", encoding="utf-8"
    )
    monkeypatch.setattr(setup, "list_repos", lambda _c: {"app": str(repo)})

    bot.handle(conn, _message("do clean-up"))

    assert conn.execute("SELECT count(*) FROM requests").fetchone()[0] == 0
    ideas = store.list_ideas(conn)
    assert [idea.original_text for idea in ideas] == ["do clean-up"]
    assert _outbox(conn, "message")[-1]["text"] == (
        f"Saved as idea {ideas[0].id}. Brainstorm or plan it from its card."
    )


def test_do_known_repo_with_non_task_prose_becomes_an_idea(
    conn, token, tmp_path, monkeypatch
):
    repo = tmp_path / "app"
    repo.mkdir(parents=True)
    (repo / ".whyline" / "relay").mkdir(parents=True)
    (repo / ".whyline" / "relay" / "config.toml").write_text(
        'plan = "plan.md"\n', encoding="utf-8"
    )
    (repo / "plan.md").write_text(
        "- [ ] TASK-1: Build rocket\n", encoding="utf-8"
    )
    monkeypatch.setattr(setup, "list_repos", lambda _c: {"app": str(repo)})

    bot.handle(conn, _message("do app laundry"))

    assert conn.execute("SELECT count(*) FROM requests").fetchone()[0] == 0
    ideas = store.list_ideas(conn)
    assert [idea.original_text for idea in ideas] == ["do app laundry"]
    assert _outbox(conn, "message")[-1]["text"] == (
        f"Saved as idea {ideas[0].id}. Brainstorm or plan it from its card."
    )


def test_task_run_stop_button_requires_confirmation(
    conn, token, tmp_path, monkeypatch
):
    repo = tmp_path / "app"
    repo.mkdir()
    monkeypatch.setattr(setup, "list_repos", lambda _c: {"app": str(repo)})

    from whyline.ideas import watch
    from whyline_relay import running

    monkeypatch.setattr(running, "live", lambda root: object())
    stopped = []
    monkeypatch.setattr(watch, "stop_relay", lambda root: stopped.append(root))

    bot.handle(conn, _press("stop:0:0", "cb-stop"))

    assert stopped == []
    confirm_card = _outbox(conn, "message")[-1]
    assert confirm_card["text"] == "Stop the running relay?"
    stop_now = _button(confirm_card, "Stop now")["callback_data"]

    bot.handle(conn, _press(stop_now, "cb-stop-now", update_id=3))

    assert stopped == [repo]
    assert _outbox(conn, "message")[-1]["text"] == "Stopped."


def test_task_run_stop_cancel_invalidates_stop_now(
    conn, token, tmp_path, monkeypatch
):
    repo = tmp_path / "app"
    repo.mkdir()
    monkeypatch.setattr(setup, "list_repos", lambda _c: {"app": str(repo)})

    from whyline.ideas import watch
    from whyline_relay import running

    monkeypatch.setattr(running, "live", lambda root: object())
    stopped = []
    monkeypatch.setattr(watch, "stop_relay", lambda root: stopped.append(root))

    bot.handle(conn, _press("stop:0:0", "cb-stop"))
    confirm_card = _outbox(conn, "message")[-1]
    stop_now = _button(confirm_card, "Stop now")["callback_data"]
    cancel = _button(confirm_card, "Cancel")["callback_data"]

    bot.handle(conn, _press(cancel, "cb-cancel", update_id=3))
    assert _outbox(conn, "message")[-1]["text"] == "Cancelled."

    bot.handle(conn, _press(stop_now, "cb-stale-stop", update_id=4))

    assert stopped == []
    assert _outbox(conn, "message")[-1]["text"] == "No relay running."


def test_task_run_stop_command_requires_confirmation(
    conn, token, tmp_path, monkeypatch
):
    repo = tmp_path / "app"
    repo.mkdir()
    monkeypatch.setattr(setup, "list_repos", lambda _c: {"app": str(repo)})

    from whyline.ideas import watch
    from whyline_relay import running

    monkeypatch.setattr(running, "live", lambda root: object())
    stopped = []
    monkeypatch.setattr(watch, "stop_relay", lambda root: stopped.append(root))

    bot.handle(conn, _message("/stop"))

    assert stopped == []
    confirm_card = _outbox(conn, "message")[-1]
    assert confirm_card["text"] == "Stop the running relay?"
    stop_now = _button(confirm_card, "Stop now")["callback_data"]

    bot.handle(conn, _press(stop_now, "cb-command-stop-now", update_id=3))

    assert stopped == [repo]
    assert _outbox(conn, "message")[-1]["text"] == "Stopped."


def test_task_run_stop_command_finds_live_later_repo(
    conn, token, tmp_path, monkeypatch
):
    idle_repo = tmp_path / "idle"
    idle_repo.mkdir()
    live_repo = tmp_path / "live"
    live_repo.mkdir()
    monkeypatch.setattr(
        setup,
        "list_repos",
        lambda _c: {"idle": str(idle_repo), "live": str(live_repo)},
    )

    from whyline_relay import running

    monkeypatch.setattr(
        running, "live", lambda root: object() if root == live_repo else None
    )

    bot.handle(conn, _message("/stop"))

    confirm_card = _outbox(conn, "message")[-1]
    assert confirm_card["text"] == "Stop the running relay?"
    assert _button(confirm_card, "Stop now")["callback_data"] == "stop_yes:0:0"


def test_task_run_stop_confirmation_only_stops_selected_relay(
    conn, token, tmp_path, monkeypatch
):
    selected_repo = tmp_path / "selected"
    selected_repo.mkdir()
    unrelated_repo = tmp_path / "unrelated"
    unrelated_repo.mkdir()
    monkeypatch.setattr(
        setup,
        "list_repos",
        lambda _c: {
            "selected": str(selected_repo),
            "unrelated": str(unrelated_repo),
        },
    )

    from whyline.ideas import watch
    from whyline_relay import running

    monkeypatch.setattr(running, "live", lambda root: object())
    stopped = []
    monkeypatch.setattr(watch, "stop_relay", lambda root: stopped.append(root))

    bot.handle(conn, _message("/stop"))
    confirm_card = _outbox(conn, "message")[-1]
    stop_now = _button(confirm_card, "Stop now")["callback_data"]

    bot.handle(conn, _press(stop_now, "cb-scoped-stop", update_id=3))

    assert stopped == [selected_repo]
    assert _outbox(conn, "message")[-1]["text"] == "Stopped."


def test_do_free_text_becomes_an_idea(conn, token, tmp_path, monkeypatch):
    repo = tmp_path / "app"
    repo.mkdir(parents=True)
    (repo / ".whyline" / "relay").mkdir(parents=True)
    (repo / ".whyline" / "relay" / "config.toml").write_text('plan = "plan.md"\n[roles]\nimplementer = "grok"\nreviewer = "codex"\n', encoding="utf-8")
    (repo / "plan.md").write_text("- [ ] TASK-1: Build rocket\n", encoding="utf-8")

    monkeypatch.setattr(setup, "list_repos", lambda _c: {"app": str(repo)})

    bot.handle(conn, _message("do build an automated testing pipeline"))

    # No requests created
    assert conn.execute("SELECT count(*) FROM requests").fetchone()[0] == 0

    # Idea created
    ideas = store.list_ideas(conn)
    assert len(ideas) == 1
    assert ideas[0].original_text == "do build an automated testing pipeline"

    # Outbox messages
    messages = [m["text"] for m in _outbox(conn, "message")]
    reply = f"Saved as idea {ideas[0].id}. Brainstorm or plan it from its card."
    assert reply in messages

    # Single-word free text like "do laundry" also becomes an idea
    bot.handle(conn, _message("do laundry", update_id=3, message_id=8))
    ideas = store.list_ideas(conn)
    assert len(ideas) == 2
    assert ideas[1].original_text == "do laundry"

    messages = [m["text"] for m in _outbox(conn, "message")]
    reply2 = f"Saved as idea {ideas[1].id}. Brainstorm or plan it from its card."
    assert reply2 in messages



def test_help_lists_each_enabled_verb_with_an_example(conn, token):
    bot.handle(conn, _message("/help", message_id=9))
    text = _outbox(conn, "message")[0]["text"]
    for name, spec in actions.REGISTRY.items():
        if name in actions.CARD_ONLY:
            assert f"{spec.verb}:" not in text
            continue
        assert f"{spec.verb}: {spec.summary}. Example: " in text


def test_help_drops_a_verb_the_policy_disabled(conn, token):
    actions.set_policy(conn, "remind", enabled=False)
    bot.handle(conn, _message("/help", message_id=9))
    text = _outbox(conn, "message")[0]["text"]
    assert "remind:" not in text
    assert "remember:" in text


def _route_block(route, **extra):
    payload = {"route": route, "confidence": 0.9, **extra}
    return SimpleNamespace(
        exit_code=0, output="```inbox-proposal\n" + json.dumps(payload) + "\n```"
    )


def _route_setup(conn, monkeypatch, tmp_path):
    _set_enabled(["claude", "grok"])
    conn.execute("INSERT INTO kv (key, value) VALUES ('assistant', 'claude')")
    monkeypatch.setattr(bot.capabilities, "can_run_unattended", lambda name: True)
    repo = tmp_path / "app"
    repo.mkdir()
    (repo / "plan.md").write_text("- [ ] TASK-1: Write tests\n", encoding="utf-8")
    monkeypatch.setattr(setup, "list_repos", lambda _c: {"app": str(repo)})


def _routed(conn, text, got, *, update_id=2):
    calls = []

    def run_fn(command, prompt, *args, **kwargs):
        calls.append(prompt)
        return got

    _handle_free(conn, _message(text, update_id=update_id, message_id=6), run_fn=run_fn)
    return calls


def test_writing_task_needs_a_tap(conn, token, monkeypatch, tmp_path):
    _route_setup(conn, monkeypatch, tmp_path)
    got = _route_block("task", action="do_task", fields={"task": "TASK-1"})
    _routed(conn, "please get TASK-1 done", got)
    (req,) = conn.execute("SELECT * FROM requests").fetchall()
    assert req["action"] == "do_task"
    assert req["state"] == "waiting_tap"
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    assert _flat(_button_rows(conn)[-1]) == ["Confirm", "Cancel"]


def test_a_task_naming_an_unknown_value_is_refused_in_the_chat(
    conn, token, monkeypatch, tmp_path
):
    _route_setup(conn, monkeypatch, tmp_path)
    got = _route_block("task", action="do_task", fields={"task": "NO-TASK"})
    _routed(conn, "get NO-TASK done", got)
    assert conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0
    assert "NO-TASK" in _outbox(conn, "message")[-1]["text"]


def test_a_question_and_chat_send_the_routed_reply(conn, token, monkeypatch, tmp_path):
    _route_setup(conn, monkeypatch, tmp_path)
    _routed(conn, "what time is it", _route_block("question", reply="Noon."))
    assert _outbox(conn, "message")[-1]["text"] == "Noon."
    _routed(conn, "thanks", _route_block("chat", reply="Any time."), update_id=3)
    assert _outbox(conn, "message")[-1]["text"] == "Any time."


def test_an_empty_reply_says_there_is_no_answer(conn, token, monkeypatch, tmp_path):
    _route_setup(conn, monkeypatch, tmp_path)
    _routed(conn, "why is the sky blue", _route_block("question", reply=""))
    assert _outbox(conn, "message")[-1]["text"] == "I don't have an answer for that."


def test_the_footer_is_added_when_a_backup_answered(conn, token, monkeypatch, tmp_path):
    _route_setup(conn, monkeypatch, tmp_path)
    monkeypatch.setattr("whyline.ideas.router.footer", lambda routed: "answered by grok")
    _routed(conn, "what time is it", _route_block("question", reply="Noon."))
    assert _outbox(conn, "message")[-1]["text"] == "Noon.\n\nanswered by grok"


def test_an_idea_route_captures_the_message(conn, token, monkeypatch, tmp_path):
    _route_setup(conn, monkeypatch, tmp_path)
    _routed(conn, "a quiet ledger for receipts", _route_block("idea"))
    (idea,) = store.list_ideas(conn)
    assert idea.original_text == "a quiet ledger for receipts"


def test_a_brainstorm_route_captures_then_opens_the_brainstorm_card(
    conn, token, monkeypatch, tmp_path
):
    _route_setup(conn, monkeypatch, tmp_path)
    opened = []
    monkeypatch.setattr(
        bot, "_open_brainstorm", lambda c, row, idea: opened.append(idea.id)
    )
    _routed(conn, "explore a quiet ledger", _route_block("brainstorm"))
    (idea,) = store.list_ideas(conn)
    assert opened == [idea.id]


def test_an_unclear_route_falls_back_to_the_assistant(conn, token, monkeypatch, tmp_path):
    _route_setup(conn, monkeypatch, tmp_path)
    seen = []

    def propose(conn_, text, **kwargs):
        seen.append(text)
        return assistant.Proposal(kind="none", fields={}, summary="s", reply="Which?")

    monkeypatch.setattr(assistant, "propose", propose)
    _routed(conn, "hmm", _route_block("unclear"))
    assert seen == ["hmm"]
    assert _outbox(conn, "message")[-1]["text"] == "Which?"


def test_an_unknown_route_is_sent_as_the_refusal(conn, token, monkeypatch, tmp_path):
    _route_setup(conn, monkeypatch, tmp_path)
    _routed(conn, "hmm", _route_block("banana"))
    assert _outbox(conn, "message")[-1]["text"] == "unknown route banana"


def test_idea_prefix_and_question_mark_shortcuts(conn, token, monkeypatch, tmp_path):
    _route_setup(conn, monkeypatch, tmp_path)
    calls = _routed(conn, "idea: a quiet ledger", _route_block("idea"))
    assert calls == []
    (idea,) = store.list_ideas(conn)
    assert idea.original_text == "a quiet ledger"
    calls = _routed(
        conn, "?what is queued", _route_block("question", reply="Nothing."), update_id=3
    )
    assert len(calls) == 1
    assert _outbox(conn, "message")[-1]["text"] == "Nothing."


def test_a_message_with_an_open_question_is_still_an_answer(
    conn, token, monkeypatch, tmp_path
):
    _route_setup(conn, monkeypatch, tmp_path)
    idea = _capture(conn)
    bot._set_open(conn, CHAT, {"kind": "refine", "idea_id": idea.id})
    calls = []
    monkeypatch.setattr(bot, "_quick_score", lambda *a, **k: calls.append("score"))
    bot.handle(conn, _message("more detail", update_id=2, message_id=6))
    assert calls == ["score"]
    assert conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == 0


def test_stale_tidy_tap_answers_out_of_date(conn, token):
    bot.handle(
        conn,
        {
            "id": 99,
            "chat_id": CHAT,
            "message_id": 12,
            "callback_data": "tidy:keep:2026-12-31:0:deadbeef",
            "handled": 0,
        },
    )
    assert _outbox(conn, "message")[-1]["text"] == bot.REQUEST_OUT_OF_DATE
