import json

import pytest

from whyline.research import jobs, plan

GOOD = """## Sub-questions
1. What is X?
- Who makes X?
* How fast is X?

## Look for
- official docs
- benchmarks
"""


def _turn(answer):
    calls = []

    def turn(prompt, job_dir, *, timeout_seconds):
        calls.append((prompt, job_dir))
        return "claude", answer

    turn.calls = calls
    return turn


def test_prompt_asks_for_both_sections():
    text = plan.plan_prompt("Why X?", ["notes"])
    assert "## Sub-questions" in text and "## Look for" in text
    assert "Why X?" in text and "- notes" in text


def test_make_parses_and_saves():
    job = jobs.create("What about X?")
    turn = _turn(GOOD)
    result = plan.make(job, turn=turn)
    assert result.questions == ("What is X?", "Who makes X?", "How fast is X?")
    assert result.look_for == ("official docs", "benchmarks")
    saved = json.loads((job.path / "plan.json").read_text())
    assert saved["questions"] == list(result.questions)
    assert turn.calls[0][1] == job.path


def test_too_few_questions_use_the_question():
    job = jobs.create("What about X?")
    result = plan.make(job, turn=_turn("## Sub-questions\n- only one\n- two\n"))
    assert result.questions == ("What about X?",)


def test_long_question_is_kept_whole_in_the_fallback():
    question = "Why " + "x" * 500 + "?"
    assert plan.parse("rambling", question).questions == (question,)


def test_no_sections_uses_the_question():
    job = jobs.create("What about X?")
    assert plan.make(job, turn=_turn("rambling")).questions == ("What about X?",)


def test_more_than_eight_are_cut():
    body = "## Sub-questions\n" + "\n".join(f"- q{i}" for i in range(12))
    job = jobs.create("What about X?")
    assert len(plan.make(job, turn=_turn(body)).questions) == 8


def test_plan_review_only_when_asked():
    plain = jobs.create("What about X?")
    plan.make(plain, turn=_turn(GOOD))
    assert jobs.load(plain.id).state != "plan_review"
    asked = jobs.create("What about X?", review_plan=True)
    plan.make(asked, turn=_turn(GOOD))
    assert jobs.load(asked.id).state == "plan_review"


def test_edit_saves_and_starts_running():
    job = jobs.create("What about X?", review_plan=True)
    plan.make(job, turn=_turn(GOOD))
    result = plan.edit(job, [" a ", "b"])
    assert result.questions == ("a", "b")
    assert result.look_for == ("official docs", "benchmarks")
    assert plan.load(job).questions == ("a", "b")
    assert jobs.load(job.id).state == "running"


@pytest.mark.parametrize("bad", [[], ["a", ""], ["  "], ["x" * 301], ["q"] * 11])
def test_edit_limits(bad):
    job = jobs.create("What about X?", review_plan=True)
    with pytest.raises(ValueError):
        plan.edit(job, bad)
    assert jobs.load(job.id).state == "plan_review"
    assert plan.load(job) is None


def test_edit_limits_allow_the_edges():
    job = jobs.create("What about X?", review_plan=True)
    assert len(plan.edit(job, ["x" * 300] * 10).questions) == 10
