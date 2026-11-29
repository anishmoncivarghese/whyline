"""The research plan: sub-questions and the kinds of source to look for.

Saved as ``plan.json`` in the job folder. A job made with ``review_plan=True``
waits in ``plan_review`` until ``edit`` saves the person's questions."""
from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from whyline.research import agents, jobs

MIN_QUESTIONS = 3
MAX_QUESTIONS = 8
EDIT_MAX_QUESTIONS = 10
MAX_LINE = 300
PLAN_SECONDS = 600
_SECTION = re.compile(r"^##\s+(.+?)\s*$")
_BULLET = re.compile(r"^(?:[-*•]|\d+[.)])\s+")


@dataclass(frozen=True)
class ResearchPlan:
    questions: tuple[str, ...]
    look_for: tuple[str, ...] = ()


def plan_prompt(question: str, packs) -> str:
    lines = [
        f"Research question: {question}",
        "",
        "Knowledge packs the person attached:",
        *([f"- {p}" for p in packs] or ["- (none)"]),
        "",
        "Plan the research. Do not answer the question yet. Answer with exactly "
        "two sections.",
        "",
        "## Sub-questions",
        f"{MIN_QUESTIONS} to {MAX_QUESTIONS} lines, one sub-question per line, "
        "that together answer the question.",
        "",
        "## Look for",
        "One line per kind of source worth reading (for example official docs, "
        "papers, the attached files).",
    ]
    return "\n".join(lines)


def _sections(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        m = _SECTION.match(line.strip())
        if m:
            current = m.group(1).strip().lower().rstrip(":")
            out.setdefault(current, [])
        elif current is not None:
            item = _BULLET.sub("", line.strip()).strip()
            if item:
                out[current].append(item[:MAX_LINE])
    return out


def parse(text: str, question: str) -> ResearchPlan:
    sections = _sections(text)
    questions = sections.get("sub-questions", [])[:MAX_QUESTIONS]
    if len(questions) < MIN_QUESTIONS:
        questions = [question]
    return ResearchPlan(tuple(questions), tuple(sections.get("look for", [])))


def _path(job: jobs.Job) -> Path:
    return job.path / "plan.json"


def _save(job: jobs.Job, plan: ResearchPlan) -> None:
    job.path.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = job.path / "plan.json.tmp"
    tmp.write_text(json.dumps({"questions": list(plan.questions),
                               "look_for": list(plan.look_for)}, indent=2),
                   encoding="utf-8")
    os.replace(tmp, _path(job))


def load(job: jobs.Job) -> ResearchPlan | None:
    try:
        data = json.loads(_path(job).read_text(encoding="utf-8"))
        return ResearchPlan(tuple(str(q) for q in data["questions"]),
                            tuple(str(q) for q in data.get("look_for", [])))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def make(job: jobs.Job, *, turn: Callable = agents.first) -> ResearchPlan:
    """Ask an agent for the plan and save it. A job that asked for review stays
    in ``plan_review``; any other job keeps its state."""
    _agent, answer = turn(plan_prompt(job.question, job.packs), job.path,
                          timeout_seconds=PLAN_SECONDS)
    plan = parse(answer, job.question)
    _save(job, plan)
    return plan


def edit(job: jobs.Job, questions: list[str]) -> ResearchPlan:
    cleaned = [str(q).strip() for q in questions]
    if not 1 <= len(cleaned) <= EDIT_MAX_QUESTIONS or not all(cleaned):
        raise ValueError(
            f"The plan needs 1 to {EDIT_MAX_QUESTIONS} sub-questions, none empty.")
    if any(len(q) > MAX_LINE for q in cleaned):
        raise ValueError(f"Each sub-question must be at most {MAX_LINE} characters.")
    old = load(job)
    plan = ResearchPlan(tuple(cleaned), old.look_for if old else ())
    _save(job, plan)
    if job.state == "plan_review":
        job.state = "running"
        jobs.save(job)
    return plan
