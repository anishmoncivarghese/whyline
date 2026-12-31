"""CLI coverage for `whyline idea`."""

import os
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from whyline import cli
from whyline.agents import launchd, telegram
from whyline.ideas import actions, documents, email_in, reminders, store, telegram_in

posix_modes = pytest.mark.skipif(os.name == "nt", reason="Windows files have no POSIX mode bits")


TOKEN = "123:secret"
_WEBHOOK_BLOCKED = (
    "this bot has a webhook, so Telegram refuses polling; "
    "use a separate bot for whyline, or remove the webhook if nothing else uses it"
)
_CONFLICT = "another program is reading this bot's messages, or it has a webhook"


@pytest.fixture
def ideas_home(tmp_path, monkeypatch):
    home = tmp_path / "ideas"
    monkeypatch.setenv("WHYLINE_IDEAS_HOME", str(home))
    # The doctor also reads ~/.whyline/agents (the morning brief), so keep
    # it off this Mac's real agents too.
    user_home = tmp_path / "user-home"
    user_home.mkdir()
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setenv("USERPROFILE", str(user_home))
    return home


@pytest.fixture(autouse=True)
def _no_live_telegram_token(monkeypatch):
    """Doctor must not call Telegram with this Mac's real bot token."""
    monkeypatch.setattr(telegram, "token_get", lambda **_kwargs: None)


@pytest.fixture
def pdf_available(monkeypatch):
    """Doctor tests unrelated to PDF must not depend on the host platform."""
    monkeypatch.setattr(
        documents,
        "probe_pdf",
        lambda run=None: documents.PdfResult("appkit"),
    )


def invoke(argv, capsys):
    code = cli.main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _payload(**overrides):
    data = {
        "title": "Local idea inbox",
        "problem": "Ideas vanish before they are judged.",
        "users": "One person capturing ideas from their phone.",
        "usefulness": 7,
        "complexity_mvp": 4,
        "complexity_full": 8,
        "verdict": "YES",
        "confidence": "medium",
        "existing": [
            {
                "name": "Notion",
                "url": "https://notion.so",
                "how_it_differs": "A workspace, not a scored inbox.",
            }
        ],
        "sources": [{"url": "https://notion.so", "title": "Notion"}],
        "deploy": "On this Mac, beside Whyline.",
        "risks": ["The score depends on the pages opened."],
        "next_step": "Ship capture and one scored report.",
    }
    data.update(overrides)
    return data


def _wrap(payload):
    return f"notes\n```idea-report\n{json.dumps(payload)}\n```\n"


def _runner(replies):
    calls = []
    queue = list(replies)

    def run_fn(command, prompt, **kwargs):
        calls.append({"prompt": prompt, "agent_name": kwargs.get("agent_name")})
        item = queue.pop(0)
        return SimpleNamespace(exit_code=0, output=item)

    return calls, run_fn


def _add(capsys, text):
    code, out, err = invoke(["idea", "add", text], capsys)
    assert code == 0, err
    lines = [line for line in out.splitlines() if line.strip()]
    assert lines[0].isdigit()
    assert Path(lines[-1]).is_file()
    return lines[0]


def test_add_then_list_shows_the_idea(ideas_home, capsys):
    idea_id = _add(capsys, "Ship a local idea inbox")

    code, out, err = invoke(["idea", "list"], capsys)

    assert code == 0, err
    assert f"{idea_id}  captured  Ship a local idea inbox" in out


def test_drop_then_reopen_round_trips(ideas_home, capsys):
    idea_id = _add(capsys, "Round trip")

    code, out, err = invoke(["idea", "drop", idea_id], capsys)
    assert code == 0, err
    assert f"idea {idea_id}  dropped" in out
    code, out, err = invoke(["idea", "list", "--status", "dropped"], capsys)
    assert code == 0, err
    assert f"{idea_id}  dropped  Round trip" in out

    code, out, err = invoke(["idea", "reopen", idea_id], capsys)
    assert code == 0, err
    assert f"idea {idea_id}  captured" in out
    code, out, err = invoke(["idea", "list"], capsys)
    assert f"{idea_id}  captured  Round trip" in out
    code, out, err = invoke(["idea", "list", "--status", "dropped"], capsys)
    assert idea_id not in out
    assert code == 0, err


def test_score_with_a_fake_runner_prints_the_scores(ideas_home, capsys, monkeypatch):
    calls, run_fn = _runner([_wrap(_payload())])
    monkeypatch.setattr("whyline_relay.agents.run", run_fn)
    idea_id = _add(capsys, "Score this idea")

    code, out, err = invoke(["idea", "score", idea_id, "--agent", "claude"], capsys)

    assert code == 0, err
    assert "agent: claude" in out
    assert "usefulness: 7" in out
    assert "complexity_mvp: 4" in out
    assert "complexity_full: 8" in out
    assert "verdict: YES" in out
    assert Path(out.splitlines()[-1]).is_file()
    assert [call["agent_name"] for call in calls] == ["claude"]

    code, shown, err = invoke(["idea", "show", idea_id], capsys)
    assert code == 0, err
    assert "Usefulness: 7/9" in shown
    assert "documents:" in shown
    assert "brainstorm:" in shown
    assert "history:" in shown
    assert "captured -> scoring" in shown
    assert "scoring -> scored" in shown


def test_refine_appends_context_and_scores_again(ideas_home, capsys, monkeypatch):
    calls, run_fn = _runner(
        [
            _wrap(_payload(title="First cut")),
            _wrap(_payload(title="Second cut", usefulness=6, verdict="NOT YET")),
        ]
    )
    monkeypatch.setattr("whyline_relay.agents.run", run_fn)
    idea_id = _add(capsys, "Keep a private ledger")
    code, _out, err = invoke(["idea", "score", idea_id, "--agent", "claude"], capsys)
    assert code == 0, err

    code, out, err = invoke(
        ["idea", "refine", idea_id, "Ship it on this Mac", "--agent", "codex"],
        capsys,
    )

    assert code == 0, err
    assert "agent: codex" in out
    assert "usefulness: 6" in out
    assert "verdict: NOT YET" in out
    assert "Ship it on this Mac" in calls[-1]["prompt"]
    code, shown, err = invoke(["idea", "show", idea_id], capsys)
    assert code == 0, err
    assert "Ship it on this Mac" in shown
    assert "scored -> scored" in shown
    assert "scored -> scoring" in shown
    assert "Second cut" in shown
    assert "# Second cut" in shown or "title: Second cut" in shown


def test_doctor_reports_an_unwritable_workbook(ideas_home, capsys, monkeypatch):
    ideas_home.mkdir()
    ideas_home.chmod(0o700)
    workbook = ideas_home / "ideas.xlsx"
    workbook.write_bytes(b"locked")
    workbook.chmod(0o444)
    monkeypatch.setattr(
        documents,
        "probe_pdf",
        lambda run=None: documents.PdfResult(None, "PDF was empty"),
    )

    code, out, err = invoke(["idea", "doctor"], capsys)

    text = out + err
    assert code == 1
    assert "workbook is not writable" in text
    assert "fail   pdf: PDF was empty" in text
    assert "Traceback" not in text
    if os.name != "nt":  # Windows files have no POSIX mode bits
        assert ideas_home.stat().st_mode & 0o777 == 0o700


@posix_modes
def test_doctor_reports_a_0755_folder_and_leaves_it(ideas_home, capsys):
    ideas_home.mkdir()
    ideas_home.chmod(0o755)

    code, out, err = invoke(["idea", "doctor"], capsys)

    text = out + err
    assert code == 1
    assert f"{ideas_home} mode is 0755, expected 0700" in text
    assert ideas_home.stat().st_mode & 0o777 == 0o755
    assert not (ideas_home / "ideas.sqlite3").exists()
    assert list(ideas_home.iterdir()) == []


def test_doctor_does_not_create_an_absent_ledger(ideas_home, capsys):
    ideas_home.mkdir()
    ideas_home.chmod(0o700)
    database = ideas_home / "ideas.sqlite3"

    code, out, err = invoke(["idea", "doctor"], capsys)

    text = out + err
    assert code == 1
    assert f"ideas database is missing ({database})" in text
    assert not database.exists()
    assert list(ideas_home.iterdir()) == []
    if os.name != "nt":  # Windows files have no POSIX mode bits
        assert ideas_home.stat().st_mode & 0o777 == 0o700


def test_doctor_reads_an_existing_ledger_without_changing_it(ideas_home, capsys):
    ideas_home.mkdir()
    ideas_home.chmod(0o700)
    conn = store.connect()
    conn.close()
    database = ideas_home / "ideas.sqlite3"
    before = database.read_bytes()
    mode = database.stat().st_mode & 0o777

    _code, out, err = invoke(["idea", "doctor"], capsys)

    text = out + err
    assert f"ok     schema: schema version {store.SCHEMA_VERSION}" in text
    if os.name != "nt":  # Windows files have no POSIX mode bits
        assert f"ok     folder: {ideas_home} mode 0700" in text
        assert database.stat().st_mode & 0o777 == mode
    assert database.read_bytes() == before
    if os.name != "nt":  # Windows files have no POSIX mode bits
        assert ideas_home.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize(
    "argv",
    [
        ["idea", "show", "42"],
        ["idea", "score", "42"],
        ["idea", "drop", "42"],
        ["idea", "reopen", "42"],
        ["idea", "refine", "42", "more context"],
    ],
)
def test_unknown_id_exits_1(ideas_home, capsys, argv):
    code, _out, err = invoke(argv, capsys)
    assert code == 1
    assert "no idea 42" in err


def test_agents_sets_the_default_used_by_score(ideas_home, capsys, monkeypatch):
    calls, run_fn = _runner([_wrap(_payload())])
    monkeypatch.setattr("whyline_relay.agents.run", run_fn)
    idea_id = _add(capsys, "Use the saved default")
    code, out, err = invoke(["idea", "agents", "codex"], capsys)
    assert code == 0, err
    assert out.splitlines()[0] == "codex"

    code, out, err = invoke(["idea", "score", idea_id], capsys)

    assert code == 0, err
    assert "agent: codex" in out
    assert [call["agent_name"] for call in calls] == ["codex"]


HINT = "Enable {agent} in Settings or choose another provider."


@pytest.fixture(autouse=True)
def _isolate_global_account(monkeypatch, tmp_path):
    from whyline import account

    home = tmp_path / "whyline-account"
    home.mkdir()
    monkeypatch.setattr(account.paths, "global_whyline_dir", lambda: home)


def _set_enabled(monkeypatch, tmp_path, enabled):
    from whyline import account

    account.save_global({
        name: {"enabled": name in set(enabled), "available": True}
        for name in account.AGENT_ORDER
    })


def test_agents_refuses_a_disabled_provider(ideas_home, capsys, monkeypatch, tmp_path):
    _set_enabled(monkeypatch, tmp_path, {"codex"})
    code, _out, err = invoke(["idea", "agents", "claude"], capsys)
    assert code == 1
    assert HINT.format(agent="claude") in err
    conn = store.connect()
    try:
        row = conn.execute(
            "SELECT value FROM kv WHERE key = 'default_agents'"
        ).fetchone()
    finally:
        conn.close()
    assert row is None


def test_score_refuses_a_disabled_named_agent_before_invocation(
    ideas_home, capsys, monkeypatch, tmp_path,
):
    _set_enabled(monkeypatch, tmp_path, {"codex"})
    calls, run_fn = _runner([_wrap(_payload())])
    monkeypatch.setattr("whyline_relay.agents.run", run_fn)
    idea_id = _add(capsys, "Score with a disabled agent")
    code, _out, err = invoke(["idea", "score", idea_id, "--agent", "claude"], capsys)
    assert code == 1
    assert HINT.format(agent="claude") in err
    assert calls == []


def test_score_uses_enabled_backup_from_the_saved_chain(
    ideas_home, capsys, monkeypatch, tmp_path,
):
    _set_enabled(monkeypatch, tmp_path, {"claude", "codex"})
    calls, run_fn = _runner([_wrap(_payload())])
    monkeypatch.setattr("whyline_relay.agents.run", run_fn)
    idea_id = _add(capsys, "Use the enabled backup")
    code, _out, err = invoke(["idea", "agents", "claude", "codex"], capsys)
    assert code == 0, err
    _set_enabled(monkeypatch, tmp_path, {"codex"})
    code, out, err = invoke(["idea", "score", idea_id], capsys)
    assert code == 0, err
    assert "agent: codex" in out
    assert [call["agent_name"] for call in calls] == ["codex"]


def test_doctor_reports_a_saved_disabled_agent(
    ideas_home, capsys, monkeypatch, tmp_path, pdf_available,
):
    ideas_home.mkdir()
    ideas_home.chmod(0o700)
    _set_enabled(monkeypatch, tmp_path, {"claude", "codex"})
    invoke(["idea", "agents", "claude", "codex"], capsys)
    _set_enabled(monkeypatch, tmp_path, {"codex"})
    code, out, err = invoke(["idea", "doctor"], capsys)
    text = out + err
    assert HINT.format(agent="claude") in text


def test_assistant_refuses_a_disabled_provider(
    ideas_home, capsys, monkeypatch, tmp_path,
):
    _set_enabled(monkeypatch, tmp_path, {"codex"})
    code, _out, err = invoke(["idea", "assistant", "claude"], capsys)
    assert code == 1
    assert HINT.format(agent="claude") in err


def test_documents_stores_the_format(ideas_home, capsys):
    code, out, err = invoke(["idea", "documents", "word"], capsys)
    assert code == 0, err
    assert out.strip() == "word"
    assert not (ideas_home / "ideas.xlsx").exists()
    conn = store.connect()
    try:
        row = conn.execute(
            "SELECT value FROM kv WHERE key = 'doc_formats'"
        ).fetchone()
    finally:
        conn.close()
    assert row["value"] == "word"


def _answers(monkeypatch, replies):
    prompts = []
    pending = iter(replies)

    def ask(prompt=""):
        prompts.append(prompt)
        return next(pending)

    monkeypatch.setattr("builtins.input", ask)
    return prompts


def _secret(monkeypatch, token=TOKEN):
    seen = []

    def hidden(prompt=""):
        seen.append(prompt)
        return token

    monkeypatch.setattr("getpass.getpass", hidden)
    return seen


def _token_box(monkeypatch, current=None):
    saved = {"token": current}

    def token_get(**_kwargs):
        return saved["token"]

    def token_set(token, **_kwargs):
        saved["token"] = token

    monkeypatch.setattr(telegram, "token_get", token_get)
    monkeypatch.setattr(telegram, "token_set", token_set)
    return saved


def _http(monkeypatch, routes):
    methods = []

    def http(method, _token, _fields, _files):
        methods.append(method)
        if method not in routes:
            raise AssertionError(method)
        item = routes[method]
        if isinstance(item, Exception):
            raise type(item)(str(item))
        return item

    monkeypatch.setattr(telegram, "_http", http)
    return methods


def _quiet_launchd(monkeypatch):
    turned = []
    monkeypatch.setattr(launchd, "supported", lambda: True)
    monkeypatch.setattr(launchd, "turn_on", lambda: turned.append("on"))
    monkeypatch.setattr(
        launchd,
        "status",
        lambda: launchd.Status(loaded=True, plist=None, last_tick=""),
    )
    return turned


def _private_home(tmp_path, monkeypatch):
    import pathlib

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(pathlib.Path, "home", lambda: home)
    return home


def _kv(conn, key, value):
    conn.execute(
        """
        INSERT INTO kv (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )


def _ready_inbox(ideas_home, _monkeypatch):
    ideas_home.mkdir(exist_ok=True)
    ideas_home.chmod(0o700)
    return store.connect()


def test_setup_without_a_token_allows_the_only_private_chat_and_turns_the_service_on(
    ideas_home, capsys, monkeypatch, tmp_path
):
    _private_home(tmp_path, monkeypatch)
    saved = _token_box(monkeypatch)
    prompts = _answers(monkeypatch, ["", "", "y"])
    secrets = _secret(monkeypatch)
    methods = _http(
        monkeypatch,
        {
            "getMe": {"ok": True, "result": {"username": "InboxBot"}},
            "setMyDescription": {"ok": True, "result": True},
            "setMyShortDescription": {"ok": True, "result": True},
            "getUpdates": {
                "ok": True,
                "result": [
                    {
                        "message": {
                            "chat": {
                                "id": 11,
                                "type": "private",
                                "first_name": "Anish",
                                "last_name": "V",
                            }
                        }
                    },
                    {
                        "message": {
                            "chat": {
                                "id": -100,
                                "type": "supergroup",
                                "title": "Family",
                            }
                        }
                    },
                ],
            },
        },
    )
    turned = _quiet_launchd(monkeypatch)

    code, out, err = invoke(["idea", "telegram", "setup"], capsys)

    text = out + err
    assert code == 0, err
    assert TOKEN not in text
    assert "Connected to @InboxBot" in out
    assert "Keeping it" not in out
    assert secrets and "hidden" in secrets[0]
    assert methods == [
        "getMe",
        "getUpdates",
        "setMyDescription",
        "setMyShortDescription",
    ]
    allow = [prompt for prompt in prompts if prompt.startswith("Allow ")]
    assert len(allow) == 1
    assert "(11)" in allow[0]
    assert "Family" not in allow[0] and "-100" not in allow[0]
    assert any(prompt.startswith("Turn the inbox on") for prompt in prompts)
    assert "Inbox on." in out
    assert turned == ["on"]
    assert not (ideas_home / "ideas.xlsx").exists()
    conn = store.connect()
    try:
        assert telegram_in.allowed_chats(conn) == [11]
        assert conn.execute(
            "SELECT value FROM kv WHERE key = 'enabled'"
        ).fetchone()[0] == "on"
    finally:
        conn.close()
    assert saved["token"] == TOKEN


def test_setup_with_a_token_asks_which_private_chat_and_never_offers_a_group(
    ideas_home, capsys, monkeypatch
):
    _token_box(monkeypatch, TOKEN)
    prompts = _answers(monkeypatch, ["22", "n"])
    secrets = _secret(monkeypatch)
    methods = _http(
        monkeypatch,
        {
            "getMe": {"ok": True, "result": {"username": "InboxBot"}},
            "setMyDescription": {"ok": True, "result": True},
            "setMyShortDescription": {"ok": True, "result": True},
        },
    )
    monkeypatch.setattr(
        telegram,
        "known_chats",
        lambda: {
            11: "Anish V (private)",
            22: "Sam Q (private)",
            -100: "Family (group)",
        },
    )
    turned = _quiet_launchd(monkeypatch)

    code, out, err = invoke(["idea", "telegram", "setup"], capsys)

    text = out + err + "\n".join(prompts)
    assert code == 0, err
    assert TOKEN not in text
    assert secrets == []
    assert methods == ["getMe", "setMyDescription", "setMyShortDescription"]
    assert "Keeping it" in out
    assert "@InboxBot" in out
    assert any(
        prompt.startswith("Which private chat id should the inbox read?")
        for prompt in prompts
    )
    assert "Anish V (private)  (11)" in out
    assert "Sam Q (private)  (22)" in out
    assert "Family" not in text and "-100" not in text
    assert "Sam Q (private)  (22)  allowed" in out
    assert "Inbox left off" in out
    assert turned == []
    conn = store.connect()
    try:
        assert telegram_in.allowed_chats(conn) == [22]
        row = conn.execute(
            "SELECT value FROM kv WHERE key = 'enabled'"
        ).fetchone()
    finally:
        conn.close()
    assert row is None


def test_setup_again_changes_nothing(ideas_home, capsys, monkeypatch):
    _token_box(monkeypatch, TOKEN)
    monkeypatch.setattr(
        telegram,
        "known_chats",
        lambda: {
            11: "Anish V (private)",
            22: "Sam Q (private)",
            -100: "Family (group)",
        },
    )
    _http(
        monkeypatch,
        {
            "getMe": {"ok": True, "result": {"username": "InboxBot"}},
            "setMyDescription": {"ok": True, "result": True},
            "setMyShortDescription": {"ok": True, "result": True},
        },
    )
    turned = _quiet_launchd(monkeypatch)
    conn = store.connect()
    try:
        telegram_in.allow(conn, 22)
        _kv(conn, "enabled", "on")
        before = conn.execute(
            "SELECT value FROM kv WHERE key = 'telegram_allow'"
        ).fetchone()[0]
    finally:
        conn.close()

    def refuse(prompt=""):
        raise AssertionError(prompt)

    monkeypatch.setattr("builtins.input", refuse)
    monkeypatch.setattr("getpass.getpass", refuse)
    monkeypatch.setattr(telegram, "token_set", lambda *_args, **_kwargs: refuse())

    code, out, err = invoke(["idea", "telegram", "setup"], capsys)

    assert code == 0, err
    assert TOKEN not in out + err
    assert "Keeping it" in out
    assert "Already allowed: Sam Q (private)  (22)" in out
    assert "Inbox already on." in out
    assert "Family" not in out and "-100" not in out
    assert turned == []
    conn = store.connect()
    try:
        assert conn.execute(
            "SELECT value FROM kv WHERE key = 'telegram_allow'"
        ).fetchone()[0] == before
        assert conn.execute(
            "SELECT value FROM kv WHERE key = 'enabled'"
        ).fetchone()[0] == "on"
    finally:
        conn.close()


def test_agents_saves_without_touching_an_unwritable_workbook(ideas_home, capsys):
    ideas_home.mkdir()
    ideas_home.chmod(0o700)
    workbook = ideas_home / "ideas.xlsx"
    workbook.write_bytes(b"locked")
    workbook.chmod(0o444)
    before = workbook.stat().st_mtime_ns

    code, out, err = invoke(["idea", "agents", "claude", "codex"], capsys)

    assert code == 0, err
    assert out.strip() == "claude codex"
    assert "ideas.xlsx" not in out
    assert workbook.stat().st_mtime_ns == before
    assert workbook.read_bytes() == b"locked"
    conn = store.connect()
    try:
        row = conn.execute(
            "SELECT value FROM kv WHERE key = 'default_agents'"
        ).fetchone()
    finally:
        conn.close()
    assert json.loads(row["value"]) == ["claude", "codex"]


def test_assistant_saves_without_writing_the_workbook(ideas_home, capsys):
    code, out, err = invoke(
        ["idea", "assistant", "grok", "--backup", "codex"], capsys
    )
    assert code == 0, err
    assert out.strip() == "grok codex"
    assert not (ideas_home / "ideas.xlsx").exists()


def test_doctor_telegram_checks_pass(
    ideas_home, capsys, monkeypatch, pdf_available
):
    conn = _ready_inbox(ideas_home, monkeypatch)
    try:
        _kv(conn, telegram_in.ALLOW_KEY, json.dumps([11]))
        _kv(conn, "enabled", "on")
    finally:
        conn.close()
    database = ideas_home / "ideas.sqlite3"
    before = database.read_bytes()
    monkeypatch.setattr(telegram, "token_get", lambda **_kwargs: TOKEN)
    methods = _http(
        monkeypatch,
        {
            "getMe": {"ok": True, "result": {"username": "InboxBot"}},
            "getWebhookInfo": {"ok": True, "result": {"url": ""}},
        },
    )

    code, out, err = invoke(["idea", "doctor"], capsys)

    text = out + err
    assert code == 0, err
    assert TOKEN not in text
    assert "ok     telegram token: @InboxBot" in text
    assert "ok     allowed chats: 1" in text
    assert "ok     service: on" in text
    assert "ok     webhook: none" in text
    assert methods == ["getMe", "getWebhookInfo"]
    assert database.read_bytes() == before


def test_doctor_reports_a_missing_telegram_token(ideas_home, capsys, monkeypatch):
    conn = _ready_inbox(ideas_home, monkeypatch)
    try:
        _kv(conn, telegram_in.ALLOW_KEY, json.dumps([11]))
        _kv(conn, "enabled", "on")
    finally:
        conn.close()

    def http(*_args, **_kwargs):
        raise AssertionError("doctor called Telegram")

    monkeypatch.setattr(telegram, "_http", http)

    code, out, err = invoke(["idea", "doctor"], capsys)

    text = out + err
    assert code == 1
    assert "fail   telegram token: run whyline idea telegram setup" in text
    assert "warn   webhook: no bot token" in text
    assert TOKEN not in text


def test_doctor_reports_no_allowed_chat(ideas_home, capsys, monkeypatch):
    conn = _ready_inbox(ideas_home, monkeypatch)
    try:
        _kv(conn, "enabled", "on")
    finally:
        conn.close()
    monkeypatch.setattr(telegram, "token_get", lambda **_kwargs: TOKEN)
    _http(
        monkeypatch,
        {
            "getMe": {"ok": True, "result": {"username": "InboxBot"}},
            "getWebhookInfo": {"ok": True, "result": {"url": ""}},
        },
    )

    code, out, err = invoke(["idea", "doctor"], capsys)

    text = out + err
    assert code == 1
    assert TOKEN not in text
    assert "fail   allowed chats: none" in text
    assert "ok     telegram token: @InboxBot" in text


def test_doctor_warns_when_the_service_is_off(
    ideas_home, capsys, monkeypatch, pdf_available
):
    conn = _ready_inbox(ideas_home, monkeypatch)
    try:
        _kv(conn, telegram_in.ALLOW_KEY, json.dumps([11, 22]))
    finally:
        conn.close()
    monkeypatch.setattr(telegram, "token_get", lambda **_kwargs: TOKEN)
    _http(
        monkeypatch,
        {
            "getMe": {"ok": True, "result": {"username": "InboxBot"}},
            "getWebhookInfo": {"ok": True, "result": {"url": ""}},
        },
    )

    code, out, err = invoke(["idea", "doctor"], capsys)

    text = out + err
    assert code == 0, err
    assert TOKEN not in text
    assert "warn   service: off; run whyline idea service on" in text
    assert "fail   service" not in text
    assert "ok     allowed chats: 2" in text


def test_doctor_fails_when_the_bot_has_a_webhook(ideas_home, capsys, monkeypatch):
    conn = _ready_inbox(ideas_home, monkeypatch)
    try:
        _kv(conn, telegram_in.ALLOW_KEY, json.dumps([11]))
        _kv(conn, "enabled", "on")
    finally:
        conn.close()
    monkeypatch.setattr(telegram, "token_get", lambda **_kwargs: TOKEN)
    methods = _http(
        monkeypatch,
        {
            "getMe": {"ok": True, "result": {"username": "InboxBot"}},
            "getWebhookInfo": {
                "ok": True,
                "result": {"url": f"https://example.test/hook/{TOKEN}"},
            },
        },
    )

    code, out, err = invoke(["idea", "doctor"], capsys)

    text = out + err
    assert code == 1
    assert TOKEN not in text
    assert f"fail   webhook: {_WEBHOOK_BLOCKED}" in text
    assert "getUpdates" not in methods
    assert "deleteWebhook" not in methods


def test_doctor_warns_when_the_webhook_check_cannot_reach_telegram(
    ideas_home, capsys, monkeypatch, pdf_available
):
    conn = _ready_inbox(ideas_home, monkeypatch)
    try:
        _kv(conn, telegram_in.ALLOW_KEY, json.dumps([11]))
        _kv(conn, "enabled", "on")
    finally:
        conn.close()
    monkeypatch.setattr(telegram, "token_get", lambda **_kwargs: TOKEN)
    _http(
        monkeypatch,
        {
            "getMe": {"ok": True, "result": {"username": "InboxBot"}},
            "getWebhookInfo": OSError("down"),
        },
    )

    code, out, err = invoke(["idea", "doctor"], capsys)

    text = out + err
    assert code == 0, err
    assert TOKEN not in text
    assert "warn   webhook: no connection to Telegram" in text


def test_doctor_fails_the_service_check_while_a_poll_error_is_set(
    ideas_home, capsys, monkeypatch
):
    conn = _ready_inbox(ideas_home, monkeypatch)
    try:
        _kv(conn, telegram_in.ALLOW_KEY, json.dumps([11]))
        _kv(conn, "enabled", "on")
        _kv(
            conn,
            telegram_in.LAST_ERROR_KEY,
            json.dumps(
                {
                    "at": "2026-10-20T12:00:00.000Z",
                    "code": 409,
                    "message": _CONFLICT,
                }
            ),
        )
    finally:
        conn.close()
    monkeypatch.setattr(telegram, "token_get", lambda **_kwargs: TOKEN)
    _http(
        monkeypatch,
        {
            "getMe": {"ok": True, "result": {"username": "InboxBot"}},
            "getWebhookInfo": {"ok": True, "result": {"url": ""}},
        },
    )

    code, out, err = invoke(["idea", "doctor"], capsys)

    text = out + err
    assert code == 1
    assert TOKEN not in text
    assert "fail   service: Last Telegram error at 2026-10-20T12:00:00.000Z: " in text
    assert _CONFLICT in text
    assert "ok     service" not in text


_DESCRIPTION = (
    "Replies only while Studio's Mac is on and awake. "
    "Messages wait about a day."
)


def test_computer_name_falls_back_to_your():
    def refuse(*_args, **_kwargs):
        raise OSError("no scutil")

    assert telegram_in.computer_name(run=refuse) == "your"
    assert telegram_in.expectation("your") == (
        "Replies only while your Mac is on and awake. "
        "Messages wait about a day."
    )

    def failed(argv, **_kwargs):
        assert argv == ["scutil", "--get", "ComputerName"]
        return SimpleNamespace(returncode=1, stdout="\n", stderr="")

    assert telegram_in.computer_name(run=failed) == "your"


def test_setup_sets_the_bot_description_once(ideas_home, capsys, monkeypatch):
    _token_box(monkeypatch, TOKEN)
    monkeypatch.setattr(telegram_in, "computer_name", lambda **_kwargs: "Studio")
    monkeypatch.setattr(telegram, "known_chats", lambda: {11: "Anish V (private)"})
    _answers(monkeypatch, ["", "n", "n"])
    calls = []

    def http(method, _token, fields, _files):
        calls.append((method, dict(fields)))
        if method == "getMe":
            return {"ok": True, "result": {"username": "InboxBot"}}
        return {"ok": True, "result": True}

    monkeypatch.setattr(telegram, "_http", http)
    _quiet_launchd(monkeypatch)

    code, _out, err = invoke(["idea", "telegram", "setup"], capsys)

    assert code == 0, err
    assert [item for item in calls if item[0] != "getMe"] == [
        ("setMyDescription", {"description": _DESCRIPTION}),
        ("setMyShortDescription", {"short_description": _DESCRIPTION}),
    ]
    conn = store.connect()
    try:
        stored = conn.execute(
            "SELECT value FROM kv WHERE key = ?",
            (telegram_in.DESCRIPTION_KEY,),
        ).fetchone()[0]
    finally:
        conn.close()
    assert stored == _DESCRIPTION

    calls.clear()
    code, _out, err = invoke(["idea", "telegram", "setup"], capsys)

    assert code == 0, err
    assert [method for method, _fields in calls] == ["getMe"]


def test_service_on_sets_the_bot_description_once(ideas_home, capsys, monkeypatch):
    _token_box(monkeypatch, TOKEN)
    monkeypatch.setattr(telegram_in, "computer_name", lambda **_kwargs: "Studio")
    calls = []

    def http(method, _token, fields, _files):
        calls.append((method, dict(fields)))
        return {"ok": True, "result": True}

    monkeypatch.setattr(telegram, "_http", http)
    _quiet_launchd(monkeypatch)

    code, out, err = invoke(["idea", "service", "on"], capsys)

    assert code == 0, err
    assert out.strip() == "Inbox on."
    assert calls == [
        ("setMyDescription", {"description": _DESCRIPTION}),
        ("setMyShortDescription", {"short_description": _DESCRIPTION}),
    ]

    calls.clear()
    code, out, err = invoke(["idea", "service", "on"], capsys)

    assert code == 0, err
    assert calls == []


def test_a_description_failure_is_reported_by_doctor_and_not_raised(
    ideas_home, capsys, monkeypatch
):
    ready = _ready_inbox(ideas_home, monkeypatch)
    ready.close()
    _token_box(monkeypatch, TOKEN)
    monkeypatch.setattr(telegram_in, "computer_name", lambda **_kwargs: "Studio")
    monkeypatch.setattr(telegram, "known_chats", lambda: {11: "Anish V (private)"})
    _answers(monkeypatch, ["", "n"])

    def http(method, _token, _fields, _files):
        if method == "getMe":
            return {"ok": True, "result": {"username": "InboxBot"}}
        if method == "getWebhookInfo":
            return {"ok": True, "result": {"url": ""}}
        if method == "setMyDescription":
            return {
                "ok": False,
                "error_code": 400,
                "description": "Bad Request: too long",
            }
        raise AssertionError(method)

    monkeypatch.setattr(telegram, "_http", http)

    code, _out, err = invoke(["idea", "telegram", "setup"], capsys)

    assert code == 0, err
    conn = store.connect()
    try:
        saved = conn.execute(
            "SELECT value FROM kv WHERE key = ?",
            (telegram_in.DESCRIPTION_KEY,),
        ).fetchone()
        error = conn.execute(
            "SELECT value FROM kv WHERE key = ?",
            (telegram_in.DESCRIPTION_ERROR_KEY,),
        ).fetchone()[0]
    finally:
        conn.close()
    assert saved is None
    assert error == "Bad Request: too long"

    code, out, err = invoke(["idea", "doctor"], capsys)

    text = out + err
    assert code == 1
    assert TOKEN not in text
    assert "fail   bot description: Bad Request: too long" in text


def test_doctor_reports_the_appkit_route(ideas_home, capsys, monkeypatch):
    ideas_home.mkdir()
    ideas_home.chmod(0o700)
    monkeypatch.setattr(
        documents,
        "probe_pdf",
        lambda run=None: documents.PdfResult("appkit"),
    )

    _code, out, err = invoke(["idea", "doctor"], capsys)

    assert "ok     pdf: AppKit" in out + err
    assert "Traceback" not in err


def test_doctor_warns_when_pdf_is_plain_text_only(ideas_home, capsys, monkeypatch):
    ideas_home.mkdir()
    ideas_home.chmod(0o700)
    monkeypatch.setattr(
        documents,
        "probe_pdf",
        lambda run=None: documents.PdfResult("plain"),
    )

    _code, out, err = invoke(["idea", "doctor"], capsys)

    text = out + err
    assert "warn   pdf: plain text only" in text
    assert "fail   pdf:" not in text
    assert "Traceback" not in text


def test_doctor_fails_cleanly_when_no_pdf_route_works(ideas_home, capsys, monkeypatch):
    ideas_home.mkdir()
    ideas_home.chmod(0o700)
    monkeypatch.setattr(
        documents,
        "probe_pdf",
        lambda run=None: documents.PdfResult(None, "AppKit: PDF was empty; plain text: PDF was empty"),
    )

    code, out, err = invoke(["idea", "doctor"], capsys)

    text = out + err
    assert code == 1
    assert "fail   pdf: AppKit: PDF was empty; plain text: PDF was empty" in text
    assert "Traceback" not in text


@pytest.mark.skipif(sys.platform != "darwin", reason="AppKit PDF rendering needs macOS")
def test_doctor_proves_the_pdf_route_on_this_mac(ideas_home, capsys):
    ideas_home.mkdir()
    ideas_home.chmod(0o700)

    _code, out, err = invoke(["idea", "doctor"], capsys)

    assert "ok     pdf: AppKit" in out + err
    assert "Traceback" not in err


def test_email_authserv_saves_through_set_authserv(ideas_home, capsys, monkeypatch):
    called = []
    real = email_in.set_authserv

    def spy(conn, value):
        called.append(value)
        return real(conn, value)

    monkeypatch.setattr(email_in, "set_authserv", spy)
    code, out, err = invoke(["idea", "email", "authserv", "mx.microsoft.com"], capsys)
    assert code == 0, err
    assert called == ["mx.microsoft.com"]
    assert out.strip() == "mx.microsoft.com"
    conn = store.connect()
    try:
        row = conn.execute(
            "SELECT value FROM kv WHERE key = ?", (email_in.AUTHSERV_KEY,)
        ).fetchone()
    finally:
        conn.close()
    assert row["value"] == "mx.microsoft.com"
    code, out, err = invoke(["idea", "email", "authserv"], capsys)
    assert code == 0, err
    assert out.strip() == "mx.microsoft.com"


def test_doctor_reports_unset_email_authserv(
    ideas_home, capsys, monkeypatch, pdf_available
):
    ideas_home.mkdir()
    ideas_home.chmod(0o700)
    code, out, err = invoke(["idea", "doctor"], capsys)
    text = out + err
    assert email_in.AUTHSERV_UNSET_NOTE in text
    assert "email authserv" in text


def _action_line(out, name):
    for line in out.splitlines():
        if line.split()[:1] == [name]:
            return line
    raise AssertionError(f"no row for {name} in:\n{out}")


def test_actions_list_shows_defaults(ideas_home, capsys):
    code, out, err = invoke(["idea", "actions", "list"], capsys)
    assert code == 0, err
    lines = [line for line in out.splitlines() if line.strip()]
    assert [line.split()[0] for line in lines] == list(actions.REGISTRY)
    for name, spec in actions.REGISTRY.items():
        line = _action_line(out, name)
        assert f"{name}  on  {spec.default_approval}  {spec.summary}" == line


def test_actions_set_updates_policy(ideas_home, capsys):
    code, out, err = invoke(
        ["idea", "actions", "set", "capture", "--off", "--approval", "tap"],
        capsys,
    )
    assert code == 0, err
    spec = actions.REGISTRY["capture"]
    assert out.strip() == f"capture  off  tap  {spec.summary}"
    conn = store.connect()
    try:
        row = actions.policy(conn)["capture"]
    finally:
        conn.close()
    assert row == {"enabled": False, "approval": "tap"}
    code, listed, err = invoke(["idea", "actions", "list"], capsys)
    assert code == 0, err
    assert _action_line(listed, "capture") == f"capture  off  tap  {spec.summary}"
    assert "on" in _action_line(listed, "status")


def test_actions_set_refuses_do_task_none(ideas_home, capsys):
    code, out, err = invoke(
        ["idea", "actions", "set", "do_task", "--approval", "none"],
        capsys,
    )
    assert code == 1
    assert "do_task changes things, so it always needs a tap." in err
    conn = store.connect()
    try:
        assert actions.policy(conn)["do_task"]["approval"] == "tap"
    finally:
        conn.close()


def test_actions_set_refuses_an_unknown_name(ideas_home, capsys):
    code, out, err = invoke(["idea", "actions", "set", "explode", "--on"], capsys)
    assert code == 1
    assert "unknown action explode" in err


def test_reminder_list_and_cancel(ideas_home, capsys):
    conn = store.connect()
    try:
        first = reminders.create(
            conn,
            11,
            datetime(2026, 10, 27, 9, 0),
            "buy milk",
            now=datetime(2026, 10, 26, 12, 0),
        )
        reminders.create(
            conn,
            11,
            datetime(2026, 10, 26, 20, 0),
            "lock up",
            now=datetime(2026, 10, 26, 12, 0),
        )
    finally:
        conn.close()

    code, out, err = invoke(["idea", "remind", "list"], capsys)
    assert code == 0, err
    assert "2026-10-26 20:00  lock up" in out
    assert f"{first.id}  2026-10-27 09:00  buy milk" in out

    code, out, err = invoke(
        ["idea", "remind", "cancel", str(first.id)], capsys
    )
    assert code == 0, err
    assert out.strip() == f"reminder {first.id} cancelled"
    code, out, err = invoke(["idea", "remind", "list"], capsys)
    assert code == 0, err
    assert "buy milk" not in out
    assert "lock up" in out


def _doctor_check(name, conn=None, now=None):
    from whyline.ideas import cli as ideas_cli

    checks = ideas_cli.assistant_doctor(conn, now=now)
    return {c.name: c for c in checks}[name]


def test_doctor_cli_and_console_share_assistant_doctor(
    ideas_home, capsys, monkeypatch, pdf_available
):
    from whyline.ideas import cli as ideas_cli

    ideas_home.mkdir()
    ideas_home.chmod(0o700)
    seen = []
    real = ideas_cli.assistant_doctor

    def spy(conn, **kwargs):
        seen.append(conn)
        return real(conn, **kwargs)

    monkeypatch.setattr(ideas_cli, "assistant_doctor", spy)
    invoke(["idea", "doctor"], capsys)
    assert len(seen) == 1


def test_doctor_reports_the_mail_rule_script(ideas_home, tmp_path, monkeypatch):
    from whyline.agents import mail

    monkeypatch.setattr(mail, "supported", lambda: True)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    conn = store.connect()
    assert _doctor_check("mail rule script", conn).level == "warn"
    email_in.allow(conn, "me@example.com")
    assert not _doctor_check("mail rule script", conn).ok
    folder = tmp_path / "Library" / "Application Scripts" / "com.apple.mail"
    folder.mkdir(parents=True)
    (folder / "whyline-idea.applescript").write_text("x")
    assert _doctor_check("mail rule script", conn).ok


def test_doctor_reports_the_last_email_seen(ideas_home):
    conn = store.connect()
    assert _doctor_check("last email", conn).detail == "none seen"
    conn.execute(
        "INSERT INTO inbound (at, kind, text, handled) "
        "VALUES ('2026-10-01T09:00:00', 'email', '', 1)"
    )
    assert _doctor_check("last email", conn).detail == "2026-10-01T09:00:00"


def test_doctor_flags_an_overdue_reminder(ideas_home):
    conn = store.connect()
    now = datetime(2026, 10, 27, 12, 0)
    assert _doctor_check("reminders", conn, now).ok
    reminders.create(conn, 1, datetime(2026, 10, 27, 9, 0), "call", now=now)
    check = _doctor_check("reminders", conn, now)
    assert not check.ok
    assert "overdue" in check.detail
    assert _doctor_check("reminders", conn, datetime(2026, 10, 27, 8, 0)).ok


@posix_modes
def test_doctor_checks_memory_is_0600(ideas_home):
    ideas_home.mkdir()
    memory_file = ideas_home / "memory.md"
    assert _doctor_check("memory").ok
    memory_file.write_text("1. a\n")
    memory_file.chmod(0o644)
    assert not _doctor_check("memory").ok
    memory_file.chmod(0o600)
    assert _doctor_check("memory").ok


def test_doctor_reports_service_agents_and_authserv(ideas_home):
    ideas_home.mkdir()
    ideas_home.chmod(0o700)
    names = [c.name for c in __import__("whyline.ideas.cli", fromlist=["x"]).assistant_doctor(None)]
    for name in ("telegram token", "webhook", "service", "agents", "email authserv"):
        assert name in names
    assert not _doctor_check("telegram token").ok


def test_doctor_agents_check_passes_for_an_enabled_unattended_provider(
    ideas_home, tmp_path, monkeypatch
):
    from whyline.agents import capabilities

    _set_enabled(monkeypatch, tmp_path, ["claude"])
    monkeypatch.setattr(capabilities, "can_run_unattended", lambda name: True)
    check = _doctor_check("agents", store.connect())
    assert check.ok
    assert "claude can run unattended" in check.detail


def test_doctor_agents_check_fails_for_a_disabled_provider(
    ideas_home, tmp_path, monkeypatch
):
    from whyline.agents import capabilities

    _set_enabled(monkeypatch, tmp_path, [])
    monkeypatch.setattr(capabilities, "can_run_unattended", lambda name: True)
    check = _doctor_check("agents", store.connect())
    assert not check.ok
    assert HINT.format(agent="claude") in check.detail


def test_doctor_agents_check_fails_when_no_provider_is_cleared(
    ideas_home, tmp_path, monkeypatch
):
    from whyline.agents import capabilities

    _set_enabled(monkeypatch, tmp_path, ["claude", "codex"])
    monkeypatch.setattr(capabilities, "can_run_unattended", lambda name: False)
    check = _doctor_check("agents", store.connect())
    assert not check.ok
    assert "no agent can run unattended" in check.detail


def test_doctor_email_authserv_check_configured_and_unset(ideas_home):
    conn = store.connect()
    unset = _doctor_check("email authserv", conn)
    assert unset.level == "warn"
    assert unset.detail == email_in.AUTHSERV_UNSET_NOTE
    email_in.set_authserv(conn, "mx.example.com")
    configured = _doctor_check("email authserv", conn)
    assert configured.ok
    assert configured.level != "warn"
    assert configured.detail == "mx.example.com"


def _brief_result(tmp_path):
    from whyline.ideas import brief

    path = tmp_path / "today.md"
    return brief.Brief(path, "# Today\n\n- 09:00-10:00 Call\n", ("Work", "Home"))


def test_brief_calendar_prints_the_path_and_uses_chosen_calendars(ideas_home, tmp_path, capsys, monkeypatch):
    from whyline.ideas import brief

    conn = store.connect()
    try:
        brief.select(conn, ["Work"])
    finally:
        conn.close()
    calls = []

    def fake(out_dir, *, calendars, run=None):
        calls.append((out_dir, calendars))
        return _brief_result(tmp_path)

    monkeypatch.setattr(brief, "calendar", fake)
    code, out, err = invoke(["idea", "brief", "calendar"], capsys)
    assert code == 0, err
    assert out.strip() == str(tmp_path / "today.md")
    assert calls == [(brief.default_dir(), ["Work"])]


def test_brief_setup_cli_calls_the_shared_setup(ideas_home, capsys, monkeypatch):
    from types import SimpleNamespace

    from whyline.ideas import brief

    calls = []

    def fake(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(trigger=SimpleNamespace(at=kwargs["at"]), runner=kwargs["runner"])

    monkeypatch.setattr(brief, "setup", fake)
    code, out, _ = invoke(
        ["idea", "brief", "setup", "--at", "06:30", "--runner", "claude",
         "--backup", "codex", "--chat", "42"], capsys)
    assert code == 0
    assert calls == [{"at": "06:30", "runner": "claude", "backup": ["codex"], "chat_id": 42}]
    assert "weekdays at 06:30" in out and "Telegram" in out


def test_brief_setup_cli_reports_a_refusal(ideas_home, capsys, monkeypatch):
    from whyline.ideas import brief

    def refuse(**kwargs):
        raise brief.SetupError("Telegram chat 9 is not an allowed inbox chat")

    monkeypatch.setattr(brief, "setup", refuse)
    code, _, err = invoke(["idea", "brief", "setup", "--runner", "claude", "--chat", "9"], capsys)
    assert code != 0 and "not an allowed inbox chat" in err


def test_brief_calendar_preview_prints_the_text(ideas_home, tmp_path, capsys, monkeypatch):
    from whyline.ideas import brief

    monkeypatch.setattr(brief, "calendar", lambda *a, **k: _brief_result(tmp_path))
    code, out, _ = invoke(["idea", "brief", "calendar", "--preview"], capsys)
    assert code == 0
    assert out == "# Today\n\n- 09:00-10:00 Call\n"


def test_brief_calendar_reports_denial(ideas_home, capsys, monkeypatch):
    from whyline.ideas import brief

    def denied(*a, **k):
        raise brief.AccessDenied()

    monkeypatch.setattr(brief, "calendar", denied)
    code, out, err = invoke(["idea", "brief", "calendar"], capsys)
    assert code == 1
    assert out == ""
    assert "System Settings" in err


def test_brief_mail_uses_chosen_mailboxes(ideas_home, tmp_path, capsys, monkeypatch):
    from whyline.ideas import brief

    conn = store.connect()
    try:
        brief.select_mailboxes(conn, ["INBOX"])
    finally:
        conn.close()
    calls = []

    def fake(out_dir, *, mailboxes, **kwargs):
        calls.append((out_dir, mailboxes))
        return brief.Brief(tmp_path / "mail.md", "# Mail\n", ("INBOX",))

    monkeypatch.setattr(brief, "mail", fake)
    code, out, err = invoke(["idea", "brief", "mail", "--preview"], capsys)
    assert code == 0, err
    assert out == "# Mail\n"
    assert calls == [(brief.default_dir(), ["INBOX"])]


def test_brief_tasks_prints_the_path_and_reports_denial(ideas_home, tmp_path, capsys, monkeypatch):
    from whyline.ideas import brief

    monkeypatch.setattr(
        brief, "reminders", lambda out_dir, **k: brief.Brief(tmp_path / "tasks.md", "# Tasks\n", ())
    )
    code, out, err = invoke(["idea", "brief", "tasks"], capsys)
    assert code == 0, err
    assert out.strip() == str(tmp_path / "tasks.md")

    def denied(*a, **k):
        raise brief.AccessDenied()

    monkeypatch.setattr(brief, "reminders", denied)
    code, out, err = invoke(["idea", "brief", "tasks"], capsys)
    assert code == 1 and "System Settings" in err


def test_brief_open_settings_calls_the_shared_function(ideas_home, capsys, monkeypatch):
    from whyline.ideas import brief

    opened = []
    monkeypatch.setattr(brief, "open_settings", lambda pane, **k: opened.append(pane))
    code, _, _ = invoke(["idea", "brief", "open-settings", "calendars"], capsys)
    assert code == 0
    assert opened == ["calendars"]


def test_brief_access_prints_the_shared_status(ideas_home, capsys, monkeypatch):
    from whyline.ideas import brief

    monkeypatch.setattr(
        brief, "access_status", lambda **k: {"Calendar": "granted", "Reminders": "denied"}
    )
    code, out, _ = invoke(["idea", "brief", "access"], capsys)
    assert code == 0
    assert "Calendar: granted" in out
    assert "Reminders: denied" in out
    assert "Mail:" in out


@pytest.fixture
def wt_repo(tmp_path, monkeypatch):
    import subprocess

    def git(cwd, *a):
        subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    root = tmp_path / "proj"
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "t")
    (root / "a.txt").write_text("a")
    git(root, "add", "a.txt")
    git(root, "commit", "-m", "init")
    monkeypatch.chdir(root)
    return root


def test_worktrees_lists_and_removes_a_clean_one(wt_repo, ideas_home, capsys):
    from whyline import worktrees

    path = worktrees.make(wt_repo, "brainstorm", "topic")

    code, out, _ = invoke(["idea", "worktrees"], capsys)
    assert code == 0
    assert "brainstorm/topic" in out and str(path) in out

    code, out, _ = invoke(["idea", "worktrees", "--remove", str(path)], capsys)
    assert code == 0 and not path.exists()
    assert "No worktrees." in invoke(["idea", "worktrees"], capsys)[1]


def test_worktrees_remove_refuses_a_dirty_one(wt_repo, ideas_home, capsys):
    from whyline import worktrees

    path = worktrees.make(wt_repo, "plan", "dirty")
    (path / "new.txt").write_text("x")

    code, _, err = invoke(["idea", "worktrees", "--remove", str(path)], capsys)
    assert code == 1
    assert "uncommitted changes" in err
    assert path.exists()


def test_doctor_warns_about_a_missing_worktree_folder_and_old_ones(
    wt_repo, ideas_home
):
    import os
    import shutil
    import time

    from whyline import worktrees
    from whyline.ideas import cli as ideas_cli

    gone = worktrees.make(wt_repo, "brainstorm", "gone")
    old = worktrees.make(wt_repo, "plan", "old")
    shutil.rmtree(gone)
    stamp = time.time() - 20 * 86400
    os.utime(old, (stamp, stamp))

    check = ideas_cli._worktrees_check(None)

    assert check.level == "warn"
    assert f"{gone} folder is gone" in check.detail
    assert f"{old} is 20 days old" in check.detail


def test_brief_access_scheduled_and_grant_share_background_access(ideas_home, capsys, monkeypatch):
    from whyline.ideas import brief

    calls = []

    def fake(**k):
        calls.append(k)
        return brief.BackgroundAccess(
            "/opt/py/python3.11", "python3.11",
            {"Calendar": "denied", "Reminders": "granted", "Mail": "allowed"},
        )

    monkeypatch.setattr(brief, "background_access", fake)
    monkeypatch.setattr(
        brief, "access_status", lambda **k: {"Calendar": "granted", "Reminders": "granted"}
    )
    code, out, _ = invoke(["idea", "brief", "access", "--scheduled"], capsys)
    assert code == 0
    assert "Scheduled runs (python3.11)" in out and "turn on python3.11" in out
    code, _, _ = invoke(["idea", "brief", "access", "--grant"], capsys)
    assert code == 0
    assert calls == [{"grant": False}, {"grant": True}]


def test_brief_access_scheduled_reports_a_failed_probe(ideas_home, capsys, monkeypatch):
    from whyline.ideas import brief

    def fail(**k):
        raise brief.CalendarError("launchctl submit failed: no")

    monkeypatch.setattr(brief, "background_access", fail)
    code, _, err = invoke(["idea", "brief", "access", "--scheduled"], capsys)
    assert code != 0 and "launchctl submit failed" in err


def test_waiting_lists_cards_and_saves_settings_through_set_enabled(
    ideas_home, capsys, monkeypatch
):
    from whyline.ideas import waiting

    conn = store.connect()
    telegram_in._save_allowed(conn, [7])
    waiting.sync(
        conn,
        [waiting.Waiting("app", Path("/r"), waiting.RELEASE_STOPPED, "k", "app v1 stopped", ())],
        enabled=lambda kind: True,
    )
    conn.close()

    code, out, _ = invoke(["idea", "waiting"], capsys)
    assert code == 0
    assert "app  release_stopped  app v1 stopped" in out
    assert "relay_finished  on" in out

    calls = []
    real = waiting.set_enabled
    monkeypatch.setattr(
        waiting, "set_enabled", lambda c, k, on: (calls.append((k, on)), real(c, k, on))[1]
    )
    code, _, _ = invoke(["idea", "waiting", "set", "relay_finished", "off"], capsys)
    assert code == 0 and calls == [("relay_finished", False)]
    _, out, _ = invoke(["idea", "waiting"], capsys)
    assert "relay_finished  off" in out


def test_waiting_set_refuses_an_unknown_kind(ideas_home, capsys):
    store.connect().close()
    code, _, err = invoke(["idea", "waiting", "set", "bogus", "on"], capsys)
    assert code == 2
    assert "unknown kind" in err


def test_doctor_has_a_waiting_line(ideas_home, capsys):
    from whyline.ideas import waiting

    conn = store.connect()
    waiting.set_enabled(conn, waiting.RELAY_FINISHED, False)
    conn.close()
    _, out, err = invoke(["idea", "doctor"], capsys)
    assert (
        "Waiting on you: on for release_stopped, relay_stopped, fix_ready; last card never"
        in out + err
    )


def test_feedback_prints_and_saves_through_the_feedback_functions(
    ideas_home, capsys, monkeypatch
):
    from whyline.ideas import feedback

    store.connect().close()
    code, out, _ = invoke(["idea", "feedback"], capsys)
    assert code == 0 and "reactions  on" in out and "delay  8" in out

    calls = []
    real_enabled, real_delay = feedback.set_enabled, feedback.set_working_delay
    monkeypatch.setattr(
        feedback, "set_enabled", lambda c, on: (calls.append(("r", on)), real_enabled(c, on))[1]
    )
    monkeypatch.setattr(
        feedback, "set_working_delay",
        lambda c, s: (calls.append(("d", s)), real_delay(c, s))[1],
    )
    assert invoke(["idea", "feedback", "reactions", "off"], capsys)[0] == 0
    assert invoke(["idea", "feedback", "delay", "15"], capsys)[0] == 0
    assert calls == [("r", False), ("d", 15)]
    _, out, _ = invoke(["idea", "feedback"], capsys)
    assert "reactions  off" in out and "delay  15" in out


def test_feedback_delay_outside_0_to_60_is_refused(ideas_home, capsys):
    from whyline.ideas import feedback

    store.connect().close()
    for bad in ("61", "-1"):
        code, _, err = invoke(["idea", "feedback", "delay", bad], capsys)
        assert code == 2 and "0 to 60" in err
    conn = store.connect()
    assert feedback.working_delay(conn) == 8
    conn.close()


def test_doctor_reports_listener_and_turns(ideas_home, capsys, monkeypatch):
    from whyline.agents import launchd
    from whyline.ideas import worker

    conn = store.connect()
    now = store._now()
    for state, finished in (("running", None), ("failed", now), ("failed", "2020-01-01T00:00:00.000Z")):
        conn.execute(
            "INSERT INTO turns (update_id, chat_id, state, created, finished) "
            "VALUES (?, 1, ?, ?, ?)",
            (hash((state, finished)) % 10**6, state, now, finished),
        )
    conn.commit()
    conn.close()

    _, out, _ = invoke(["idea", "doctor"], capsys)
    assert "Listener: not running — turn the inbox on" in out
    assert "Turns: 1 running, 1 failed in the last day" in out

    monkeypatch.setattr(launchd, "supported", lambda: True)
    monkeypatch.setattr(
        launchd, "listener_status", lambda run=None: launchd.Status(True, None, "")
    )
    conn = store.connect()
    worker._kv_set(conn, worker.LAST_POLL_KEY, "2026-12-03 10:00")
    conn.commit()
    conn.close()
    _, out, _ = invoke(["idea", "doctor"], capsys)
    assert "Listener: running, last poll 2026-12-03 10:00" in out


def _router_conn(ideas_home):
    ideas_home.mkdir(exist_ok=True)
    ideas_home.chmod(0o700)
    return store.connect()


def test_doctor_router_names_main_backup_and_remembered_limits(ideas_home, monkeypatch):
    from whyline.ideas import assistant, router

    conn = _router_conn(ideas_home)
    monkeypatch.setattr(assistant, "selected", lambda _conn: ("claude", "codex"))
    now = datetime(2026, 12, 5, 10, 0).astimezone()
    router.note_limit(conn, "claude", now + timedelta(hours=2))
    router.note_limit(conn, "grok", now - timedelta(hours=1))
    check = _doctor_check("router", conn, now)
    conn.close()
    lines = check.detail.splitlines()
    assert lines[0] == "Router: claude, backup codex"
    assert lines[1] == f"claude is out of usage until {(now + timedelta(hours=2)).strftime('%H:%M')}"
    assert len(lines) == 2


def test_doctor_router_without_an_agent_says_where_to_choose(ideas_home, monkeypatch):
    from whyline.ideas import assistant

    conn = _router_conn(ideas_home)
    monkeypatch.setattr(assistant, "selected", lambda _conn: (None, None))
    assert _doctor_check("router", conn).detail == "Router: no agent set — choose one in Assistant"
    conn.close()
    assert _doctor_check("router", None).detail == "Router: no agent set — choose one in Assistant"


def test_cli_notes_show_days_and_keep(ideas_home, capsys):
    from datetime import date as _date
    from whyline.ideas import notes

    today = _date.today()
    older = _date(2026, 12, 1)
    notes.add(today, datetime(today.year, today.month, today.day, 9, 0), "check flights", "question", "found 2")
    notes.add(older, datetime(2026, 12, 1, 10, 30), "draft spec", "task", "saved")

    code, out, err = invoke(["idea", "notes"], capsys)
    assert code == 0, err
    assert "check flights" in out

    code, out, err = invoke(["idea", "notes", "2026-12-01"], capsys)
    assert code == 0, err
    assert "draft spec" in out

    code, out, err = invoke(["idea", "notes", "days"], capsys)
    assert code == 0, err
    assert today.isoformat() in out
    assert "2026-12-01" in out

    code, out, err = invoke(["idea", "notes", "keep", "90"], capsys)
    assert code == 0, err
    conn = store.connect()
    try:
        assert notes.keep_days(conn) == 90
    finally:
        conn.close()

    code, out, err = invoke(["idea", "notes", "keep", "-5"], capsys)
    assert code != 0
    assert err.strip()


def test_cli_recall_prints_hits(ideas_home, capsys):
    from datetime import date as _date
    from whyline.ideas import notes

    conn = store.connect()
    conn.close()
    today = _date.today()
    notes.add(today, datetime(today.year, today.month, today.day, 11, 0), "book dentist", "task", "booked")

    code, out, err = invoke(["idea", "recall", "dentist"], capsys)
    assert code == 0, err
    assert "book dentist" in out

    code, out, err = invoke(["idea", "recall", "nonexistentword"], capsys)
    assert code == 0, err
    assert "No matches." in out


def test_cli_tidy_and_tidy_at(ideas_home, monkeypatch, capsys):
    from datetime import date as _date
    from whyline.ideas import notes, tidy

    # No notes today -> Nothing to tidy today.
    code, out, err = invoke(["idea", "tidy"], capsys)
    assert code == 0, err
    assert "Nothing to tidy today." in out

    # Set valid time and off, refuse bad time
    code, out, err = invoke(["idea", "tidy", "at", "22:15"], capsys)
    assert code == 0, err
    conn = store.connect()
    try:
        assert tidy.tidy_at(conn) == (22, 15)
    finally:
        conn.close()

    code, out, err = invoke(["idea", "tidy", "at", "off"], capsys)
    assert code == 0, err
    conn = store.connect()
    try:
        assert tidy.tidy_at(conn) is None
    finally:
        conn.close()

    code, out, err = invoke(["idea", "tidy", "at", "25:99"], capsys)
    assert code != 0
    assert err.strip()

    # With notes today, tidy calls tidy.run_day and prints proposal
    today = _date.today()
    notes.add(today, datetime(today.year, today.month, today.day, 12, 0), "prefer tea", "chat", "noted")
    proposal = tidy.Tidy(
        day=today.isoformat(),
        keep=("User prefers tea.",),
        drop=(),
        items=(tidy.TidyItem(kind="keep", text="User prefers tea."),),
        agent="claude",
    )
    called = []

    def fake_run_day(conn, day, **kwargs):
        called.append(day)
        return proposal

    monkeypatch.setattr(tidy, "run_day", fake_run_day)
    code, out, err = invoke(["idea", "tidy"], capsys)
    assert code == 0, err
    assert called == [today]
    assert "User prefers tea." in out
