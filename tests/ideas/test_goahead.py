import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from whyline.ideas import bot, goahead, store, telegram_in
from whyline.release import cli as release_cli

CHAT = 5
STEP = SimpleNamespace(id="tag", title="Tag v1.2.3")
START = datetime(2026, 1, 1, tzinfo=timezone.utc)
PAUSED = ("No answer in 30 minutes; the release is paused. "
          "Press Resume on the stopped card to go on.")


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("WHYLINE_IDEAS_HOME", str(tmp_path / "ideas"))
    conn = store.connect()
    telegram_in._save_allowed(conn, [CHAT])
    return conn


def outbox(conn):
    return conn.execute("SELECT * FROM outbox ORDER BY id").fetchall()


def buttons(row):
    cells = json.loads(row["buttons_json"])[0]
    return {c["text"]: c["callback_data"] for c in cells}


def press(conn, data):
    row = {"update_id": 1, "chat_id": CHAT, "message_id": 5, "text": "",
           "callback_data": data, "callback_id": "cb", "kind": "callback_query", "handled": 0}
    bot.handle(conn, row)


class Clock:
    def __init__(self):
        self.now = START

    def __call__(self):
        return self.now


def drive(conn, taps, call, minutes=31):
    """Each poll presses the next button label on the newest card; none left means time passes."""
    clock = Clock()
    queue = list(taps)

    def poll():
        if queue:
            press(conn, buttons(outbox(conn)[-1])[queue.pop(0)])
        else:
            clock.now += timedelta(minutes=minutes)

    return call(clock, poll)


def run(conn, taps, step=STEP):
    return drive(conn, taps, lambda clock, poll: goahead.confirm_step(
        Path("/work/app"), "1.2.3", step, clock=clock, poll=poll, conn=conn))


def run_notes(conn, taps, path):
    return drive(conn, taps, lambda clock, poll: goahead.confirm_notes(
        Path("/work/app"), "1.2.3", path, clock=clock, poll=poll, conn=conn))


def request_state(conn):
    return conn.execute("SELECT state FROM requests WHERE action = 'release_go'").fetchone()[0]


def test_go_ahead_needs_two_taps_and_times_out(conn):
    assert run(conn, ["Go on", "Yes, tag"]) is True
    first, second = outbox(conn)[0], outbox(conn)[1]
    assert first["text"] == "app v1.2.3 is ready to: Tag v1.2.3."
    assert set(buttons(first)) == {"Go on", "Stop"}
    assert second["text"] == "Tag v1.2.3 for v1.2.3? This can't be undone."
    assert set(buttons(second)) == {"Yes, tag", "Stop"}
    assert request_state(conn) == "done"


def test_go_on_alone_times_out_and_edits_the_cards(conn):
    assert run(conn, ["Go on"]) is False
    assert [r["text"] for r in outbox(conn)] == [PAUSED, PAUSED]
    assert all(r["buttons_json"] is None for r in outbox(conn))
    assert request_state(conn) == "cancelled"


def test_no_tap_at_all_times_out(conn):
    assert run(conn, []) is False
    assert outbox(conn)[0]["text"] == PAUSED


def test_stop_gives_false_on_either_card(conn):
    assert run(conn, ["Stop"]) is False
    assert request_state(conn) == "cancelled"
    conn.execute("DELETE FROM requests")
    assert run(conn, ["Go on", "Stop"]) is False


@pytest.mark.parametrize("step_id,verb", [
    ("push", "push"),
    ("push_branch", "push the branch"),
    ("open_pr", "open the pull request"),
    ("merge", "merge"),
    ("tag", "tag"),
    ("github_release", "release"),
    ("pypi", "publish"),
])
def test_short_verb_comes_from_the_step_id(conn, step_id, verb):
    step = SimpleNamespace(id=step_id, title="Do it")
    assert run(conn, ["Go on", f"Yes, {verb}"], step=step) is True


def test_push_card_shows_the_commit_count(conn, monkeypatch):
    monkeypatch.setattr(goahead, "_commits_ahead", lambda root: 3)
    run(conn, ["Stop"], step=SimpleNamespace(id="push", title="Push to main"))
    assert outbox(conn)[0]["text"] == "app v1.2.3 is ready to: Push to main (3 commits)."


def test_commits_ahead_asks_git(monkeypatch):
    seen = []

    def fake(root, *argv):
        seen.append(argv)
        return "feature" if argv[0] == "rev-parse" else "4"

    monkeypatch.setattr(goahead, "_git", fake)
    assert goahead._commits_ahead(Path("/r")) == 4
    assert seen[1] == ("rev-list", "--count", "origin/feature..HEAD")


def test_no_allowed_chat_means_no(tmp_path, monkeypatch):
    monkeypatch.setenv("WHYLINE_IDEAS_HOME", str(tmp_path / "ideas"))
    conn = store.connect()
    assert run(conn, []) is False
    assert outbox(conn) == []


def test_a_stale_button_is_out_of_date(conn):
    run(conn, ["Go on"])
    assert goahead.handle_tap(conn, "go:yes:1:abcdefgh", CHAT) == goahead.OUT_OF_DATE


def test_notes_go_as_a_message(conn, tmp_path):
    path = tmp_path / "v1.2.3.md"
    path.write_text("## 1.2.3\n- Added a thing\n", encoding="utf-8")
    assert run_notes(conn, ["Approve notes"], path) is True
    row = outbox(conn)[0]
    assert row["kind"] == "message"
    assert "Added a thing" in row["text"]
    assert set(buttons(row)) == {"Approve notes", "Stop"}


def test_notes_go_as_a_file_when_long(conn, tmp_path):
    path = tmp_path / "v1.2.3.md"
    path.write_text("\n".join(f"- change number {n}" for n in range(600)), encoding="utf-8")
    assert run_notes(conn, ["Stop"], path) is False
    row = outbox(conn)[0]
    assert row["kind"] == "document"
    assert "change number 599" in Path(row["document_path"]).read_text(encoding="utf-8")


def test_notes_hide_secrets(conn, tmp_path):
    path = tmp_path / "v1.2.3.md"
    fake = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"  # split so secret scans skip it
    path.write_text(f"- token {fake} leaked\n", encoding="utf-8")
    run_notes(conn, ["Stop"], path)
    assert "ghp_a1B2" not in outbox(conn)[0]["text"]


def test_telegram_confirmers_use_goahead(monkeypatch):
    calls = []
    monkeypatch.setattr(goahead, "confirm_step", lambda *a, **k: calls.append(("step", a)) or True)
    monkeypatch.setattr(goahead, "confirm_notes", lambda *a, **k: calls.append(("notes", a)) or True)
    args = SimpleNamespace(yes=False, confirm_via="telegram")
    confirm, confirm_notes = release_cli._confirmers(args, root=Path("/r"), version="1.2.3")
    assert confirm(STEP) is True and confirm_notes(Path("n.md"), None) is True
    assert calls == [("step", (Path("/r"), "1.2.3", STEP)),
                     ("notes", (Path("/r"), "1.2.3", Path("n.md")))]


def test_terminal_confirmer_unchanged_without_the_option(monkeypatch):
    monkeypatch.setattr(goahead, "confirm_step", lambda *a, **k: pytest.fail("asked Telegram"))
    asked = []
    monkeypatch.setattr(release_cli, "_ask", lambda question: asked.append(question) or True)
    for args in (SimpleNamespace(yes=False), SimpleNamespace(yes=False, confirm_via="terminal")):
        confirm, _ = release_cli._confirmers(args, root=Path("/r"), version="1.2.3")
        assert confirm(STEP) is True
    assert asked == ["Tag v1.2.3?"] * 2
