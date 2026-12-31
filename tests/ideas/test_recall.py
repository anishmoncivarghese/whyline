from __future__ import annotations

import sqlite3
from datetime import date, datetime

import pytest

from whyline.ideas import memory, notes, paths, recall, store


@pytest.fixture
def ideas_home(tmp_path, monkeypatch):
    home = tmp_path / "ideas"
    monkeypatch.setenv("WHYLINE_IDEAS_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return home


@pytest.fixture
def conn(ideas_home):
    c = store.connect()
    try:
        yield c
    finally:
        c.close()


def test_recall_query_is_escaped(conn):
    memory.add('quoted "token" and OR NEAR( star * dash - value')
    for query in ['"', "*", "OR", "NEAR(", "-"]:
        hits = recall.search(conn, query)
        assert isinstance(hits, list)

    assert recall.search(conn, "") == []
    assert recall.search(conn, "   ") == []


def test_hits_from_notes_and_memory(conn):
    day = date(2026, 12, 31)
    notes.add(day, datetime(2026, 12, 31, 9, 30), "deploy alpha", "task", "shipped alpha")
    memory.add("alpha release checklist lives in docs")

    hits = recall.search(conn, "alpha")
    by_source = {hit.source: hit for hit in hits}
    assert set(by_source) == {"note", "memory"}
    assert by_source["note"].ref == "2026-12-31:1"
    assert "deploy alpha" in by_source["note"].text
    assert by_source["memory"].ref == "1"
    assert by_source["memory"].text == "alpha release checklist lives in docs"


def test_index_follows_memory_and_note_mutations(conn):
    memory.add("first banana fact")
    memory.add("second mango fact")
    assert [h.ref for h in recall.search(conn, "mango")] == ["2"]

    memory.forget(1)
    assert recall.search(conn, "banana") == []
    # Renumbered from 2 to 1 after forgetting line 1.
    hits = recall.search(conn, "mango")
    assert [(h.source, h.ref, h.text) for h in hits] == [
        ("memory", "1", "second mango fact")
    ]

    memory.edit(1, "updated papaya fact")
    assert recall.search(conn, "mango") == []
    assert [h.ref for h in recall.search(conn, "papaya")] == ["1"]

    memory.clear()
    assert recall.search(conn, "papaya") == []

    day = date(2026, 12, 30)
    notes.add(day, datetime(2026, 12, 30, 8, 0), "first note", "question", "done")
    notes.add(day, datetime(2026, 12, 30, 9, 0), "second note", "question", "done")
    assert [h.ref for h in recall.search(conn, "second")] == ["2026-12-30:2"]

    notes.remove_line(day, 1)
    assert recall.search(conn, "first") == []
    assert [h.ref for h in recall.search(conn, "second")] == ["2026-12-30:1"]

    notes.remove_line(day, 1)
    assert recall.search(conn, "second") == []


def test_fallback_when_fts5_unavailable(ideas_home, monkeypatch):
    monkeypatch.setattr(store, "_SCHEMA_11_FTS5", "CREATE VIRTUAL TABLE recall_index USING no_such_fts5_mod(a)")
    conn = store.connect()
    try:
        assert not recall._is_fts5(conn)
        memory.add("MixedCase Fallback Entry")
        notes.add(
            date(2026, 12, 31),
            datetime(2026, 12, 31, 10, 0),
            "check fallback",
            "question",
            "MixedCase note hit",
        )
        hits = recall.search(conn, "mixedcase entry")
        assert len(hits) == 1
        assert hits[0].source == "memory"
        assert hits[0].ref == "1"

        both = recall.search(conn, "mixedcase")
        assert {h.source for h in both} == {"memory", "note"}
    finally:
        conn.close()


def test_reindex_after_files_changed_on_disk(conn):
    day = date(2026, 12, 28)
    note_file = notes.path(day)
    note_file.write_text(
        "- 11:00 · idea · edited directly on disk → saved\n",
        encoding="utf-8",
    )
    mem_file = memory.memory_path()
    mem_file.write_text("1. direct disk memory entry\n", encoding="utf-8")

    assert recall.search(conn, "direct") == []

    recall.reindex(conn)

    note_hits = recall.search(conn, "edited directly")
    assert [(h.source, h.ref) for h in note_hits] == [("note", "2026-12-28:1")]
    mem_hits = recall.search(conn, "direct disk")
    assert [(h.source, h.ref) for h in mem_hits] == [("memory", "1")]


def test_memory_and_notes_writes_do_not_create_db_and_survive_index_error(
    ideas_home, monkeypatch
):
    db = paths.configured_home() / "ideas.sqlite3"
    assert not db.exists()
    memory.add("no db yet")
    notes.add(
        date(2026, 12, 31),
        datetime(2026, 12, 31, 12, 0),
        "no db note",
        "question",
        "done",
    )
    assert not db.exists()

    conn = store.connect()
    conn.close()
    assert db.exists()

    def boom(*_args, **_kwargs):
        raise RuntimeError("index failure")

    monkeypatch.setattr(recall, "reindex_memory", boom)
    monkeypatch.setattr(recall, "reindex_note_day", boom)

    assert memory.add("still succeeds") == 2
    notes.add(
        date(2026, 12, 31),
        datetime(2026, 12, 31, 12, 5),
        "still succeeds note",
        "question",
        "done",
    )
    assert len(notes.read(date(2026, 12, 31))) == 2
