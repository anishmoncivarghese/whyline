"""The Done checklist: is this feature finished, in seven lines.

Each line reports `done`, `not_done` or `not_applicable`; a line whose input
doesn't exist (no results yet, no RAAID log, no remote) is not applicable, never
a failure. Nothing here blocks anything: callers show the list and the user decides.
"""
from __future__ import annotations

import importlib
import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from whyline.sdlc import docset as docset_mod
from whyline.sdlc import goldfish

DONE = "done"
NOT_DONE = "not_done"
NOT_APPLICABLE = "not_applicable"

_MAX_IDS = 3
_GH_TIMEOUT = 30
_GIT_TIMEOUT = 15
_REPORT_VERSION = re.compile(r"-v(\d+)\.md$")
_NON_TASK_COMMIT = ("docs:", "setup:", "chore: release")


@dataclass(frozen=True)
class Line:
    key: str
    label: str
    state: str
    detail: str = ""


def _line(key: str, label: str, state: str, detail: str = "") -> Line:
    return Line(key, label, state, detail)


def _run(run, argv: list[str], cwd: Path, timeout: int):
    """The completed process, or None when the command can't run at all."""
    try:
        return run(argv, cwd=str(cwd), capture_output=True, text=True, check=False, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None


def _documents(docs: Path, found) -> Line:
    for doc in found.documents:
        kind = doc["kind"]
        if kind == "build-record" or doc["status"] == docset_mod.Status.SUPERSEDED.value:
            continue
        status = doc["status"]
        if status != docset_mod.Status.APPROVED.value:
            label = docset_mod.Status(status).label.lower()
            return _line("documents", "Documents", NOT_DONE, f"The {kind} is {label}.")
    return _line("documents", "Documents", DONE, "Every document is approved and up to date.")


def _evidence():
    try:
        return importlib.import_module("whyline.sdlc.evidence")
    except ImportError:
        return None


def _criteria(root: Path, docs: Path, found) -> Line:
    label = "Criteria"
    module = _evidence()
    results = None
    if module is not None:
        try:
            results = module.load(docs, found.slug)
        except (OSError, ValueError):
            results = None
    per = dict(getattr(results, "per_criterion", None) or {}) if results is not None else {}
    if not per:
        return _line("criteria", label, NOT_APPLICABLE, "No criteria results yet.")
    if "manual" in per.values():
        from whyline.sdlc import accept

        # The run can't know these: the user marks them in the test plan.
        shown = {line.criterion_id: line.result
                 for line in accept.table(root, docs, found, results=results, report=False)}
        per = {key: shown.get(key, value) if value == "manual" else value for key, value in per.items()}
    passing = sum(1 for value in per.values() if value == "passed")
    detail = f"{passing} of {len(per)} passing"
    try:
        stale = bool(module.stale(root, results))
    except (OSError, ValueError):
        stale = False
    if stale:
        detail += "; results are older than the code"
    return _line("criteria", label, DONE if passing == len(per) else NOT_DONE, detail)


def _review_version(path: Path) -> int | None:
    m = _REPORT_VERSION.search(path.name)
    return int(m.group(1)) if m else None


def _findings(root: Path, found) -> Line:
    """Blockers in a document's latest review of its current version, until it is approved."""
    open_blockers: list[str] = []
    for doc in found.documents:
        if doc["status"] in (docset_mod.Status.APPROVED.value, docset_mod.Status.SUPERSEDED.value):
            continue
        latest = goldfish.latest_review(root, found, doc["kind"])
        if latest is None or _review_version(latest.path) != int(doc["version"]):
            continue
        if any(item.severity == "blocker" for item in latest.findings):
            open_blockers.append(doc["kind"])
    if open_blockers:
        return _line("findings", "Findings", NOT_DONE,
                     "Blocker findings in: " + ", ".join(open_blockers) + ".")
    return _line("findings", "Findings", DONE, "No open blocker findings.")


def _text(value) -> str:
    return str(getattr(value, "value", value) or "")


def _raaid(root: Path, found) -> Line:
    label = "RAAID"
    try:
        store = importlib.import_module("whyline.raaid.store")
        items = store.load(root)
    except (ImportError, AttributeError, OSError):
        return _line("raaid", label, NOT_APPLICABLE, "This repository has no RAAID log.")
    ids: list[str] = []
    for item in items:
        if getattr(item, "set", None) != found.slug or _text(item.status) != "open":
            continue
        kind, severity = _text(item.kind), _text(item.severity)
        if (kind == "issue" and severity == "blocker") or (kind == "risk" and severity == "high"):
            ids.append(item.id)
    if not ids:
        return _line("raaid", label, DONE, "No open blocker issues or high risks.")
    more = f" and {len(ids) - _MAX_IDS} more" if len(ids) > _MAX_IDS else ""
    return _line("raaid", label, NOT_DONE, ", ".join(ids[:_MAX_IDS]) + more)


def _ci(root: Path, run) -> Line:
    label = "CI"
    na = lambda why: _line("ci", label, NOT_APPLICABLE, why)  # noqa: E731
    remote = _run(run, ["git", "remote", "get-url", "origin"], root, _GIT_TIMEOUT)
    if remote is None or remote.returncode != 0:
        return na("No remote to check.")
    head = _run(run, ["git", "rev-parse", "HEAD"], root, _GIT_TIMEOUT)
    sha = (head.stdout or "").strip() if head is not None and head.returncode == 0 else ""
    if not sha:
        return na("No commit to check.")
    listed = _run(
        run,
        ["gh", "run", "list", "--commit", sha, "--limit", "1", "--json", "status,conclusion"],
        root, _GH_TIMEOUT,
    )
    if listed is None or listed.returncode != 0:
        return na("GitHub could not be reached.")
    try:
        runs = json.loads(listed.stdout or "[]")
    except ValueError:
        return na("GitHub's answer could not be read.")
    if not runs:
        return na("GitHub has no run for this commit.")
    latest = runs[0]
    if latest.get("status") != "completed":
        return _line("ci", label, NOT_DONE, "The latest run is still going.")
    if latest.get("conclusion") == "success":
        return _line("ci", label, DONE, "The latest run for this commit passed.")
    return _line("ci", label, NOT_DONE, f"The latest run {latest.get('conclusion') or 'did not pass'}.")


def _accepted(docs: Path, found) -> Line:
    from whyline.sdlc import accept

    label = "Accepted"
    if found.accepted_at:
        who = found.accepted_by
        return _line("accepted", label, DONE, f"Accepted by {who}." if who else "Accepted.")
    if not accept.has_criteria(docs, found):
        return _line("accepted", label, NOT_APPLICABLE, "This set has no acceptance criteria.")
    return _line("accepted", label, NOT_DONE, "Nobody has accepted it yet.")


def _last_task_commit(root: Path, run) -> float | None:
    done = _run(run, ["git", "log", "-n", "50", "--format=%ct %s"], root, _GIT_TIMEOUT)
    if done is None or done.returncode != 0:
        return None
    for row in (done.stdout or "").splitlines():
        stamp, _, subject = row.partition(" ")
        if subject.startswith(_NON_TASK_COMMIT):
            continue
        try:
            return float(stamp)
        except ValueError:
            return None
    return None


def _record(root: Path, docs: Path, found, run) -> Line:
    label = "Build record"
    doc = found.document("build-record")
    if doc is None:
        return _line("record", label, NOT_APPLICABLE, "This set has no build record.")
    path = docs / doc["path"]
    if not path.is_file():
        return _line("record", label, NOT_DONE, "The build record isn't written yet.")
    last = _last_task_commit(root, run)
    if last is not None and path.stat().st_mtime < last:
        return _line("record", label, NOT_DONE, "The build record is older than the last task commit.")
    return _line("record", label, DONE, "The build record is up to date.")


def checklist(root, docs, docset, *, run=subprocess.run) -> list[Line]:
    """The seven lines, in order, for one document set."""
    root, docs = Path(root), Path(docs)
    return [
        _documents(docs, docset),
        _criteria(root, docs, docset),
        _findings(root, docset),
        _raaid(root, docset),
        _ci(root, run),
        _accepted(docs, docset),
        _record(root, docs, docset, run),
    ]


def pending(lines: list[Line]) -> list[Line]:
    return [line for line in lines if line.state == NOT_DONE]


def summary(lines: list[Line]) -> str:
    left = pending(lines)
    if not left:
        return "Done"
    return f"{len(left)} not done: " + ", ".join(line.label for line in left)


def markdown(lines: list[Line]) -> str:
    """A checklist for the build record and the pull request body."""
    rows = []
    for line in lines:
        mark = " " if line.state == NOT_DONE else "x"
        text = f"- [{mark}] {line.label}"
        if line.state == NOT_APPLICABLE:
            text += " (not applicable)"
        if line.detail:
            text += f": {line.detail}"
        rows.append(text)
    return "\n".join(["## Done", "", summary(lines), "", *rows]) + "\n"
