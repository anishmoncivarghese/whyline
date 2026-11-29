import json

import pytest

from whyline.research import followup, jobs


def make_job():
    job = jobs.create("What about A, B and C?")
    (job.path / "report.md").write_text("# Report\n", encoding="utf-8")
    rounds = job.path / "rounds"
    rounds.mkdir()
    (rounds / "1.json").write_text(json.dumps({
        "n": 1, "agent": "claude", "gap": False, "seconds": 1.0, "findings": [],
        "sources": [{"n": 1, "ref": "https://s.example/1", "title": "One", "read": "read"},
                    {"n": 2, "ref": "https://s.example/2", "title": "Two", "read": "read"}],
        "open_questions": []}), encoding="utf-8")
    return job


def said(text):
    prompts = []

    def turn(prompt, job_dir, *, timeout_seconds):
        prompts.append((prompt, job_dir))
        return "claude", text

    turn.prompts = prompts
    return turn


def test_answer_is_returned_and_appended():
    job = make_job()
    turn = said("A is bigger than B [1].\nB is small [2].")
    answer = followup.ask(job.id, "Which is bigger?", turn=turn)
    assert answer == "A is bigger than B [1].\nB is small [2]."
    prompt, folder = turn.prompts[0]
    assert folder == job.path and "Which is bigger?" in prompt and "1, 2" in prompt
    saved = (job.path / "followups.md").read_text(encoding="utf-8")
    assert "## Which is bigger?" in saved and answer in saved


def test_followups_accumulate():
    job = make_job()
    followup.ask(job.id, "First?", turn=said("One [1]."))
    followup.ask(job.id, "Second?", turn=said("Two [2]."))
    saved = (job.path / "followups.md").read_text(encoding="utf-8")
    assert saved.index("## First?") < saved.index("## Second?")


def test_unknown_source_is_marked():
    job = make_job()
    answer = followup.ask(job.id, "Q?", turn=said("Fine [1].\nMade up [7]."))
    assert answer == "Fine [1].\nMade up [7]. (source missing)"
    assert "Made up [7]. (source missing)" in (job.path / "followups.md").read_text(encoding="utf-8")


def test_needs_new_sources():
    job = make_job()
    answer = followup.ask(job.id, "Q?", turn=said("NEEDS NEW SOURCES"))
    assert answer == "This needs new sources. Research it?"
    assert not (job.path / "followups.md").exists()


def test_needs_a_report_and_a_question():
    job = jobs.create("What about A, B and C?")
    with pytest.raises(ValueError):
        followup.ask(job.id, "Q?", turn=said("x"))
    with pytest.raises(ValueError):
        followup.ask(make_job().id, "  ", turn=said("x"))
    with pytest.raises(KeyError):
        followup.ask("nope", "Q?", turn=said("x"))
