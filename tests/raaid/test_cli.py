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
