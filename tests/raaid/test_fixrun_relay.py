from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from whyline.raaid import fix
from whyline.raaid import settings as raaid_settings


def settings(**fix_kw):
    base = raaid_settings.RaaidSettings()
    return replace(base, fix=replace(base.fix, **fix_kw))


class Clock:
    def __init__(self, on_sleep=None):
        self.t = 0.0
        self.on_sleep = on_sleep

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds
        if self.on_sleep:
            self.on_sleep(self)


class Proc:
    """Exits with `code` after `after` seconds of fake time; ignores stop unless stops=True."""

    def __init__(self, clock, code=0, after=10.0, stops=False, log=None, lines=()):
        self.clock, self.code, self.after, self.stops = clock, code, after, stops
        self.pid = 4242
        self.returncode = None
        self.stopped_at = None
        self.killed = False
        self.log, self.lines = log, list(lines)

    def poll(self):
        if self.log and self.lines:
            with open(self.log, "ab") as fh:
                fh.write(("\n".join(self.lines) + "\n").encode())
            self.lines = []
        if self.killed:
            self.returncode = -9
        elif self.stopped_at is not None and self.stops:
            self.returncode = 0
        elif self.code is not None and self.clock.t >= self.after:
            self.returncode = self.code
        return self.returncode

    def kill(self):
        self.killed = True


class Env:
    def __init__(self, tmp_path, **proc_kw):
        self.root = tmp_path
        self.clock = Clock()
        self.proc_kw = proc_kw
        self.popens = []
        self.runs = []
        self.proc = None
        self.made = []
        self.existing = None
        self.status = "paused: waiting on you\nmore"
        self.killpg = []

    def popen(self, args, **kw):
        self.popens.append((args, kw))
        self.proc = Proc(self.clock, log=self.root / ".whyline" / "raaid-fix" / "relay.log", **self.proc_kw)
        return self.proc

    def run(self, args, **kw):
        self.runs.append(args)
        if args[1] == "stop":
            self.proc.stopped_at = self.clock.t
        return SimpleNamespace(stdout=self.status if args[1] == "status" else "", returncode=0)

    gitflow = SimpleNamespace(before_start=lambda root: None)

    @property
    def worktrees(self):
        env = self

        class W:
            @staticmethod
            def for_plan(root, plan):
                return env.existing

            @staticmethod
            def _default_branch(root):
                return "origin/main"

            @staticmethod
            def make(root, kind, name, base=None):
                env.made.append((kind, name, base))
                env.existing = Path("/wt") / name
                return env.existing

        return W

    def go(self, settings=None, plan="/r/plans/raaid-fix-x.plan.md"):
        return fix.run_fix(self.root, plan, popen=self.popen, clock=self.clock,
                           settings=settings or raaid_settings.RaaidSettings(), run=self.run,
                           gitflow=self.gitflow, worktrees=self.worktrees)


def test_exit_zero_is_done(tmp_path):
    env = Env(tmp_path, code=0)
    res = env.go()
    assert (res.state, res.reason) == ("done", "")
    args, kw = env.popens[0]
    assert args == ["whyline-relay", "start", "--repo", "/wt/raaid-fix-x", "--plan", "/r/plans/raaid-fix-x.plan.md",
                    "--branch", "relay/raaid-fix-x", "--mode", "auto"]
    assert kw["start_new_session"] is True
    assert env.made == [("relay", "raaid-fix-x", "origin/main")]
    assert (res.worktree, res.branch) == ("/wt/raaid-fix-x", "relay/raaid-fix-x")


def test_exit_two_is_paused_with_status_first_line(tmp_path):
    env = Env(tmp_path, code=2)
    res = env.go()
    assert (res.state, res.reason) == ("paused", "paused: waiting on you")
    assert ["whyline-relay", "status", "--repo", "/wt/raaid-fix-x"] in env.runs


def test_other_exit_is_failed_with_last_20_log_lines(tmp_path):
    log = tmp_path / ".whyline" / "raaid-fix" / "relay.log"
    log.parent.mkdir(parents=True)
    log.write_text("".join(f"line {i}\n" for i in range(30)))
    res = Env(tmp_path, code=1).go()
    assert res.state == "failed"
    assert res.reason.splitlines() == [f"line {i}" for i in range(10, 30)]


def test_time_limit_stops_then_waits(tmp_path):
    env = Env(tmp_path, code=None, stops=True)
    s = settings(max_minutes=1)
    res = env.go(s)
    assert (res.state, res.reason) == ("stopped", "time limit")
    assert ["whyline-relay", "stop", "--repo", "/wt/raaid-fix-x"] in env.runs
    assert not env.proc.killed


def test_time_limit_kills_group_when_stop_ignored(tmp_path, monkeypatch):
    env = Env(tmp_path, code=None, stops=False)
    killed = []
    monkeypatch.setattr("os.getpgid", lambda pid: 99)
    monkeypatch.setattr("os.killpg", lambda pg, sig: (killed.append((pg, sig)), setattr(env.proc, "killed", True)))
    s = settings(max_minutes=1)
    res = env.go(s)
    assert (res.state, res.reason) == ("stopped", "time limit")
    assert killed and killed[0][0] == 99
    assert env.clock.t >= 60 + fix.STOP_WAIT


def test_agent_limit_stops(tmp_path):
    lines = ["[12:00:00] ==> relay: starting RFX-6",
             "[12:00:01] ==> claude: implement RFX-6 (round 1 of 5)",
             "[12:00:31] ... claude still running (30s)",
             "[12:01:00] ==> grok: review RFX-6, visit 2 (round 2 of 5)",
             "[12:02:00] ==> antigravity: test RFX-6 (round 3 of 5)",
             "other"]
    env = Env(tmp_path, code=None, stops=True, lines=lines)
    s = settings(agent_budget=3)
    res = env.go(s)
    assert (res.state, res.reason, res.agent_starts) == ("stopped", "agent limit", 3)
    assert ["whyline-relay", "stop", "--repo", "/wt/raaid-fix-x"] in env.runs


def test_worktree_reused_on_second_call(tmp_path):
    env = Env(tmp_path, code=0)
    env.go()
    env.go()
    assert len(env.made) == 1
    assert env.popens[1][0][3] == "/wt/raaid-fix-x"


def test_worktree_object_is_reused_by_path(tmp_path):
    env = Env(tmp_path, code=0)
    env.existing = SimpleNamespace(path=Path("/wt/obj"))
    res = env.go()
    assert env.made == []
    assert env.popens[0][0][3] == "/wt/obj"
    assert res.worktree == "/wt/obj"


def test_before_start_failure_is_failed(tmp_path):
    env = Env(tmp_path, code=0)

    def boom(root):
        raise RuntimeError("dirty")

    env.gitflow = SimpleNamespace(before_start=boom)
    res = env.go()
    assert res.state == "failed" and "dirty" in res.reason and not env.popens
