"""Daily notes: one-line activity log per day under ``paths.home() / 'notes'``.

Each day is stored as ``YYYY-MM-DD.md`` with mode ``0600`` inside a ``0700``
directory. Appends use a single ``os.write`` on an ``O_APPEND`` descriptor so
detached turn and request processes can write concurrently without clobbering
each other.
"""

from __future__ import annotations

import os
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

from whyline import ledgerops
from whyline.ideas import paths

KEEP_DAYS_KEY = "notes_keep_days"
DEFAULT_KEEP_DAYS = 180
MAX_ASKED = 120
MAX_OUTCOME = 160


def folder() -> Path:
    """Return the private daily notes folder, creating it with mode 0700."""
    return paths._private_dir(paths.home() / "notes")


def path(day: date) -> Path:
    """Return the Markdown file path for ``day`` (``YYYY-MM-DD.md``)."""
    return folder() / f"{day.isoformat()}.md"


def _clean(text: str, *, first_line: bool = False, limit: int = 120) -> str:
    raw = str(text or "")
    if first_line:
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        raw = lines[0] if lines else ""
    collapsed = " ".join(raw.split())
    redacted = ledgerops.redact(collapsed)
    if len(redacted) > limit:
        return redacted[: limit - 1].rstrip() + "…"
    return redacted


def add(
    day: date,
    at: datetime,
    asked: str,
    route: str,
    outcome: str,
) -> None:
    """Append one redacted summary line to ``day``'s note file."""
    clean_route = " ".join(str(route or "turn").split()) or "turn"
    clean_asked = _clean(asked, first_line=True, limit=MAX_ASKED)
    clean_outcome = _clean(outcome, first_line=False, limit=MAX_OUTCOME)
    line = f"- {at.strftime('%H:%M')} · {clean_route} · {clean_asked} → {clean_outcome}\n"
    data = line.encode("utf-8")
    target = path(day)
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    fd = os.open(str(target), flags, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    if os.name != "nt":
        os.chmod(target, 0o600)
    from whyline.ideas import recall

    recall.sync_note_day(day)


def read(day: date) -> list[str]:
    """Return the non-empty lines stored for ``day``."""
    target = paths.configured_home() / "notes" / f"{day.isoformat()}.md"
    if not target.is_file():
        return []
    return [
        line
        for line in target.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def days() -> list[date]:
    """Return all dates that have a note file, newest first."""
    notes_dir = paths.configured_home() / "notes"
    if not notes_dir.is_dir():
        return []
    found: list[date] = []
    for entry in notes_dir.iterdir():
        if not entry.is_file() or entry.suffix != ".md":
            continue
        try:
            found.append(date.fromisoformat(entry.stem))
        except ValueError:
            continue
    found.sort(reverse=True)
    return found


def remove_line(day: date, n: int) -> None:
    """Remove the 1-indexed line ``n`` from ``day``'s note file."""
    lines = read(day)
    if n < 1 or n > len(lines):
        raise IndexError(f"no note line {n}")
    lines.pop(n - 1)
    target = path(day)
    if not lines:
        target.unlink(missing_ok=True)
        from whyline.ideas import recall

        recall.sync_note_day(day)
        return
    content = "".join(f"{line}\n" for line in lines)
    fd = os.open(str(target), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    try:
        with open(fd, "w", encoding="utf-8", closefd=False) as handle:
            handle.write(content)
    finally:
        os.close(fd)
    if os.name != "nt":
        os.chmod(target, 0o600)
    from whyline.ideas import recall

    recall.sync_note_day(day)


def keep_days(conn: sqlite3.Connection) -> int:
    """Read ``notes_keep_days`` from kv, defaulting to 180 (0 keeps all)."""
    row = conn.execute(
        "SELECT value FROM kv WHERE key = ?", (KEEP_DAYS_KEY,)
    ).fetchone()
    if row is None or row["value"] is None or str(row["value"]).strip() == "":
        return DEFAULT_KEEP_DAYS
    try:
        value = int(str(row["value"]).strip())
    except ValueError:
        return DEFAULT_KEEP_DAYS
    return max(0, value)


def set_keep_days(conn: sqlite3.Connection, days: int) -> int:
    """Save ``notes_keep_days`` in kv. 0 keeps all; negative values are refused."""
    if isinstance(days, bool) or not isinstance(days, int) or days < 0:
        raise ValueError("keep period must be 0 or greater")
    from whyline.ideas import store

    with store._txn(conn):
        conn.execute(
            """
            INSERT INTO kv (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (KEEP_DAYS_KEY, str(days)),
        )
    return days


def trim(today: date, keep_days: int = DEFAULT_KEEP_DAYS) -> int:
    """Delete note files older than ``keep_days``. 0 keeps everything."""
    if keep_days <= 0:
        return 0
    cutoff = today - timedelta(days=keep_days)
    removed = 0
    for day in days():
        if day < cutoff:
            target = paths.configured_home() / "notes" / f"{day.isoformat()}.md"
            try:
                target.unlink()
                removed += 1
            except FileNotFoundError:
                pass
    return removed
