"""Follow-up questions on a finished research job.

One read-only agent turn in the job folder answers from the report, the rounds
and the saved pages. Each answer is appended to ``followups.md``."""
from __future__ import annotations

import os
import re
from collections.abc import Callable
from datetime import datetime

from whyline.research import agents, jobs, run

FOLLOWUP_SECONDS = 600
NEEDS_SOURCES = "NEEDS NEW SOURCES"
NEEDS_SOURCES_REPLY = "This needs new sources. Research it?"
_CITE = re.compile(r"\[(\d+)\]")


def prompt(question: str, numbers: list[int]) -> str:
    known = ", ".join(str(n) for n in numbers) or "none"
    return "\n".join([
        f"Follow-up question: {question}",
        "",
        "This folder holds a finished research job: report.md, rounds/*.json (the "
        "findings and sources) and pages/*.txt (the pages that were read). Read "
        "them. Do not search the web and do not change any file.",
        "",
        f"Answer from them only. Cite a source by its number, like [2]. The source "
        f"numbers are: {known}. Use no other number.",
        f"If they cannot answer the question, reply with only {NEEDS_SOURCES}.",
    ])


def _numbers(job: jobs.Job) -> list[int]:
    return sorted({s.n for data in run._load_rounds(job) for s in data["sources"]})


def _mark_unknown(answer: str, known: set[int]) -> str:
    lines = []
    for line in answer.splitlines():
        cites = [int(c) for c in _CITE.findall(line)]
        if any(c not in known for c in cites) and not line.rstrip().endswith(run.SOURCE_MISSING.strip()):
            line = line.rstrip() + run.SOURCE_MISSING
        lines.append(line)
    return "\n".join(lines).strip()


def _append(job: jobs.Job, question: str, answer: str) -> None:
    path = job.path / "followups.md"
    stamp = datetime.now().astimezone().isoformat(timespec="seconds")
    old = path.read_text(encoding="utf-8") if path.is_file() else ""
    entry = f"## {question.strip()}\n\n_{stamp}_\n\n{answer}\n\n"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(old + entry, encoding="utf-8")
    os.replace(tmp, path)


def ask(job_id: str, question: str, *, turn: Callable = agents.first) -> str:
    question = str(question).strip()
    if not question:
        raise ValueError("Type a question.")
    job = jobs.load(job_id)
    if not (job.path / "report.md").is_file():
        raise ValueError("This job has no report to ask about yet.")
    numbers = _numbers(job)
    _agent, raw = turn(prompt(question, numbers), job.path, timeout_seconds=FOLLOWUP_SECONDS)
    text = raw.strip()
    if text.strip("`*_ .").upper() == NEEDS_SOURCES:
        return NEEDS_SOURCES_REPLY
    answer = _mark_unknown(text, set(numbers))
    _append(job, question, answer)
    return answer
