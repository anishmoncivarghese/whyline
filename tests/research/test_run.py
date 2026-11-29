import threading
from datetime import datetime, timedelta, timezone

import pytest

from whyline.agents.pagefetch import Page
from whyline.ideas.documents import Exported
from whyline.research import agents, jobs, run

T0 = datetime(2026, 11, 29, tzinfo=timezone.utc)
PLAN = """## Sub-questions
- What is A?
- What is B?
- What is C?

## Look for
- docs
"""


def page_text(i):
    return f"Page {i} says that thing {i} is true and well known."


def round_text(sources, open_questions=("What is B?",)):
    """sources: list of (n, url, quote)."""
    lines = ["## Findings", "### What is A?"]
    lines += [f'- claim {n} [{n}] "{quote}"' for n, _url, quote in sources]
    lines += ["", "## Sources"] + [f"{n}. Title {n} — {url}" for n, url, _q in sources]
    lines += ["", "## Open"] + [f"- {q}" for q in open_questions]
    return "\n".join(lines)


def good(n=1, open_questions=("What is B?",)):
    return round_text([(1, f"https://s.example/{n}", f"thing {n} is true")], open_questions)


class Script:
    """A fake agent turn: answers by the kind of prompt."""

    def __init__(self, rounds, gaps="Gaps: none", writer="## Answer\n- Fine [1]", fail_at=None):
        self.rounds = list(rounds)
        self.gaps = gaps
        self.writer = writer
        self.prompts = []
        self.names = []
        self.fail_at = fail_at

    def __call__(self, prompt, job_dir, *, timeout_seconds, names=None, run_fn=None):
        self.prompts.append(prompt)
        self.names.append(names)
        if "Plan the research" in prompt:
            return "claude", PLAN
        if "Review the research" in prompt:
            return "codex", self.gaps
        if "Write the answer" in prompt:
            return "claude", self.writer
        if self.fail_at is not None and len(self.rounds) == self.fail_at:
            raise self.fail_error()
        return "claude", self.rounds.pop(0)

    fail_error = staticmethod(lambda: agents.TurnFailed("claude exited with code 1."))

    def round_prompts(self):
        return [p for p in self.prompts if "Use at most" in p]


def fetcher(url, *, now):
    n = url.rsplit("/", 1)[-1]
    return Page(url, "ok", page_text(n))


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setattr(agents, "order", lambda: ["claude", "codex"])
    monkeypatch.setattr(agents, "can_search", lambda cli: True)
    monkeypatch.setattr(run.documents, "export", lambda path, formats=None: Exported(None, None, []))


def go(script, depth="standard", **kw):
    job = jobs.create("What about A, B and C?", depth=depth)
    kw.setdefault("fetch", fetcher)
    return run.run(job.id, turn=script, **kw), job


def report_of(job):
    return (job.path / "report.md").read_text(encoding="utf-8")


def test_budgets():
    assert run.BUDGETS == {"quick": (1, 10, 8), "standard": (3, 30, 20), "deep": (6, 90, 40)}


def test_budget_stops_the_job_at_rounds():
    script = Script([good(1), good(2), good(3), good(4)])
    done, _ = go(script)
    assert done.state == "done" and done.rounds == 3
    assert "stopped at the limit" in report_of(done)
    assert len(script.round_prompts()) == 3


def test_budget_stops_the_job_at_minutes():
    ticks = iter(range(1000))
    script = Script([good(1), good(2)])
    done, _ = go(script, now=lambda: T0 + timedelta(minutes=40 * next(ticks)))
    assert done.rounds == 1
    assert "stopped at the limit" in report_of(done)


def test_budget_stops_the_job_at_sources():
    many = round_text([(i, f"https://s.example/{i}", f"thing {i} is true") for i in range(1, 21)])
    script = Script([many, good(2)])
    done, _ = go(script)
    assert done.rounds == 1
    assert "stopped at the limit" in report_of(done)


def test_source_limit_is_never_exceeded():
    first = round_text([(i, f"https://s.example/{i}", f"thing {i} is true") for i in range(1, 16)])
    second = round_text([(i, f"https://s.example/{i + 100}", f"thing {i + 100} is true")
                         for i in range(1, 9)])
    script = Script([first, second])
    done, _ = go(script)
    text = report_of(done)
    assert done.rounds == 2
    assert "stopped at the limit" in text
    assert "https://s.example/105" in text
    assert "https://s.example/108" not in text
    saved = jobs.load(done.id).path / "rounds" / "2.json"
    assert '"n": 20' in saved.read_text(encoding="utf-8")
    assert '"n": 21' not in saved.read_text(encoding="utf-8")


def test_unprobed_agents_do_not_count_as_web(monkeypatch):
    monkeypatch.setattr(agents, "can_search", lambda cli: None)
    script = Script([good(1)])
    done, _ = go(script)
    assert done.state == "failed" and done.error == run.NO_WAY
    assert script.prompts == []


def test_gap_review_failure_on_every_agent_ends_failed():
    script = Script([good(1, open_questions=())])
    original = script.__call__

    def turn(prompt, job_dir, **kw):
        if "Review the research" in prompt:
            raise agents.TurnFailed("codex exited with code 2.")
        return original(prompt, job_dir, **kw)

    done, _ = go(turn)
    assert done.state == "failed" and "exited with code 2" in done.error


def test_writer_failure_on_every_agent_ends_failed():
    script = Script([good(1, open_questions=())])
    original = script.__call__

    def turn(prompt, job_dir, **kw):
        if "Write the answer" in prompt:
            raise agents.TurnFailed("claude exited with code 3.")
        return original(prompt, job_dir, **kw)

    done, _ = go(turn)
    assert done.state == "failed" and "exited with code 3" in done.error


def test_quick_stops_after_one_round():
    done, _ = go(Script([good(1), good(2)]), depth="quick")
    assert done.rounds == 1 and "stopped at the limit" in report_of(done)


def test_stops_when_a_round_adds_nothing_checked():
    bad = round_text([(1, "https://s.example/1", "words the page never says")])
    script = Script([bad, good(2)])
    done, _ = go(script)
    assert done.state == "done" and done.rounds == 1
    assert "stopped at the limit" not in report_of(done)
    assert "Couldn't confirm" in report_of(done)


def test_stops_when_nothing_is_open():
    done, _ = go(Script([good(1, open_questions=())]))
    assert done.rounds == 1


def test_gap_round_runs_on_the_next_agent(monkeypatch):
    script = Script([good(1, open_questions=()), good(2, open_questions=())],
                    gaps="Gaps: What about Z?")
    done, _ = go(script)
    assert done.rounds == 2
    assert script.names[script.prompts.index(next(p for p in script.prompts if "Review the research" in p))] == ["codex"]
    assert "What about Z?" in script.round_prompts()[1]


def test_no_gap_round_when_the_budget_is_spent():
    script = Script([good(1, open_questions=())], gaps="Gaps: What about Z?")
    done, _ = go(script, depth="quick")
    assert done.rounds == 1 and len(script.round_prompts()) == 1


def test_writer_unknown_citation_is_flagged():
    script = Script([good(1, open_questions=())], writer="## Answer\n- Real [1]\n- Made up [9]")
    done, _ = go(script)
    text = report_of(done)
    assert "Made up [9] (source missing)" in text
    assert "Real [1] (source missing)" not in text


def test_failure_on_every_agent_ends_failed():
    script = Script([good(1)], fail_at=1)
    done, _ = go(script)
    assert done.state == "failed" and "exited with code 1" in done.error


def test_cancel_keeps_findings():
    event = threading.Event()
    script = Script([good(1), good(2)], fail_at=1)

    def cancelling():
        event.set()
        return agents.TurnFailed("cancelled")

    script.fail_error = staticmethod(cancelling)
    done, _ = go(script, cancel_event=event)
    assert done.state == "cancelled"
    assert "claim 1" in report_of(done)


def test_no_web_and_no_packs_fails(monkeypatch):
    monkeypatch.setattr(agents, "can_search", lambda cli: False)
    script = Script([good(1)])
    done, _ = go(script)
    assert done.state == "failed" and done.error == run.NO_WAY
    assert script.prompts == []


def test_no_web_uses_packs_only(monkeypatch):
    monkeypatch.setattr(agents, "can_search", lambda cli: False)
    job = jobs.create("What about A, B and C?")
    (job.path / "packs").mkdir()
    (job.path / "packs" / "01-notes.txt").write_text("Notes: the thing is true.", encoding="utf-8")
    job.packs = ["notes"]
    jobs.save(job)
    text = ('## Findings\n### What is A?\n- claim [1] "the thing is true"\n\n## Sources\n'
            '1. Notes — 01-notes.txt\n2. Web — https://x.example/a\n\n## Open\n')
    script = Script([text])
    done = run.run(job.id, turn=script, fetch=fetcher)
    assert done.state == "done" and done.web is False
    assert run.NO_WEB_NOTE in script.round_prompts()[0]
    assert "claim [1] ✓" in report_of(done)
    assert "x.example" not in report_of(done)


def test_no_web_reads_url_backed_pack_pages(monkeypatch):
    monkeypatch.setattr(agents, "can_search", lambda cli: False)
    job = jobs.create("What about A, B and C?")
    (job.path / "pages").mkdir()
    page = "x-example-a-1234abcd.txt"
    (job.path / "pages" / page).write_text("Fetched: the thing is true.", encoding="utf-8")
    job.packs = ["web-pack"]
    jobs.save(job)
    text = ('## Findings\n### What is A?\n- claim [1] "the thing is true"\n\n## Sources\n'
            f'1. Page — {page}\n\n## Open\n')
    script = Script([text])
    done = run.run(job.id, turn=script, fetch=fetcher)
    assert done.state == "done" and done.web is False
    assert page in script.round_prompts()[0]
    assert "claim [1] ✓" in report_of(done)


def test_progress_lines():
    lines = []
    script = Script([good(1), good(2, open_questions=())])
    go(script, progress=lines.append)
    assert lines[0] == "Planning…"
    assert lines[1] == "Round 1 of 3: What is A?"
    assert lines[2] == "Read 1 sources, 1 of 1 quotes checked"
    assert "Round 2 of 3: What is B?" in lines
    assert lines[-2:] == ["Checking for gaps…", "Writing the report…"]


def test_plan_review_stops_after_the_plan():
    job = jobs.create("What about A, B and C?", review_plan=True)
    script = Script([good(1)])
    done = run.run(job.id, turn=script, fetch=fetcher)
    assert done.state == "plan_review" and script.round_prompts() == []


def test_sources_are_numbered_across_rounds():
    script = Script([good(1), good(2, open_questions=())])
    done, _ = go(script)
    text = report_of(done)
    assert "1. Title 1 — https://s.example/1" in text
    assert "2. Title 1 — https://s.example/2" in text


def test_resume_continues_from_the_last_saved_round():
    job = jobs.create("What about A, B and C?")
    first = Script([good(1), good(2)])

    def dying(prompt, job_dir, *, timeout_seconds, **kw):
        if "Use at most" in prompt and len(first.round_prompts()) == 1:
            first.prompts.append(prompt)
            raise KeyboardInterrupt
        return first(prompt, job_dir, timeout_seconds=timeout_seconds, **kw)

    with pytest.raises(KeyboardInterrupt):
        run.run(job.id, turn=dying, fetch=fetcher)
    assert jobs.load(job.id).state == "running"
    assert (job.path / "rounds" / "1.json").is_file()

    second = Script([good(2, open_questions=())])
    done = run.resume(job.id, turn=second, fetch=fetcher)
    assert done.state == "done" and done.rounds == 2
    assert not any("Plan the research" in p for p in second.prompts)
    assert len(second.round_prompts()) == 1


def test_resume_after_a_saved_gap_round_goes_straight_to_writing():
    job = jobs.create("What about A, B and C?")
    first = Script([good(1, open_questions=()), good(2)], gaps="Gaps: What about Z?")

    def dying(prompt, job_dir, *, timeout_seconds, **kw):
        if "Write the answer" in prompt:
            raise KeyboardInterrupt
        return first(prompt, job_dir, timeout_seconds=timeout_seconds, **kw)

    with pytest.raises(KeyboardInterrupt):
        run.run(job.id, turn=dying, fetch=fetcher)
    assert (job.path / "rounds" / "2.json").is_file()
    assert jobs.load(job.id).rounds == 2

    second = Script([good(3)])
    done = run.resume(job.id, turn=second, fetch=fetcher)
    assert done.state == "done" and done.rounds == 2
    assert second.round_prompts() == []
    assert any("Write the answer" in p for p in second.prompts)


def test_resume_ignores_a_finished_job():
    done, job = go(Script([good(1, open_questions=())]))
    script = Script([])
    assert run.resume(job.id, turn=script).state == "done"
    assert script.prompts == []


def test_resume_does_not_double_count_reused_sources():
    job = jobs.create("What about A, B and C?")

    def ten():
        return round_text([(i, f"https://s.example/{i}", f"thing {i} is true")
                           for i in range(1, 11)])

    first = Script([ten(), ten(), ten()])

    def dying(prompt, job_dir, *, timeout_seconds, **kw):
        if "Use at most" in prompt and len(first.round_prompts()) == 2:
            first.prompts.append(prompt)
            raise KeyboardInterrupt
        return first(prompt, job_dir, timeout_seconds=timeout_seconds, **kw)

    with pytest.raises(KeyboardInterrupt):
        run.run(job.id, turn=dying, fetch=fetcher)
    assert (job.path / "rounds" / "2.json").is_file()

    last = round_text([(i, f"https://s.example/{i}", f"thing {i} is true")
                       for i in range(1, 11)], ())
    done = run.resume(job.id, turn=Script([last]), fetch=fetcher)
    assert done.rounds == 3
    assert "stopped at the limit" not in report_of(done)
