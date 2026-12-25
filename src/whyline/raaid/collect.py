"""Collect RAAID items from external sources (relay, ledger, plans, docs)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import importlib.metadata
from pathlib import Path
import re
from typing import Callable

from whyline import events, handoff, ledger, paths
from whyline.raaid import store
from whyline.raaid.store import Kind

_PASSED_STATUSES = (handoff.TERMINAL_STATUSES - {"cancelled", "canceled"}) | {"passed"}
_MAX_TITLE_LEN = 120
_BACKTICK_PLAN_RE = re.compile(r"`(plans/[^/`\s]+\.plan\.md)`")
_BEFORE_WORD_RE = re.compile(r"\bbefore\b")
_NEEDS_RE = re.compile(r"^\s*needs:\s*([A-Za-z0-9._-]+)\s*>=\s*(\S+)\s*$")
_LEADING_INT_RE = re.compile(r"^(\d+)")


@dataclass(frozen=True)
class Dep:
    waiter: str
    target: str
    kind: str
    plan_file: str
    line: int
    package: str | None = None
    min_version: str | None = None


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


def _version_tuple(version: str) -> tuple[int, ...] | None:
    parts: list[int] = []
    for part in version.strip().split("."):
        match = _LEADING_INT_RE.match(part)
        if not match:
            return None
        parts.append(int(match.group(1)))
    return tuple(parts) if parts else None


def _package_version_at_least(package: str, required: str) -> bool:
    try:
        installed = importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return False
    inst_parts = _version_tuple(installed)
    req_parts = _version_tuple(required)
    if inst_parts is None or req_parts is None:
        return False
    width = max(len(inst_parts), len(req_parts))
    inst_padded = inst_parts + (0,) * (width - len(inst_parts))
    req_padded = req_parts + (0,) * (width - len(req_parts))
    return inst_padded >= req_padded


def plan_dependencies(root: Path | str) -> list[Dep]:
    """Read plan-to-plan and package dependencies from headers of plans/*.plan.md."""
    root_path = Path(root)
    plans_dir = root_path / "plans"
    if not plans_dir.is_dir():
        return []

    by_pair: dict[tuple[str, str], Dep] = {}
    waiter_declared: set[tuple[str, str]] = set()

    for plan_path in sorted(plans_dir.glob("*.plan.md")):
        this_plan = plan_path.relative_to(root_path).as_posix()
        try:
            text = plan_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        for lineno, line in enumerate(text.splitlines(), start=1):
            if line.startswith("## "):
                break
            stripped = line.strip()
            if stripped.startswith("Runs after"):
                parts = _BEFORE_WORD_RE.split(stripped, maxsplit=1)
                before_part = parts[0]
                after_part = parts[1] if len(parts) > 1 else ""

                for target in _BACKTICK_PLAN_RE.findall(before_part):
                    if target == this_plan:
                        continue
                    dep = Dep(
                        waiter=this_plan,
                        target=target,
                        kind="plan",
                        plan_file=this_plan,
                        line=lineno,
                    )
                    pair = (dep.waiter, dep.target)
                    by_pair[pair] = dep
                    waiter_declared.add(pair)

                for waiter in _BACKTICK_PLAN_RE.findall(after_part):
                    if waiter == this_plan:
                        continue
                    dep = Dep(
                        waiter=waiter,
                        target=this_plan,
                        kind="plan",
                        plan_file=waiter,
                        line=lineno,
                    )
                    pair = (dep.waiter, dep.target)
                    if pair not in waiter_declared:
                        by_pair[pair] = dep
                continue

            needs_match = _NEEDS_RE.match(line)
            if needs_match:
                package = needs_match.group(1)
                min_version = needs_match.group(2)
                target = f"{package} >= {min_version}"
                dep = Dep(
                    waiter=this_plan,
                    target=target,
                    kind="package",
                    plan_file=this_plan,
                    line=lineno,
                    package=package,
                    min_version=min_version,
                )
                by_pair[(dep.waiter, dep.target)] = dep

    return list(by_pair.values())


def _is_plan_header_dep_met(root: Path, target: str) -> tuple[bool, str]:
    if target.startswith("plans/") and target.endswith(".plan.md"):
        done_path = root / "plans" / "done" / Path(target).name
        if done_path.is_file():
            return True, "target plan is in plans/done/"
        return False, ""
    if ">=" in target:
        package, required = (part.strip() for part in target.split(">=", 1))
        if package and required and _package_version_at_least(package, required):
            return True, f"{package} >= {required} is installed"
    return False, ""


def _collect_plan_dependencies(
    root: Path,
    result: CollectResult,
    *,
    now: datetime | None = None,
) -> None:
    del now
    deps = plan_dependencies(root)
    existing_keys = {item.key for item in store.load(root) if item.key is not None}

    for dep in deps:
        key = f"dep:{dep.waiter}:{dep.target}"
        if key in existing_keys:
            continue
        title = f"{dep.waiter} waits for {dep.target}"
        store.add(
            root,
            Kind.DEPENDENCY,
            title,
            source={"type": "plan-header", "path": dep.plan_file, "line": dep.line},
            source_plan=dep.waiter,
            key=key,
            by="whyline",
        )
        existing_keys.add(key)
        result.added[Kind.DEPENDENCY] += 1

    open_deps = [
        item
        for item in store.load(root)
        if item.status == "open"
        and item.kind == Kind.DEPENDENCY
        and item.source.get("type") == "plan-header"
        and item.key
        and item.key.startswith("dep:")
    ]
    for item in open_deps:
        parts = (item.key or "").split(":", 2)
        if len(parts) != 3:
            continue
        target = parts[2]
        met, reason = _is_plan_header_dep_met(root, target)
        if met:
            store.close(
                root,
                item.id,
                outcome="Met",
                reason=reason,
                by="whyline",
            )
            result.closed[Kind.DEPENDENCY] += 1


def _collect_prd_waits(
    root: Path,
    result: CollectResult,
    *,
    now: datetime | None = None,
) -> None:
    del now
    from whyline.sdlc import docset, product

    holder = product.claim_holder(root)
    existing_keys = {item.key for item in store.load(root) if item.key is not None}

    if holder:
        for ds in docset.all_sets(root):
            if ds.slug == holder:
                continue
            if ds.prd_mode != docset.PrdMode.UPDATE.value:
                continue
            prd = ds.document("prd")
            if prd is None or prd.get("status") != docset.Status.DRAFT.value:
                continue
            key = f"dep:prd:{ds.slug}:{holder}"
            if key in existing_keys:
                continue
            store.add(
                root,
                Kind.DEPENDENCY,
                f"{ds.slug} waits for {holder}'s PRD update",
                source={"type": "docs"},
                set=ds.slug,
                key=key,
                by="whyline",
            )
            existing_keys.add(key)
            result.added[Kind.DEPENDENCY] += 1

    open_prd_waits = [
        item
        for item in store.load(root)
        if item.status == "open"
        and item.kind == Kind.DEPENDENCY
        and item.key
        and item.key.startswith("dep:prd:")
    ]
    for item in open_prd_waits:
        parts = (item.key or "").split(":", 3)
        if len(parts) != 4:
            continue
        wait_holder = parts[3]
        if holder != wait_holder:
            store.close(
                root,
                item.id,
                outcome="Met",
                reason="PRD update claim released",
                by="whyline",
            )
            result.closed[Kind.DEPENDENCY] += 1


SourceFn = Callable[[Path, CollectResult], None]

_SOURCES: tuple[tuple[str, Callable[..., None]], ...] = (
    ("relay-pause", _collect_relay_pauses),
    ("review", _collect_review_issues),
    ("plan-header", _collect_plan_dependencies),
    ("prd-waits", _collect_prd_waits),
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
    "Dep",
    "collect",
    "plan_dependencies",
]
