"""What the release-hardening parts do together, on real git repositories.

Their own tests use fakes for the neighbouring part, which is how a rehearsal that ran no
step, and settings the next save dropped, once passed every test.
"""

from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from whyline.release import config as release_config
from whyline.release import engine, notes, ready, record, recover, rehearse, workflows
from whyline.release import plan as release_plan
from whyline.release.config import ReleaseConfig, Targets
from whyline.release.engine import Plan, Step
from whyline.release.targets.pypi import PyPITarget, template_text
from whyline.security import code
from whyline.security import settings as st


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout.strip()


def commit(repo: Path, name: str, text: str, message: str) -> None:
    (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "-m", message)


@pytest.fixture
def repo(tmp_path):
    """A clone on relay/x: one commit ahead of origin/main, and one behind it."""
    git(tmp_path, "init", "--bare", "-b", "main", "origin.git")
    git(tmp_path, "clone", "origin.git", "repo")
    root = tmp_path / "repo"
    git(root, "checkout", "-B", "main")
    for key, value in (("user.name", "T"), ("user.email", "t@example.com"),
                       ("core.hooksPath", str(tmp_path / "no-hooks"))):
        git(root, "config", key, value)
    commit(root, "pyproject.toml", '[project]\nname = "demo"\nversion = "0.1.0"\n', "first")
    git(root, "tag", "v0.1.0")
    git(root, "push", "origin", "main", "--tags")
    git(root, "checkout", "-b", "relay/x")
    commit(root, "app.py", "def go(text):\n    return eval(text)\n", "feat: go")
    git(root, "checkout", "main")
    commit(root, "other.py", "x = 1\n", "feat: other")
    git(root, "push", "origin", "main")
    git(root, "checkout", "relay/x")
    return root


def fake_run(args, **kwargs):
    if args[0] == "gh":
        return ready.Result(0)
    if args[:3] == ["git", "remote", "get-url"]:
        return ready.Result(0, "https://github.com/x/y.git")
    return ready.default_run(args, **kwargs)


def config(**changes) -> ReleaseConfig:
    base = ReleaseConfig(checks=("echo checked",), notes_review=False,
                         security=st.SecuritySettings(contents="off", history_scanned="x"))
    return replace(base, **changes)


def rehearsed(repo, cfg) -> rehearse.Rehearsal:
    return rehearse.run(repo, cfg, "0.1.1", run=fake_run,
                        fetch=lambda root, branch: git(root, "fetch", "origin", branch),
                        ask_agent=lambda _p: "<notes>\n## New\n- Go\n</notes>")


def test_rehearse_with_the_default_settings_runs_the_steps(repo):
    assert config().bring_in_main  # the default, and what once stopped it at step one
    before = git(repo, "for-each-ref"), git(repo, "status", "--porcelain")
    result = rehearsed(repo, config())
    assert result.ok, result.failed
    assert result.stopped_at == "Push to main"
    assert [c.command for c in result.checks] == ["echo checked"]
    assert result.would[:2] == ("Bring in 1 commit from main", "Push 3 commits to origin/main")
    # the scan's own findings, not zeros: eval() in app.py
    assert (result.security.high, result.security.warning, result.security.blocking) == (1, 1, 0)
    assert "- Go" in result.notes.text
    assert before == (git(repo, "for-each-ref"), git(repo, "status", "--porcelain"))


def test_rehearse_reports_a_conflict_with_main(repo):
    commit(repo, "other.py", "x = 2\n", "feat: mine")
    result = rehearsed(repo, config())
    assert not result.ok
    assert result.failed.title == "Bring in main" and "other.py" in result.failed.reason
    assert len(git(repo, "worktree", "list").splitlines()) == 1


def test_security_settings_survive_every_save(tmp_path):
    release_config.save(tmp_path, ReleaseConfig(security=st.SecuritySettings(pre_commit=False)))
    st.set_level(tmp_path, "code", "block-high")
    st.set_licences(tmp_path, "off")
    st.set_audit_scope(tmp_path, "full")
    cfg = release_config.load(tmp_path)
    release_config.save(tmp_path, replace(cfg, mode="auto",
                                          security=replace(cfg.security, flag_licences=("GPL",))))
    kept = release_config.load(tmp_path).security
    assert (kept.code, kept.licences, kept.audit_scope) == ("block-high", "off", "full")
    assert kept.flag_licences == ("GPL",)


def test_a_security_table_from_before_keeps_the_hook_and_audit_off():
    old = st.parse({"secrets": "block"})
    assert (old.pre_commit, old.audit) == (False, "off")
    assert st.parse({}).pre_commit is True


def test_code_check_goes_on_after_a_file_with_a_null_byte(tmp_path):
    (tmp_path / "bad.py").write_bytes(b"x = 1\x00\n")
    (tmp_path / "ok.py").write_text("eval(x)\n", encoding="utf-8")
    found = code.check(tmp_path, ["bad.py", "ok.py"])
    assert [f.rule for f in found] == ["unparsed", "eval-exec"]


def test_the_record_says_who_confirmed_and_what_ran(repo):
    cfg = config(checks=("echo one", "exit 3"))
    steps = {s.id: s for s in release_plan.build(
        repo, cfg, "0.1.1", run=fake_run, ask_agent=lambda _p: "").steps}
    release = [replace(steps["checks"]),
               Step("push", "Push", True, lambda: False, lambda cancel: None)]
    result = engine.run(repo, Plan("0.1.1", release), confirm_source="console")
    assert result.status == engine.FAILED
    kept = record.load_working(repo)
    assert [(c.command, c.exit_code) for c in kept.checks] == [("echo one", 0), ("exit 3", 3)]
    release[0] = replace(release[0], run=lambda cancel: None)
    engine.resume(repo, {s.id: s for s in release}, version="0.1.1", confirm_source="console")
    kept = record.load_working(repo)
    assert {s.id: s.confirmed_by for s in kept.steps} == {"checks": "", "push": "console"}
    # Ready run by the console after the release does not change its record.
    assert record.update(repo, notes="later") is None


def test_ready_puts_the_scan_counts_in_the_record(repo):
    record.start(repo, "0.1.1")
    ready._security(repo, config(), "0.1.1", fake_run)
    assert record.load_working(repo).security.counts["code"] == {"high": 1}


def test_the_record_has_the_files_pypi_serves(repo):
    record.start(repo, "0.1.0")
    file = {"filename": "demo-0.1.0.tar.gz", "size": 9, "digests": {"sha256": "ab" * 32}}
    target = PyPITarget(get=lambda url: (200, {"urls": [file]}) if url.endswith("/json") else 200)
    assert target.verify(repo, config(), "0.1.0", run=fake_run, fetch=None) == (True, "")
    assert record.load_working(repo).artifacts == (
        record.ArtifactRecord("demo-0.1.0.tar.gz", 9, "ab" * 32),)


def test_a_verify_warning_is_said(repo, monkeypatch):
    class Target:
        key, title = "pypi", "PyPI"
        def steps(self, *a, **k): return []
        def verify(self, *a, **k): return True, "Warning: missing attestations"
    monkeypatch.setattr(release_plan.targets, "enabled", lambda cfg: [Target()])
    said = []
    plan = release_plan.build(repo, config(targets=Targets(pypi=True)), "0.1.1",
                              run=fake_run, say=said.append)
    next(s for s in plan.steps if s.id == "verify").run(engine.threading.Event())
    assert said == ["Warning: missing attestations"]


def test_recovery_leaves_the_checkout_ready_for_the_fix(repo):
    def run(args, **kwargs):
        if args[0] == "whyline":
            (repo / ".whyline").mkdir(exist_ok=True)
            (repo / ".whyline" / "decisions.md").write_text("noted\n", encoding="utf-8")
            return ready.Result(0)
        return ready.Result(0, '{"body": "Notes"}') if args[0] == "gh" else fake_run(args, **kwargs)

    recover.warn(repo, "0.1.0", "crashes\non start", run=run, cfg=config())
    assert record.load(repo, config(), "0.1.0").recovery[0].action == "warn"
    assert git(repo, "status", "--porcelain")
    assert ready._clean(repo, config(), "0.1.1", fake_run).ok
    (repo / "mine.txt").write_text("x", encoding="utf-8")
    assert not ready._clean(repo, config(), "0.1.1", fake_run).ok


def test_the_first_line_goes_under_a_title():
    assert notes.with_hint("# v2\n\n- a\n", "Fixes x.") == "# v2\n\nFixes x.\n\n- a\n"


def test_a_reason_on_two_lines_is_replaced_whole():
    once = recover.apply_notice("Notes\n", "crashes\non start")
    assert recover.apply_notice(once, "bad") == "> **Do not use this version.** bad\n\nNotes\n"


def test_the_fix_release_notes_open_with_what_it_fixes(repo):
    notes.save_hint(repo, "0.1.1", recover.patch_notes_hint("0.1.0", "crashes"))
    assert notes.take_hint(repo, "0.1.2") == ""
    steps = {s.id: s for s in release_plan.build(
        repo, config(mode="auto"), "0.1.1", run=fake_run,
        ask_agent=lambda _p: "<notes>\n## Fixed\n- Go\n</notes>", say=lambda _t: None).steps}
    steps["notes"].run(engine.threading.Event())
    text = (repo / "docs/releases/v0.1.1.md").read_text(encoding="utf-8")
    assert text.startswith("Fixes a problem in v0.1.0: crashes\n\n## Fixed")
    assert notes.take_hint(repo, "0.1.1") == ""


JOB = """on:
  push:
    tags: ["v*"]
{top}jobs:
  pub:
    runs-on: ubuntu-latest
{perms}    steps:
    - uses: actions/checkout@v4
    - run: uv publish
"""


def patched(tmp_path, text):
    folder = tmp_path / ".github" / "workflows"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "publish.yml").write_text(text, encoding="utf-8")
    return workflows.plan_attestations(tmp_path)


@pytest.mark.parametrize("perms", ["", "    permissions:\n      contents: read\n"])
def test_the_added_steps_get_the_permissions_they_need(tmp_path, perms):
    plan = patched(tmp_path, JOB.format(top="", perms=perms))
    assert plan.can_apply
    for scope in ("id-token", "contents", "attestations"):
        assert plan.after.count(f"      {scope}: write\n") == 1
    assert "contents: read" not in plan.after
    # items sit at the indent of `steps:` in this file, and stay after the publish
    assert plan.after.index("uv publish") < plan.after.index("\n    - uses: actions/attest")
    assert "pipx run whyline release sbom" in plan.after


@pytest.mark.parametrize("text", [
    JOB.format(top="", perms="    permissions: write-all\n"),
    JOB.format(top="permissions:\n  packages: write\n", perms=""),
    JOB.format(top="", perms="").replace("actions/checkout@v4", "actions/download-artifact@v4"),
])
def test_a_job_that_cannot_be_extended_safely_gets_the_lines_by_hand(tmp_path, text):
    assert not patched(tmp_path, text).can_apply


def test_the_template_can_upload_and_is_pinned():
    text = template_text()
    assert "contents: write" in text and "pipx run whyline release sbom" in text
    uses = [line for line in text.splitlines() if "uses:" in line]
    assert uses and all(len(line.split("@")[1].split()[0]) == 40 for line in uses)


def test_dependabot_entries_go_inside_updates(tmp_path):
    path = tmp_path / ".github" / "dependabot.yml"
    path.parent.mkdir()
    path.write_text('version: 2\nupdates:\n- package-ecosystem: "npm"\n  directory: "/"\n'
                    "registries:\n  mine:\n    type: x\n", encoding="utf-8")
    workflows.apply_dependabot(tmp_path)
    text = path.read_text(encoding="utf-8")
    assert '\n- package-ecosystem: "github-actions"\n  directory: "/"\n' in text
    assert text.index("github-actions") < text.index("registries:")


def test_pin_says_what_github_could_not_answer(tmp_path, monkeypatch, capsys):
    from whyline.release import cli

    patched(tmp_path, JOB.format(top="", perms=""))
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli.release_ready, "default_run", lambda *a, **k: ready.Result(1))
    assert cli.main(["setup", "workflows", "--pin", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "Couldn't check actions/checkout@v4 on GitHub" in out and "Nothing to pin" not in out


def test_the_record_can_be_turned_off_from_the_terminal(tmp_path, monkeypatch):
    from whyline.release import cli

    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    assert cli.main(["settings", "record", "off"]) == 0
    assert release_config.load(tmp_path).record is False


@pytest.mark.asyncio
async def test_the_console_saves_the_record_and_code_settings(tmp_path):
    pytest.importorskip("textual")
    from textual.app import App
    from textual.widgets import Checkbox, Select

    from whyline.console.release_screens import ReleaseScreen

    app = App()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = ReleaseScreen(tmp_path, start_release=lambda _c: None, config=ReleaseConfig(),
                               current_version="1.0.0", released=lambda _v: True,
                               steps=lambda _v: [], source_text=lambda: "",
                               recent_releases=lambda: [])
        app.push_screen(screen)
        await pilot.pause()
        screen.query_one("#rs-record", Checkbox).value = False
        screen.query_one("#rs-sec-code", Select).value = "off"
        await pilot.pause()
        screen._save_setup()
    saved = release_config.load(tmp_path)
    assert (saved.record, saved.security.code) == (False, "off")
