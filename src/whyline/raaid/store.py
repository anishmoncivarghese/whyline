"""Append-only RAAID log store (.whyline/raaid.jsonl)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any


class Kind(str, Enum):
    RISK = "risk"
    ASSUMPTION = "assumption"
    ACTION = "action"
    ISSUE = "issue"
    DEPENDENCY = "dependency"

    @property
    def prefix(self) -> str:
        return KIND_PREFIXES[self]

    @property
    def label(self) -> str:
        return KIND_LABELS[self]


KIND_PREFIXES: dict[Kind, str] = {
    Kind.RISK: "RSK",
    Kind.ASSUMPTION: "ASM",
    Kind.ACTION: "ACT",
    Kind.ISSUE: "ISS",
    Kind.DEPENDENCY: "DEP",
}

KIND_LABELS: dict[Kind, str] = {
    Kind.RISK: "Risk",
    Kind.ASSUMPTION: "Assumption",
    Kind.ACTION: "Action",
    Kind.ISSUE: "Issue",
    Kind.DEPENDENCY: "Dependency",
}

SEVERITIES: dict[Kind, tuple[str, ...]] = {
    Kind.RISK: ("high", "medium", "low"),
    Kind.ASSUMPTION: (),
    Kind.ACTION: (),
    Kind.ISSUE: ("blocker", "major", "nit"),
    Kind.DEPENDENCY: (),
}

DEFAULT_SEVERITY: dict[Kind, str | None] = {
    Kind.RISK: "medium",
    Kind.ASSUMPTION: None,
    Kind.ACTION: None,
    Kind.ISSUE: "major",
    Kind.DEPENDENCY: None,
}

OUTCOMES: dict[Kind, tuple[str, ...]] = {
    Kind.RISK: ("Mitigated", "Accepted", "Happened", "No longer applies"),
    Kind.ASSUMPTION: ("Confirmed", "Wrong", "No longer applies"),
    Kind.ACTION: ("Done", "Dropped"),
    Kind.ISSUE: ("Fixed", "Accepted (won't fix)", "Duplicate"),
    Kind.DEPENDENCY: ("Met", "Dropped"),
}

SOURCE_TYPES: tuple[str, ...] = (
    "you",
    "agent",
    "relay-pause",
    "review",
    "plan-header",
    "docs",
    "github",
    "self-check",
)

SOURCE_LABELS: dict[str, str] = {
    "you": "You",
    "agent": "Agent",
    "relay-pause": "Relay",
    "review": "Relay",
    "plan-header": "Plan header",
    "docs": "Docs",
    "github": "GitHub",
    "self-check": "Self-check",
}

FIX_STATUSES: tuple[str, ...] = (
    "none",
    "to_fix",
    "planned",
    "fixing",
    "fix_ready",
    "fix_failed",
)

FIX_LABELS: dict[str, str] = {
    "none": "",
    "to_fix": "To fix",
    "planned": "Planned",
    "fixing": "Fixing",
    "fix_ready": "Fix ready",
    "fix_failed": "Fix failed",
}

_JUDGMENT_OUTCOMES: frozenset[tuple[Kind, str]] = frozenset({
    (Kind.RISK, "Accepted"),
    (Kind.ASSUMPTION, "Confirmed"),
    (Kind.ASSUMPTION, "Wrong"),
    (Kind.ACTION, "Dropped"),
    (Kind.ISSUE, "Accepted (won't fix)"),
    (Kind.DEPENDENCY, "Dropped"),
})

_FOLLOW_UP_KINDS: dict[tuple[Kind, str], Kind] = {
    (Kind.RISK, "Happened"): Kind.ISSUE,
    (Kind.ASSUMPTION, "Wrong"): Kind.ISSUE,
}

_VALID_EVENTS = frozenset({"add", "edit", "close", "reopen", "tick", "untick", "fix"})
_ID_RE = re.compile(r"^([A-Z]+)-(\d+)([a-z]*)$")
_TASK_LINE_RE = re.compile(r"^\s*-\s*\[[ xX]\]\s+([A-Za-z0-9][A-Za-z0-9_-]*)\s*:")


@dataclass
class Item:
    id: str
    kind: Kind
    title: str
    detail: str = ""
    severity: str | None = None
    status: str = "open"
    outcome: str | None = None
    reason: str = ""
    raised_by: str = ""
    raised_at: str = ""
    closed_by: str | None = None
    closed_at: str | None = None
    source: dict[str, Any] = field(default_factory=dict)
    source_plan: str | None = None
    task: str | None = None
    set: str | None = None
    key: str | None = None
    fix_status: str = "none"
    fix_plan: str | None = None
    fix_reason: str = ""
    ticked_by: str | None = None
    ticked_at: str | None = None
    history: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class CloseResult:
    item: Item
    follow_up_kind: Kind | None = None


def log_path(root: Path | str) -> Path:
    return Path(root) / ".whyline" / "raaid.jsonl"


def source_label(source: dict[str, Any] | str | None) -> str:
    if isinstance(source, dict):
        source_type = str(source.get("type") or "")
    elif isinstance(source, str):
        source_type = source
    else:
        source_type = ""
    return SOURCE_LABELS.get(source_type, "Other")


def display_status(item: Item) -> str:
    if item.status == "closed":
        return "Closed"
    label = FIX_LABELS.get(item.fix_status, "")
    return label if label else "Open"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _coerce_kind(kind: Kind | str) -> Kind:
    if isinstance(kind, Kind):
        return kind
    try:
        return Kind(str(kind).strip().lower())
    except ValueError as exc:
        valid = ", ".join(k.value for k in Kind)
        raise ValueError(f"Unknown kind {kind!r}; expected one of: {valid}") from exc


def _validate_severity(kind: Kind, severity: str | None, *, default_if_none: bool) -> str | None:
    allowed = SEVERITIES[kind]
    if severity is None:
        return DEFAULT_SEVERITY[kind] if default_if_none else None
    sev = str(severity).strip().lower()
    if not allowed:
        raise ValueError(f"{kind.label} items do not have a severity")
    if sev not in allowed:
        raise ValueError(
            f"Invalid severity {severity!r} for {kind.value}; expected one of: {', '.join(allowed)}"
        )
    return sev


def _normalize_source(source: dict[str, Any] | None, *, by: str) -> dict[str, Any]:
    if source is None:
        return {"type": "you" if by == "you" else "agent"}
    if not isinstance(source, dict):
        raise ValueError("source must be a dict")
    cleaned: dict[str, Any] = {}
    for k in ("type", "path", "line", "ref", "url"):
        if k in source and source[k] is not None:
            cleaned[k] = source[k]
    if "type" not in cleaned or not cleaned["type"]:
        cleaned["type"] = "you" if by == "you" else "agent"
    return cleaned


def _suffix_for(index: int) -> str:
    """0 -> '', 1 -> 'b', 2 -> 'c', ..., 25 -> 'z', 26 -> 'aa', ..."""
    if index <= 0:
        return ""
    if index < 26:
        return chr(ord("a") + index)
    # Fallback for >25 collisions on the same id
    chars: list[str] = []
    n = index - 26
    while True:
        chars.append(chr(ord("a") + (n % 26)))
        n = n // 26 - 1
        if n < 0:
            break
    return "".join(reversed(chars))


def _find_plan_for_task(root: Path, task: str) -> str | None:
    plans_dir = root / "plans"
    if not plans_dir.is_dir():
        return None
    candidates: list[Path] = []
    for directory in (plans_dir, plans_dir / "done"):
        if directory.is_dir():
            candidates.extend(sorted(directory.glob("*.plan.md")))
    for plan_file in candidates:
        try:
            text = plan_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            match = _TASK_LINE_RE.match(line)
            if match and match.group(1) == task:
                return plan_file.relative_to(root).as_posix()
    return None


def _replay(root: Path | str) -> tuple[list[Item], int]:
    path = log_path(root)
    if not path.is_file():
        return [], 0

    items_by_id: dict[str, Item] = {}
    order: list[str] = []
    add_counts: dict[str, int] = {}
    problems = 0

    try:
        raw_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return [], 0

    for line in raw_lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            ev = json.loads(stripped)
        except json.JSONDecodeError:
            problems += 1
            continue
        if not isinstance(ev, dict):
            problems += 1
            continue
        event_type = ev.get("event")
        item_id = ev.get("id")
        if event_type not in _VALID_EVENTS or not isinstance(item_id, str) or not item_id:
            problems += 1
            continue

        if event_type == "add":
            try:
                kind = _coerce_kind(ev.get("kind", ""))
            except ValueError:
                problems += 1
                continue
            count = add_counts.get(item_id, 0)
            add_counts[item_id] = count + 1
            resolved_id = f"{item_id}{_suffix_for(count)}"
            while resolved_id in items_by_id:
                count += 1
                add_counts[item_id] = count
                resolved_id = f"{item_id}{_suffix_for(count)}"

            by = str(ev.get("by") or "")
            at = str(ev.get("at") or "")
            raw_source = ev.get("source")
            source = dict(raw_source) if isinstance(raw_source, dict) else {"type": "you" if by == "you" else "agent"}
            item = Item(
                id=resolved_id,
                kind=kind,
                title=str(ev.get("title") or ""),
                detail=str(ev.get("detail") or ""),
                severity=ev.get("severity"),
                status="open",
                raised_by=by,
                raised_at=at,
                source=source,
                source_plan=ev.get("source_plan"),
                task=ev.get("task"),
                set=ev.get("set"),
                key=ev.get("key"),
                fix_status="none",
                history=[ev],
            )
            items_by_id[resolved_id] = item
            order.append(resolved_id)
            continue

        item = items_by_id.get(item_id)
        if item is None:
            problems += 1
            continue

        if event_type == "edit":
            if "title" in ev and ev["title"] is not None:
                item.title = str(ev["title"])
            if "detail" in ev and ev["detail"] is not None:
                item.detail = str(ev["detail"])
            if "severity" in ev and ev["severity"] is not None:
                item.severity = str(ev["severity"])
            item.history.append(ev)
        elif event_type == "close":
            item.status = "closed"
            item.outcome = ev.get("outcome")
            item.reason = str(ev.get("reason") or "")
            item.closed_by = str(ev.get("by") or "")
            item.closed_at = str(ev.get("at") or "")
            item.history.append(ev)
        elif event_type == "reopen":
            item.status = "open"
            item.outcome = None
            item.reason = str(ev.get("reason") or "")
            item.closed_by = None
            item.closed_at = None
            item.history.append(ev)
        elif event_type == "tick":
            item.fix_status = "to_fix"
            item.ticked_by = str(ev.get("by") or "")
            item.ticked_at = str(ev.get("at") or "")
            item.history.append(ev)
        elif event_type == "untick":
            item.fix_status = "none"
            item.history.append(ev)
        elif event_type == "fix":
            item.fix_status = str(ev.get("status") or item.fix_status)
            if "plan" in ev and ev["plan"] is not None:
                item.fix_plan = str(ev["plan"])
            if "reason" in ev:
                item.fix_reason = str(ev["reason"] or "")
            item.history.append(ev)

    return [items_by_id[i] for i in order], problems


def load(root: Path | str) -> list[Item]:
    items, _ = _replay(root)
    return items


def load_problems(root: Path | str) -> int:
    _, problems = _replay(root)
    return problems


def _append_event(root: Path | str, event: dict[str, Any]) -> None:
    path = log_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


def commit_log(root: Path | str) -> bool:
    """Commit the RAAID log, and nothing else, when it has changes.

    whyline collects into the log by itself, often right after a plan finishes,
    so an uncommitted log must not stop the next relay or release. Any failure
    returns False: the caller's own clean-tree check then reports the file.
    """
    path = log_path(root)
    if not path.is_file():
        return False
    rel = path.relative_to(root).as_posix()

    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=60)

    try:
        status = git("status", "--porcelain", "--untracked-files=all", "--", rel)
        if status.returncode != 0 or not status.stdout.strip():
            return False
        if git("add", "--", rel).returncode != 0:
            return False
        return git("commit", "-m", "chore: record the RAAID log", "--", rel).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _next_id(items: list[Item], kind: Kind) -> str:
    prefix = kind.prefix
    highest = 0
    for item in items:
        match = _ID_RE.match(item.id)
        if match and match.group(1) == prefix:
            num = int(match.group(2))
            if num > highest:
                highest = num
    return f"{prefix}-{highest + 1}"


def _get_item(root: Path | str, item_id: str) -> Item:
    for item in load(root):
        if item.id == item_id:
            return item
    raise ValueError(f"Unknown item: {item_id}")


def add(
    root: Path | str,
    kind: Kind | str,
    title: str,
    *,
    detail: str = "",
    severity: str | None = None,
    source: dict[str, Any] | None = None,
    source_plan: str | None = None,
    task: str | None = None,
    set: str | None = None,
    key: str | None = None,
    by: str,
) -> Item:
    root_path = Path(root)
    coerced_kind = _coerce_kind(kind)
    clean_title = title.strip()
    if not clean_title:
        raise ValueError("Title cannot be empty")
    resolved_severity = _validate_severity(coerced_kind, severity, default_if_none=True)
    resolved_source = _normalize_source(source, by=by)

    existing = load(root_path)
    if key is not None:
        for item in existing:
            if item.key == key:
                return item

    resolved_plan = source_plan
    if resolved_plan is None and task:
        resolved_plan = _find_plan_for_task(root_path, task)

    item_id = _next_id(existing, coerced_kind)
    event: dict[str, Any] = {
        "v": 1,
        "event": "add",
        "id": item_id,
        "at": _now_iso(),
        "by": by,
        "kind": coerced_kind.value,
        "title": clean_title,
        "detail": detail,
        "severity": resolved_severity,
        "source": resolved_source,
        "source_plan": resolved_plan,
        "task": task,
        "set": set,
        "key": key,
    }
    _append_event(root_path, event)
    return _get_item(root_path, item_id)


def edit(
    root: Path | str,
    id: str,
    *,
    title: str | None = None,
    detail: str | None = None,
    severity: str | None = None,
    by: str,
) -> Item:
    item = _get_item(root, id)
    event: dict[str, Any] = {
        "v": 1,
        "event": "edit",
        "id": item.id,
        "at": _now_iso(),
        "by": by,
    }
    if title is not None:
        clean_title = title.strip()
        if not clean_title:
            raise ValueError("Title cannot be empty")
        event["title"] = clean_title
    if detail is not None:
        event["detail"] = detail
    if severity is not None:
        event["severity"] = _validate_severity(item.kind, severity, default_if_none=False)
    _append_event(root, event)
    return _get_item(root, item.id)


def close(
    root: Path | str,
    id: str,
    *,
    outcome: str,
    reason: str,
    by: str,
) -> CloseResult:
    item = _get_item(root, id)
    allowed = OUTCOMES[item.kind]
    if outcome not in allowed:
        raise ValueError(
            f"Invalid outcome {outcome!r} for {item.kind.value}; expected one of: {', '.join(allowed)}"
        )
    clean_reason = reason.strip() if isinstance(reason, str) else ""
    if not clean_reason:
        raise ValueError("Reason is required when closing an item")
    event: dict[str, Any] = {
        "v": 1,
        "event": "close",
        "id": item.id,
        "at": _now_iso(),
        "by": by,
        "outcome": outcome,
        "reason": clean_reason,
    }
    _append_event(root, event)
    closed_item = _get_item(root, item.id)
    if (closed_item.kind, outcome) in _JUDGMENT_OUTCOMES:
        from whyline import decisions

        decisions.record_note(
            root,
            decision=f"{closed_item.id} {outcome}: {closed_item.title}",
            because=clean_reason,
            actor=by,
            role="raaid",
            task=closed_item.task or "raaid",
        )
    follow_up_kind = _FOLLOW_UP_KINDS.get((closed_item.kind, outcome))
    return CloseResult(item=closed_item, follow_up_kind=follow_up_kind)


def reopen(
    root: Path | str,
    id: str,
    *,
    reason: str,
    by: str,
) -> Item:
    item = _get_item(root, id)
    if item.status != "closed":
        raise ValueError(f"Item {item.id} is already open")
    clean_reason = reason.strip() if isinstance(reason, str) else ""
    if not clean_reason:
        raise ValueError("Reason is required when reopening an item")
    event: dict[str, Any] = {
        "v": 1,
        "event": "reopen",
        "id": item.id,
        "at": _now_iso(),
        "by": by,
        "reason": clean_reason,
    }
    _append_event(root, event)
    return _get_item(root, item.id)


def tick(
    root: Path | str,
    id: str,
    *,
    by: str,
) -> Item:
    item = _get_item(root, id)
    if item.status == "closed":
        raise ValueError(f"Cannot tick closed item {item.id}")
    if item.kind not in (Kind.ISSUE, Kind.ACTION):
        raise ValueError(
            f"Only issues and actions can be fixed; a {item.kind.value} is a judgment, not a ticket"
        )
    if item.fix_status in ("planned", "fixing", "fix_ready"):
        raise ValueError(
            f"Cannot tick {item.id}: already {FIX_LABELS[item.fix_status].lower()}"
        )
    event: dict[str, Any] = {
        "v": 1,
        "event": "tick",
        "id": item.id,
        "at": _now_iso(),
        "by": by,
    }
    _append_event(root, event)
    return _get_item(root, item.id)


def untick(
    root: Path | str,
    id: str,
    *,
    by: str,
) -> Item:
    item = _get_item(root, id)
    if item.fix_status != "to_fix":
        raise ValueError(
            f"Cannot untick {item.id}: status is {display_status(item)}, not To fix"
        )
    event: dict[str, Any] = {
        "v": 1,
        "event": "untick",
        "id": item.id,
        "at": _now_iso(),
        "by": by,
    }
    _append_event(root, event)
    return _get_item(root, item.id)


def set_fix(
    root: Path | str,
    id: str,
    *,
    status: str,
    plan: str | None = None,
    reason: str = "",
    by: str = "whyline",
) -> Item:
    item = _get_item(root, id)
    if status == "to_fix":
        raise ValueError("Cannot set fix_status to to_fix directly; use tick()")
    if status not in FIX_STATUSES:
        raise ValueError(
            f"Invalid fix_status {status!r}; expected one of: {', '.join(FIX_STATUSES)}"
        )
    event: dict[str, Any] = {
        "v": 1,
        "event": "fix",
        "id": item.id,
        "at": _now_iso(),
        "by": by,
        "status": status,
        "reason": reason,
    }
    if plan is not None:
        event["plan"] = plan
    _append_event(root, event)
    return _get_item(root, item.id)


__all__ = [
    "CloseResult",
    "DEFAULT_SEVERITY",
    "FIX_LABELS",
    "FIX_STATUSES",
    "Item",
    "KIND_LABELS",
    "KIND_PREFIXES",
    "Kind",
    "OUTCOMES",
    "SEVERITIES",
    "SOURCE_LABELS",
    "SOURCE_TYPES",
    "add",
    "close",
    "commit_log",
    "display_status",
    "edit",
    "load",
    "load_problems",
    "log_path",
    "reopen",
    "set_fix",
    "source_label",
    "tick",
    "untick",
]
