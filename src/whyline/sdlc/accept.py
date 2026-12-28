"""The Accept step: criteria evidence table, acceptance decisions, and build-record section."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Iterable

from whyline import decisions
from whyline.sdlc import backlog, docset as docset_mod, record, trace
from whyline.sdlc.docset import DocSet

DECISIONS = ("accept", "follow_ups", "send_back")
_CHECKED_RE = re.compile(r"- \[[xX]\]")


@dataclass(frozen=True)
class ScenarioState:
    id: str
    title: str
    state: str


@dataclass(frozen=True)
class Line:
    criterion_id: str
    requirement: str
    text: str
    scenarios: tuple[ScenarioState, ...]
    tasks: tuple[str, ...]


@dataclass(frozen=True)
class Outcome:
    decision: str
    accepted: bool
    accepted_at: str = ""
    accepted_by: str = ""
    backlog_rows: tuple[backlog.Row, ...] = ()
    raaid_items: tuple[object, ...] = ()
    reopened_tasks: tuple[str, ...] = ()
    note: dict | None = None


def _scenario_state(scenario) -> str:
    if (scenario.note or "").upper().startswith("FAILED"):
        return "failed"
    if scenario.checked:
        return "passed"
    if getattr(scenario, "kind", "") == "manual":
        return "open manual check"
    return "not run"


def has_criteria(docs: Path, docset: DocSet) -> bool:
    """Whether the document set's in-scope requirements have any acceptance criteria."""
    docs = Path(docs)
    scope_text = trace._scope_text(docs, docset)
    if not scope_text:
        return False
    wanted = trace.requirements(scope_text)
    if not wanted:
        return False
    by_req = trace.criteria(scope_text)
    return any(by_req.get(req) for req in wanted)


def table(root: Path, docs: Path, docset: DocSet) -> list[Line]:
    """One line per criterion with its requirement, covering scenarios + state, and covering tasks."""
    from whyline_relay import plan, testplan

    root, docs = Path(root), Path(docs)
    scope_text = trace._scope_text(docs, docset)
    if not scope_text:
        return []
    wanted = trace.requirements(scope_text)
    if not wanted:
        return []
    by_req = trace.criteria(scope_text)

    plan_text = record._read(root, docset.slug, tests=False)
    if plan_text is None:
        plan_text = record._approved_plan_text(docs, docset)
    tests_text = record._read(root, docset.slug, tests=True)
    if tests_text is None:
        tests_text = trace._tests_text(docs, docset)

    try:
        by_task = trace.plan_covers(plan_text) if plan_text else {}
    except plan.PlanError:
        by_task = {}
    scenarios = testplan.parse(tests_text) if tests_text else []
    by_test = trace.test_covers(tests_text) if tests_text else {}

    lines: list[Line] = []
    for req in wanted:
        for crit in by_req.get(req, []):
            tasks = tuple(t for t, numbers in by_task.items() if req in numbers)
            cases = tuple(
                ScenarioState(s.id, s.title, _scenario_state(s))
                for s in scenarios
                if req in by_test.get(s.id, [])
            )
            lines.append(
                Line(
                    criterion_id=crit.id,
                    requirement=req,
                    text=crit.text,
                    scenarios=cases,
                    tasks=tasks,
                )
            )
    return lines


def _cell(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).replace("|", "/").strip()


def format_table(lines: list[Line], readings: dict | None = None) -> str:
    """Format the criteria table (and optional readings) as Markdown."""
    if not lines:
        return "No acceptance criteria."
    has_readings = readings is not None
    if has_readings:
        rows = [
            "| Criterion | Requirement | Criteria | Tests | Tasks | Reading |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
    else:
        rows = [
            "| Criterion | Requirement | Criteria | Tests | Tasks |",
            "| --- | --- | --- | --- | --- |",
        ]
    for line in lines:
        tests = ", ".join(f"{s.id} ({s.state})" for s in line.scenarios) or "—"
        tasks = ", ".join(line.tasks) or "—"
        base = f"| {line.criterion_id} | {line.requirement} | {_cell(line.text)} | {_cell(tests)} | {_cell(tasks)}"
        if has_readings:
            reading = readings.get(line.criterion_id)
            if reading is not None:
                verdict = reading.verdict
                reason = _cell(reading.reason)
                reading_cell = f"{verdict} — {reason}" if reason else verdict
            else:
                reading_cell = "can't tell"
            rows.append(f"{base} | {reading_cell} |")
        else:
            rows.append(f"{base} |")
    return "\n".join(rows)


def acceptance_markdown(
    root: Path,
    docs: Path,
    docset: DocSet,
    *,
    readings: dict | None = None,
    decision_line: str = "",
) -> str:
    """Render the `## Acceptance` section for the build record."""
    lines = table(root, docs, docset)
    if not lines and not decision_line:
        return ""
    parts = ["## Acceptance", "", format_table(lines, readings=readings)]
    if decision_line:
        parts += ["", decision_line]
    elif docset.accepted_at:
        who = f" by {docset.accepted_by}" if docset.accepted_by else ""
        parts += ["", f"Accepted {docset.accepted_at}{who}."]
    return "\n".join(parts)


def _replace_or_append_section(text: str, heading: str, body: str) -> str:
    lines = text.splitlines()
    target = heading.strip().lower()
    start = None
    end = len(lines)
    for idx, line in enumerate(lines):
        match = record._HEADING.match(line)
        if not match:
            continue
        if start is None:
            if match.group(2).strip().lower() == target and len(match.group(1)) == 2:
                start = idx
        else:
            if len(match.group(1)) <= 2:
                end = idx
                break
    new_block = body.rstrip().splitlines()
    if start is not None:
        updated = lines[:start] + new_block + ([""] if end < len(lines) else []) + lines[end:]
    else:
        prefix = lines[:]
        if prefix and prefix[-1].strip():
            prefix.append("")
        updated = prefix + new_block
    return "\n".join(updated).rstrip() + "\n"


def update_build_record(
    root: Path,
    docs: Path,
    docset: DocSet,
    *,
    readings: dict | None = None,
    decision_line: str = "",
    append_line: str = "",
) -> Path | None:
    """Update the build record's `## Acceptance` section (and optionally append a line)."""
    doc = docset.document("build-record")
    if doc is None:
        return None
    path = Path(docs) / doc["path"]
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8")
    section = acceptance_markdown(
        root, docs, docset, readings=readings, decision_line=decision_line
    )
    if section:
        text = _replace_or_append_section(text, "Acceptance", section)
    if append_line:
        text = text.rstrip() + "\n\n" + append_line + "\n"
    path.write_text(text, encoding="utf-8")
    return path


def _untick_tasks(plan_path: Path, task_ids: Iterable[str]) -> list[str]:
    from whyline_relay import plan

    wanted = set(task_ids)
    if not wanted or not plan_path.is_file():
        return []
    content = plan_path.read_text(encoding="utf-8")
    tasks = plan.parse(content)
    lines = content.splitlines(keepends=True)
    reopened: list[str] = []
    for task in tasks:
        if task.task_id in wanted:
            line = lines[task.line_index]
            updated = _CHECKED_RE.sub("- [ ]", line, count=1)
            if updated != line:
                lines[task.line_index] = updated
                reopened.append(task.task_id)
    if reopened:
        plan_path.write_text("".join(lines), encoding="utf-8")
    return reopened


def _add_raaid_action(root: Path, slug: str, text: str, *, by: str):
    try:
        from whyline.raaid import store as raaid_store
    except ImportError:
        return None
    return raaid_store.add(
        root,
        "action",
        text,
        detail=f"Follow-up from {slug}",
        source={"type": "manual", "ref": f"follow-up:{slug}"},
        set=slug,
        key=f"follow-up:{slug}:{text.lower()}",
        by=by,
    )


def decide(
    root: Path,
    docs: Path,
    docset: DocSet,
    decision: str,
    *,
    by: str,
    follow_ups: Iterable[str] = (),
    criteria: Iterable[str] = (),
    reason: str = "",
    readings: dict | None = None,
) -> Outcome:
    """Record an acceptance decision: accept, follow_ups, or send_back."""
    root, docs = Path(root), Path(docs)
    if decision not in DECISIONS:
        raise ValueError(f"Unknown decision {decision!r}; expected one of: {', '.join(DECISIONS)}.")
    actor = str(by or "").strip() or "user"
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    today = now[:10]

    if decision in ("accept", "follow_ups"):
        cleaned_follow_ups = [re.sub(r"\s+", " ", str(item or "")).strip() for item in follow_ups]
        cleaned_follow_ups = [item for item in cleaned_follow_ups if item]
        if decision == "follow_ups" and not cleaned_follow_ups:
            raise ValueError("follow_ups requires at least one follow-up item.")

        docset.accepted_at = now
        docset.accepted_by = actor
        docset_mod.save(docs, docset)

        created_rows: list[backlog.Row] = []
        created_raaid: list[object] = []
        if decision == "follow_ups":
            source = f"follow-up {docset.slug}"
            for item in cleaned_follow_ups:
                row = backlog.add(
                    docs,
                    title=item,
                    outcome=item,
                    priority="Next",
                    size="Small",
                    source=source,
                )
                created_rows.append(row)
                raaid_item = _add_raaid_action(root, docset.slug, item, by=actor)
                if raaid_item is not None:
                    created_raaid.append(raaid_item)

        if decision == "accept":
            decision_line = f"Accepted {now} by {actor}."
            note_decision = f"Accepted {docset.slug}"
            note_because = reason.strip() or "Accepted by product owner"
        else:
            decision_line = (
                f"Accepted {now} by {actor} with follow-ups: {', '.join(cleaned_follow_ups)}."
            )
            note_decision = f"Accepted {docset.slug} with {len(cleaned_follow_ups)} follow-up(s)"
            note_because = "; ".join(cleaned_follow_ups)

        record_path = update_build_record(
            root, docs, docset, readings=readings, decision_line=decision_line
        )
        files = [str(record_path.relative_to(docs))] if record_path and record_path.is_relative_to(docs) else []
        note = decisions.record_note(
            root,
            decision=note_decision,
            because=note_because,
            files=files,
            actor=actor,
            role="product-owner",
            task=docset.slug,
        )
        return Outcome(
            decision=decision,
            accepted=True,
            accepted_at=now,
            accepted_by=actor,
            backlog_rows=tuple(created_rows),
            raaid_items=tuple(created_raaid),
            note=note,
        )

    # decision == "send_back"
    cleaned_criteria = [str(c or "").strip().upper() for c in criteria]
    cleaned_criteria = [c for c in cleaned_criteria if c]
    cleaned_reason = re.sub(r"\s+", " ", str(reason or "")).strip()
    if not cleaned_criteria:
        raise ValueError("send_back requires at least one criterion.")
    if not cleaned_reason:
        raise ValueError("send_back requires a reason.")

    target_reqs = {crit.split(".", 1)[0] for crit in cleaned_criteria}
    plan_paths: list[Path] = []
    for base in (root, docs):
        candidate = docset_mod.plan_file(base, docset.slug, tests=False)
        if candidate is not None and candidate.resolve() not in {p.resolve() for p in plan_paths}:
            plan_paths.append(candidate)

    reopened_all: list[str] = []
    for plan_path in plan_paths:
        by_task = trace.plan_covers(plan_path.read_text(encoding="utf-8"))
        matching = [t for t, reqs in by_task.items() if any(r in target_reqs for r in reqs)]
        for task_id in _untick_tasks(plan_path, matching):
            if task_id not in reopened_all:
                reopened_all.append(task_id)

    docset.accepted_at = ""
    docset.accepted_by = ""
    docset_mod.save(docs, docset)

    sent_line = f"Sent back {today}: {', '.join(cleaned_criteria)} — {cleaned_reason}"
    record_path = update_build_record(
        root, docs, docset, readings=readings, decision_line=sent_line
    )
    files = [str(record_path.relative_to(docs))] if record_path and record_path.is_relative_to(docs) else []
    note = decisions.record_note(
        root,
        decision=f"Sent back {docset.slug}: {', '.join(cleaned_criteria)}",
        because=cleaned_reason,
        files=files,
        actor=actor,
        role="product-owner",
        task=docset.slug,
    )
    return Outcome(
        decision="send_back",
        accepted=False,
        reopened_tasks=tuple(reopened_all),
        note=note,
    )
