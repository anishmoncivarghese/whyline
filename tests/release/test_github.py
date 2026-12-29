import os
import json
import subprocess
import threading
from types import SimpleNamespace

import pytest

from whyline.release import config as release_config
from whyline.release import github
from whyline.release.config import ReleaseConfig
from whyline.release.github import StepError

EVENT = threading.Event()


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    origin = tmp_path / "origin.git"
    root = tmp_path / "work"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(origin)], check=True,
                   capture_output=True)
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "T")
    git(root, "remote", "add", "origin", str(origin))
    (root / "a.txt").write_text("1")
    git(root, "add", ".")
    git(root, "commit", "-m", "first")
    git(root, "push", "origin", "main")
    return root


class FakeGh:
    """Real git, faked gh."""

    def __init__(self, runs=None, release_exists=False):
        self.runs = runs if runs is not None else []
        self.release_exists = release_exists
        self.calls = []

    def __call__(self, args, cwd=None, **kw):
        if args[0] == "gh":
            self.calls.append(args)
            if args[1:3] == ["run", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps(self.runs), stderr="")
            if args[1:3] == ["release", "view"]:
                return SimpleNamespace(returncode=0 if self.release_exists else 1,
                                       stdout="", stderr="not found")
            if args[1:3] == ["release", "create"]:
                self.release_exists = True
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            if args[1:3] == ["pr", "create"]:
                return SimpleNamespace(returncode=0, stdout="https://x/pr/1", stderr="")
        p = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
        return SimpleNamespace(returncode=p.returncode, stdout=p.stdout, stderr=p.stderr)


def steps(root, run, cfg=None, **kw):
    out = github.build_steps(root, cfg or ReleaseConfig(), "1.2.3", run=run, **kw)
    return {s.id: s for s in out}


def test_step_order_and_irreversible(repo):
    s = steps(repo, FakeGh())
    assert list(s) == ["commit", "checks", "push", "ci", "tag", "github_release"]
    assert [k for k, v in s.items() if v.irreversible] == ["push", "tag", "github_release"]


def test_commit_adds_only_listed_paths(repo):
    (repo / "pyproject.toml").write_text("v")
    notes = repo / "notes.md"
    notes.write_text("n")
    (repo / "pend.txt").write_text("p")
    (repo / "stray.txt").write_text("s")
    release_config.add_pending(repo, "pend.txt")
    s = steps(repo, FakeGh(), changed_files=lambda: [repo / "pyproject.toml"],
              notes_path=notes)
    assert not s["commit"].done_check()
    s["commit"].run(EVENT)
    assert git(repo, "log", "-1", "--format=%s") == "chore: release v1.2.3"
    assert set(git(repo, "show", "--name-only", "--format=", "HEAD").split()) == {
        "pyproject.toml", "notes.md", "pend.txt"}
    assert "stray.txt" in git(repo, "status", "--porcelain")
    assert release_config.pending(repo) == []
    assert s["commit"].done_check()


def test_commit_is_done_when_main_was_merged_after_the_release_commit(repo):
    # 0.3.77: main was merged on top of "chore: release v0.3.77", and every
    # Resume re-ran the commit step and failed with "nothing to commit".
    (repo / "pyproject.toml").write_text("v")
    s = steps(repo, FakeGh(), changed_files=lambda: [repo / "pyproject.toml"])
    s["commit"].run(EVENT)
    (repo / "b.txt").write_text("from main")
    git(repo, "add", "b.txt")
    git(repo, "commit", "-m", "merge: bring main in")
    s = steps(repo, FakeGh(), changed_files=lambda: [repo / "pyproject.toml"])
    assert s["commit"].done_check()
    s["commit"].run(EVENT)  # and running it anyway is not an error
    assert git(repo, "log", "-1", "--format=%s") == "merge: bring main in"


def test_commit_still_runs_when_release_files_changed_after_it(repo):
    (repo / "pyproject.toml").write_text("v")
    s = steps(repo, FakeGh(), changed_files=lambda: [repo / "pyproject.toml"])
    s["commit"].run(EVENT)
    git(repo, "commit", "--allow-empty", "-m", "merge: bring main in")
    (repo / "pyproject.toml").write_text("v2")
    s = steps(repo, FakeGh(), changed_files=lambda: [repo / "pyproject.toml"])
    assert not s["commit"].done_check()
    s["commit"].run(EVENT)
    assert git(repo, "log", "-1", "--format=%s") == "chore: release v1.2.3"


@pytest.mark.parametrize("mode, moved", [("pr", True), ("direct", False)])
def test_releasing_from_main_moves_finished_plans_in_the_release_commit(
        repo, monkeypatch, mode, moved):
    # Pull request delivery skips Bring in main, which used to be the only place that did it.
    from whyline import delivery

    monkeypatch.setattr(delivery, "deliver_as", lambda *a, **k: mode)
    marker = "<!-- whyline-plan v1 | source: hand | drafted-by: claude -->\n"
    (repo / "plans").mkdir()
    (repo / "plans" / "over.plan.md").write_text(marker + "# Over\n\n- [x] OV-1: Done\n")
    (repo / "plans" / "open.plan.md").write_text(marker + "# Open\n\n- [ ] OP-1: Not yet\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "plans")
    (repo / "pyproject.toml").write_text("v")
    steps(repo, FakeGh(), changed_files=lambda: [repo / "pyproject.toml"])["commit"].run(EVENT)

    assert git(repo, "log", "-1", "--format=%s") == "chore: release v1.2.3"
    assert (repo / "plans" / "done" / "over.plan.md").exists() is moved
    assert (repo / "plans" / "open.plan.md").exists()
    assert git(repo, "status", "--porcelain") == ""


def test_commit_with_nothing_and_no_release_commit_still_fails(repo):
    s = steps(repo, FakeGh())
    assert not s["commit"].done_check()
    with pytest.raises(StepError):
        s["commit"].run(EVENT)


@pytest.mark.skipif(os.name == "nt", reason="the check uses POSIX sh syntax; Windows runs cmd.exe")
def test_checks_stream_and_fail(repo):
    seen = []
    cfg = ReleaseConfig(checks=("echo hello",))
    steps(repo, FakeGh(), cfg, on_progress=seen.append)["checks"].run(EVENT)
    assert any("hello" in t for t in seen)
    cfg = ReleaseConfig(checks=("for i in $(seq 1 30); do echo line$i; done; exit 3",))
    with pytest.raises(StepError) as exc:
        steps(repo, FakeGh(), cfg)["checks"].run(EVENT)
    text = str(exc.value)
    assert "Check failed: for i" in text and "line30" in text and "line10\n" not in text


@pytest.mark.skipif(os.name == "nt", reason="the check uses POSIX sh syntax; Windows runs cmd.exe")
def test_warn_check_failure_does_not_stop_release(repo):
    from whyline.release import record as release_record

    release_record.start(repo, "1.2.3", mode="auto")
    seen = []
    cfg = ReleaseConfig(
        checks=("echo ok-check",),
        warn_checks=("echo lint-problem; exit 2",),
    )
    result = steps(repo, FakeGh(), cfg, on_progress=seen.append)["checks"].run(EVENT)
    assert result is None
    assert any("Warning: check failed:" in line for line in seen)
    rec = release_record.load_working(repo)
    assert rec is not None
    assert any(c.command == "echo lint-problem; exit 2" and c.exit_code == 2 for c in rec.checks)


def test_push_and_done_check(repo):
    (repo / "b.txt").write_text("2")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "second")
    s = steps(repo, FakeGh())
    assert not s["push"].done_check()
    s["push"].run(EVENT)
    assert s["push"].done_check()


def test_push_refuses_diverged_origin(repo, tmp_path):
    other = tmp_path / "other"
    git(tmp_path, "clone", str(tmp_path / "origin.git"), str(other))
    git(other, "config", "user.email", "t@example.com")
    git(other, "config", "user.name", "T")
    (other / "c.txt").write_text("3")
    git(other, "add", ".")
    git(other, "commit", "-m", "remote")
    git(other, "push", "origin", "main")
    (repo / "b.txt").write_text("2")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "local")
    with pytest.raises(StepError) as exc:
        steps(repo, FakeGh())["push"].run(EVENT)
    assert str(exc.value) == "origin/main has commits this branch doesn't; merge them first"
    assert not exc.value.open_pr


@pytest.mark.parametrize("stderr", ["remote: error: GH006: Protected branch update failed",
                                    "remote: protected branch hook declined"])
def test_push_protected_branch_offers_pr(repo, stderr):
    base = FakeGh()

    def run(args, cwd=None, **kw):
        if args[:2] == ["git", "push"]:
            return SimpleNamespace(returncode=1, stdout="", stderr=stderr)
        return base(args, cwd=cwd, **kw)

    with pytest.raises(StepError) as exc:
        steps(repo, run)["push"].run(EVENT)
    assert exc.value.open_pr is True
    assert github.open_pr(repo, "main", run=base) == "https://x/pr/1"
    assert base.calls[-1] == ["gh", "pr", "create", "--fill", "--base", "main"]


def test_push_other_failure_is_not_pr(repo):
    base = FakeGh()

    def run(args, cwd=None, **kw):
        if args[:2] == ["git", "push"]:
            return SimpleNamespace(returncode=1, stdout="", stderr="network down")
        return base(args, cwd=cwd, **kw)

    with pytest.raises(StepError) as exc:
        steps(repo, run)["push"].run(EVENT)
    assert not exc.value.open_pr and "network down" in str(exc.value)


class Clock:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, n):
        self.sleeps.append(n)
        self.t += n


def ci_step(repo, runs, cfg=None, sequence=None):
    gh = FakeGh(runs)
    clock = Clock()
    seen = []
    run = gh
    if sequence:
        items = iter(sequence)

        def run(args, cwd=None, **kw):
            if args[:3] == ["gh", "run", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps(next(items)), stderr="")
            return gh(args, cwd=cwd, **kw)

    s = steps(repo, run, cfg, sleep=clock.sleep, now=clock.now, on_progress=seen.append)
    return s["ci"], clock, seen


def item(name, status="completed", conclusion="success"):
    return {"name": name, "status": status, "conclusion": conclusion, "url": f"u/{name}"}


def test_ci_passes_after_polling(repo):
    step, clock, seen = ci_step(repo, [], sequence=[
        [item("a", "in_progress", "")],
        [item("a"), item("b", "in_progress", "")],
        [item("a"), item("b")]])
    step.run(EVENT)
    assert clock.sleeps == [15, 15]
    assert "1 of 2 checks" in seen and seen[-1] == "2 of 2 checks"


def test_ci_failure_names_run_and_url(repo):
    step, _, _ = ci_step(repo, [item("lint"), item("tests", conclusion="failure")])
    with pytest.raises(StepError) as exc:
        step.run(EVENT)
    assert "tests" in str(exc.value) and "u/tests" in str(exc.value)


def test_ci_ignores_named_runs(repo):
    cfg = ReleaseConfig(ci_ignore=("flaky",))
    step, _, _ = ci_step(repo, [item("flaky", conclusion="failure"), item("tests")], cfg)
    assert step.run(EVENT) is None


# -- ignoring single jobs inside a workflow run --------------------------------


WIN = "test (windows-latest, 3.13)"
LINUX = "test (ubuntu-latest, 3.13)"


def wf(run_id, name="ci", status="completed", conclusion="failure"):
    return {"databaseId": run_id, "name": name, "status": status,
            "conclusion": conclusion, "url": f"u/{name}"}


def job(name, status="completed", conclusion="success"):
    return {"name": name, "status": status, "conclusion": conclusion, "url": f"j/{name}"}


def jobs_step(repo, run_seq, jobs_seq, cfg):
    """ci step whose `gh run list` and `gh run view <id> --json jobs` answer from
    sequences, one item per poll; the last item repeats."""
    gh = FakeGh()
    clock = Clock()
    seen = []
    calls = []
    lists, views = list(run_seq), list(jobs_seq)

    def answer(items):
        return items.pop(0) if len(items) > 1 else items[0]

    def run(args, cwd=None, **kw):
        if args[:3] == ["gh", "run", "list"]:
            calls.append(args)
            return SimpleNamespace(returncode=0, stdout=json.dumps(answer(lists)), stderr="")
        if args[:3] == ["gh", "run", "view"]:
            calls.append(args)
            return SimpleNamespace(returncode=0, stdout=json.dumps({"jobs": answer(views)}),
                                   stderr="")
        return gh(args, cwd=cwd, **kw)

    s = steps(repo, run, cfg, sleep=clock.sleep, now=clock.now, on_progress=seen.append)
    return s["ci"], clock, seen, calls


def test_ci_passes_when_only_an_ignored_job_failed(repo):
    cfg = ReleaseConfig(ci_ignore=(WIN,))
    step, _, seen, calls = jobs_step(
        repo, [[wf(7)]], [[job(LINUX), job(WIN, conclusion="failure")]], cfg)
    assert step.run(EVENT) is None
    assert ["gh", "run", "view", "7", "--json", "jobs"] in calls
    assert seen[-1] == "1 of 1 checks"


def test_ci_fails_on_a_job_that_is_not_ignored_and_names_it(repo):
    cfg = ReleaseConfig(ci_ignore=(WIN,))
    step, _, _, _ = jobs_step(
        repo, [[wf(7)]],
        [[job(LINUX, conclusion="failure"), job(WIN, conclusion="failure")]], cfg)
    with pytest.raises(StepError) as exc:
        step.run(EVENT)
    assert LINUX in str(exc.value)
    assert f"j/{LINUX}" in str(exc.value)
    assert WIN not in str(exc.value)


def test_ci_waits_for_jobs_still_running_but_not_for_ignored_ones(repo):
    cfg = ReleaseConfig(ci_ignore=(WIN,))
    step, clock, _, _ = jobs_step(
        repo,
        [[wf(7, status="in_progress", conclusion="")]],
        [[job(LINUX, "in_progress", ""), job(WIN, "in_progress", "")],
         [job(LINUX), job(WIN, "in_progress", "")]],
        cfg)
    assert step.run(EVENT) is None
    assert clock.sleeps == [15]


def test_ci_whole_workflow_name_still_ignores_the_run(repo):
    cfg = ReleaseConfig(ci_ignore=("nightly",))
    step, _, _, calls = jobs_step(
        repo, [[wf(7, "nightly"), wf(8, "ci", conclusion="success")]], [[]], cfg)
    assert step.run(EVENT) is None
    assert not any(c[:3] == ["gh", "run", "view"] for c in calls)


def test_ci_without_ignores_never_reads_jobs(repo):
    step, _, _, calls = jobs_step(repo, [[wf(7, conclusion="success")]], [[]], ReleaseConfig())
    assert step.run(EVENT) is None
    assert not any(c[:3] == ["gh", "run", "view"] for c in calls)


def test_ci_failed_run_with_no_jobs_still_fails(repo):
    cfg = ReleaseConfig(ci_ignore=(WIN,))
    step, _, _, _ = jobs_step(repo, [[wf(7, conclusion="startup_failure")]], [[]], cfg)
    with pytest.raises(StepError) as exc:
        step.run(EVENT)
    assert "ci, attempt 1" in str(exc.value) and exc.value.failure.cause == "other"


def test_ci_no_runs_counts_as_passed_after_two_minutes(repo):
    step, clock, seen = ci_step(repo, [])
    step.run(EVENT)
    assert clock.t >= 120 and seen[-1] == "no CI configured"


def test_ci_times_out_resumably(repo):
    step, clock, _ = ci_step(repo, [item("a", "in_progress", "")])
    with pytest.raises(StepError) as exc:
        step.run(EVENT)
    assert "120 minutes (0 of 1 checks)" in str(exc.value) and "resume" in str(exc.value)
    assert clock.t >= 120 * 60
    assert exc.value.kind == "ci-timeout"
    assert exc.value.data["url"] == "u/a" and exc.value.data["sha"]
    assert not step.done_check()


def test_ci_does_not_call_an_unpushed_commit_no_ci(repo):
    (repo / "b.txt").write_text("2")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "after the push")
    step, clock, seen = ci_step(repo, [])
    with pytest.raises(StepError) as exc:
        step.run(EVENT)
    assert "is not on origin/main" in str(exc.value) and "resume" in str(exc.value)
    assert "no CI configured" not in seen


def test_ci_cancel(repo):
    step, _, _ = ci_step(repo, [item("a", "in_progress", "")])
    cancel = threading.Event()
    cancel.set()
    assert step.run(cancel) is False


def test_tag_creates_annotated_and_pushes(repo):
    s = steps(repo, FakeGh())
    assert not s["tag"].done_check()
    s["tag"].run(EVENT)
    assert git(repo, "cat-file", "-t", "v1.2.3") == "tag"
    assert git(repo, "tag", "-l", "--format=%(contents:subject)", "v1.2.3") == "v1.2.3"
    assert s["tag"].done_check()


def test_tag_reuses_existing_local_tag(repo):
    git(repo, "tag", "-a", "v1.2.3", "-m", "v1.2.3")
    s = steps(repo, FakeGh())
    s["tag"].run(EVENT)
    assert s["tag"].done_check()


def test_github_release_with_notes_file(repo):
    gh = FakeGh()
    notes = repo / "n.md"
    s = steps(repo, gh, notes_path=notes)
    assert not s["github_release"].done_check()
    s["github_release"].run(EVENT)
    assert gh.calls[-1] == ["gh", "release", "create", "v1.2.3", "--title", "v1.2.3",
                            "--notes-file", str(notes)]
    assert s["github_release"].done_check()


def test_github_release_generates_notes_when_none(repo):
    gh = FakeGh()
    steps(repo, gh)["github_release"].run(EVENT)
    assert gh.calls[-1][-1] == "--generate-notes"


def _push_with_other(repo, tmp_path, monkeypatch, other_path, dirty=False):
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(tmp_path / "origin.git"), str(other)], check=True)
    if dirty:
        (other / "a.txt").write_text("changed")
    (repo / "b.txt").write_text("2")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "second")
    monkeypatch.setattr(github.worktrees, "default_branch_worktree",
                        lambda root: other if other_path is None else other_path(other))
    seen = []
    steps(repo, FakeGh(), on_progress=seen.append)["push"].run(EVENT)
    return other, seen


def test_push_fast_forwards_clean_other_checkout(repo, tmp_path, monkeypatch):
    other, seen = _push_with_other(repo, tmp_path, monkeypatch, None)
    assert (other / "b.txt").exists()
    assert seen == [f"Updated {other} to v1.2.3"]


def test_push_leaves_dirty_other_checkout_alone(repo, tmp_path, monkeypatch):
    other, seen = _push_with_other(repo, tmp_path, monkeypatch, None, dirty=True)
    assert not (other / "b.txt").exists()
    assert seen == [f"Your main checkout at {other} has changes; update it with git pull"]


def test_push_without_other_checkout(repo, tmp_path, monkeypatch):
    other, seen = _push_with_other(repo, tmp_path, monkeypatch, lambda o: None)
    assert seen == [] and not (other / "b.txt").exists()


def test_push_other_checkout_merge_failure_is_a_warning(repo, tmp_path, monkeypatch):
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(tmp_path / "origin.git"), str(other)], check=True)
    git(other, "config", "user.email", "t@example.com")
    git(other, "config", "user.name", "T")
    (other / "c.txt").write_text("x")
    git(other, "add", ".")
    git(other, "commit", "-m", "diverged")
    (repo / "b.txt").write_text("2")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "second")
    monkeypatch.setattr(github.worktrees, "default_branch_worktree", lambda root: other)
    seen = []
    steps(repo, FakeGh(), on_progress=seen.append)["push"].run(EVENT)
    assert len(seen) == 1 and seen[0].startswith(f"Could not update {other}")


def flaky_ci(repo, replies, after_sleep=None):
    """A ci step whose `gh run list` answers come from `replies`: an exception is raised,
    a list is returned as the runs, "fail" is a non-zero gh."""
    gh = FakeGh([])
    clock = Clock()
    seen = []
    items = iter(replies)

    def run(args, cwd=None, **kw):
        if args[:3] == ["gh", "run", "list"]:
            reply = next(items)
            if isinstance(reply, Exception):
                raise reply
            if reply == "fail":
                return SimpleNamespace(returncode=1, stdout="", stderr="HTTP 502")
            return SimpleNamespace(returncode=0, stdout=json.dumps(reply), stderr="")
        return gh(args, cwd=cwd, **kw)

    def sleep(n):
        clock.sleep(n)
        if after_sleep:
            after_sleep(len(clock.sleeps))

    s = steps(repo, run, sleep=sleep, now=clock.now, on_progress=seen.append)
    return s["ci"], clock, seen


TIMEOUT = subprocess.TimeoutExpired(["gh"], 30)


def test_gh_timeout_is_retried(repo):
    step, clock, seen = flaky_ci(repo, [TIMEOUT, [item("a")]])
    assert step.run(EVENT) is None
    assert clock.sleeps == [15]
    assert "GitHub is slow to answer (1 of 5)" in seen


def test_gh_five_misses_in_a_row_stop(repo):
    step, clock, seen = flaky_ci(repo, [TIMEOUT, OSError("gone"), "fail", TIMEOUT, TIMEOUT])
    with pytest.raises(StepError) as exc:
        step.run(EVENT)
    assert str(exc.value) == (
        "GitHub didn't answer 5 times in a row; check your connection and resume")
    assert "GitHub is slow to answer (2 of 5)" in seen
    assert clock.sleeps == [15] * 4


def test_gh_good_reply_resets_the_count(repo):
    in_progress = [item("a", "in_progress", "")]
    step, _, seen = flaky_ci(repo, [TIMEOUT] * 4 + [in_progress] + [TIMEOUT] * 4 + [[item("a")]])
    assert step.run(EVENT) is None
    assert seen.count("GitHub is slow to answer (4 of 5)") == 2


def test_gh_cancel_during_retries(repo):
    cancel = threading.Event()
    step, clock, _ = flaky_ci(repo, [TIMEOUT, TIMEOUT, TIMEOUT],
                              after_sleep=lambda n: cancel.set() if n == 2 else None)
    assert step.run(cancel) is False
    assert clock.sleeps == [15, 15]


# Plain `python -c` runs the same under sh and cmd.exe (checks run with shell=True).
OUT_EXIT_3 = "python -c \"print('out'); raise SystemExit(3)\""
FIFTY_EXIT_3 = "python -c \"[print(i) for i in range(1, 51)]; raise SystemExit(3)\""


def test_check_failed_carries_kind_and_data(repo):
    cfg = ReleaseConfig(checks=(OUT_EXIT_3,))
    with pytest.raises(StepError) as exc:
        steps(repo, FakeGh(), cfg)["checks"].run(EVENT)
    assert exc.value.kind == "check-failed"
    assert exc.value.data == {"command": OUT_EXIT_3, "tail": "out"}
    assert str(exc.value) == f"Check failed: {OUT_EXIT_3}\nout"


def test_push_behind_kind(repo, tmp_path):
    other = tmp_path / "other"
    git(tmp_path, "clone", str(tmp_path / "origin.git"), str(other))
    git(other, "config", "user.email", "t@example.com")
    git(other, "config", "user.name", "T")
    (other / "b.txt").write_text("x")
    git(other, "add", ".")
    git(other, "commit", "-m", "ahead")
    git(other, "push", "origin", "main")
    with pytest.raises(StepError) as exc:
        steps(repo, FakeGh())["push"].run(EVENT)
    assert exc.value.kind == "push-behind"
    assert str(exc.value) == "origin/main has commits this branch doesn't; merge them first"


def test_tag_exists_kind_when_the_remote_refuses(repo):
    git(repo, "tag", "-a", "v1.2.3", "-m", "v1.2.3")

    def run(args, cwd=None, **kw):
        if args[:2] == ["git", "push"]:
            return SimpleNamespace(returncode=1, stdout="",
                                   stderr="! [rejected] v1.2.3 (already exists)")
        return FakeGh()(args, cwd=cwd, **kw)

    with pytest.raises(StepError) as exc:
        steps(repo, run)["tag"].run(EVENT)
    assert exc.value.kind == "tag-exists"
    assert exc.value.data == {"tag": "v1.2.3"}


def test_release_exists_kind(repo):
    def run(args, cwd=None, **kw):
        if args[:3] == ["gh", "release", "create"]:
            return SimpleNamespace(returncode=1, stdout="",
                                   stderr="a release with the same tag name already exists")
        return FakeGh()(args, cwd=cwd, **kw)

    with pytest.raises(StepError) as exc:
        steps(repo, run)["github_release"].run(EVENT)
    assert exc.value.kind == "release-exists"


def test_other_failures_have_no_kind(repo):
    def run(args, cwd=None, **kw):
        if args[:3] == ["gh", "release", "create"]:
            return SimpleNamespace(returncode=1, stdout="", stderr="network down")
        return FakeGh()(args, cwd=cwd, **kw)

    with pytest.raises(StepError) as exc:
        steps(repo, run)["github_release"].run(EVENT)
    assert exc.value.kind == "" and exc.value.data == {}


def test_check_failed_keeps_forty_lines_in_data_and_twenty_in_the_message(repo):
    cfg = ReleaseConfig(checks=(FIFTY_EXIT_3,))
    with pytest.raises(StepError) as exc:
        steps(repo, FakeGh(), cfg)["checks"].run(EVENT)
    assert exc.value.data["tail"].splitlines() == [str(i) for i in range(11, 51)]
    assert str(exc.value).splitlines()[1:] == [str(i) for i in range(31, 51)]


def test_unprotected_gives_todays_step_ids(repo, monkeypatch):
    from whyline.release import setup_github

    monkeypatch.setattr(setup_github, "_origin", lambda r, run: "https://github.com/o/r.git")
    monkeypatch.setattr(setup_github, "branch_protection", lambda o, b, *, run: None)
    s = steps(repo, FakeGh())
    assert list(s) == ["commit", "checks", "push", "ci", "tag", "github_release"]


def test_protected_step_order_and_merge_waits_in_auto_with_you(repo, monkeypatch):
    from whyline.release import engine, setup_github

    monkeypatch.setattr(setup_github, "_origin", lambda r, run: "https://github.com/o/r.git")
    monkeypatch.setattr(setup_github, "branch_protection", lambda o, b, *, run: {"strict": True})
    built = github.build_steps(repo, ReleaseConfig(), "1.2.3", run=FakeGh(), who_merges="you")
    ids = [s.id for s in built]
    assert ids == [
        "commit", "checks", "push_branch", "open_pr", "ci", "merge", "tag", "github_release"
    ]
    by_id = {s.id: s for s in built}
    assert by_id["merge"].irreversible is True
    assert by_id["merge"].always_confirm is True

    # Auto mode still waits for user's yes at merge when Who merges is You.
    asked = []
    plan = engine.Plan("1.2.3", [
        engine.Step("open_pr", "Open pull request", True, lambda: False, lambda c: None),
        by_id["merge"],
    ])
    res = engine.run(
        repo,
        plan,
        mode="auto",
        confirm=lambda step: (asked.append(step.id), False)[1],
    )
    assert res.status == engine.PAUSED
    assert asked == ["merge"]


def test_protected_release_tags_merge_commit_and_resumes_skipping_done(repo):
    from whyline.release import engine

    (repo / "pyproject.toml").write_text("1.2.3")
    notes = repo / "notes.md"
    notes.write_text("Release notes body\n")
    merge_sha = None
    pr_state = {"open": False, "merged": False, "merge_sha": ""}

    def run(args, cwd=None, **kw):
        nonlocal merge_sha
        if args[0] == "gh":
            if args[1:3] == ["pr", "list"]:
                state_idx = args.index("--state") + 1 if "--state" in args else -1
                wanted = args[state_idx] if state_idx > 0 else "open"
                if pr_state["merged"] and wanted in ("merged", "all"):
                    data = [{
                        "number": 7,
                        "url": "https://github.com/o/r/pull/7",
                        "state": "MERGED",
                        "mergeCommit": {"oid": pr_state["merge_sha"]},
                    }]
                elif pr_state["open"] and not pr_state["merged"] and wanted in ("open", "all"):
                    data = [{
                        "number": 7,
                        "url": "https://github.com/o/r/pull/7",
                        "state": "OPEN",
                        "mergeCommit": None,
                    }]
                else:
                    data = []
                return SimpleNamespace(returncode=0, stdout=json.dumps(data), stderr="")
            if args[1:3] == ["pr", "create"]:
                pr_state["open"] = True
                return SimpleNamespace(returncode=0, stdout="https://github.com/o/r/pull/7\n", stderr="")
            if args[1:3] == ["pr", "checks"]:
                data = [{"name": "ci", "state": "SUCCESS", "bucket": "pass"}]
                return SimpleNamespace(returncode=0, stdout=json.dumps(data), stderr="")
            if args[1:3] == ["pr", "merge"]:
                # Simulate GitHub creating a merge commit on origin/main
                other = repo.parent / "merge_clone"
                subprocess.run(["git", "clone", str(repo.parent / "origin.git"), str(other)],
                               check=True, capture_output=True)
                git(other, "config", "user.email", "m@example.com")
                git(other, "config", "user.name", "M")
                git(other, "fetch", "origin", "release/v1.2.3")
                git(other, "merge", "--no-ff", "FETCH_HEAD", "-m", "Merge pull request #7")
                git(other, "push", "origin", "main")
                merge_sha = git(other, "rev-parse", "HEAD")
                pr_state["merged"] = True
                pr_state["merge_sha"] = merge_sha
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            if args[1:3] == ["pr", "view"]:
                return SimpleNamespace(
                    returncode=0,
                    stdout=json.dumps({"mergeCommit": {"oid": pr_state["merge_sha"]}}),
                    stderr="",
                )
            if args[1:3] == ["release", "view"]:
                return SimpleNamespace(returncode=1, stdout="", stderr="not found")
            if args[1:3] == ["release", "create"]:
                return SimpleNamespace(returncode=0, stdout="", stderr="")
        p = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
        return SimpleNamespace(returncode=p.returncode, stdout=p.stdout, stderr=p.stderr)

    built = github.build_steps(
        repo, ReleaseConfig(), "1.2.3",
        changed_files=lambda: [repo / "pyproject.toml"],
        notes_path=notes,
        run=run,
        protected=True,
        who_merges="you",
    )
    plan = engine.Plan("1.2.3", built)
    # First run pauses at merge in Auto mode
    paused = engine.run(repo, plan, mode="auto", confirm=lambda step: False)
    assert paused.status == engine.PAUSED

    # Resume approves merge; finished steps (commit, push_branch, open_pr) are skipped.
    built2 = github.build_steps(
        repo, ReleaseConfig(), "1.2.3",
        changed_files=lambda: [repo / "pyproject.toml"],
        notes_path=notes,
        run=run,
        protected=True,
        who_merges="you",
    )
    resumed = engine.resume(
        repo, {s.id: s for s in built2}, version="1.2.3", mode="auto", confirm=lambda step: True
    )
    assert resumed.status == engine.DONE
    assert merge_sha is not None
    assert git(repo, "rev-list", "-n", "1", "v1.2.3") == merge_sha
