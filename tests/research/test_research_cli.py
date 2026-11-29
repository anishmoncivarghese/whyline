import os
import sys

import pytest

from whyline import cli
from whyline.research import agents, followup, jobs, plan as research_plan, run
from whyline.research import cli as rcli


@pytest.fixture
def spawned(monkeypatch):
    calls = []
    monkeypatch.setattr(rcli.subprocess, "Popen", lambda argv, **kw: calls.append((argv, kw)))
    return calls


def go(*argv):
    return cli.main(["research", *argv])


def test_start_creates_a_job_and_spawns_the_child(spawned, capsys):
    assert go("What about A and B?", "--depth", "deep", "--plan-first") == 0
    (job,) = jobs.list()
    assert (job.question, job.depth, job.state) == ("What about A and B?", "deep", "plan_review")
    argv, options = spawned[0]
    assert argv == [sys.executable, "-m", "whyline", "research", "_run", job.id]
    assert options["stdin"] is rcli.subprocess.DEVNULL
    assert job.id in capsys.readouterr().out


def test_unquoted_words_make_one_question(spawned):
    assert go("what", "is", "A") == 0
    assert jobs.list()[0].question == "what is A"


def test_bad_depth_and_short_question(spawned, capsys):
    with pytest.raises(SystemExit):
        go("Question here", "--depth", "huge")
    assert go("hi") == 1 and not spawned
    assert "characters" in capsys.readouterr().err


def test_wait_runs_in_process_and_prints_the_report(monkeypatch, spawned, capsys):
    def fake_run(job_id, **kw):
        job = jobs.load(job_id)
        (job.path / "report.md").write_text("# Report\nThe answer is 42 [1].\n", encoding="utf-8")
        job.state = "done"
        jobs.save(job)
        kw["progress"]("Round 1")
        return job

    monkeypatch.setattr(run, "run", fake_run)
    assert go("What is the answer?", "--wait") == 0
    out = capsys.readouterr()
    assert "The answer is 42 [1]." in out.out and "Round 1" in out.err
    assert not spawned


def test_wait_on_a_plan_first_job_prints_the_plan(monkeypatch, capsys):
    def fake_run(job_id, **kw):
        job = jobs.load(job_id)
        research_plan._save(job, research_plan.ResearchPlan(("Sub one", "Sub two")))
        return job

    monkeypatch.setattr(run, "run", fake_run)
    assert go("What is the answer?", "--wait", "--plan-first") == 0
    assert "Sub one" in capsys.readouterr().out


def test_list_and_show(capsys):
    job = jobs.create("What about A, B and C?")
    assert go("list") == 0
    assert job.id in capsys.readouterr().out
    assert go("show", job.id) == 0
    assert "What about A, B and C?" in capsys.readouterr().out
    assert go("show", "nope") == 1


def test_plan_calls_edit_then_starts(spawned):
    job = jobs.create("What about A, B and C?", review_plan=True)
    assert go("plan", job.id, "--question", "One?", "--question", "Two?") == 0
    assert research_plan.load(jobs.load(job.id)).questions == ("One?", "Two?")
    assert jobs.load(job.id).state == "running"
    assert spawned[0][0][-2:] == ["_run", job.id]


def test_plan_needs_a_plan_review_job(spawned, capsys):
    job = jobs.create("What about A, B and C?")
    assert go("plan", job.id, "--question", "One?") == 1 and not spawned
    assert go("plan", job.id) == 2


def test_ask_calls_followup(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(followup, "ask", lambda job_id, q: seen.append((job_id, q)) or "Answer [1].")
    assert go("ask", "someid", "Why", "so?") == 0
    assert seen == [("someid", "Why so?")]
    assert "Answer [1]." in capsys.readouterr().out


def test_ask_reports_errors(monkeypatch, capsys):
    def boom(job_id, q):
        raise ValueError("This job has no report to ask about yet.")

    monkeypatch.setattr(followup, "ask", boom)
    assert go("ask", "x", "Q?") == 1
    assert "no report" in capsys.readouterr().err


def test_agents_saves_and_shows(monkeypatch, capsys):
    monkeypatch.setattr("whyline.agents.capabilities.can_run_unattended", lambda n: True)
    assert go("agents", "--main", "claude", "--backup", "codex") == 0
    assert "claude, codex" in capsys.readouterr().out
    assert agents._read()["main"] == "claude"


def test_agents_refuses_an_agent_that_cannot_run(monkeypatch, capsys):
    monkeypatch.setattr("whyline.agents.capabilities.can_run_unattended", lambda n: False)
    assert go("agents", "--main", "nope") == 1
    assert agents._read() == {}


def test_check_search_probes(monkeypatch, capsys):
    monkeypatch.setattr(agents, "probe", lambda cli: cli == "claude")
    assert go("check-search", "claude") == 0
    assert "claude: yes" in capsys.readouterr().out
    monkeypatch.setattr(agents, "order", lambda: ["claude", "codex"])
    assert go("check-search") == 0
    assert "codex: no" in capsys.readouterr().out


def test_child_runs_the_job_and_records_its_pid(monkeypatch):
    job = jobs.create("What about A, B and C?")
    seen = {}

    def fake_run(job_id, *, cancel_event):
        seen["pid"] = jobs.load(job_id).pid
        seen["event"] = cancel_event
        return jobs.load(job_id)

    monkeypatch.setattr(run, "run", fake_run)
    assert go("_run", job.id) == 0
    assert seen["pid"] == os.getpid() and not seen["event"].is_set()
    assert jobs.load(job.id).pid == 0


def test_cancel_signals_the_child(monkeypatch, capsys):
    job = jobs.create("What about A, B and C?")
    job.state, job.pid = "running", 424242
    jobs.save(job)
    sent = []

    def kill(pid, sig):
        sent.append((pid, sig))
        done = jobs.load(job.id)
        done.state = "cancelled"
        jobs.save(done)

    monkeypatch.setattr(rcli.os, "kill", kill)
    assert go("cancel", job.id) == 0
    assert sent[0][0] == 424242
    assert "Cancelled" in capsys.readouterr().out


def test_cancel_without_a_live_child_marks_it(monkeypatch):
    job = jobs.create("What about A, B and C?")
    job.state, job.pid = "running", 424242
    jobs.save(job)

    def gone(pid, sig):
        raise ProcessLookupError

    monkeypatch.setattr(rcli.os, "kill", gone)
    assert go("cancel", job.id) == 0
    assert jobs.load(job.id).state == "cancelled"
