"""Estimates from the plan and actuals from the relay's logs and git, for the build record."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from whyline import worktrees
from whyline.sdlc import workspace
from whyline.sdlc.docset import DocSet

MISSING = "—"
# Rounds an estimate expects; L has no upper bound.
BOUNDS = {"S": 1, "M": 3}
_ESTIMATE = re.compile(r"^estimate:\s*([SML])\b", re.IGNORECASE)
_LOG = re.compile(r"^(?P<task>.+)-(?P<turn>\d+)-(?P<agent>[^-]+)-(?P<stage>draft|test|review)\.log$")
_TOTAL = re.compile(r'"total_tokens"\s*:\s*(\d+)|tokens used\s*:?\s*([\d,]+)', re.IGNORECASE)


@dataclass
class Actual:
    rounds: int = 0
    turns: int = 0
    minutes: int | None = None
    tokens: int | None = None


def estimates(plan_text: str) -> dict[str, str]:
    """Each task's `Estimate: S|M|L` detail line, by task id; a task without one is absent."""
    from whyline_relay import plan

    found: dict[str, str] = {}
    for task in plan.parse(plan_text):
        for line in task.text.splitlines()[1:]:
            match = _ESTIMATE.match(line.strip())
            if match:
                found[task.task_id] = match.group(1).upper()
                break
    return found


def counts(plan_text: str) -> tuple[int, int, int, int]:
    """(tasks, S, M, L) for a plan."""
    from whyline_relay import plan

    chosen = estimates(plan_text)
    values = list(chosen.values())
    return len(plan.parse(plan_text)), values.count("S"), values.count("M"), values.count("L")


def _logs(root: Path) -> dict[str, list[tuple[int, str, Path]]]:
    folder = Path(root) / ".whyline" / "relay" / "logs"
    found: dict[str, list[tuple[int, str, Path]]] = {}
    if not folder.is_dir():
        return found
    for path in folder.iterdir():
        match = _LOG.match(path.name)
        if match:
            found.setdefault(match["task"], []).append((int(match["turn"]), match["stage"], path))
    return {task: sorted(items) for task, items in found.items()}


def _started(path: Path) -> float:
    stat = path.stat()
    return getattr(stat, "st_birthtime", None) or stat.st_mtime


def _tokens(path: Path) -> int | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    totals = [int((m[0] or m[1]).replace(",", "")) for m in _TOTAL.findall(text)]
    return totals[-1] if totals else None


def _committed(root: Path, task: str) -> float | None:
    try:
        out = worktrees._git(
            Path(root), "log", "-1", "--format=%ct", "--fixed-strings", f"--grep=({task})"
        ).strip()
    except Exception:
        return None
    return float(out) if out else None


def actuals(root: Path, docset: DocSet) -> dict[str, Actual]:
    """Rounds, minutes, turns and tokens per plan task id, for tasks the relay has logs for."""
    from whyline.sdlc import record

    root = Path(root)
    ids = record._task_ids(workspace.docs_root(root), docset)
    logs = _logs(root)
    result: dict[str, Actual] = {}
    for task in ids:
        items = logs.get(task)
        if not items:
            continue
        actual = Actual(
            rounds=sum(1 for _, stage, _ in items if stage == "draft"),
            turns=len(items),
        )
        end = _committed(root, task)
        if end is not None:
            actual.minutes = max(0, round((end - min(_started(p) for _, _, p in items)) / 60))
        totals = [t for t in (_tokens(p) for _, _, p in items) if t is not None]
        if totals:
            actual.tokens = sum(totals)
        result[task] = actual
    return result


def over(estimate: str | None, rounds: int | None) -> bool:
    bound = BOUNDS.get(estimate or "")
    return bound is not None and rounds is not None and rounds > bound


def _cell(value) -> str:
    return MISSING if value is None else str(value)


def _tasks(estimated: dict[str, str], measured: dict[str, Actual]) -> list[str]:
    return list(dict.fromkeys([*estimated, *measured]))


def table(estimated: dict[str, str], measured: dict[str, Actual]) -> str:
    """Task, estimate, rounds, minutes, tokens, and `Over` when rounds pass the estimate's bound."""
    rows = ["| Task | Estimate | Rounds | Minutes | Tokens | Over |", "| --- | --- | --- | --- | --- | --- |"]
    for task in _tasks(estimated, measured):
        actual = measured.get(task)
        rounds = actual.rounds if actual else None
        rows.append(
            f"| {task} | {_cell(estimated.get(task))} | {_cell(rounds)} | "
            f"{_cell(actual.minutes if actual else None)} | {_cell(actual.tokens if actual else None)} | "
            f"{'Over' if over(estimated.get(task), rounds) else MISSING} |"
        )
    return "\n".join(rows)


def totals(estimated: dict[str, str], measured: dict[str, Actual]) -> str:
    tasks = list(measured.values())
    parts = [f"{len(tasks)} tasks built", f"{sum(a.rounds for a in tasks)} rounds"]
    minutes = [a.minutes for a in tasks if a.minutes is not None]
    if minutes:
        parts.append(f"{sum(minutes)} minutes")
    tokens = [a.tokens for a in tasks if a.tokens is not None]
    if tokens:
        parts.append(f"{sum(tokens)} tokens")
    late = sum(1 for t in measured if over(estimated.get(t), measured[t].rounds))
    parts.append(f"{late} over estimate")
    return "Totals: " + ", ".join(parts) + "."


def markdown(estimated: dict[str, str], measured: dict[str, Actual]) -> str:
    """The build record's `## Effort` section."""
    return "\n".join(["## Effort", "", table(estimated, measured), "", totals(estimated, measured)])
