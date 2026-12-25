"""Collect RAAID items from external sources (relay, ledger, plans, docs)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
from pathlib import Path
from typing import Callable

from whyline import events, handoff, ledger, paths
from whyline.raaid import store
from whyline.raaid.store import Kind

_PASSED_STATUSES = (handoff.TERMINAL_STATUSES - {"cancelled", "canceled"}) | {"passed"}
_MAX_TITLE_LEN = 120


@dataclass
class CollectResult:
    added: dict[Kind, int] = field(default_factory=lambda: {k: 0 for k in Kind})
    closed: dict[Kind, int] = field(default_factory=lambda: {k: 0 for k in Kind})
    problems: list[str] = field(default_factory=list)


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts or not isinstance(ts, str):
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _truncate_first_line(text: str, *, limit: int = _MAX_TITLE_LEN) -> str:
    first = text.splitlines()[0].strip() if text else ""
    if len(first) <= limit:
        return first
    return first[:limit].rstrip()


def _read_handoff_events(root: Path) -> list[dict]:
    skip = (events.INSTRUCTION, events.FILE_TOUCHED, events.SESSION_STARTED, events.SESSION_ENDED)
    all_events, _ = ledger.read_all(paths.ledger_path(root), skip_types=skip)
    return all_events


def _collect_relay_pauses(
    root: Path,
    result: CollectResult,
    *,
    now: datetime | None = None,
) -> None:
    del now
    from whyline_relay import state as relay_state

    existing = store.load(root)
    existing_keys = {item.key for item in existing if item.key is not None}

    saved = relay_state.load(root)
    if saved is not None:
        paused_reason = getattr(saved, "paused_reason", "") or ""
        if paused_reason.strip():
            task_id = str(getattr(saved, "task_id", "") or "")
            round_num = getattr(saved, "round", 0)
            digest = hashlib.sha1(paused_reason.encode("utf-8")).hexdigest()
            key = f"pause:{task_id}:{round_num}:{digest}"
            if key not in existing_keys:
                first_reason = paused_reason.splitlines()[0].strip()
                raw_title = f"{task_id} paused: {first_reason}" if task_id else f"paused: {first_reason}"
                title = _truncate_first_line(raw_title, limit=_MAX_TITLE_LEN)
                log_path = getattr(saved, "log_path", "") or ""
                source: dict[str, str] = {"type": "relay-pause"}
                if log_path:
                    source["path"] = str(log_path)
                plan = getattr(saved, "plan", None) or None
                store.add(
                    root,
                    Kind.ISSUE,
                    title,
                    detail=paused_reason.strip() if paused_reason.strip() != first_reason or len(raw_title) > _MAX_TITLE_LEN else "",
                    severity="major",
                    source=source,
                    source_plan=str(plan) if plan else None,
                    task=task_id or None,
                    key=key,
                    by="whyline",
                )
                existing_keys.add(key)
                result.added[Kind.ISSUE] += 1

    # Close open pause issues whose task has a later terminal handoff in the ledger.
    open_pauses = [
        item
        for item in store.load(root)
        if item.status == "open"
        and item.kind == Kind.ISSUE
        and item.source.get("type") == "relay-pause"
        and item.task
    ]
    if not open_pauses:
        return

    ledger_events = _read_handoff_events(root)
    finished = handoff.finished_tasks(ledger_events)
    if not finished:
        return

    for item in open_pauses:
        finished_ts = finished.get(item.task or "")
        if not finished_ts:
            continue
        finished_dt = _parse_iso(finished_ts)
        raised_dt = _parse_iso(item.raised_at)
        if finished_dt is not None and raised_dt is not None:
            if finished_dt <= raised_dt:
                continue
        elif finished_ts <= item.raised_at:
            continue
        store.close(
            root,
            item.id,
            outcome="Fixed",
            reason="task finished",
            by="whyline",
        )
        result.closed[Kind.ISSUE] += 1


def _collect_review_issues(
    root: Path,
    result: CollectResult,
    *,
    now: datetime | None = None,
) -> None:
    del now
    ledger_events = _read_handoff_events(root)

    last_by_task: dict[str, dict] = {}
    for ev in ledger_events:
        if ev.get("type") != events.HANDOFF:
            continue
        task = ev.get("task")
        if not isinstance(task, str) or not task.strip():
            continue
        last_by_task[task] = ev

    if not last_by_task:
        return

    existing_keys = {item.key for item in store.load(root) if item.key is not None}

    for task, last_ev in last_by_task.items():
        status = str(last_ev.get("status", "")).strip().lower()
        if status not in _PASSED_STATUSES:
            continue
        raw_issues = last_ev.get("issues")
        if not isinstance(raw_issues, list) or not raw_issues:
            continue
        handoff_ts = str(last_ev.get("ts") or "")
        actor = str(last_ev.get("from_actor") or "").strip() or "whyline"
        for n, entry in enumerate(raw_issues, start=1):
            text = str(entry).strip()
            if not text:
                continue
            key = f"review:{task}:{handoff_ts}:{n}"
            if key in existing_keys:
                continue
            store.add(
                root,
                Kind.ISSUE,
                text,
                severity="nit",
                source={"type": "review"},
                task=task,
                key=key,
                by=actor,
            )
            existing_keys.add(key)
            result.added[Kind.ISSUE] += 1


SourceFn = Callable[[Path, CollectResult], None]

_SOURCES: tuple[tuple[str, Callable[..., None]], ...] = (
    ("relay-pause", _collect_relay_pauses),
    ("review", _collect_review_issues),
)


def collect(root: Path | str, *, now: datetime | None = None) -> CollectResult:
    """Collect RAAID items from all configured sources."""
    root_path = Path(root)
    result = CollectResult()
    for name, source_fn in _SOURCES:
        try:
            source_fn(root_path, result, now=now)
        except Exception as exc:
            result.problems.append(f"{name}: {exc}")
    return result


__all__ = [
    "CollectResult",
    "collect",
]
