from __future__ import annotations

import os
from datetime import date, datetime

import pytest

from whyline.ideas import notes, store

# Joined at run time so secret scanners do not take it for a real key.
FAKE_TOKEN = "ghp_" + "1234567890123456789012345"


@pytest.fixture
def ideas_home(tmp_path, monkeypatch):
    home = tmp_path / "ideas"
    monkeypatch.setenv("WHYLINE_IDEAS_HOME", str(home))
    return home


def test_folder_and_file_modes(ideas_home):
    day = date(2026, 12, 31)
    at = datetime(2026, 12, 31, 9, 15)
    notes.add(day, at, "check status", "question", "done")

    folder = notes.folder()
    target = notes.path(day)
    assert folder == ideas_home / "notes"
    assert target == folder / "2026-12-31.md"
    if os.name != "nt":
        assert (folder.stat().st_mode & 0o777) == 0o700
        assert (target.stat().st_mode & 0o777) == 0o600


def test_note_line_is_redacted(ideas_home):
    day = date(2026, 12, 31)
    at = datetime(2026, 12, 31, 14, 5)
    secret_msg = (
        "login with password=supersecret and sk-1234567890abcdef1234 "
        "for alice@example.com\nsecond line ignored"
    )
    notes.add(
        day,
        at,
        secret_msg,
        "task",
        "failed: token=" + FAKE_TOKEN,
    )

    lines = notes.read(day)
    assert len(lines) == 1
    line = lines[0]
    assert line.startswith("- 14:05 · task · ")
    assert "supersecret" not in line
    assert "sk-1234567890abcdef1234" not in line
    assert "alice@example.com" not in line
    assert "second line ignored" not in line
    assert FAKE_TOKEN not in line
    assert "[redacted]" in line


def test_days_newest_first_and_remove_line(ideas_home):
    d1 = date(2026, 12, 29)
    d2 = date(2026, 12, 31)
    d3 = date(2026, 12, 30)
    notes.add(d1, datetime(2026, 12, 29, 8, 0), "first", "idea", "saved as idea")
    notes.add(d2, datetime(2026, 12, 31, 9, 0), "second", "question", "done")
    notes.add(d2, datetime(2026, 12, 31, 10, 0), "third", "task", "waiting for a tap")
    notes.add(d3, datetime(2026, 12, 30, 11, 0), "fourth", "research", "done")

    assert notes.days() == [d2, d3, d1]
    assert len(notes.read(d2)) == 2

    notes.remove_line(d2, 1)
    assert notes.read(d2) == ["- 10:00 · task · third → waiting for a tap"]

    with pytest.raises(IndexError):
        notes.remove_line(d2, 2)
    with pytest.raises(IndexError):
        notes.remove_line(d2, 0)

    notes.remove_line(d2, 1)
    assert notes.read(d2) == []
    assert d2 not in notes.days()


def test_old_notes_are_trimmed(ideas_home):
    today = date(2026, 12, 31)
    old = date(2026, 1, 1)
    recent = date(2026, 12, 20)
    notes.add(old, datetime(2026, 1, 1, 9, 0), "old note", "idea", "saved as idea")
    notes.add(recent, datetime(2026, 12, 20, 9, 0), "recent note", "idea", "saved as idea")

    assert notes.trim(today, keep_days=0) == 0
    assert notes.days() == [recent, old]

    assert notes.trim(today, keep_days=180) == 1
    assert notes.days() == [recent]
    assert not notes.path(old).exists()


def test_keep_days_reads_kv_and_defaults_to_180(ideas_home):
    conn = store.connect()
    try:
        assert notes.keep_days(conn) == 180
        conn.execute("INSERT INTO kv (key, value) VALUES ('notes_keep_days', '30')")
        assert notes.keep_days(conn) == 30
        conn.execute(
            "UPDATE kv SET value = '0' WHERE key = 'notes_keep_days'"
        )
        assert notes.keep_days(conn) == 0
    finally:
        conn.close()
