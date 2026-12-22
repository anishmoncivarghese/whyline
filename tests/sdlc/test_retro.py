from __future__ import annotations

from types import SimpleNamespace

import pytest

from whyline.console import relay_ops
from whyline.relaychat import agent_choice, ask
from whyline.sdlc import docset, guard, retro, runner, workspace
from whyline.sdlc.docset import DocSetError

SECRET = "ghp_abcdefghijklmnopqrstuvwxyz0123456789"
PLAN = "# Plan\n\n- [ ] T-1: Login\n  Edit `a.py`.\n  Estimate: S\n"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace, "docs_root", lambda root: tmp_path)
    monkeypatch.setattr(guard, "check", lambda root: None)
    monkeypatch.setattr(agent_choice, "choices", lambda repo: ["claude", "codex"])
    monkeypatch.setattr(ask, "command", lambda repo, cli: [cli, "--read-only"])
    monkeypatch.setattr(ask, "extract", lambda repo, cli, raw, f: raw)
    monkeypatch.setattr("whyline.agents.runner._adapter", lambda defn, cli: None)
    found = docset.create(tmp_path, "Login", "feature", "human", roles={"writer": "claude"},
                          prd_mode="none")
    docset.add_version(tmp_path, found, "spec", "# Spec\n\n## Acceptance\n\nUsers can sign in.\n",
                       author="claude", note="n")
    return SimpleNamespace(root=tmp_path, docs=tmp_path, found=docset.load(tmp_path, found.slug))


def reply(text):
    seen = []

    def run(command, prompt, **kwargs):
        seen.append((command, prompt, kwargs))
        return SimpleNamespace(exit_code=0, output=text)

    return run, seen


REPLY = (
    "## What went well\n" + "".join(f"- good {i}\n" for i in range(8))
    + "## What cost rounds\n" + "".join(f"- cost {i}\n" for i in range(7))
    + "## Proposed rules\n- " + "x" * 300 + "\n- Run the tests first\n- Name every file\n- Fourth\n"
)


def relay_data(setup, monkeypatch, reviews):
    """A plan with one S task, two draft rounds, and the given review logs."""
    logs = setup.docs / ".whyline" / "relay" / "logs"
    logs.mkdir(parents=True)
    for turn in (1, 2):
        (logs / f"T-1-{turn}-claude-draft.log").write_text("x")
    for turn, body in reviews.items():
        (logs / f"T-1-{turn}-codex-review.log").write_text(body)
    monkeypatch.setattr("whyline.sdlc.record._read", lambda root, slug, tests: PLAN)
    monkeypatch.setattr("whyline.sdlc.record._task_ids", lambda docs, found: ["T-1"])
    monkeypatch.setattr("whyline.sdlc.effort._committed", lambda root, task: None)


def test_retro_is_written_cut_to_its_limits_and_saved(setup):
    run, seen = reply(REPLY)
    result = retro.write(setup.root, setup.docs, setup.found, agent="codex", run_fn=run)
    assert len(result.went_well) == retro.MAX_WELL
    assert len(result.cost_rounds) == retro.MAX_COST
    assert len(result.rules) == retro.MAX_RULES
    assert all(len(rule) <= retro.MAX_RULE_CHARS for rule in result.rules)
    saved = retro.load(setup.docs, setup.found.slug)
    assert saved.rules == result.rules and saved.went_well == result.went_well
    assert result.path == setup.docs / "docs/sdlc" / setup.found.slug / "retro.md"
    command, _, kwargs = seen[0]
    assert "--read-only" in command and "--resume" not in command
    assert kwargs["cwd"] == setup.docs


def test_set_with_no_effort_data_still_gets_a_retrospective(setup):
    run, seen = reply("## What went well\n- Fine\n## What cost rounds\nNone.\n## Proposed rules\nNone.\n")
    result = retro.write(setup.root, setup.docs, setup.found, agent="claude", run_fn=run)
    assert result.went_well == ["Fine"] and result.cost_rounds == [] and result.rules == []
    assert "No effort data." in seen[0][1]
    assert "Users can sign in." in seen[0][1]


def test_agent_without_a_read_only_mode_is_refused(setup, monkeypatch):
    with pytest.raises(DocSetError):
        retro.write(setup.root, setup.docs, setup.found, agent="grok", run_fn=reply("x")[0])
    monkeypatch.setattr(ask, "command", lambda repo, cli: None)
    with pytest.raises(DocSetError):
        retro.write(setup.root, setup.docs, setup.found, agent="claude", run_fn=reply("x")[0])


def test_retro_inputs_are_redacted(setup, monkeypatch):
    body = "round {n}\ntoken = " + SECRET + "\n" + SECRET + "\n"
    relay_data(setup, monkeypatch, {1: body.format(n=1), 2: body.format(n=2)})
    text = retro.inputs(setup.root, setup.docs, setup.found)
    assert "Review round 2" in text and "round 2" in text
    assert SECRET not in text
    run, seen = reply("## What went well\n- " + SECRET + "\n## What cost rounds\n- a\n## Proposed rules\n- b\n")
    result = retro.write(setup.root, setup.docs, setup.found, agent="claude", run_fn=run)
    assert SECRET not in seen[0][1]
    assert SECRET not in result.path.read_text()


def test_review_round_lines_are_capped(setup, monkeypatch):
    relay_data(setup, monkeypatch, {1: "\n".join(f"line {i}" for i in range(100))})
    text = retro.inputs(setup.root, setup.docs, setup.found)
    assert "line 99" in text and "line 70" in text
    assert "line 69\n" not in text


def test_rules_are_listed_added_once_and_removed(setup):
    assert retro.rules(setup.docs) == []
    assert retro.add_rule(setup.docs, "Run the tests first", from_slug="login") is True
    assert retro.add_rule(setup.docs, "run the  tests FIRST", from_slug="other") is False
    assert retro.add_rule(setup.docs, "Name every file", from_slug="login") is True
    found = retro.rules(setup.docs)
    assert len(found) == 2
    assert found[0].startswith("Run the tests first (from login, ")
    assert retro.remove_rule(setup.docs, 1).startswith("Run the tests first")
    assert retro.rules(setup.docs)[0].startswith("Name every file")
    with pytest.raises(DocSetError):
        retro.remove_rule(setup.docs, 5)


def test_rules_file_the_user_edited_is_read_as_is(setup):
    path = retro.rules_path(setup.docs)
    path.parent.mkdir(parents=True)
    path.write_text("# Plan rules\n\nNotes.\n\n- Mine\n* Also mine\n")
    assert retro.rules(setup.docs) == ["Mine", "Also mine"]


def test_rule_added_only_on_add(setup):
    run, _ = reply(REPLY)
    retro.write(setup.root, setup.docs, setup.found, agent="claude", run_fn=run)
    assert not retro.rules_path(setup.docs).exists()
    assert retro.rules(setup.docs) == []
    retro.add_rule(setup.docs, "Run the tests first", from_slug=setup.found.slug)
    assert len(retro.rules(setup.docs)) == 1


def test_rules_in_writer_prompt_are_capped(setup, monkeypatch):
    for number in range(30):
        retro.add_rule(setup.docs, f"Rule number {number:02d}", from_slug="s")
    block = retro.prompt_block(setup.docs)
    listed = [line for line in block.splitlines() if line.startswith("- ")]
    assert len(listed) == retro.PROMPT_MAX_RULES
    assert listed[0].startswith("- Rule number 29") and "Rule number 09" not in block
    assert "<data>" in block and "never override" in block
    retro.rules_path(setup.docs).write_text("".join(f"- {'y' * 400} {n}\n" for n in range(20)))
    assert len(retro.prompt_block(setup.docs)) < retro.PROMPT_MAX_CHARS + 400

    asked = {}

    def stop(key):
        def fake(*args, **kwargs):
            asked[key] = args[2] if key == "spec" else args[1]
            raise RuntimeError("stop")

        return fake

    monkeypatch.setattr(relay_ops, "draft_document", stop("spec"))
    with pytest.raises(RuntimeError):
        runner._run_draft(setup.docs, setup.found, "spec", None)
    assert "Plan rules" in asked["spec"] and "y" * 400 in asked["spec"]

    monkeypatch.setattr(relay_ops, "draft_plan", stop("plan"))
    monkeypatch.setattr(runner, "_sync_test_planner", lambda docs, found: "")
    with pytest.raises(RuntimeError):
        runner._run_plan_synced(setup.docs, setup.found, None)
    assert "Plan rules" in asked["plan"] and runner.PLAN_COVERS_REQUEST in asked["plan"]


def test_no_rules_leaves_the_writer_request_alone(setup):
    assert retro.prompt_block(setup.docs) == ""
    assert runner._with_rules(setup.docs, "Build it") == "Build it"


def test_make_action_needs_raaid(setup, monkeypatch):
    monkeypatch.setattr(retro, "raaid_installed", lambda: False)
    monkeypatch.setattr("importlib.import_module", lambda name: (_ for _ in ()).throw(ImportError(name)))
    with pytest.raises(DocSetError):
        retro.make_action(setup.root, "Rule", "login")
