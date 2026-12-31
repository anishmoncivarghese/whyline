"""Full-text search index over daily notes and user memory.

Indexed rows live in ``recall_index(source, ref, text)`` where ``source`` is
``'note'`` or ``'memory'`` and ``ref`` is ``'YYYY-MM-DD:<line>'`` or the
1-indexed memory line number. When SQLite is built without FTS5, ``search``
falls back to a case-insensitive substring match over the same rows.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import date

from whyline.ideas import memory, notes, paths, store

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Hit:
    source: str
    ref: str
    text: str


def _quote_query(words: str) -> str:
    tokens = words.split()
    return " ".join('"' + token.replace('"', '""') + '"' for token in tokens)


def _is_fts5(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'recall_index'"
    ).fetchone()
    if row is None or not row[0]:
        return False
    return "using fts5" in str(row[0]).lower()


def reindex(conn: sqlite3.Connection) -> None:
    """Rebuild ``recall_index`` from all note files and memory on disk."""
    note_rows: list[tuple[str, str, str]] = []
    for day in notes.days():
        prefix = day.isoformat()
        for line_no, line in enumerate(notes.read(day), 1):
            note_rows.append(("note", f"{prefix}:{line_no}", line))

    memory_rows = [
        ("memory", str(line_no), fact)
        for line_no, fact in enumerate(memory.show(), 1)
    ]

    with store._txn(conn):
        conn.execute("DELETE FROM recall_index")
        if note_rows:
            conn.executemany(
                "INSERT INTO recall_index (source, ref, text) VALUES (?, ?, ?)",
                note_rows,
            )
        if memory_rows:
            conn.executemany(
                "INSERT INTO recall_index (source, ref, text) VALUES (?, ?, ?)",
                memory_rows,
            )


def reindex_memory(conn: sqlite3.Connection) -> None:
    """Re-index all memory rows in ``recall_index``."""
    rows = [
        ("memory", str(line_no), fact)
        for line_no, fact in enumerate(memory.show(), 1)
    ]
    with store._txn(conn):
        conn.execute("DELETE FROM recall_index WHERE source = 'memory'")
        if rows:
            conn.executemany(
                "INSERT INTO recall_index (source, ref, text) VALUES (?, ?, ?)",
                rows,
            )


def reindex_note_day(conn: sqlite3.Connection, day: date) -> None:
    """Re-index all note rows for ``day`` in ``recall_index``."""
    prefix = day.isoformat()
    rows = [
        ("note", f"{prefix}:{line_no}", line)
        for line_no, line in enumerate(notes.read(day), 1)
    ]
    with store._txn(conn):
        conn.execute(
            "DELETE FROM recall_index WHERE source = 'note' AND ref LIKE ?",
            (f"{prefix}:%",),
        )
        if rows:
            conn.executemany(
                "INSERT INTO recall_index (source, ref, text) VALUES (?, ?, ?)",
                rows,
            )


def sync_memory() -> None:
    """Best-effort update of memory rows when the ideas database already exists."""
    try:
        db = paths.configured_home() / "ideas.sqlite3"
        if not db.is_file():
            return
        conn = store.connect()
        try:
            reindex_memory(conn)
        finally:
            conn.close()
    except Exception:
        log.debug("recall memory index update failed", exc_info=True)


def sync_note_day(day: date) -> None:
    """Best-effort update of a day's note rows when the ideas database exists."""
    try:
        db = paths.configured_home() / "ideas.sqlite3"
        if not db.is_file():
            return
        conn = store.connect()
        try:
            reindex_note_day(conn, day)
        finally:
            conn.close()
    except Exception:
        log.debug("recall note index update failed", exc_info=True)


def _search_fallback(
    conn: sqlite3.Connection,
    tokens: list[str],
    limit: int,
    *,
    source: str | None = None,
) -> list[Hit]:
    needles = [token.lower() for token in tokens]
    if source is not None:
        rows = conn.execute(
            "SELECT source, ref, text FROM recall_index WHERE source = ?",
            (source,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT source, ref, text FROM recall_index"
        ).fetchall()
    hits: list[Hit] = []
    for row in rows:
        text = str(row["text"])
        lowered = text.lower()
        if all(needle in lowered for needle in needles):
            hits.append(Hit(source=str(row["source"]), ref=str(row["ref"]), text=text))
            if len(hits) >= limit:
                break
    return hits


def search(
    conn: sqlite3.Connection,
    words: str,
    limit: int = 10,
    *,
    source: str | None = None,
) -> list[Hit]:
    """Search ``recall_index`` for all space-separated ``words``."""
    tokens = str(words or "").split()
    if not tokens or limit <= 0:
        return []
    if _is_fts5(conn):
        query = _quote_query(words)
        try:
            if source is not None:
                rows = conn.execute(
                    "SELECT source, ref, text FROM recall_index "
                    "WHERE recall_index MATCH ? AND source = ? LIMIT ?",
                    (query, source, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT source, ref, text FROM recall_index "
                    "WHERE recall_index MATCH ? LIMIT ?",
                    (query, limit),
                ).fetchall()
            return [
                Hit(
                    source=str(row["source"]),
                    ref=str(row["ref"]),
                    text=str(row["text"]),
                )
                for row in rows
            ]
        except sqlite3.OperationalError:
            pass
    return _search_fallback(conn, tokens, limit, source=source)
