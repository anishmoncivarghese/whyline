from __future__ import annotations

import argparse
import sys
from types import SimpleNamespace

import pytest

from whyline import paths
from whyline.raaid import changes, fixrun, github
from whyline.raaid import cli as C
from whyline.raaid import settings as S


@pytest.fixture
def root(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(paths, "find_repo_root", lambda start=None: tmp_path)
    return tmp_path


def go(*argv) -> int:
    parser = argparse.ArgumentParser()
    C.add_parser(parser.add_subparsers(dest="command", required=True))
    return C.run(parser.parse_args(["raaid", *argv]))


def tty(monkeypatch, answer=None):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: answer is not None)
    if answer is not None:
        monkeypatch.setattr("builtins.input", lambda prompt="": answer)


def waiting(root, **over):
    state = fixrun.RunState(run_id="r1", stage="fix_ready", items=["ISS-1"], plan="fix-plan",
                            head_sha="abc123", base_sha="base", branch="relay/fix-plan",
                            worktree=str(root / "wt"))
    for key, value in over.items():
        setattr(state, key, value)
    fixrun.save(root, state)
    return state


# ---- github -----------------------------------------------------------------------------


def test_github_on_saves_schedule_and_labels(root, capsys):
    assert go("github", "on", "--weekly", "Mon, Wed", "--at", "08:30", "--label", "bug", "--label", "raaid") == 0
    section = S.load(root).github
    assert (section.on, section.schedule, section.days, section.at, section.labels) == (
        True, "weekly", ("mon", "wed"), "08:30", ("bug", "raaid"))
    assert str(root.resolve()) in S.repos()
    assert "on" in capsys.readouterr().out


def test_github_daily_and_off_keep_other_settings(root):
    go("github", "on", "--daily", "--label", "bug")
    assert go("github", "off") == 0
    section = S.load(root).github
    assert (section.on, section.schedule, section.labels) == (False, "daily", ("bug",))


def test_github_bad_time_is_refused_and_nothing_saved(root, capsys):
    assert go("github", "on", "--at", "25:99") == 1
    assert "09:00" in capsys.readouterr().err
    assert not S.path(root).exists()


def test_daily_and_weekly_together_is_a_usage_error(root):
    with pytest.raises(SystemExit) as caught:
        go("github", "on", "--daily", "--weekly", "mon")
    assert caught.value.code == 2


def test_github_import_calls_the_import_and_prints_counts(root, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(github, "import_issues",
                        lambda r: seen.append(r) or github.ImportResult(added=2, seen=5))
    assert go("github", "import") == 0
    assert seen == [root]
    assert "Seen 5, added 2" in capsys.readouterr().out


def test_github_import_problems_exit_one(root, monkeypatch, capsys):
    monkeypatch.setattr(github, "import_issues",
                        lambda r: github.ImportResult(problems=["gh is not installed"]))
    assert go("github", "import") == 1
    assert "gh is not installed" in capsys.readouterr().err


# ---- fixing -----------------------------------------------------------------------------


def test_fixing_on_refused_with_the_reason(root, monkeypatch, capsys):
    monkeypatch.setattr(S, "fix_available", lambda r, **kw: (False, "Fixing needs this repository on GitHub"))
    assert go("fixing", "on") == 1
    assert "needs this repository on GitHub" in capsys.readouterr().err
    assert not S.path(root).exists()


def test_fixing_on_saves_schedule_and_max_items(root, monkeypatch):
    monkeypatch.setattr(S, "fix_available", lambda r, **kw: (True, ""))
    assert go("fixing", "on", "--weekly", "sun", "--at", "22:00", "--max-items", "3") == 0
    fix = S.load(root).fix
    assert (fix.on, fix.days, fix.at, fix.max_items) == (True, ("sun",), "22:00", 3)


def test_fixing_max_items_out_of_range_is_refused(root, monkeypatch, capsys):
    monkeypatch.setattr(S, "fix_available", lambda r, **kw: (True, ""))
    assert go("fixing", "on", "--max-items", "11") == 1
    assert "max_items" in capsys.readouterr().err


def test_fixing_off_does_not_check_availability(root, monkeypatch):
    def boom(*a, **kw):
        raise AssertionError("not asked")

    monkeypatch.setattr(S, "fix_available", boom)
    assert go("fixing", "off") == 0
    assert S.load(root).fix.on is False


# ---- fix now / status -------------------------------------------------------------------


def test_fix_now_spawns_detached_and_prints_the_log(root, monkeypatch, capsys):
    spawned = []
    from whyline.agents import tick

    monkeypatch.setattr(tick, "detached", lambda command: spawned.append(command))
    assert go("fix", "now") == 0
    assert spawned == [[sys.executable, "-m", "whyline", "raaid", "fix", "_run", "--repo", str(root)]]
    assert str(fixrun.fix_dir(root) / "runs.log") in capsys.readouterr().out


def test_start_fix_is_what_fix_now_uses(root):
    spawned = []
    log = C.start_fix(root, spawn=spawned.append)
    assert log == fixrun.fix_dir(root) / "runs.log"
    assert spawned[0][-2:] == ["--repo", str(root)]


def test_fix_status_without_a_run(root, capsys):
    assert go("fix", "status") == 0
    assert "No fix run yet" in capsys.readouterr().out


def test_fix_status_shows_everything(root, capsys):
    waiting(root, stage="pr_open", reason="", pr={"number": 7, "url": "https://x/7"})
    assert go("fix", "status") == 0
    out = capsys.readouterr().out
    for text in ("pr_open", "ISS-1", "fix-plan", "abc123", "#7", "https://x/7"):
        assert text in out


# ---- approve ----------------------------------------------------------------------------


def test_approve_yes_calls_changes_approve(root, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(changes, "approve", lambda r, sha, by: calls.append((r, sha, by)) or
                        changes.ApproveResult("pushed", {"number": 9, "url": "https://x/9"}, ""))
    tty(monkeypatch, None)
    assert go("fix", "approve", "abc123", "--yes") == 0
    assert calls == [(root, "abc123", "cli")]
    assert "#9" in capsys.readouterr().out


def test_approve_without_a_terminal_refuses(root, monkeypatch, capsys):
    monkeypatch.setattr(changes, "approve", lambda *a, **kw: pytest.fail("must not run"))
    tty(monkeypatch, None)
    assert go("fix", "approve", "abc123") == 1
    assert "--yes" in capsys.readouterr().err


def test_approve_asks_and_no_stops(root, monkeypatch):
    monkeypatch.setattr(changes, "approve", lambda *a, **kw: pytest.fail("must not run"))
    tty(monkeypatch, "n")
    assert go("fix", "approve", "abc123") == 1


def test_approve_asks_and_yes_goes_ahead(root, monkeypatch):
    monkeypatch.setattr(changes, "approve", lambda r, sha, by: changes.ApproveResult("pushed", {"number": 1}, ""))
    tty(monkeypatch, "y")
    assert go("fix", "approve", "abc123") == 0


def test_approve_stale_exits_one_with_the_reason(root, monkeypatch, capsys):
    waiting(root)
    tty(monkeypatch, None)
    assert go("fix", "approve", "old", "--yes") == 1
    assert changes.STALE in capsys.readouterr().err


def test_approve_needs_approval_again_names_the_new_commit(root, monkeypatch, capsys):
    waiting(root, head_sha="new456")
    monkeypatch.setattr(changes, "approve",
                        lambda r, sha, by: changes.ApproveResult("needs approval again", None, "moved"))
    assert go("fix", "approve", "abc123", "--yes") == 1
    assert "new456" in capsys.readouterr().err


# ---- changes ----------------------------------------------------------------------------


def test_changes_calls_revise_and_reports_the_new_commit(root, monkeypatch, capsys):
    calls = []

    def fake(r, feedback, by):
        calls.append((r, feedback, by))
        return fixrun.RunState(stage="fix_ready", head_sha="def789")

    monkeypatch.setattr(changes, "revise", fake)
    assert go("fix", "changes", "rename it") == 0
    assert calls == [(root, "rename it", "cli")]
    assert "def789" in capsys.readouterr().out


@pytest.mark.parametrize("state", [
    fixrun.RunState(stage="fix_ready", reason="A fix run is already running"),
    fixrun.RunState(stage="failed", reason="The relay stopped"),
    fixrun.RunState(stage="done", reason="Nothing is waiting for changes"),
])
def test_changes_not_done_exits_one(root, monkeypatch, capsys, state):
    monkeypatch.setattr(changes, "revise", lambda r, feedback, by: state)
    assert go("fix", "changes", "x") == 1
    assert state.reason in capsys.readouterr().err


def test_changes_empty_feedback_is_usage(root, monkeypatch):
    monkeypatch.setattr(changes, "revise", lambda *a, **kw: pytest.fail("must not run"))
    assert go("fix", "changes", "   ") == 2


# ---- discard ----------------------------------------------------------------------------


def test_discard_yes_calls_changes_discard(root, monkeypatch, capsys):
    waiting(root)
    calls = []
    monkeypatch.setattr(changes, "discard", lambda r, by: calls.append((r, by)))
    tty(monkeypatch, None)
    assert go("fix", "discard", "--yes") == 0
    assert calls == [(root, "cli")]
    assert "Discarded" in capsys.readouterr().out


def test_discard_without_a_terminal_refuses(root, monkeypatch, capsys):
    waiting(root)
    monkeypatch.setattr(changes, "discard", lambda *a, **kw: pytest.fail("must not run"))
    tty(monkeypatch, None)
    assert go("fix", "discard") == 1
    assert "--yes" in capsys.readouterr().err


def test_discard_asks_and_no_stops(root, monkeypatch):
    waiting(root)
    monkeypatch.setattr(changes, "discard", lambda *a, **kw: pytest.fail("must not run"))
    tty(monkeypatch, "")
    assert go("fix", "discard") == 1


def test_discard_with_nothing_waiting(root, monkeypatch, capsys):
    monkeypatch.setattr(changes, "discard", lambda *a, **kw: pytest.fail("must not run"))
    assert go("fix", "discard", "--yes") == 1
    assert "Nothing to discard" in capsys.readouterr().err


def test_discard_refuses_a_running_run(root, monkeypatch, capsys):
    waiting(root, stage="fixing")
    monkeypatch.setattr(changes, "discard", lambda *a, **kw: pytest.fail("must not run"))
    assert go("fix", "discard", "--yes") == 1
    assert "running" in capsys.readouterr().err


# ---- _run -------------------------------------------------------------------------------


def test_run_calls_run_once_and_exits_zero(root, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(fixrun, "run_once",
                        lambda r: seen.append(r) or fixrun.RunState(stage="fix_ready"))
    assert go("fix", "_run", "--repo", str(root)) == 0
    assert seen == [root]
    assert "fix_ready" in capsys.readouterr().out


def test_run_failed_exits_one(root, monkeypatch):
    monkeypatch.setattr(fixrun, "run_once", lambda r: fixrun.RunState(stage="failed", reason="x"))
    assert go("fix", "_run", "--repo", str(root)) == 1


def test_run_skipped_exits_zero(root, monkeypatch, capsys):
    monkeypatch.setattr(fixrun, "run_once", lambda r: fixrun.RunState(stage="done", reason="Fixing is off"))
    assert go("fix", "_run", "--repo", str(root)) == 0
    assert "Fixing is off" in capsys.readouterr().out


def test_underscore_run_is_hidden_from_help(root, capsys):
    with pytest.raises(SystemExit):
        go("fix", "--help")
    assert "_run" not in capsys.readouterr().out


def test_help_names_fix_now_and_github_import(capsys):
    parser = argparse.ArgumentParser()
    C.add_parser(parser.add_subparsers(dest="command", required=True))
    with pytest.raises(SystemExit) as caught:
        parser.parse_args(["raaid", "--help"])
    assert caught.value.code == 0
    text = capsys.readouterr().out
    assert "fix now" in text
    assert "github import" in text


def test_outside_a_repository(monkeypatch, capsys):
    monkeypatch.setattr(paths, "find_repo_root", lambda start=None: None)
    assert go("fix", "status") == 1
    assert "git repository" in capsys.readouterr().err


def test_run_without_a_command_is_usage():
    assert C.run(SimpleNamespace(raaid_command=None)) == 2


# ---- log subcommands --------------------------------------------------------------------


def test_raaid_is_registered_in_top_level_cli(root, monkeypatch, capsys):
    from whyline import cli as top_cli

    tty(monkeypatch, None)
    assert top_cli.main(["raaid", "add", "issue", "Top level works"]) == 0
    assert capsys.readouterr().out.strip() == "ISS-1"
    assert top_cli.main(["raaid", "list"]) == 0
    assert "ISS-1" in capsys.readouterr().out


def test_add_defaults_by_from_tty_and_sets_fields(root, monkeypatch, capsys):
    from whyline.raaid import store

    tty(monkeypatch, None)
    assert go(
        "add", "issue", "Broken link",
        "--detail", "404 on docs",
        "--severity", "blocker",
        "--task", "T-1",
        "--set", "auth",
        "--plan", "plans/auth.plan.md",
    ) == 0
    assert capsys.readouterr().out.strip() == "ISS-1"
    item = store.load(root)[0]
    assert item.raised_by == "agent"
    assert item.severity == "blocker"
    assert item.detail == "404 on docs"
    assert item.task == "T-1"
    assert item.set == "auth"
    assert item.source_plan == "plans/auth.plan.md"

    tty(monkeypatch, "y")
    assert go("add", "risk", "Latency spike") == 0
    assert capsys.readouterr().out.strip() == "RSK-1"
    assert store.load(root)[1].raised_by == "you"

    assert go("add", "action", "Run migration", "--by", "reviewer") == 0
    assert capsys.readouterr().out.strip() == "ACT-1"
    assert store.load(root)[2].raised_by == "reviewer"


def test_add_invalid_kind_exits_nonzero(root, capsys):
    assert go("add", "bogus", "Nope") == 1
    assert "Unknown kind" in capsys.readouterr().err


def test_list_format_and_filters(root, monkeypatch, capsys):
    from whyline.raaid import store

    tty(monkeypatch, None)
    iss = store.add(root, "issue", "Crash on boot", severity="major", source_plan="plans/a.plan.md", set="s1", by="agent")
    act = store.add(root, "action", "Update docs", source_plan="plans/b.plan.md", set="s2", by="you")
    store.tick(root, iss.id, by="you")
    store.close(root, act.id, outcome="Done", reason="merged", by="you")

    assert go("list") == 0
    out = capsys.readouterr().out.strip()
    assert out == (
        f"{iss.id} \u00b7 major \u00b7 To fix \u00b7 Crash on boot"
        f" \u00b7 Agent \u00b7 agent \u00b7 {iss.raised_at[:10]} \u00b7 -"
    )

    assert go("list", "--to-fix") == 0
    assert iss.id in capsys.readouterr().out

    assert go("list", "--closed") == 0
    closed_out = capsys.readouterr().out.strip()
    assert act.id in closed_out and iss.id not in closed_out

    assert go("list", "--all") == 0
    all_out = capsys.readouterr().out
    assert iss.id in all_out and act.id in all_out

    assert go("list", "--all", "--kind", "action") == 0
    kind_out = capsys.readouterr().out
    assert act.id in kind_out and iss.id not in kind_out

    assert go("list", "--all", "--plan", "plans/a.plan.md") == 0
    plan_out = capsys.readouterr().out
    assert iss.id in plan_out and act.id not in plan_out

    assert go("list", "--all", "--set", "s2") == 0
    set_out = capsys.readouterr().out
    assert act.id in set_out and iss.id not in set_out

    assert go("list", "--kind", "nope") == 1
    assert "Unknown kind" in capsys.readouterr().err


def test_show_prints_fields_and_history(root, capsys):
    from whyline.raaid import store

    item = store.add(root, "issue", "Slow query", detail="takes 5s", severity="major", by="you")
    store.edit(root, item.id, title="Very slow query", by="you")
    assert go("show", item.id) == 0
    out = capsys.readouterr().out
    for expected in (
        f"ID: {item.id}",
        "Kind: Issue",
        "Title: Very slow query",
        "Detail: takes 5s",
        "Severity: major",
        "History:",
        "add",
        "edit",
    ):
        assert expected in out

    assert go("show", "ISS-999") == 1
    assert "Unknown item" in capsys.readouterr().err


def test_edit_updates_fields_and_refuses_bad_severity(root, monkeypatch, capsys):
    from whyline.raaid import store

    tty(monkeypatch, None)
    item = store.add(root, "issue", "Old", detail="old d", severity="nit", by="you")
    assert go("edit", item.id, "--title", "New", "--detail", "new d", "--severity", "blocker") == 0
    updated = store.load(root)[0]
    assert (updated.title, updated.detail, updated.severity) == ("New", "new d", "blocker")

    assert go("edit", item.id, "--severity", "invalid") == 1
    assert "Invalid severity" in capsys.readouterr().err


def test_close_terminal_non_terminal_and_followup_hint(root, monkeypatch, capsys):
    from whyline.raaid import store

    rsk = store.add(root, "risk", "Cache stampede", by="you")
    # Non-terminal without --yes refuses
    tty(monkeypatch, None)
    assert go("close", rsk.id, "--as", "Happened", "--because", "seen in prod") == 1
    assert "--yes" in capsys.readouterr().err
    assert store.load(root)[0].status == "open"

    # Terminal with 'n' stops
    prompts = []
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda p="": prompts.append(p) or "n")
    assert go("close", rsk.id, "--as", "Happened", "--because", "seen in prod") == 1
    assert f"Close {rsk.id} as Happened?" in prompts[0]
    assert store.load(root)[0].status == "open"

    # Terminal with 'y' closes and prints follow-up hint
    tty(monkeypatch, "y")
    assert go("close", rsk.id, "--as", "Happened", "--because", "seen in prod") == 0
    out = capsys.readouterr().out
    assert f'Raise a follow-up issue: whyline raaid add issue "Cache stampede"' in out
    assert store.load(root)[0].status == "closed"

    # Non-terminal with --yes succeeds
    iss = store.add(root, "issue", "Minor typo", by="agent")
    tty(monkeypatch, None)
    assert go("close", iss.id, "--as", "Fixed", "--because", "fixed in PR", "--yes") == 0
    out = capsys.readouterr().out
    assert "Raise a follow-up issue" not in out


def test_reopen_works_and_refuses_open_item(root, monkeypatch, capsys):
    from whyline.raaid import store

    tty(monkeypatch, None)
    iss = store.add(root, "issue", "Flaky test", by="you")
    assert go("reopen", iss.id, "--because", "still flaky") == 1
    assert "already open" in capsys.readouterr().err

    store.close(root, iss.id, outcome="Fixed", reason="done", by="you")
    assert go("reopen", iss.id, "--because", "failed again") == 0
    assert store.load(root)[0].status == "open"


def test_tick_and_untick_terminal_non_terminal_and_refusal(root, monkeypatch, capsys):
    from whyline.raaid import store

    iss = store.add(root, "issue", "Memory leak", by="agent")
    rsk = store.add(root, "risk", "Vendor lock-in", by="agent")

    # Non-terminal without --yes refuses
    tty(monkeypatch, None)
    assert go("tick", iss.id) == 1
    assert "--yes" in capsys.readouterr().err
    assert store.load(root)[0].fix_status == "none"

    # Terminal with 'n' stops
    tty(monkeypatch, "n")
    assert go("tick", iss.id) == 1
    assert store.load(root)[0].fix_status == "none"

    # Terminal with 'y' ticks with by="you"
    tty(monkeypatch, "y")
    assert go("tick", iss.id) == 0
    loaded = store.load(root)[0]
    assert loaded.fix_status == "to_fix"
    assert loaded.ticked_by == "you"

    # Untick succeeds with by="you"
    assert go("untick", iss.id) == 0
    assert store.load(root)[0].fix_status == "none"

    # Non-terminal with --yes ticks with by="you"
    tty(monkeypatch, None)
    assert go("tick", iss.id, "--yes") == 0
    assert store.load(root)[0].fix_status == "to_fix"
    assert store.load(root)[0].ticked_by == "you"

    # Ticking a risk is refused with exit code 1
    assert go("tick", rsk.id, "--yes") == 1
    assert "Only issues and actions" in capsys.readouterr().err

    # Unticking an unticked item is refused with exit code 1
    assert go("untick", rsk.id) == 1
    assert "Cannot untick" in capsys.readouterr().err


def test_collect_prints_counts_and_problems(root, monkeypatch, capsys):
    from whyline.raaid import collect as collect_mod
    from whyline.raaid.store import Kind

    ok_result = collect_mod.CollectResult()
    ok_result.added[Kind.ISSUE] = 2
    ok_result.closed[Kind.ACTION] = 1
    monkeypatch.setattr(collect_mod, "collect", lambda r: ok_result)
    assert go("collect") == 0
    assert "Added 2, closed 1" in capsys.readouterr().out

    bad_result = collect_mod.CollectResult(problems=["docs: failed"])
    monkeypatch.setattr(collect_mod, "collect", lambda r: bad_result)
    assert go("collect") == 1
    assert "docs: failed" in capsys.readouterr().err


def test_export_writes_files_to_out_dir(root, monkeypatch, capsys, tmp_path):
    from whyline.agents import convert
    from whyline.raaid import store

    store.add(root, "issue", "Crash on empty input", by="you")

    def fake_to_docx(md, out):
        out.write_bytes(b"docx")
        return out

    monkeypatch.setattr(convert, "to_docx", fake_to_docx)
    out_dir = tmp_path / "exported"
    assert go("export", "--out", str(out_dir)) == 0
    out = capsys.readouterr().out
    assert str(out_dir / "raaid-log.md") in out
    assert str(out_dir / "raaid-log.docx") in out
    assert (out_dir / "raaid-log.md").is_file()
    assert (out_dir / "raaid-log.docx").is_file()
