import json
import re
from pathlib import Path

import pytest

from whyline.agents import capabilities
from whyline.research import agents, jobs
from whyline.tools import knowledge


def _snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


class Fake:
    """A run_fn that answers from a script, one entry per call."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.argv = []

    def __call__(self, command, prompt, **kwargs):
        from whyline_relay.agents import RunResult

        self.argv.append((list(command), kwargs))
        code, text = self.replies.pop(0)
        return RunResult(code, text)


@pytest.fixture
def two_agents(monkeypatch):
    monkeypatch.setattr("whyline.relaychat.ask.base_command",
                        lambda repo, cli: {
                            "claude": [cli, "-p", "--permission-mode", "acceptEdits"],
                            "codex": [cli, "exec", "--sandbox", "workspace-write"],
                            "grok": [cli, "--permission-mode", "acceptEdits", "-p"],
                        }[cli])
    monkeypatch.setattr("whyline.relaychat.ask.extract", lambda repo, cli, raw, f: raw)
    monkeypatch.setattr("whyline.research.agents._limited",
                        lambda name, d, text, cmd: "usage limit" in text)


def test_id_and_state_values():
    job = jobs.create("What is the capital of France?")
    assert re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{4}", job.id)
    assert job.state == "planning"
    assert jobs.create("What is the capital of Spain?", review_plan=True).state == "plan_review"
    assert set(jobs.STATES) == {"planning", "plan_review", "running", "writing",
                                "done", "failed", "cancelled"}
    saved = json.loads((jobs.home() / job.id / "job.json").read_text())
    assert set(saved) == {"id", "question", "depth", "packs", "state", "agents", "rounds",
                          "started", "finished", "error", "web", "idea_id", "pid"}
    assert jobs.load(job.id) == job


def test_question_depth_and_pack_checks():
    for bad in ("hi", "x" * 2001):
        with pytest.raises(ValueError):
            jobs.create(bad)
    jobs.create("abc")
    jobs.create("x" * 2000)
    with pytest.raises(ValueError):
        jobs.create("A fine question", depth="huge")
    with pytest.raises(ValueError):
        jobs.create("A fine question", packs=["missing"])
    assert jobs.list() == jobs.list() and len(jobs.list()) == 2


def test_pack_files_and_pages_are_copied(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    for n in range(55):
        (docs / f"f{n:02d}.txt").write_text("hello")
    (docs / "big.bin").write_bytes(b"0" * (jobs.MAX_FILE_BYTES + 1))
    knowledge.save_pack(knowledge.Pack("notes", items=(str(docs), "https://example.com/a")))
    seen = []

    def opener(url, timeout):
        seen.append(url)
        raise OSError("offline")

    job = jobs.create("What do my notes say?", packs=["notes"], opener=opener)
    copied = list((job.path / "packs").iterdir())
    assert len(copied) == jobs.MAX_PACK_FILES
    assert all(p.stat().st_size <= jobs.MAX_FILE_BYTES for p in copied)
    assert seen == ["https://example.com/a"]


def test_list_for_idea_and_load():
    first = jobs.create("First question here", idea_id=7)
    second = jobs.create("Second question here", idea_id=7)
    assert jobs.for_idea(7) is None
    for job in (first, second):
        job.state = "done"
        jobs.save(job)
    assert [j.id for j in jobs.list()] == sorted([first.id, second.id], reverse=True)
    assert jobs.for_idea(7).id == max(first.id, second.id)
    assert jobs.for_idea(8) is None
    with pytest.raises(KeyError):
        jobs.load("../etc")
    with pytest.raises(ValueError):
        second.state = "bogus"
        jobs.save(second)


def test_order_skips_agents_that_cannot_run_unattended():
    jobs.home().mkdir(parents=True)
    (jobs.home() / "agents.json").write_text(
        json.dumps({"main": "antigravity", "backup": "codex"}))
    assert agents.order() == ["codex"]
    (jobs.home() / "agents.json").write_text(
        json.dumps({"main": "claude", "backup": "claude"}))
    assert agents.order() == ["claude"]


def test_order_falls_back_to_the_assistant(monkeypatch):
    monkeypatch.setattr(agents, "_assistant_pair", lambda: ("grok", "codex"))
    assert agents.order() == ["grok", "codex"]


def test_turns_are_read_only(monkeypatch, two_agents, tmp_path):
    built = []
    real = capabilities.read_only_command

    def spy(cli, command):
        result = real(cli, command)
        built.append(result)
        return result

    monkeypatch.setattr(capabilities, "read_only_command", spy)
    job = jobs.create("Is this read only?")
    before = _snapshot(Path.home())
    fake = Fake((0, "answer one"), (0, "answer two"))
    agents.turn("p", job.path, name="claude", timeout_seconds=5, run_fn=fake)
    agents.turn("p", job.path, name="grok", timeout_seconds=5, run_fn=fake)
    assert len(built) == 2 and all(b is not None for b in built)
    assert [argv for argv, _ in fake.argv] == built
    assert all(kw["cwd"] == job.path for _, kw in fake.argv)
    assert "acceptEdits" not in fake.argv[0][0]
    after = _snapshot(Path.home())
    changed = {k for k in after if before.get(k) != after[k]} | (set(before) - set(after))
    prefix = str(job.path.relative_to(Path.home()))
    assert all(k.startswith(prefix) for k in changed)


def test_turn_failures(two_agents):
    job = jobs.create("Does it fail well?")
    for reply, word in (((1, "boom"), "exited"), ((0, "  "), "no answer"),
                        ((0, "usage limit hit"), "usage limit")):
        with pytest.raises(agents.TurnFailed, match=word):
            agents.turn("p", job.path, name="claude", timeout_seconds=5, run_fn=Fake(reply))


def test_usage_limit_falls_back_and_records_the_answerer(two_agents):
    job = jobs.create("Who answers?")
    fake = Fake((0, "usage limit hit"), (0, "the answer"))
    name, text = agents.first("p", job.path, timeout_seconds=5, run_fn=fake,
                              names=["claude", "codex"])
    assert (name, text) == ("codex", "the answer")
    assert jobs.load(job.id).agents == ["codex"]
    with pytest.raises(agents.TurnFailed):
        agents.first("p", job.path, timeout_seconds=5,
                     run_fn=Fake((1, "x"), (1, "y")), names=["claude", "codex"])


def test_probe_saves_its_result(two_agents):
    assert agents.can_search("claude") is None
    assert agents.probe("claude", run_fn=Fake((0, "See https://www.python.org/"))) is True
    assert agents.can_search("claude") is True
    assert agents.probe("codex", run_fn=Fake((0, "I cannot browse."))) is False
    assert agents.can_search("codex") is False
    assert agents.can_search("claude") is True
    assert agents.probe("grok", run_fn=Fake((1, "error"))) is False
    assert agents.can_search("grok") is None
