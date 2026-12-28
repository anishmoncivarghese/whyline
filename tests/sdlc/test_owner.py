from __future__ import annotations

from types import SimpleNamespace

import pytest

from whyline import cli
from whyline.console import relay_ops
from whyline.relaychat import ask
from whyline.sdlc import backlog, cli as docs_cli, docset, owner, product, stages, workspace


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(docs_cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(workspace, "docs_root", lambda root: tmp_path)
    monkeypatch.setattr(relay_ops, "current_roles", lambda root: {"writer": "claude"})
    monkeypatch.setattr(ask, "command", lambda repo, agent: [agent, "--read-only"])
    monkeypatch.setattr(ask, "extract", lambda repo, agent, raw, f: raw)
    monkeypatch.setattr("whyline.agents.runner._adapter", lambda defn, agent: None)
    return tmp_path


def _fake_run(output: str, *, exit_code: int = 0):
    seen = []

    def run(command, prompt, **kwargs):
        seen.append((command, prompt, kwargs))
        return SimpleNamespace(exit_code=exit_code, output=output)

    return run, seen


def _seed_backlog(docs):
    b1 = backlog.add(docs, title="First", outcome="Outcome one", priority="Now")
    b2 = backlog.add(docs, title="Second", outcome="Outcome two", priority="Now")
    b3 = backlog.add(docs, title="Third", outcome="Outcome three", priority="Next")
    b4 = backlog.add(docs, title="Later item", outcome="Outcome four", priority="Later")
    return b1, b2, b3, b4


def test_groom_only_proposes(env):
    _seed_backlog(env)
    prd_path = env / product.PRODUCT_DIR / product.PRD_FILE
    prd_path.parent.mkdir(parents=True, exist_ok=True)
    prd_path.write_text("# Product PRD\n\n## Goals\n\nShip faster onboarding.\n", encoding="utf-8")

    before_text = backlog.path_for(env).read_text(encoding="utf-8")
    run, seen = _fake_run("B3: Unblocks onboarding\nB1: High impact\nB2: Nice to have\n")

    proposal = owner.groom(env, agent="claude", run_fn=run)

    assert proposal is not None
    assert proposal.order == ["B3", "B1", "B2"]
    assert proposal.reasons["B3"] == "Unblocks onboarding"
    assert backlog.path_for(env).read_text(encoding="utf-8") == before_text
    assert len(seen) == 1
    assert "--read-only" in seen[0][0]
    assert "Ship faster onboarding." in seen[0][1]
    assert "B4" not in seen[0][1]


def test_groom_drops_unknown_rows_and_keeps_unnamed_rows_in_place(env):
    _seed_backlog(env)
    run, _ = _fake_run("B99: Does not exist\nB3: First priority\nB4: Later row ignored\n")

    proposal = owner.groom(env, agent="claude", run_fn=run)

    assert proposal is not None
    assert proposal.order == ["B3", "B1", "B2"]
    assert "B99" not in proposal.reasons
    assert "B4" not in proposal.reasons
    assert proposal.reasons["B3"] == "First priority"
    assert proposal.reasons["B1"] == ""
    assert proposal.reasons["B2"] == ""


def test_groom_cuts_long_reason_to_200_chars(env):
    _seed_backlog(env)
    long_reason = "x" * 260
    run, _ = _fake_run(f"B2: {long_reason}\n")

    proposal = owner.groom(env, agent="claude", run_fn=run)

    assert proposal is not None
    assert len(proposal.reasons["B2"]) == owner.REASON_MAX
    assert proposal.reasons["B2"] == "x" * owner.REASON_MAX


def test_groom_returns_none_when_unreadable_or_empty(env):
    _seed_backlog(env)
    run_garbage, _ = _fake_run("Sorry, I cannot help with that.")
    assert owner.groom(env, agent="claude", run_fn=run_garbage) is None

    run_failed, _ = _fake_run("B1: good", exit_code=1)
    assert owner.groom(env, agent="claude", run_fn=run_failed) is None


def test_apply_reorders_through_backlog_move(env, monkeypatch):
    _seed_backlog(env)
    calls = []
    real_move = backlog.move

    def spy_move(docs, row_id, before_id):
        calls.append((row_id, before_id))
        return real_move(docs, row_id, before_id)

    monkeypatch.setattr(backlog, "move", spy_move)
    proposal = owner.Proposal(order=["B3", "B2", "B1"], reasons={"B3": "top", "B2": "mid", "B1": "low"})

    updated = owner.apply(env, proposal)

    assert calls
    assert [r.id for r in updated] == ["B3", "B2", "B1", "B4"]


def test_product_owner_role_defaults_and_repo_setting(env):
    made = docset.create(env, "Login", "feature", "human", roles={"writer": "claude"}, prd_mode="none")
    assert docset.product_owner(made, env) == "claude"

    docset.set_default_product_owner(env, "codex")
    assert docset.default_product_owner(env) == "codex"
    assert docset.product_owner(made, env) == "codex"

    second = docset.create(env, "Signup", "feature", "human", roles={"writer": "claude"}, prd_mode="none")
    assert second.roles["product_owner"] == "codex"
    assert docset.product_owner(second, env) == "codex"

    explicit = docset.create(
        env, "Billing", "feature", "human",
        roles={"writer": "claude", "product_owner": "grok"}, prd_mode="none",
    )
    assert docset.product_owner(explicit, env) == "grok"


def test_stages_line_product_owner_first_and_accept_last():
    planned = stages.plan_stages("feature", "description", brainstorm_first=False, build=True)
    line = stages.stages_line(planned, {"writer": "claude"}, size="feature")
    roles_line = line.splitlines()[1]
    assert roles_line.startswith("Roles: Product owner (claude) → Writer (claude)")
    assert roles_line.endswith("→ Accept (claude, you decide)")


def test_cli_backlog_groom_asks_and_respects_yes(env, monkeypatch, capsys):
    _seed_backlog(env)
    proposal = owner.Proposal(order=["B3", "B1", "B2"], reasons={"B3": "Urgent", "B1": "", "B2": ""})
    monkeypatch.setattr(owner, "groom", lambda docs, *, agent, run_fn=None: proposal)

    # Decline: file order stays unchanged
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    assert cli.main(["docs", "backlog", "groom"]) == 0
    out = capsys.readouterr().out
    assert "1. B3: Third — Urgent" in out
    assert "Order unchanged." in out
    assert [r.id for r in backlog.rows(env)] == ["B1", "B2", "B3", "B4"]

    # --yes: applies without prompting
    assert cli.main(["docs", "backlog", "groom", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "Applied proposed order." in out
    assert [r.id for r in backlog.rows(env)] == ["B3", "B1", "B2", "B4"]
