from datetime import datetime, timedelta

import pytest

from whyline import cli
from whyline.agents import launchd, telegram
from whyline.ideas import listener, store, worker

NOW = datetime(2026, 10, 20, 12, 0, 0)


@pytest.fixture
def ideas_home(tmp_path, monkeypatch):
    home = tmp_path / "ideas"
    monkeypatch.setenv("WHYLINE_IDEAS_HOME", str(home))
    return home


@pytest.fixture
def conn(ideas_home):
    return store.connect()


def _kv(conn, key, value):
    conn.execute(
        """
        INSERT INTO kv (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )


def _run(poll, *, clock=lambda: NOW, forever, **extra):
    worker.run_once(
        now=NOW,
        clock=clock,
        poll=poll,
        handle=lambda _db, _row: None,
        flush=lambda _db: 0,
        spawn=lambda _job_id: 1,
        pid_alive=lambda _pid: False,
        stop=lambda _pid: None,
        forever=forever,
        **extra,
    )


def test_tick_does_not_poll_while_listener_holds_lock(conn):
    _kv(conn, "enabled", "on")
    lock = worker._acquire_poll_lock()
    assert lock is not None
    polls = []
    try:
        _run(lambda db, timeout=0: polls.append(timeout) or 0, forever=False)
    finally:
        worker._release_poll_lock(lock)
    assert polls == []


def test_forever_ignores_the_quiet_window_and_stops_when_the_inbox_is_off(conn):
    _kv(conn, "enabled", "on")
    moment = {"at": NOW}
    polls = []

    def poll(db, timeout=0):
        polls.append(timeout)
        moment["at"] = moment["at"] + timedelta(minutes=11)
        if len(polls) == 4:
            _kv(db, "enabled", "off")
        return 0

    _run(poll, clock=lambda: moment["at"], forever=True)

    assert polls == [25, 25, 25, 25]
    assert worker.read_kv("last_poll") is not None


def test_without_forever_the_quiet_window_still_ends_the_loop(conn):
    _kv(conn, "enabled", "on")
    polls = []
    _run(lambda db, timeout=0: polls.append(timeout) or 0, forever=False)
    assert polls == [0]


def test_forever_ends_on_a_telegram_error(conn):
    _kv(conn, "enabled", "on")
    polls = []

    def poll(db, timeout=0):
        polls.append(timeout)
        raise telegram.TelegramError("down")

    _run(poll, forever=True)
    assert polls == [25]


def test_listener_waits_thirty_seconds_after_a_telegram_error(conn):
    _kv(conn, "enabled", "on")
    slept = []

    def poll(db, timeout=0):
        raise telegram.TelegramError("down")

    listener.run(
        sleeper=slept.append,
        now=NOW,
        clock=lambda: NOW,
        poll=poll,
        handle=lambda _db, _row: None,
        flush=lambda _db: 0,
        spawn=lambda _job_id: 1,
        pid_alive=lambda _pid: False,
        stop=lambda _pid: None,
    )
    assert slept == [30]


def test_listener_exits_when_the_inbox_is_off_without_waiting(conn):
    _kv(conn, "enabled", "off")
    slept = []
    listener.run(
        sleeper=slept.append,
        poll=lambda db, timeout=0: pytest.fail("polled while off"),
    )
    assert slept == []


def test_service_on_and_off_start_and_stop_the_listener(ideas_home, capsys, monkeypatch):
    calls = []
    monkeypatch.setattr(launchd, "supported", lambda: True)
    monkeypatch.setattr(telegram, "token_get", lambda **_kwargs: None)
    monkeypatch.setattr(launchd, "turn_on", lambda: ideas_home / "agent.plist")
    monkeypatch.setattr(launchd, "listener_on", lambda: calls.append("on"))
    monkeypatch.setattr(launchd, "listener_off", lambda: calls.append("off"))
    monkeypatch.setattr(
        launchd,
        "listener_status",
        lambda: launchd.Status(bool(calls) and calls[-1] == "on", None, ""),
    )
    monkeypatch.setattr(launchd, "status", lambda: launchd.Status(True, None, ""))

    assert cli.main(["idea", "service", "on"]) == 0
    assert cli.main(["idea", "service", "status"]) == 0
    assert "Listener: running (last poll never)" in capsys.readouterr().out
    assert cli.main(["idea", "service", "off"]) == 0
    assert cli.main(["idea", "service", "status"]) == 0
    assert "Listener: not running" in capsys.readouterr().out
    assert calls == ["on", "off"]


def test_service_status_reports_the_last_poll(ideas_home, capsys, monkeypatch):
    seed = store.connect()
    _kv(seed, "last_poll", "2026-10-20T12:00:00")
    seed.close()
    monkeypatch.setattr(launchd, "supported", lambda: True)
    monkeypatch.setattr(launchd, "status", lambda: launchd.Status(True, None, ""))
    monkeypatch.setattr(launchd, "listener_status", lambda: launchd.Status(True, None, ""))
    assert cli.main(["idea", "service", "status"]) == 0
    assert "Listener: running (last poll 2026-10-20T12:00:00)" in capsys.readouterr().out


def test_service_on_and_status_on_an_unsupported_platform(ideas_home, capsys, monkeypatch):
    monkeypatch.setattr(launchd, "supported", lambda: False)
    assert cli.main(["idea", "service", "status"]) == 0
    assert launchd.NEEDS_MACOS in capsys.readouterr().out
    assert cli.main(["idea", "service", "on"]) == 1
    assert launchd.NEEDS_MACOS in capsys.readouterr().err
