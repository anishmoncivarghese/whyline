import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from whyline.raaid import changes
from whyline.raaid import fix as fixmod
from whyline.raaid import fixrun as F
from whyline.raaid import guard
from whyline.raaid import settings as S


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def _repo(tmp_path):
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "a@b.c")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "a.txt").write_text("0\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    return subprocess.check_output(["git", "-C", str(tmp_path), "rev-parse", "HEAD"], text=True).strip()


def _head(root):
    return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()


class Item:
    def __init__(self, id, title):
        self.id, self.title = id, title


def test_summary_names_commits_and_flags_unnamed_item(tmp_path):
    base = _repo(tmp_path)
    (tmp_path / "a.txt").write_text("1\n")
    _git(tmp_path, "commit", "-qam", "fix: handle empty list (ISS-7)")
    summary = changes.summary(tmp_path, base, _head(tmp_path),
                              [Item("ISS-7", "Empty list"), Item("ISS-9", "Other")])
    assert "ISS-7 · Empty list\n  fix: handle empty list (ISS-7)" in summary
    assert "a.txt" in summary
    assert summary.endswith("ISS-9: no commit names it")
    assert "ISS-7: no commit" not in summary


def test_id_prefix_is_not_a_match(tmp_path):
    base = _repo(tmp_path)
    (tmp_path / "a.txt").write_text("1\n")
    _git(tmp_path, "commit", "-qam", "fix ISS-12")
    summary = changes.summary(tmp_path, base, _head(tmp_path), [Item("ISS-1", "x")])
    assert "ISS-1: no commit names it" in summary


# ---- approve, revise, discard on real repositories with a bare origin ----------------

PLAN = "raaid-fix-x"


class _Store:
    def __init__(self):
        self.status = {"ISS-1": "fix_ready"}
        self.reasons = {}
        self.history = []

    def load(self, root):
        return [Item("ISS-1", "t")]

    def set_fix(self, root, id, *, status, reason="", **kw):
        self.status[id] = status
        self.reasons[id] = reason
        self.history.append(status)


def _out(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def _commit(root, name, text, message):
    (root / name).write_text(text)
    _git(root, "add", ".")
    _git(root, "commit", "-qm", message)


@pytest.fixture
def env(tmp_path, monkeypatch):
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    root = tmp_path / "work"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "a@b.c")
    _git(root, "config", "user.name", "t")
    _commit(root, "a.txt", "0\n", "base")
    _git(root, "remote", "add", "origin", str(origin))
    _git(root, "push", "-q", "-u", "origin", "main")
    wt = tmp_path / "wt"
    _git(root, "worktree", "add", "-q", "-b", f"relay/{PLAN}", str(wt), "origin/main")
    _commit(wt, "b.txt", "mine\n", "fix: ISS-1")
    (root / "plans").mkdir()
    (root / "plans" / f"{PLAN}.plan.md").write_text("# Fix the thing\n\n- [x] FIX-1: do it\n")
    store = _Store()
    monkeypatch.setattr(F, "_store", lambda: store)
    monkeypatch.setattr(F, "_default_branch", lambda r: "main")
    monkeypatch.setattr(F.raaid_settings, "load", lambda r: S.RaaidSettings(fix=S.FixSection(on=True)))
    box = SimpleNamespace(root=root, wt=wt, origin=origin, tmp=tmp_path, store=store, refusals=[],
                          calls=[], other=None)
    monkeypatch.setattr(guard, "check", lambda *a: box.refusals)
    F.save(root, F.RunState(
        run_id="r1", stage="fix_ready", items=["ISS-1"], plan=PLAN, branch=f"relay/{PLAN}",
        worktree=str(wt), base_sha=_out(root, "rev-parse", "main"), head_sha=_out(wt, "rev-parse", "HEAD")))

    def fetch(worktree, run=None):
        _git(worktree, "fetch", "-q", "origin")

    def ensure(r, branch, base, title, body, *, run):
        box.calls.append((branch, base, title, body))
        return SimpleNamespace(number=7, url="https://example.test/pr/7")

    box.gitflow = SimpleNamespace(freshen=fetch)
    box.pr = SimpleNamespace(ensure=ensure, body=lambda r, plan_path: f"body of {Path(plan_path).name}")
    return box


def _approve(box, sha=None):
    sha = sha or F.load(box.root).head_sha
    return changes.approve(box.root, sha, by="anish", gitflow=box.gitflow, pullrequest=box.pr)


def _remote_branch(box):
    done = subprocess.run(["git", "--git-dir", str(box.origin), "rev-parse", "--verify", "-q",
                           f"refs/heads/relay/{PLAN}"], capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 else ""


def _move_origin(box, name, text):
    other = box.tmp / "other"
    if not other.exists():
        _git(box.tmp, "clone", "-q", str(box.origin), str(other))
        _git(other, "config", "user.email", "a@b.c")
        _git(other, "config", "user.name", "t")
    _commit(other, name, text, f"upstream {name}")
    _git(other, "push", "-q", "origin", "main")


def test_wrong_sha_is_refused_and_nothing_pushed(env):
    result = _approve(env, "deadbeef")
    assert (result.state, result.reason) == ("refused", changes.STALE)
    assert _remote_branch(env) == "" and env.calls == []
    assert F.load(env.root).stage == "fix_ready"


def test_unmoved_origin_pushes_once_and_opens_the_pull_request(env):
    result = _approve(env)
    assert result.state == "pushed" and result.pr == {"number": 7, "url": "https://example.test/pr/7"}
    assert _remote_branch(env) == _out(env.wt, "rev-parse", "HEAD")
    assert env.calls == [(f"relay/{PLAN}", "main", "Fix the thing", f"body of {PLAN}.plan.md")]
    state = F.load(env.root)
    assert state.stage == "pr_open" and state.pr["number"] == 7
    assert "approved by anish" in (F.fix_dir(env.root) / "runs.log").read_text()
    assert _approve(env).state == "refused"  # no second push or pull request
    assert len(env.calls) == 1


def test_origin_moved_cleanly_rebases_and_asks_again_without_pushing(env):
    old_head = F.load(env.root).head_sha
    _move_origin(env, "c.txt", "theirs\n")
    result = _approve(env)
    assert result.state == "needs approval again"
    state = F.load(env.root)
    assert state.stage == "fix_ready" and state.head_sha != old_head
    assert state.head_sha == _out(env.wt, "rev-parse", "HEAD")
    assert state.base_sha == _out(env.wt, "rev-parse", "origin/main")
    assert (env.wt / "c.txt").exists() and (env.wt / "b.txt").exists()
    assert _remote_branch(env) == "" and env.calls == []


def test_conflict_aborts_the_rebase_and_does_not_push(env):
    old_head = F.load(env.root).head_sha
    _move_origin(env, "b.txt", "theirs\n")
    result = _approve(env)
    assert result.state == "not pushed" and "conflicted" in result.reason
    assert _out(env.wt, "rev-parse", "HEAD") == old_head
    assert _out(env.wt, "status", "--porcelain") == ""
    assert F.load(env.root).head_sha == old_head
    assert _remote_branch(env) == "" and env.calls == []


def test_guard_refusal_after_a_clean_rebase_is_not_pushed(env):
    old_head = F.load(env.root).head_sha
    _move_origin(env, "c.txt", "theirs\n")
    env.refusals = ["c.txt: matches never_touch"]
    result = _approve(env)
    assert (result.state, result.reason) == ("not pushed", "c.txt: matches never_touch")
    assert _out(env.wt, "rev-parse", "HEAD") == old_head
    assert F.load(env.root).head_sha == old_head and _remote_branch(env) == ""


def test_revise_appends_the_feedback_task_and_runs_again(env, monkeypatch):
    runs = []

    def run_fix(root, plan_path, **kw):
        runs.append(Path(plan_path))
        _commit(env.wt, f"d{len(runs)}.txt", "more\n", "fix: feedback")
        return fixmod.FixResult(state="done", worktree=str(env.wt), branch=f"relay/{PLAN}")

    monkeypatch.setattr(fixmod, "run_fix", run_fix)
    notified = []
    old_head = F.load(env.root).head_sha
    state = changes.revise(env.root, "use a\nsmaller   fix", by="anish",
                           deps=F.Deps(notify=lambda r, s: notified.append(s.head_sha)))
    plan = (env.root / "plans" / f"{PLAN}.plan.md").read_text()
    assert plan.rstrip().endswith('- [ ] REV-1: Apply the reviewer\'s feedback: "use a smaller fix"')
    assert runs == [env.root / "plans" / f"{PLAN}.plan.md"]
    assert state.stage == "fix_ready" and state.head_sha != old_head
    assert state.head_sha == _out(env.wt, "rev-parse", "HEAD") == notified[0]
    assert env.store.history == ["fixing", "fix_ready"]
    assert not (F.fix_dir(env.root) / "lock").exists()
    changes.revise(env.root, "again", by="anish", deps=F.Deps())
    assert "REV-2: " in (env.root / "plans" / f"{PLAN}.plan.md").read_text()


def test_revise_that_fails_sends_items_to_fix_failed(env, monkeypatch):
    monkeypatch.setattr(fixmod, "run_fix", lambda *a, **k: fixmod.FixResult(
        state="failed", reason="relay broke", worktree=str(env.wt), branch=f"relay/{PLAN}"))
    state = changes.revise(env.root, "x", by="anish", deps=F.Deps())
    assert state.stage == "failed" and env.store.status["ISS-1"] == "fix_failed"
    assert env.store.reasons["ISS-1"] == "relay broke"


def test_discard_removes_local_work_and_leaves_the_remote_alone(env):
    before = _out(env.root, "ls-remote", "origin")
    state = changes.discard(env.root, by="anish")
    assert state.stage == "failed" and state.reason == "Discarded by you"
    assert env.store.status["ISS-1"] == "fix_failed" and env.store.reasons["ISS-1"] == "Discarded by you"
    assert not env.wt.exists()
    assert _out(env.root, "branch", "--list", f"relay/{PLAN}") == ""
    assert _out(env.root, "ls-remote", "origin") == before
    assert "discarded by anish" in (F.fix_dir(env.root) / "runs.log").read_text()
