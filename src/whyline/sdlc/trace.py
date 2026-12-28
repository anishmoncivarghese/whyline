"""Trace requirements through the plan and test plan: which are built and tested."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from whyline.sdlc import docset as docset_mod
from whyline.sdlc.docset import DocSet, Status

_HEADING = re.compile(r"^#{1,6}\s+(?P<title>.*?)\s*#*\s*$")
_REQUIREMENT = re.compile(r"^\s*(?:[-*]\s+)?\W{0,4}(R\d+)\b(?P<rest>.*)$")
_CRITERION = re.compile(
    r"^\s*(?:[-*]\s+)?\W{0,4}(?P<id>(?P<req>R\d+)\.A\d+)\W{0,4}\s*:\s*(?P<text>.*)$"
)
_R_NUMBER = re.compile(r"\bR\d+\b")
_CRITERION_ID = re.compile(r"\bR\d+\.A\d+\b")
_TITLE_TAG = re.compile(r"\[(R\d+(?:\s*,\s*R\d+)*)\]")
_REMOVED = re.compile(r"removed in v", re.IGNORECASE)
_CHECKBOX = re.compile(r"^(?P<indent>\s*)- \[(?P<mark>[ xX])\]\s+(?P<body>.*)$")
_TEST_ID = re.compile(
    r"^(?P<path>[A-Za-z0-9_./-]+\.py)(?:::(?P<node>[A-Za-z0-9_]+(?:::[A-Za-z0-9_]+)*))?$"
)


@dataclass
class Criterion:
    id: str
    requirement: str
    text: str


@dataclass
class Check:
    scenario: str
    kind: str
    tests: tuple[str, ...] = ()
    problem: str = ""


@dataclass
class Coverage:
    total: int = 0
    unbuilt: list[str] = field(default_factory=list)
    untested: list[str] = field(default_factory=list)
    out_of_scope: list[str] = field(default_factory=list)
    uncovered_tasks: list[str] = field(default_factory=list)
    criteria: list[str] = field(default_factory=list)
    no_criteria: list[str] = field(default_factory=list)
    unchecked: list[str] = field(default_factory=list)
    manual_only: list[str] = field(default_factory=list)

    def line(self) -> str:
        gaps = set(self.unbuilt) | set(self.untested)
        parts = [f"Covers {self.total - len(gaps)} of {self.total} requirements"]
        if self.criteria:
            label = "criterion" if len(self.criteria) == 1 else "criteria"
            parts.append(f"{len(self.criteria)} {label}")
        parts += [f"{number} has no criterion" for number in self.no_criteria]
        parts += [f"{number} has no task" for number in self.unbuilt]
        parts += [f"{number} has no test" for number in self.untested]
        parts += [f"{task} covers {number}, not in scope" for task, number in self._pairs()]
        parts += [f"{task} has no covers line" for task in self.uncovered_tasks]
        return " · ".join(parts)

    def _pairs(self) -> list[tuple[str, str]]:
        pairs = []
        for item in self.out_of_scope:
            task, _, number = item.partition(":")
            pairs.append((task, number))
        return pairs


def requirements(text: str) -> list[str]:
    """R-numbers listed under a Requirements or Requirements covered heading."""
    found: list[str] = []
    inside = False
    for line in text.splitlines():
        heading = _HEADING.match(line)
        if heading:
            title = heading.group("title").strip().lower()
            inside = title in ("requirements", "requirements covered")
            continue
        if not inside:
            continue
        match = _REQUIREMENT.match(line)
        if match and not _REMOVED.search(match.group("rest")):
            if match.group(1) not in found:
                found.append(match.group(1))
    return found


def criteria(text: str) -> dict[str, list[Criterion]]:
    """Criteria `R<n>.A<m>: <text>` under an Acceptance criteria heading, keyed by requirement.

    Criteria whose requirement is not in `requirements(text)` are returned under the key `""`.
    """
    known = set(requirements(text))
    found: dict[str, list[Criterion]] = {}
    inside = False
    for line in text.splitlines():
        heading = _HEADING.match(line)
        if heading:
            inside = heading.group("title").strip().lower() == "acceptance criteria"
            continue
        if not inside:
            continue
        match = _CRITERION.match(line)
        if not match:
            continue
        req = match.group("req")
        crit = Criterion(
            id=match.group("id"),
            requirement=req,
            text=match.group("text").strip(),
        )
        key = req if req in known else ""
        found.setdefault(key, []).append(crit)
    return found


def _numbers(value: str) -> list[str]:
    value = value.strip()
    if value.lower().startswith("none"):
        return []
    return list(dict.fromkeys(_R_NUMBER.findall(value)))


def plan_covers(plan_text: str) -> dict[str, list[str]]:
    """Each task's covers line, by task id; a task with no covers line is absent."""
    from whyline_relay import plan

    result: dict[str, list[str]] = {}
    for task in plan.parse(plan_text):
        for line in task.text.splitlines()[1:]:
            stripped = line.strip()
            if stripped.startswith("covers:"):
                result[task.task_id] = _numbers(stripped.removeprefix("covers:"))
                break
    return result


def test_covers(tests_text: str) -> dict[str, list[str]]:
    """R-numbers in each test case's title, `[R3]` or `[R3, R4]`, by case id."""
    from whyline_relay import testplan

    result: dict[str, list[str]] = {}
    for scenario in testplan.parse(tests_text):
        numbers: list[str] = []
        for tag in _TITLE_TAG.findall(scenario.title):
            numbers += _R_NUMBER.findall(tag)
        result[scenario.id] = list(dict.fromkeys(numbers))
    return result


def _scenario_id(body: str) -> str:
    head, separator, _ = body.partition(":")
    if separator:
        return head.strip()
    parts = body.split()
    return parts[0] if parts else ""


def _validate_test_id(test_id: str, root: Path | None) -> str:
    """Return an empty string when `test_id` is safe and exists under `root`, else a problem."""
    match = _TEST_ID.match(test_id)
    if not match:
        return f"invalid test id {test_id!r}"
    rel = match.group("path")
    if rel.startswith("/") or ".." in Path(rel).parts:
        return f"test path outside repository: {test_id!r}"
    if root is not None:
        base = Path(root).resolve()
        candidate = (base / rel).resolve()
        try:
            candidate.relative_to(base)
        except ValueError:
            return f"test path outside repository: {test_id!r}"
        if not candidate.is_file():
            return f"missing test file: {rel}"
    return ""


def checks(tests_text: str, root: Path | None = None) -> dict[str, list[Check]]:
    """Scenario checks keyed by criterion id, reading `Checks:` and `Test:` detail lines."""
    lines = tests_text.splitlines()
    result: dict[str, list[Check]] = {}
    index = 0
    while index < len(lines):
        match = _CHECKBOX.match(lines[index])
        if match is None:
            index += 1
            continue
        scenario_id = _scenario_id(match.group("body").strip())
        cursor = index + 1
        kind = ""
        crit_ids: list[str] = []
        raw_tests: list[str] = []
        while cursor < len(lines):
            following = lines[cursor]
            if _CHECKBOX.match(following) or (
                following.strip() and not following.startswith((" ", "\t"))
            ):
                break
            stripped = following.strip()
            lower = stripped.lower()
            if lower.startswith("kind:"):
                kind = stripped.split(":", 1)[1].strip().lower()
            elif lower.startswith("checks:"):
                crit_ids += _CRITERION_ID.findall(stripped.split(":", 1)[1])
            elif lower.startswith("test:"):
                for part in stripped.split(":", 1)[1].split(","):
                    item = part.strip()
                    if item:
                        raw_tests.append(item)
            cursor += 1
        index = cursor
        if not crit_ids:
            continue
        runnable: list[str] = []
        problems: list[str] = []
        if kind != "manual":
            for test_id in raw_tests:
                problem = _validate_test_id(test_id, root)
                if problem:
                    problems.append(problem)
                else:
                    runnable.append(test_id)
        entry = Check(
            scenario=scenario_id,
            kind=kind,
            tests=tuple(runnable),
            problem="; ".join(problems),
        )
        for crit_id in dict.fromkeys(crit_ids):
            result.setdefault(crit_id, []).append(entry)
    return result


def _approved_text(docs: Path, docset: DocSet, kind: str) -> str | None:
    doc = docset.document(kind)
    if doc is None or doc["status"] != Status.APPROVED.value:
        return None
    return docset_mod._current_text(docs, docset, doc)


def _scope_text(docs: Path, docset: DocSet) -> str:
    for kind in ("spec", "design"):
        text = _approved_text(docs, docset, kind)
        if text is not None:
            return text
    prd = docset.document("prd")
    if prd is not None:
        return docset_mod._current_text(docs, docset, prd)
    return ""


def scope(docs: Path, docset: DocSet) -> list[str]:
    """The requirements in scope: the approved spec's or design's, else the PRD's."""
    text = _scope_text(docs, docset)
    return requirements(text) if text else []


def _tests_text(docs: Path, docset: DocSet) -> str:
    doc = docset.document("plan")
    if doc is None:
        return ""
    target = docset_mod.plan_file(docs, docset.slug, tests=True)
    if target is not None:
        return target.read_text(encoding="utf-8")
    history = docset_mod._history_path(docs, docset.slug, "plan", int(doc["version"]))
    history = history.with_name(f"plan-v{doc['version']}.tests.md")
    return history.read_text(encoding="utf-8") if history.is_file() else ""


def coverage(docs: Path, docset: DocSet) -> Coverage:
    docs = Path(docs)
    scope_text = _scope_text(docs, docset)
    wanted = requirements(scope_text) if scope_text else []
    by_req = criteria(scope_text) if scope_text else {}
    plan_doc = docset.document("plan")
    plan_text = docset_mod._current_text(docs, docset, plan_doc) if plan_doc else ""
    from whyline_relay import plan

    task_ids = [task.task_id for task in plan.parse(plan_text)] if plan_text else []
    by_task = plan_covers(plan_text) if plan_text else {}
    tests_text = _tests_text(docs, docset)
    by_test = test_covers(tests_text)
    by_check = checks(tests_text, docs)
    built = {number for numbers in by_task.values() for number in numbers}
    tested = {number for numbers in by_test.values() for number in numbers}
    result = Coverage(total=len(wanted))
    result.unbuilt = [number for number in wanted if number not in built]
    result.untested = [number for number in wanted if number not in tested]
    result.out_of_scope = [
        f"{task}:{number}"
        for task, numbers in by_task.items()
        for number in numbers
        if number not in wanted
    ]
    result.uncovered_tasks = [task for task in task_ids if task not in by_task]
    result.criteria = [crit.id for req in wanted for crit in by_req.get(req, [])]
    result.no_criteria = [number for number in wanted if not by_req.get(number)]
    result.unchecked = [crit for crit in result.criteria if not by_check.get(crit)]
    result.manual_only = [
        crit
        for crit in result.criteria
        if by_check.get(crit) and all(c.kind == "manual" for c in by_check[crit])
    ]
    return result
