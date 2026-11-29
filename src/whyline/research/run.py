"""Run a research job: plan, rounds of reading, a gap review, the writer, the report.

Every finished round is saved as ``rounds/<n>.json`` with its sources already
numbered across the whole job, so a job left ``running`` by a restart picks up
from its last saved round."""
from __future__ import annotations

import functools
import json
import os
import re
import shutil
from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path

from whyline.agents import pagefetch
from whyline.ideas import documents
from whyline.research import agents, check, jobs, plan as research_plan, report
from whyline.research.report import Finding, Round, Source

# depth -> (rounds, minutes, sources)
BUDGETS = {"quick": (1, 10, 8), "standard": (3, 30, 20), "deep": (6, 90, 40)}
ROUND_SECONDS = 900
GAP_SECONDS = 600
WRITER_SECONDS = 600
NO_WAY = ("Nothing to research with: no agent can search the web here and no "
          "knowledge pack was given.")
SOURCE_MISSING = " (source missing)"
NO_WEB_NOTE = ("Web search is not available. Read only the files listed and cite only them.")
_DONE_STATES = ("done", "failed", "cancelled")
_GAPS = re.compile(r"^(?:[-*•]\s*)?Gaps:\s*(.*?)\s*$", re.IGNORECASE)
_BULLET = re.compile(r"^(?:[-*•]|\d+[.)])\s+")


class _Cancelled(Exception):
    pass


class _Failed(Exception):
    pass


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _is_web(ref: str) -> bool:
    return ref.startswith(("http://", "https://"))


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _round_path(job: jobs.Job, n: int) -> Path:
    return job.path / "rounds" / f"{n}.json"


def _save_round(job: jobs.Job, rnd: Round, *, agent: str, gap: bool, seconds: float) -> None:
    data = {
        "n": rnd.n, "agent": agent, "gap": gap, "seconds": seconds,
        "findings": [asdict(f) for f in rnd.findings],
        "sources": [asdict(s) for s in rnd.sources],
        "open_questions": list(rnd.open_questions),
    }
    _write(_round_path(job, rnd.n), json.dumps(data, indent=2))


def _load_rounds(job: jobs.Job) -> list[dict]:
    out: list[dict] = []
    n = 1
    while True:
        try:
            data = json.loads(_round_path(job, n).read_text(encoding="utf-8"))
            data["findings"] = [Finding(**f) for f in data["findings"]]
            data["sources"] = [Source(**s) for s in data["sources"]]
        except (OSError, ValueError, TypeError, KeyError):
            return out
        out.append(data)
        n += 1


def _pack_files(job: jobs.Job) -> list[str]:
    folder = job.path / "packs"
    if not folder.is_dir():
        return []
    return sorted(p.name for p in folder.iterdir() if p.is_file())


def _adopt_pack_pages(job: jobs.Job) -> None:
    """Make the pack pages ``jobs.create`` fetched readable like pack files.

    They sit in ``pages/`` next to the numbered copies ``check`` writes; copy
    them into ``packs/`` so a no-web job can cite them by file name."""
    folder = job.path / "pages"
    if not job.packs or not folder.is_dir():
        return
    for page in sorted(folder.iterdir()):
        if not page.is_file() or page.name == "index.json" or re.fullmatch(r"\d+\.txt", page.name):
            continue
        target = job.path / "packs" / page.name
        if target.exists():
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copyfile(page, target)
        except OSError:
            pass


def _known_summary(findings: list[Finding]) -> str:
    lines = [f"- {f.claim} [{f.source}]" for f in findings if f.mark == "checked"]
    return "\n".join(lines[-40:])


def gap_prompt(question: str, findings: list[Finding], open_questions: list[str]) -> str:
    lines = [
        f"Research question: {question}",
        "",
        "What was found so far:",
        *([f"- {f.claim} [{f.source}] ({f.mark})" for f in findings] or ["- (nothing)"]),
        "",
        "Still open:",
        *([f"- {q}" for q in open_questions] or ["- (none)"]),
        "",
        "Review the research. Do not research anything yourself. Name what is "
        "still missing to answer the question, one line each, like this:",
        "Gaps: <a sub-question to look into>",
        "If nothing important is missing, reply with the single line `Gaps: none`.",
    ]
    return "\n".join(lines)


def parse_gaps(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        m = _GAPS.match(line.strip())
        if m and m.group(1) and m.group(1).lower().rstrip(".") != "none":
            out.append(m.group(1)[:research_plan.MAX_LINE])
    return out[:3]


def writer_prompt(question: str, findings: list[Finding], open_questions: list[str]) -> str:
    lines = [
        f"Research question: {question}",
        "",
        "Findings (number in brackets is the source; the mark says whether the "
        "quote was found in that page):",
        *([f"- {f.claim} [{f.source}] {f.mark}" for f in findings if f.mark != "not_found"]
          or ["- (nothing usable)"]),
        "",
        "Still open:",
        *([f"- {q}" for q in open_questions] or ["- (none)"]),
        "",
        "Write the answer. Use only these findings. Reply with one section:",
        "",
        "## Answer",
        f"{report.MIN_ANSWER_LINES} to {report.MAX_ANSWER_LINES} lines, one point per "
        "line, each ending with the source number it rests on, like [2].",
    ]
    return "\n".join(lines)


def parse_answer(text: str, findings: list[Finding]) -> list[str]:
    """The writer's ``## Answer`` lines. A line citing a source no finding has gets a note."""
    known = {f.source for f in findings}
    lines: list[str] = []
    in_answer = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("##") and not line.startswith("###"):
            in_answer = line.lstrip("#").strip().lower() == "answer"
            continue
        if not in_answer or not line:
            continue
        line = _BULLET.sub("", line).strip()
        if not line:
            continue
        cites = [int(c) for c in re.findall(r"\[(\d+)\]", line)]
        if any(c not in known for c in cites):
            line += SOURCE_MISSING
        lines.append(line)
    return lines[:report.MAX_ANSWER_LINES]


class _Runner:
    def __init__(self, job, *, turn, fetch, now, progress, cancel_event):
        self.job = job
        self.turn = turn
        self.fetch = fetch
        self.now = now
        self.progress = progress or (lambda line: None)
        self.cancel_event = cancel_event
        self.rounds_max, self.minutes_max, self.sources_max = BUDGETS[job.depth]
        self.start = now()
        self.saved_seconds = 0.0
        self.findings: list[Finding] = []
        self.sources: list[Source] = []
        self.open: list[str] = []
        self.n_rounds = 0
        self.last_agent = ""
        self.stopped = False
        self.gap_done = False
        self.last_added = 1

    # -- plumbing -----------------------------------------------------------

    def say(self, line: str) -> None:
        try:
            self.progress(line)
        except Exception:
            pass

    def cancelled(self) -> bool:
        return self.cancel_event is not None and self.cancel_event.is_set()

    def check_cancel(self) -> None:
        if self.cancelled():
            raise _Cancelled()

    def minutes(self) -> float:
        return (self.saved_seconds + (self.now() - self.start).total_seconds()) / 60

    def ask(self, prompt: str, seconds: int, names: list[str] | None = None) -> str:
        self.check_cancel()
        extra: dict = {}
        if names:
            extra["names"] = names
        if self.cancel_event is not None and self.turn is agents.first:
            from whyline_relay import agents as relay_agents

            extra["run_fn"] = functools.partial(
                relay_agents.run, cancel_event=self.cancel_event)
        try:
            name, answer = self.turn(prompt, self.job.path, timeout_seconds=seconds, **extra)
        except agents.TurnFailed as error:
            self.check_cancel()
            raise _Failed(str(error)) from error
        self.check_cancel()
        try:  # agents.first records the agent on disk; keep that list
            self.job.agents = jobs.load(self.job.id).agents
        except (KeyError, OSError, ValueError):
            pass
        if name not in self.job.agents:
            self.job.agents.append(name)
        self.last_agent = name
        return answer

    def plan_turn(self, prompt: str, _job_dir, *, timeout_seconds: int) -> tuple[str, str]:
        answer = self.ask(prompt, timeout_seconds)
        return self.last_agent, answer

    # -- steps --------------------------------------------------------------

    def restore(self) -> None:
        for data in _load_rounds(self.job):
            self.findings += data["findings"]
            known = {s.n for s in self.sources}
            self.sources += [s for s in data["sources"] if s.n not in known]
            self.open = list(data["open_questions"])
            self.saved_seconds += float(data.get("seconds", 0))
            self.n_rounds = data["n"]
            self.last_agent = data.get("agent", "")
            self.gap_done = self.gap_done or bool(data.get("gap"))
            self.last_added = sum(f.mark == "checked" for f in data["findings"])

    def limit_reached(self) -> bool:
        return (self.n_rounds >= self.rounds_max or self.minutes() >= self.minutes_max
                or len(self.sources) >= self.sources_max)

    def run_round(self, questions: list[str], plan_questions: list[str], *,
                  gap: bool = False) -> int:
        """One round on ``questions``. Returns how many checked findings it added."""
        n = self.n_rounds + 1
        began = self.now()
        self.say(f"Round {n} of {self.rounds_max}: {questions[0] if questions else self.job.question}")
        files = _pack_files(self.job)
        summary = _known_summary(self.findings)
        if not self.job.web:
            summary = f"{NO_WEB_NOTE}\n{summary}".strip()
        prompt = report.round_prompt(self.job.question, plan_questions, questions,
                                     summary, files)
        answer = self.ask(prompt, ROUND_SECONDS)
        parsed = report.parse_round(answer, n=n, allowed_files=set(files))
        rnd = self._number(parsed)
        pages = check.fetch_sources(rnd.sources, self.job.path, now=self.now(),
                                    fetch=self.fetch)
        self.check_cancel()
        sources = []
        for source in rnd.sources:
            page = pages.get(source.n)
            read = "read" if page and page.state == "ok" else (
                (page.reason or page.state) if page else "not read")
            sources.append(replace(source, read=read))
        findings = check.mark(rnd.findings, pages)
        rnd = Round(n, findings, sources, rnd.open_questions, [])
        self.findings += findings
        known = {s.n for s in self.sources}
        self.sources += [s for s in sources if s.n not in known]
        self.open = list(rnd.open_questions)
        self.n_rounds = n
        seconds = (self.now() - began).total_seconds()
        _save_round(self.job, rnd, agent=self.last_agent, gap=gap, seconds=seconds)
        self.job.rounds = n
        jobs.save(self.job)
        checked = sum(f.mark == "checked" for f in findings)
        done = sum(f.mark == "checked" for f in self.findings)
        self.say(f"Read {len(self.sources)} sources, {done} of {len(self.findings)} "
                 "quotes checked")
        return checked

    def _number(self, parsed: Round) -> Round:
        """Renumber this round's sources so they continue after the earlier rounds."""
        by_ref = {s.ref: s.n for s in self.sources}
        next_n = max([s.n for s in self.sources] + [0]) + 1
        mapping: dict[int, int] = {}
        kept: list[Source] = []
        room = self.sources_max - len(self.sources)
        for source in parsed.sources:
            if not self.job.web and _is_web(source.ref):
                continue
            if source.ref in by_ref:
                mapping[source.n] = by_ref[source.ref]
            elif room <= 0:
                self.stopped = True  # over the source limit: leave this one out
                continue
            else:
                room -= 1
                mapping[source.n] = by_ref[source.ref] = next_n
                mapping[source.n] = by_ref[source.ref] = next_n
                next_n += 1
            kept.append(replace(source, n=mapping[source.n]))
        seen: set[int] = set()
        kept = [s for s in kept if not (s.n in seen or seen.add(s.n))]
        findings = []
        for f in parsed.findings:
            if f.source in mapping:
                findings.append(replace(f, source=mapping[f.source]))
            else:
                findings.append(replace(f, source=0, mark="not_found",
                                        note=f.note or report.NO_SOURCE_NOTE))
        return replace(parsed, findings=findings, sources=kept)

    def rounds(self, plan_questions: list[str]) -> None:
        if self.gap_done:
            return  # the gap round was the last one saved: go straight to writing
        if not self.n_rounds:
            self.open = list(plan_questions)
            added = self.run_round(self.open, plan_questions)
        else:
            added = self.last_added  # resumed: carry on from the saved round
        while self.open and added:
            if self.limit_reached():
                self.stopped = True
                return
            added = self.run_round(self.open, plan_questions)

    def gap_review(self, plan_questions: list[str]) -> None:
        if self.gap_done:
            return
        self.say("Checking for gaps…")
        try:
            order = agents.order()
        except Exception:
            order = []
        others = [n for n in order if n != self.last_agent]
        if self.last_agent in order:
            i = order.index(self.last_agent)
            others = order[i + 1:] + order[:i]
        answer = self.ask(gap_prompt(self.job.question, self.findings, self.open),
                          GAP_SECONDS, names=others[:1] or None)
        gaps = parse_gaps(answer)
        if gaps and not self.limit_reached():
            self.run_round(gaps, plan_questions + gaps, gap=True)
        elif gaps:
            self.stopped = True

    def write(self, plan_questions: list[str]) -> str:
        self.say("Writing the report…")
        self.job.state = "writing"
        jobs.save(self.job)
        meta: dict = {}
        answer = self.ask(writer_prompt(self.job.question, self.findings, self.open),
                          WRITER_SECONDS)
        lines = parse_answer(answer, self.findings)
        if lines:
            meta["answer_lines"] = lines
        return self.report_text(plan_questions, meta)

    def report_text(self, plan_questions: list[str], meta: dict | None = None) -> str:
        meta = dict(meta or {})
        meta.update(depth=self.job.depth, rounds=self.n_rounds,
                    agents=", ".join(self.job.agents), minutes=round(self.minutes()),
                    web=bool(self.job.web), stopped=self.stopped)
        return report.write_report(self.job.question, plan_questions, self.findings,
                                   self.sources, self.open, meta)

    def save_report(self, text: str) -> None:
        path = self.job.path / "report.md"
        _write(path, text)
        try:
            exported = documents.export(path, formats="pdf")
            pdf = exported.pdf
            if pdf and Path(pdf).is_file():
                shutil.copyfile(pdf, self.job.path / "report.pdf")
        except Exception:
            pass  # the Markdown report is the report; the PDF is a copy


def _finish(runner: _Runner, state: str, error: str = "") -> jobs.Job:
    job = runner.job
    job.state = state
    job.error = error
    job.finished = runner.now().astimezone().isoformat(timespec="seconds")
    jobs.save(job)
    return job


def run(job_id: str, *, turn: Callable = agents.first, fetch: Callable = pagefetch.fetch,
        now: Callable[[], datetime] = _utc_now, progress: Callable[[str], None] | None = None,
        cancel_event=None) -> jobs.Job:
    job = jobs.load(job_id)
    if job.state in _DONE_STATES:
        return job
    runner = _Runner(job, turn=turn, fetch=fetch, now=now, progress=progress,
                     cancel_event=cancel_event)
    plan_questions: list[str] = []
    try:
        if job.web is None:
            try:
                names = agents.order()
            except Exception:
                names = []
            job.web = any(agents.can_search(n) is True for n in names)
            jobs.save(job)
        if not job.web and not job.packs:
            return _finish(runner, "failed", NO_WAY)
        _adopt_pack_pages(job)
        plan = research_plan.load(job)
        if plan is None:
            runner.say("Planning…")
            plan = research_plan.make(job, turn=runner.plan_turn)
        if job.state == "plan_review":
            jobs.save(job)
            return job
        plan_questions = list(plan.questions)
        job.state = "running"
        jobs.save(job)
        runner.restore()
        runner.rounds(plan_questions)
        runner.check_cancel()
        runner.gap_review(plan_questions)
        text = runner.write(plan_questions)
        runner.save_report(text)
        return _finish(runner, "done")
    except _Cancelled:
        runner.save_report(runner.report_text(plan_questions))
        return _finish(runner, "cancelled")
    except _Failed as error:
        return _finish(runner, "failed", str(error))


def resume(job_id: str, **kwargs) -> jobs.Job:
    """Carry on a job a restart left ``running`` (or ``writing``) from its last saved round."""
    job = jobs.load(job_id)
    if job.state not in ("running", "writing"):
        return job
    return run(job_id, **kwargs)
