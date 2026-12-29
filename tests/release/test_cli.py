import threading
from dataclasses import replace
from types import SimpleNamespace

import pytest

from whyline.release import cli as release_cli
from whyline.release import engine, plan as release_plan
from whyline.release import notes as release_notes
from whyline.release import ready as release_ready
from whyline.release import state as release_state
from whyline.release.config import ReleaseConfig


@pytest.fixture
def root(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "1.2.3"\n')
    monkeypatch.setattr(release_cli, "_root", lambda: tmp_path)
    return tmp_path


def tty(monkeypatch, value):
    monkeypatch.setattr(release_cli, "_interactive", lambda: value)


def test_check_prints_items_and_exits_one_on_a_failure(root, monkeypatch, capsys):
    seen = []
    items = [release_ready.ReadyItem("git", True, "git is installed"),
             release_ready.ReadyItem("clean", False, "Uncommitted changes: a.py", "Commit them")]

    def fake_check(r, cfg, version):
        seen.append(version)
        return items

    monkeypatch.setattr(release_ready, "check", fake_check)
    assert release_cli.main(["check"]) == 1
    out = capsys.readouterr().out
    assert "✓ git is installed" in out and "✗ Uncommitted changes: a.py" in out
    assert "Commit them" in out and seen == ["1.2.4"]
    assert release_cli.main(["check", "--version", "2.0.0"]) == 1
    assert seen[-1] == "2.0.0"


def test_check_exits_zero_when_all_ready(root, monkeypatch):
    monkeypatch.setattr(release_ready, "check",
                        lambda *a, **k: [release_ready.ReadyItem("git", True, "ok")])
    assert release_cli.main(["check"]) == 0


def fake_run(monkeypatch, status=engine.DONE):
    calls = {}

    def run(r, plan, **kwargs):
        calls.update(plan=plan, **kwargs)
        kwargs["on_progress"](engine.Progress(0, 2, "Check ready", "Running", None, None))
        return engine.Result(status, "The release finished." if status == engine.DONE else "Stopped")

    monkeypatch.setattr(engine, "run", run)
    return calls


def test_run_bumps_and_prints_progress(root, monkeypatch, capsys):
    tty(monkeypatch, True)
    calls = fake_run(monkeypatch)
    assert release_cli.main(["run", "--bump", "minor", "--yes"]) == 0
    assert calls["plan"].version == "1.3.0" and calls["mode"] == "ask"
    assert calls["confirm"](None) is True
    out = capsys.readouterr().out
    assert "[1/2] Check ready: Running" in out and "The release finished." in out


def test_run_with_explicit_version_and_mode(root, monkeypatch):
    calls = fake_run(monkeypatch)
    assert release_cli.main(["run", "--version", "3.0.0", "--mode", "auto"]) == 0
    assert calls["plan"].version == "3.0.0" and calls["mode"] == "auto"


def test_run_asks_at_each_confirm_on_a_terminal(root, monkeypatch):
    tty(monkeypatch, True)
    calls = fake_run(monkeypatch)
    release_cli.main(["run"])
    step = engine.Step("push", "Push", True, lambda: False, lambda c: None)
    monkeypatch.setattr("builtins.input", lambda prompt: "y")
    assert calls["confirm"](step) is True
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    assert calls["confirm"](step) is False


def test_run_refuses_without_a_terminal(root, monkeypatch, capsys):
    tty(monkeypatch, False)
    calls = fake_run(monkeypatch)
    assert release_cli.main(["run"]) == 1
    assert "--yes" in capsys.readouterr().err and not calls


def test_run_without_a_terminal_goes_ahead_with_yes_or_auto(root, monkeypatch):
    tty(monkeypatch, False)
    calls = fake_run(monkeypatch)
    assert release_cli.main(["run", "--yes"]) == 0
    calls.clear()
    assert release_cli.main(["run", "--mode", "auto"]) == 0
    assert calls["mode"] == "auto"


def test_run_stopped_exits_one(root, monkeypatch, capsys):
    fake_run(monkeypatch, status=engine.FAILED)
    assert release_cli.main(["run", "--yes"]) == 1
    assert "whyline release resume" in capsys.readouterr().err


def test_status(root, capsys):
    assert release_cli.main(["status"]) == 0
    assert "No release in progress." in capsys.readouterr().out
    release_state.save(root, release_state.State(
        version="1.2.4", step_ids=["a", "b", "c"], done=["a"], failed_id="b", reason="b broke"))
    assert release_cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "v1.2.4" in out and "failed at b" in out and "1 of 3" in out and "b broke" in out


def test_resume(root, monkeypatch, capsys):
    release_state.save(root, release_state.State(version="1.2.4", step_ids=["ready"], mode="step"))
    tty(monkeypatch, False)
    assert release_cli.main(["resume"]) == 1
    assert "--yes" in capsys.readouterr().err
    seen = {}

    def resume(r, steps, **kwargs):
        seen.update(steps=steps, **kwargs)
        return engine.Result(engine.DONE, "The release finished.")

    monkeypatch.setattr(engine, "resume", resume)
    assert release_cli.main(["resume", "--yes"]) == 0
    assert seen["version"] == "1.2.4" and "ready" in seen["steps"]


def test_resume_without_a_saved_run(root, capsys):
    assert release_cli.main(["resume", "--yes"]) == 1
    assert "no stopped release" in capsys.readouterr().err


def test_release_verbs_are_routed_from_the_main_command(root, monkeypatch, capsys):
    from whyline import cli

    assert cli.main(["release", "status"]) == 0
    assert "No release in progress." in capsys.readouterr().out


# --- plan.py: the after step -------------------------------------------------


def after_step(root, cfg, target, shell, said):
    plan = release_plan.build(root, cfg, "1.2.4", run_shell=shell, telegram_target=lambda: target,
                              say=said.append)
    return next(s for s in plan.steps if s.id == "after")


def test_after_runs_commands_warns_on_failure_and_sends_telegram(root, monkeypatch):
    from whyline.agents import telegram

    sent = []
    monkeypatch.setattr(telegram, "send_message",
                        lambda token, chat, text, **kw: sent.append((token, chat, text)))
    ran, said = [], []

    def shell(command, r, on_line):
        ran.append(command)
        return (1 if command == "bad" else 0), []

    cfg = ReleaseConfig(after=("good", "bad"))
    after_step(root, cfg, ("tok", 7), shell, said).run(threading.Event())
    assert ran == ["good", "bad"]
    assert any("bad" in line and "Warning" in line for line in said)
    assert sent == [("tok", 7, f"Released v1.2.4 of {root.name}")]


def test_after_skips_quietly_without_telegram_and_warns_when_it_fails(root, monkeypatch):
    from whyline.agents import telegram

    said = []
    after_step(root, ReleaseConfig(), None, lambda *a: (0, []), said).run(threading.Event())
    assert said == []

    def boom(token, chat, text, **kw):
        raise telegram.TelegramError("down tok")

    monkeypatch.setattr(telegram, "send_message", boom)
    after_step(root, ReleaseConfig(), ("tok", 7), lambda *a: (0, []), said).run(threading.Event())
    assert len(said) == 1 and "tok" not in said[0] and "Telegram" in said[0]


def test_plan_step_order(root):
    plan = release_plan.build(root, ReleaseConfig(), "1.2.4")
    assert [s.id for s in plan.steps] == [
        "ready", "version", "notes", "commit", "checks", "push", "ci", "tag",
        "github_release", "after"]


def test_notes_step_writes_checked_text_logs_summary_and_confirms_result(root):
    seen = []
    said = []

    def writer(prompt):
        return "<notes>\n# v1.2.4\n\n- Users can pause a run\n</notes>"

    writer.agent = "claude"
    cfg = replace(ReleaseConfig(), notes_review=False)
    built = release_plan.build(
        root,
        cfg,
        "1.2.4",
        ask_agent=writer,
        confirm_notes=lambda path, result: seen.append((path, result)) or True,
        say=said.append,
    )

    next(step for step in built.steps if step.id == "notes").run(threading.Event())

    path, result = seen[0]
    assert path.read_text(encoding="utf-8") == result.text
    assert isinstance(result, release_plan.notes.Checked)
    assert result.summary == "Written by claude, checked by fixed rules only."
    assert result.summary in said


def test_run_prints_the_source_line_before_the_steps(root, monkeypatch, capsys):
    calls = fake_run(monkeypatch)
    monkeypatch.setattr(release_plan, "bring_confirmation",
                        lambda r, cfg, **k: "Releasing feat · 3 commits\nMoves to plans/done: a.plan.md")
    assert release_cli.main(["run", "--yes"]) == 0
    out = capsys.readouterr().out
    assert out.index("Releasing feat · 3 commits") < out.index("[1/2]")
    assert "Moves to plans/done: a.plan.md" in out
    assert calls["plan"].version == "1.2.4"


def test_run_on_main_prints_the_short_line(root, monkeypatch, capsys):
    fake_run(monkeypatch)
    monkeypatch.setattr(release_plan, "bring_confirmation", lambda r, cfg, **k: "Releasing main")
    release_cli.main(["run", "--yes"])
    assert "Releasing main" in capsys.readouterr().out


def test_no_bring_in_turns_the_step_and_line_off(root, monkeypatch, capsys):
    seen = []
    fake_run(monkeypatch)
    monkeypatch.setattr(release_plan, "bring_confirmation",
                        lambda r, cfg, **k: seen.append(cfg.bring_in_main) or "Releasing feat")
    real_build = release_plan.build
    built = []
    monkeypatch.setattr(release_plan, "build",
                        lambda r, cfg, v, **k: built.append(cfg.bring_in_main) or real_build(r, cfg, v, **k))
    assert release_cli.main(["run", "--yes", "--no-bring-in"]) == 0
    assert seen == [] and built == [False]
    assert "Releasing feat" not in capsys.readouterr().out
    release_cli.main(["run", "--yes"])
    assert seen == [True] and built == [False, True]


def test_ask_mode_confirmation_shows_the_source_text(root, monkeypatch, capsys):
    tty(monkeypatch, True)
    calls = fake_run(monkeypatch)
    monkeypatch.setattr(release_plan, "bring_confirmation", lambda r, cfg, **k: "Releasing feat")
    release_cli.main(["run"])
    capsys.readouterr()
    monkeypatch.setattr("builtins.input", lambda prompt: "y")
    step = engine.Step("bring-in-main", "Bring in main", True, lambda: False, lambda c: None)
    assert calls["confirm"](step) is True
    assert "Releasing feat" in capsys.readouterr().out


def test_run_defaults_to_an_unreleased_current_version(root, monkeypatch, capsys):
    tty(monkeypatch, True)
    calls = fake_run(monkeypatch)
    monkeypatch.setattr(release_cli.release_version, "released", lambda *a, **k: False)
    assert release_cli.main(["run", "--yes"]) == 0
    assert calls["plan"].version == "1.2.3"
    assert "1.2.3" in capsys.readouterr().out.split("not released yet")[0]


def test_run_keeps_patch_when_the_current_version_is_tagged(root, monkeypatch):
    tty(monkeypatch, True)
    calls = fake_run(monkeypatch)
    monkeypatch.setattr(release_cli.release_version, "released", lambda *a, **k: True)
    assert release_cli.main(["run", "--yes"]) == 0
    assert calls["plan"].version == "1.2.4"


def _notes(root, text="# v1.2.3\n- a\n"):
    (root / "docs/releases").mkdir(parents=True, exist_ok=True)
    path = root / "docs/releases/v1.2.3.md"
    path.write_text(text)
    return path


def test_notes_prompt_shows_summary_forty_lines_and_choices(root, monkeypatch, capsys):
    path = _notes(root, "\n".join(f"line {i}" for i in range(60)) + "\n")
    prompts = []
    monkeypatch.setattr("builtins.input", lambda prompt: prompts.append(prompt) or "a")
    confirm_notes = release_cli._confirmers(SimpleNamespace(yes=False))[1]
    checked = release_notes.Checked(path.read_text(encoding="utf-8"), "claude", "codex", (), path.read_text(encoding="utf-8"),
                                    False, "Written by claude, checked by codex.")
    assert confirm_notes(path, checked) is True
    out = capsys.readouterr().out
    assert "Written by claude, checked by codex." in out
    assert "line 39" in out and "line 40" not in out
    assert prompts == ["[a]pprove, [e]dit, [c]ommit list, [s]top: "]


def test_notes_prompt_edit_shows_again_and_no_stops(root, monkeypatch, capsys):
    path = _notes(root)
    edited = []
    monkeypatch.setattr(release_cli, "_edit", lambda p: edited.append(p))
    answers = iter(["e", "s"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    confirm_notes = release_cli._confirmers(SimpleNamespace(yes=False))[1]
    assert confirm_notes(path) is False
    assert edited == [path] and capsys.readouterr().out.count("# v1.2.3") == 2


def test_notes_prompt_can_replace_text_with_commit_list(root, monkeypatch):
    path = _notes(root, "agent text\n")
    monkeypatch.setattr(release_cli, "_fallback_notes", lambda p: "# v1.2.3\n\n- commit\n")
    answers = iter(["c", "a"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    assert release_cli._confirmers(SimpleNamespace(yes=False))[1](path) is True
    assert path.read_text(encoding="utf-8") == "# v1.2.3\n\n- commit\n"


def test_edited_notes_with_problem_offer_both_choices(root, monkeypatch, capsys):
    path = _notes(root, "# v1.2.3\n\n- Fixed it\n")
    prompts = []

    def edit(p):
        p.write_text("# v1.2.3\n\n- I fixed it\n")

    answers = iter(["e", "a", "r"])
    monkeypatch.setattr(release_cli, "_edit", edit)
    monkeypatch.setattr("builtins.input", lambda prompt: prompts.append(prompt) or next(answers))
    assert release_cli._confirmers(SimpleNamespace(yes=False))[1](path) is True
    assert "I fixed it" not in path.read_text(encoding="utf-8")
    assert "line 3: first person" in capsys.readouterr().out
    assert any("[a]pprove anyway" in prompt and "[r]emove these lines" in prompt
               for prompt in prompts)


def test_yes_skips_the_notes_question(root, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt: 1 / 0)
    assert release_cli._confirmers(SimpleNamespace(yes=True))[1](_notes(root)) is True


def test_bump_with_unreleased_notes_asks_and_defaults_to_yes(root, monkeypatch):
    tty(monkeypatch, True)
    calls = fake_run(monkeypatch)
    _notes(root)
    monkeypatch.setattr(release_cli.release_version, "released", lambda *a, **k: False)
    asked = []
    monkeypatch.setattr("builtins.input", lambda prompt: asked.append(prompt) or "")
    assert release_cli.main(["run", "--bump", "minor"]) == 0
    assert asked == ["v1.2.3 has notes and was never released. Release v1.2.3 instead? [Y/n] "]
    assert calls["plan"].version == "1.2.3"


def test_bump_keeps_the_bump_when_answered_no_or_no_notes(root, monkeypatch):
    tty(monkeypatch, True)
    calls = fake_run(monkeypatch)
    monkeypatch.setattr(release_cli.release_version, "released", lambda *a, **k: False)
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    assert release_cli.main(["run", "--bump", "minor"]) == 0  # no notes file: no question
    assert calls["plan"].version == "1.3.0"
    _notes(root)
    assert release_cli.main(["run", "--bump", "minor", "--mode", "auto"]) == 0
    assert calls["plan"].version == "1.3.0"


# --- why and rerun -------------------------------------------------------------


def _stopped(root, cause="no-runner"):
    from whyline.release.ci_failure import Failure

    failure = Failure(cause=cause, run_id="77", job="test (macos)", workflow="ci", attempt=1)
    release_state.save(root, release_state.State(
        version="1.2.4", step_ids=["ready"], mode="auto", failed_id="ready",
        failure=failure.to_dict()))
    return failure


def test_why_prints_the_failure_text(root, capsys):
    failure = _stopped(root)
    assert release_cli.main(["why"]) == 0
    assert capsys.readouterr().out.strip() == failure.text()


def test_why_without_a_stopped_release(root, capsys):
    assert release_cli.main(["why"]) == 0
    assert "The release isn't stopped" in capsys.readouterr().out


def test_rerun_without_a_failure(root, capsys):
    assert release_cli.main(["rerun", "--yes"]) == 1
    assert "Nothing to rerun" in capsys.readouterr().err


@pytest.mark.parametrize("cause,asked", [("tests", True), ("no-runner", False)])
def test_rerun_asks_only_for_tests(root, monkeypatch, cause, asked):
    _stopped(root, cause)
    tty(monkeypatch, True)
    questions = []
    monkeypatch.setattr("builtins.input", lambda q="": questions.append(q) or "y")
    monkeypatch.setattr(engine, "rerun_and_resume",
                        lambda r, steps, **kw: engine.Result(engine.DONE, "The release finished."))
    assert release_cli.main(["rerun"]) == 0
    assert bool(questions) is asked
    if asked:
        assert "Rerunning won't fix a real failure" in questions[0]


def test_rerun_declined_does_nothing(root, monkeypatch):
    _stopped(root, "tests")
    tty(monkeypatch, True)
    monkeypatch.setattr("builtins.input", lambda q="": "n")
    monkeypatch.setattr(engine, "rerun_and_resume",
                        lambda *a, **k: pytest.fail("must not rerun"))
    assert release_cli.main(["rerun"]) == 1


def test_ask_prints_the_answer(root, monkeypatch, capsys):
    from whyline.release import ci_failure

    failure = ci_failure.Failure(cause="tests", run_id="7", job="test")
    release_state.save(root, release_state.State(
        version="1.2.3", step_ids=["a"], failed_id="a", failure=failure.to_dict()))
    seen = []
    monkeypatch.setattr(release_plan, "default_ask_agent", lambda r, **kw: lambda p: seen.append(p) or
                        "<answer>Fix it.</answer>\nNEEDS_CODE_FIX: yes")
    monkeypatch.setattr(release_ready, "default_run",
                        lambda args, cwd=None, **kw: SimpleNamespace(returncode=1, stdout="", stderr=""))
    assert release_cli.main(["ask"]) == 0
    assert "Fix it." in capsys.readouterr().out
    assert seen


def test_ask_without_a_stopped_release(root, capsys):
    assert release_cli.main(["ask"]) == 1
    assert "isn't stopped" in capsys.readouterr().err


def test_settings_prints_and_saves_on_no_runner(root, capsys):
    from whyline.release import config as release_config

    assert release_cli.main(["settings"]) == 0
    assert "release.on_no_runner = ask" in capsys.readouterr().out
    assert release_cli.main(["settings", "--on-no-runner", "rerun once"]) == 0
    assert release_config.load(root).on_no_runner == "rerun once"
    assert release_cli.main(["settings", "--on-no-runner", "off"]) == 0
    assert release_config.load(root).on_no_runner == "off"
    assert release_cli.main(["settings"]) == 0
    assert "release.on_no_runner = off" in capsys.readouterr().out


def test_notes_review_settings_save_through_config_save(root, monkeypatch):
    saved = []
    real_save = release_cli.release_config.save
    monkeypatch.setattr(release_cli.release_config, "save",
                        lambda r, cfg: saved.append(cfg) or real_save(r, cfg))
    assert release_cli.main(["settings", "notes-review", "off"]) == 0
    assert release_cli.main(["settings", "notes-reviewer", "codex"]) == 0
    assert release_cli.main(["settings", "notes-reviewer", "any"]) == 0
    assert [cfg.notes_review for cfg in saved] == [False, False, False]
    assert [cfg.notes_reviewer for cfg in saved] == ["", "codex", ""]


def test_notes_check_exit_codes_and_prints_problems(root, capsys):
    clean = _notes(root, "# v1.2.3\n\n- Fixed a bug\n")
    assert release_cli.main(["notes", "--check", str(clean)]) == 0
    clean.write_text("# v1.2.3\n\n- I fixed a bug\n")
    assert release_cli.main(["notes", "--check", str(clean)]) == 1
    assert "line 3: first person" in capsys.readouterr().out


@pytest.mark.parametrize("verb", ["resume", "rerun"])
def test_confirm_via_parses_and_defaults_to_terminal(verb):
    parser = release_cli.build_parser()
    assert parser.parse_args([verb]).confirm_via == "terminal"
    assert parser.parse_args([verb, "--confirm-via", "telegram"]).confirm_via == "telegram"
    with pytest.raises(SystemExit):
        parser.parse_args([verb, "--confirm-via", "email"])


@pytest.mark.parametrize("verb", ["resume", "rerun"])
def test_confirm_via_is_hidden_from_help(verb, capsys):
    with pytest.raises(SystemExit):
        release_cli.build_parser().parse_args([verb, "--help"])
    assert "confirm-via" not in capsys.readouterr().out


@pytest.mark.parametrize("head,bring", [("feature", True), ("main", False)])
def test_release_stage_runs_every_step(root, monkeypatch, head, bring):
    tty(monkeypatch, False)
    cfg = ReleaseConfig()
    ids = []
    real_out = release_plan.source_mod._out

    def fake_out(r, run, *args):
        return head if "--abbrev-ref" in args else real_out(r, run, *args)

    def run(r, plan, **kwargs):
        ids.append([s.id for s in plan.steps])
        assert kwargs["mode"] == "auto"
        return engine.Result(engine.DONE, "The release finished.")

    monkeypatch.setattr(release_plan.source_mod, "_out", fake_out)
    monkeypatch.setattr(release_cli.release_config, "load", lambda r: cfg)
    monkeypatch.setattr(engine, "run", run)
    assert release_cli.run_auto(root, cfg, bump="patch", say=print).status == engine.DONE
    assert release_cli.main(["run", "--mode", "auto", "--yes"]) == 0
    assert ids[0] == ids[1] and ids[0]
    assert ("bring-in-main" in ids[0]) is bring


def test_a_cli_plan_has_the_same_target_steps_as_the_console(tmp_path):
    """`whyline release resume` refused a console-started release on 2026-12-07: the
    console imports the target modules, the CLI did not, so its plan had no pypi or
    verify step. Run in a fresh interpreter so no earlier import registers them."""
    import subprocess
    import sys

    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "1.2.3"\n')
    script = (
        "from pathlib import Path\n"
        "from whyline.release import cli, plan\n"
        "from whyline.release.config import ReleaseConfig, Targets\n"
        "cfg = ReleaseConfig(targets=Targets(pypi=True))\n"
        f"built = plan.build(Path({str(tmp_path)!r}), cfg, '1.2.4')\n"
        "print(' '.join(s.id for s in built.steps))\n"
    )
    out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    ids = out.stdout.split()
    assert "pypi" in ids and "verify" in ids, ids


def _lines(*not_done):
    from whyline.sdlc import done

    lines = [done.Line("documents", "Documents", done.DONE, "ok")]
    for key, label in not_done:
        lines.append(done.Line(key, label, done.NOT_DONE, f"{label} is open."))
    return lines


def test_done_text_counts_the_items_and_lists_them():
    text = release_plan.done_text(_lines(("criteria", "Criteria"), ("raaid", "RAAID")))
    assert text.splitlines() == [
        "2 items aren't done:", "- Criteria: Criteria is open.", "- RAAID: RAAID is open."]
    assert release_plan.done_text(_lines()) == "Done"
    assert release_plan.done_text(None) == ""


@pytest.mark.parametrize("mode", ["ask", "step"])
def test_checklist_never_blocks_release(root, monkeypatch, capsys, mode):
    tty(monkeypatch, True)
    calls = fake_run(monkeypatch)
    monkeypatch.setattr(release_plan, "done_checklist",
                        lambda r, **k: _lines(("criteria", "Criteria"), ("raaid", "RAAID")))
    assert release_cli.main(["run", "--mode", mode]) == 0
    out = capsys.readouterr().out
    assert "2 items aren't done:" in out and "- Criteria: Criteria is open." in out
    questions = []

    def answer(prompt):
        questions.append(prompt)
        return "y"

    monkeypatch.setattr("builtins.input", answer)
    step = engine.Step("push", "Push", True, lambda: False, lambda c: None)
    assert calls["confirm"](step) is True  # Release anyway
    assert "Release anyway?" in questions[0]
    assert calls["confirm"](step) is True
    assert "Release anyway?" not in questions[1]
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    assert calls["confirm"](step) is False  # Stop pauses, it does not fail


def test_checklist_never_blocks_a_yes_run(root, monkeypatch, capsys):
    calls = fake_run(monkeypatch)
    monkeypatch.setattr(release_plan, "done_checklist", lambda r, **k: _lines(("criteria", "Criteria")))
    assert release_cli.main(["run", "--yes"]) == 0
    assert "1 item isn't done:" in capsys.readouterr().out
    assert calls["confirm"](None) is True


def test_checklist_never_blocks_release_in_auto(root, monkeypatch):
    ran, said = [], []
    monkeypatch.setattr(
        release_plan.github, "build_steps",
        lambda *a, **k: [engine.Step("push", "Push", True, lambda: False, lambda c: ran.append("push"))])
    built = release_plan.build(
        root, ReleaseConfig(mode="auto"), "1.2.4", say=said.append,
        done_lines=_lines(("criteria", "Criteria"), ("raaid", "RAAID")))
    push = next(s for s in built.steps if s.id == "push")
    push.run(threading.Event())
    assert ran == ["push"]  # the release goes on
    assert said and said[0].startswith("2 items aren't done:")


def test_a_hand_plan_shows_no_checklist_and_asks_as_before(root, monkeypatch, capsys):
    tty(monkeypatch, True)
    calls = fake_run(monkeypatch)
    assert release_plan.done_checklist(root) is None
    assert release_cli.main(["run"]) == 0
    assert "aren't done" not in capsys.readouterr().out
    questions = []
    monkeypatch.setattr("builtins.input", lambda prompt: questions.append(prompt) or "y")
    step = engine.Step("push", "Push", True, lambda: False, lambda c: None)
    assert calls["confirm"](step) is True
    assert questions == ["Push? [y/N] "]
    plain = release_plan.build(root, ReleaseConfig(), "1.2.4")
    assert [s.id for s in plain.steps] == [s.id for s in release_plan.build(
        root, ReleaseConfig(), "1.2.4", done_lines=None).steps]


def _sample_rehearsal(*, ok: bool = True):
    from whyline.release import rehearse

    if not ok:
        return rehearse.Rehearsal(
            ok=False,
            stopped_at="Push",
            failed=rehearse.FailedStep(title="Checks", reason="pytest exited 1"),
            version="2.0.0",
            commits=("feat: add thing",),
            notes=rehearse.RehearsalNotes(),
            checks=(rehearse.CheckResult("pytest", False, "1 failed"),),
            security=rehearse.SecurityCounts(),
            artifacts=(),
            would=(),
        )
    return rehearse.Rehearsal(
        ok=True,
        stopped_at="Push",
        failed=None,
        version="2.0.0",
        commits=("feat: add thing", "fix: bug [1]"),
        notes=rehearse.RehearsalNotes(text="## v2.0.0\n- Added thing", summary="1 feature, 1 fix"),
        checks=(rehearse.CheckResult("pytest -q", True, "ok"),),
        security=rehearse.SecurityCounts(blocking=0, warning=1, total=2, high=0, medium=1, low=1),
        artifacts=(rehearse.ArtifactInfo("pkg-2.0.0.whl", 4096, 12),),
        would=("Push 2 commits to origin/main", "Tag v2.0.0"),
    )


def test_run_rehearse_ok_prints_sections_in_order_and_exits_0(root, monkeypatch, capsys):
    from whyline.release import rehearse

    seen = {}

    def fake_rehearse(repo_root, cfg, version, **kwargs):
        seen["root"] = repo_root
        seen["version"] = version
        return _sample_rehearsal(ok=True)

    monkeypatch.setattr(rehearse, "run", fake_rehearse)
    assert release_cli.main(["run", "--rehearse", "--version", "2.0.0"]) == 0
    assert seen["version"] == "2.0.0"
    out = capsys.readouterr().out
    assert "Would do:" in out
    assert "Push 2 commits to origin/main" in out
    assert "Version: v2.0.0" in out
    assert "feat: add thing" in out
    assert "Summary: 1 feature, 1 fix" in out
    assert "## v2.0.0" in out
    assert "✓ pytest -q" in out
    assert "blocking: 0, warning: 1, total: 2" in out
    assert "pkg-2.0.0.whl (4096 bytes, 12 files)" in out
    assert out.index("Would do:") < out.index("Version: v2.0.0") < out.index("Commits")
    assert out.index("Commits") < out.index("Notes:") < out.index("Checks:")
    assert out.index("Checks:") < out.index("Security:") < out.index("Artifacts:")


def test_run_rehearse_failure_prints_step_and_reason_and_exits_1(root, monkeypatch, capsys):
    from whyline.release import rehearse

    monkeypatch.setattr(rehearse, "run", lambda *a, **k: _sample_rehearsal(ok=False))
    assert release_cli.main(["run", "--rehearse", "--version", "2.0.0"]) == 1
    out = capsys.readouterr().out
    assert "Rehearsal failed at Checks" in out
    assert "pytest exited 1" in out


def _sample_recover_status(*, github_exists: bool = True):
    from whyline.release import recover

    return recover.Status(
        version="1.2.3",
        github=recover.GitHubStatus(
            exists=github_exists,
            prerelease=False,
            has_notice=False,
            url="https://github.com/org/repo/releases/tag/v1.2.3" if github_exists else "",
        ),
        pypi=recover.PyPIStatus(configured=True, name="demo-pkg", exists=True, yanked=False),
        npm=recover.NpmStatus(configured=True, name="demo-pkg", exists=True, deprecated=False),
    )


def test_recover_prints_status(root, monkeypatch, capsys):
    from whyline.release import recover

    monkeypatch.setattr(recover, "status", lambda *a, **k: _sample_recover_status())
    assert release_cli.main(["recover", "1.2.3"]) == 0
    out = capsys.readouterr().out
    assert "Release v1.2.3" in out
    assert "GitHub: published" in out
    assert "PyPI (demo-pkg): published" in out
    assert "npm (demo-pkg): published" in out


def test_recover_actions_ask_first(root, monkeypatch, capsys):
    from whyline.release import recover
    from whyline.release.targets import npm as npm_target
    from whyline.release.targets import pypi as pypi_target

    called = []
    monkeypatch.setattr(release_cli, "_interactive", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _prompt: "n")
    monkeypatch.setattr(recover, "warn", lambda *a, **k: called.append("warn") or "ok")
    monkeypatch.setattr(recover, "wait_yanked", lambda *a, **k: called.append("yank") or True)
    monkeypatch.setattr(recover, "deprecate_npm", lambda *a, **k: called.append("npm") or "ok")
    monkeypatch.setattr(
        recover,
        "patch_base",
        lambda *a, **k: recover.PatchBase(
            version="1.2.3",
            bad_tag="v1.2.3",
            previous_tag="v1.2.2",
            branch_contains_bad_tag=True,
            next_patch="1.2.4",
            notes_hint="Fixes a problem in v1.2.3: ",
        ),
    )
    monkeypatch.setattr(pypi_target, "project_name", lambda _root: "demo-pkg")
    monkeypatch.setattr(npm_target, "package_info", lambda _root: ("demo-pkg", False))
    monkeypatch.setattr(release_cli, "_run", lambda *a, **k: called.append("patch") or 0)

    assert release_cli.main(["recover", "1.2.3", "--warn", "broken"]) == 1
    assert release_cli.main(["recover", "1.2.3", "--yank", "broken"]) == 1
    assert release_cli.main(["recover", "1.2.3", "--deprecate", "broken"]) == 1
    assert release_cli.main(["recover", "1.2.3", "--patch"]) == 1
    assert called == []


def test_recover_cli_actions_call_functions_with_yes(root, monkeypatch, capsys):
    from whyline.release import recover
    from whyline.release.targets import npm as npm_target
    from whyline.release.targets import pypi as pypi_target

    calls: list[tuple] = []
    monkeypatch.setattr(
        recover,
        "warn",
        lambda r, v, reason, prerelease=False, cfg=None: calls.append(
            ("warn", v, reason, prerelease)
        ) or f"Warned v{v}",
    )
    monkeypatch.setattr(
        recover,
        "yank_steps",
        lambda name, v, reason: recover.Steps(
            name=name,
            version=v,
            reason=reason,
            url=f"https://pypi.org/manage/project/{name}/release/{v}/",
            steps=("Open page", "Click Yank"),
        ),
    )
    monkeypatch.setattr(
        recover,
        "wait_yanked",
        lambda name, v, **kw: calls.append(("wait_yanked", name, v, kw.get("reason"))) or True,
    )
    monkeypatch.setattr(
        recover,
        "deprecate_npm",
        lambda name, v, reason, **kw: calls.append(("deprecate_npm", name, v, reason))
        or f"Deprecated {name}@{v}",
    )
    monkeypatch.setattr(
        recover,
        "patch_base",
        lambda r, v: recover.PatchBase(
            version=v,
            bad_tag=f"v{v}",
            previous_tag="v1.2.2",
            branch_contains_bad_tag=True,
            next_patch="1.2.4",
            notes_hint=f"Fixes a problem in v{v}: ",
        ),
    )
    monkeypatch.setattr(pypi_target, "project_name", lambda _root: "demo-pkg")
    monkeypatch.setattr(npm_target, "package_info", lambda _root: ("demo-pkg", False))
    monkeypatch.setattr(
        release_cli,
        "_run",
        lambda args, r, cfg: calls.append(("patch", args.version)) or 0,
    )

    assert release_cli.main(["recover", "1.2.3", "--warn", "bad", "--prerelease", "--yes"]) == 0
    assert release_cli.main(["recover", "1.2.3", "--yank", "bad", "--yes"]) == 0
    out_yank = capsys.readouterr().out
    assert "Waiting for PyPI to show it as yanked…" in out_yank
    assert release_cli.main(["recover", "1.2.3", "--deprecate", "bad", "--yes"]) == 0
    assert release_cli.main(["recover", "1.2.3", "--patch", "--yes"]) == 0

    assert calls == [
        ("warn", "1.2.3", "bad", True),
        ("wait_yanked", "demo-pkg", "1.2.3", "bad"),
        ("deprecate_npm", "demo-pkg", "1.2.3", "bad"),
        ("patch", "1.2.4"),
    ]


def test_settings_checks_suggest_and_add(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(release_cli, "_root", lambda: tmp_path)
    (tmp_path / "ruff.toml").write_text("line-length = 100\n", encoding="utf-8")
    (tmp_path / "tsconfig.json").write_text("{}\n", encoding="utf-8")

    assert release_cli.main(["settings", "checks", "suggest"]) == 0
    out = capsys.readouterr().out
    assert "ruff: uv run ruff check ." in out
    assert "tsc: npx tsc --noEmit" in out

    assert release_cli.main(["settings", "checks", "add", "uv run ruff check ."]) == 0
    assert "Added to checks" in capsys.readouterr().out
    assert release_cli.main(["settings", "checks", "add", "npx tsc --noEmit", "--warn"]) == 0
    assert "Added to warn_checks" in capsys.readouterr().out

    from whyline.release import config as release_config

    cfg = release_config.load(tmp_path)
    assert cfg.checks == ("uv run ruff check .",)
    assert cfg.warn_checks == ("npx tsc --noEmit",)

    # Already configured checks are no longer suggested
    assert release_cli.main(["settings", "checks", "suggest"]) == 0
    assert "No checks to suggest." in capsys.readouterr().out
