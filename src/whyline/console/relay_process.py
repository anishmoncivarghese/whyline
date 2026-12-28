"""Runs `whyline relay start|resume` as its own process for the console.
Output goes to a log file, not a pipe, and a thread follows that file: once
the console quits there is no reader left, and a relay writing to a closed
pipe would die of it. The process also gets its own session / process group,
so closing the terminal doesn't take it down."""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

_RELAY_MAIN = (
    "import sys; from whyline_relay.cli import main; "
    "sys.exit(main(sys.argv[1:], prog='whyline relay'))"
)


@dataclass(frozen=True)
class WorktreeLaunch:
    root: Path
    args: list[str]
    plan: str = ""
    branch: str = ""
    switched: bool = False


def _flag_value(args: list[str], flag: str) -> str | None:
    prefix = f"{flag}="
    for i, arg in enumerate(args):
        if arg == flag and i + 1 < len(args):
            return args[i + 1]
        if arg.startswith(prefix):
            return arg.removeprefix(prefix)
    return None


def _has_flag(args: list[str], flag: str) -> bool:
    prefix = f"{flag}="
    return any(arg == flag or arg.startswith(prefix) for arg in args)


def _plan_name(plan_path: str | Path) -> str:
    name = Path(plan_path).name
    for suffix in (".plan.md", ".plan"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return Path(name).stem


def _resolve_plan_name(root: Path, args: list[str]) -> str | None:
    explicit = _flag_value(args, "--plan")
    if explicit:
        return _plan_name(explicit)
    try:
        from whyline.console import relay_ops

        configured = relay_ops.configured_plan(root)
        if configured:
            return _plan_name(configured)
        plans = relay_ops.list_plans(root)
        if plans:
            return _plan_name(plans[0].path)
    except Exception:
        pass
    return None


def _is_relay_worktree(root: Path) -> bool:
    return (root / ".git").is_file() and root.name.startswith("relay-")


def _branch_for_worktree(root: Path, wt_path: Path) -> str:
    from whyline import worktrees

    target = wt_path.resolve()
    try:
        for wt in worktrees.list_all(root):
            if wt.path.resolve() == target:
                return wt.branch
    except Exception:
        pass
    return ""


def active_plan_worktree(root: Path):
    """Return an existing relay worktree for `root`, if any."""
    if _is_relay_worktree(root):
        return None
    from whyline import worktrees

    try:
        all_wt = [wt for wt in worktrees.list_all(root) if wt.kind == "relay" and wt.exists]
    except Exception:
        return None
    if not all_wt:
        return None
    plan = _resolve_plan_name(root, [])
    if plan:
        wanted = f"relay/{worktrees._clean_name(plan)}"
        for wt in all_wt:
            if wt.branch == wanted:
                return wt
    return all_wt[0]


# Set for a relay that a background job starts (the plan queue, Telegram): those jobs
# follow the project folder, so their relay runs there and not in a plan worktree.
IN_PLACE_ENV = "WHYLINE_RELAY_IN_PLACE"

# Local choices git never carries over. Copied on every start, so the latest one counts.
_LOCAL_CHOICES = (
    ".whyline/relay/active-roles.json",
    ".whyline/relay/who-merges.json",
)
# Setup that may not be committed yet. Copied only into a new worktree.
_SETUP_FILES = (".whyline/relay/config.toml", ".whyline/relay/prompts", ".whyline/release.toml")


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", check=False)


def _with_plan(args: list[str], plan: str) -> list[str]:
    """`args` with `--plan` naming the plan inside the worktree, whatever its config says."""
    out: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif plan and arg == "--plan":
            skip = True
        elif not (plan and arg.startswith("--plan=")):
            out.append(arg)
    return [*out, "--plan", plan] if plan else out


def _worktree_base(root: Path, default: str) -> str:
    """Where a new plan branch starts: `origin/<default>`, or the local default branch
    when it only adds commits that aren't on GitHub yet (a plan just written, say)."""
    remote = f"origin/{default}"
    head = _git(root, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if head == default and _git(root, "merge-base", "--is-ancestor", remote, "HEAD").returncode == 0:
        return default
    return remote


def _relative_plan(root: Path, plan: str | None) -> str:
    """The plan as a path inside the project, or "" when it lies elsewhere."""
    if not plan:
        return ""
    path = Path(plan)
    if not path.is_absolute():
        return path.as_posix()
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return ""


def _plan_file(root: Path, args: list[str]) -> str:
    explicit = _flag_value(args, "--plan")
    if explicit:
        return _relative_plan(root, explicit)
    try:
        from whyline.console import relay_ops

        configured = relay_ops.configured_plan(root)
        if configured:
            return _relative_plan(root, str(configured))
        plans = relay_ops.list_plans(root)
        if plans:
            return _relative_plan(root, str(plans[0].path))
    except Exception:
        pass
    return ""


def _uncommitted(root: Path, rel: str) -> bool:
    res = _git(root, "status", "--porcelain", "--untracked-files=all", "--", rel)
    return res.returncode == 0 and bool(res.stdout.strip())


def _copy_path(source: Path, target: Path) -> None:
    if source.is_dir():
        shutil.copytree(source, target, dirs_exist_ok=True)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def carry_local_files(root: Path, worktree: Path, plan: str, *, new: bool) -> None:
    """Bring what the worktree's branch lacks from the project folder.

    A worktree holds only committed files, so an uncommitted plan, relay setup
    that git ignores and this run's choices would otherwise be missing or stale.
    A plan already in a reused worktree is never replaced: its ticks live there.
    """
    from whyline import delivery

    for rel in _LOCAL_CHOICES:
        source, target = root / rel, worktree / rel
        if source.is_file():
            delivery.ignore_locally(worktree, rel)
            _copy_path(source, target)
        elif rel.endswith("who-merges.json"):
            target.unlink(missing_ok=True)  # back to the global setting
    wanted: list[str] = []
    if plan:
        wanted += [plan, plan.removesuffix(".plan.md") + ".tests.md"]
    if new:
        wanted += _SETUP_FILES
    carried: list[str] = []
    for rel in wanted:
        source, target = root / rel, worktree / rel
        if not source.exists():
            continue
        if not target.exists() or (new and _uncommitted(root, rel)):
            _copy_path(source, target)
            carried.append(rel)
    # The relay refuses to start on a tree with changes, so commit what git tracks.
    commit = [rel for rel in carried if _uncommitted(worktree, rel)]
    if commit:
        _git(worktree, "add", "--", *commit)
        _git(worktree, "commit", "-m", "chore: bring in the plan and relay setup", "--", *commit)


def prepare_worktree_launch(root: Path, args: list[str]) -> WorktreeLaunch:
    """Resolve the worktree and relay args for `start` / `resume` under PR delivery."""
    cmd = args[0] if args else ""
    if cmd not in ("start", "resume") or os.environ.get(IN_PLACE_ENV) == "1":
        return WorktreeLaunch(root=root, args=list(args))
    from whyline import delivery, gitflow, worktrees

    if delivery.deliver_as(root) != "pr":
        return WorktreeLaunch(root=root, args=list(args))
    if cmd == "start":
        plan = _resolve_plan_name(root, args)
        if not plan:
            return WorktreeLaunch(root=root, args=list(args))
        if _is_relay_worktree(root):
            branch = f"relay/{worktrees._clean_name(plan)}"
            new_args = list(args)
            if not _has_flag(new_args, "--branch"):
                new_args.extend(["--branch", branch])
            return WorktreeLaunch(root=root, args=new_args, plan=plan, branch=branch, switched=False)
        existing = worktrees.for_plan(root, plan)
        if existing is not None:
            wt_path = existing.path
            branch = existing.branch
        else:
            default = gitflow.default_branch(root)
            wt_path = worktrees.make(root, "relay", plan, base=_worktree_base(root, default))
            branch = _branch_for_worktree(root, wt_path) or f"relay/{worktrees._clean_name(plan)}"
        plan_file = _plan_file(root, args)
        carry_local_files(root, wt_path, plan_file, new=existing is None)
        new_args = _with_plan(args, plan_file)
        if not _has_flag(new_args, "--branch"):
            new_args.extend(["--branch", branch])
        return WorktreeLaunch(root=wt_path, args=new_args, plan=plan, branch=branch, switched=True)
    # resume: stay in the worktree if already there, otherwise switch to the existing relay worktree
    if _is_relay_worktree(root) or (root / ".whyline" / "relay" / "state.json").is_file():
        return WorktreeLaunch(root=root, args=list(args))
    existing = active_plan_worktree(root)
    if existing is not None:
        return WorktreeLaunch(
            root=existing.path,
            args=list(args),
            plan=existing.branch.removeprefix("relay/"),
            branch=existing.branch,
            switched=True,
        )
    return WorktreeLaunch(root=root, args=list(args))


def log_path(root: Path) -> Path:
    return root / ".whyline" / "relay" / "logs" / "console-run.log"


def stop_path(root: Path) -> Path:
    return root / ".whyline" / "relay" / "STOP"


def relay_argv(args: list[str], root: Path) -> list[str]:
    return [sys.executable, "-c", _RELAY_MAIN, *args, "--repo", str(root)]


class RelayProcess:
    def __init__(
        self,
        root: Path,
        args: list[str],
        *,
        on_line,
        on_exit,
        argv: list[str] | None = None,
        poll: float = 0.1,
    ) -> None:
        self.root = root
        self.args = args
        self._argv = argv if argv is not None else relay_argv(args, root)
        self._on_line = on_line
        self._on_exit = on_exit
        self._poll = poll
        self._proc: subprocess.Popen | None = None
        self._following = True

    def start(self) -> None:
        if self.args[:1] in (["start"], ["resume"]) and "--allow-dirty" not in self.args:
            from whyline.raaid import store as raaid_store

            raaid_store.commit_log(self.root)
            if self.args[0] == "start":  # a resumed task's base commit must not move
                from whyline.sdlc import pending

                pending.commit(self.root)
        path = log_path(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, "PYTHONUNBUFFERED": "1"}
        if os.name == "nt":
            group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        else:
            group = {"start_new_session": True}
        with path.open("w", encoding="utf-8") as log:
            self._proc = subprocess.Popen(
                self._argv,
                cwd=self.root,
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=env,
                **group,
            )
        threading.Thread(target=self._follow, args=(path,), daemon=True).start()

    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def wait(self, timeout: float | None = None) -> int:
        if self._proc is None:
            raise RuntimeError("Process not started")
        return self._proc.wait(timeout)

    def request_stop(self) -> None:
        """The relay checks for this file between agent turns: the current
        agent finishes, nothing new starts, and the run pauses cleanly."""
        target = stop_path(self.root)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("", encoding="utf-8")

    def interrupt(self) -> None:
        """Stops the relay now, like Ctrl+C: it ends the agent's turn and
        saves a paused state that Resume carries on from. Windows has no
        Ctrl+C for another process, so there it pauses after this turn."""
        if not self.running():
            return
        if os.name == "nt":
            self.request_stop()
        else:
            self._proc.send_signal(signal.SIGINT)

    def stop_following(self) -> None:
        """Stops reporting (the console is quitting); the relay keeps going."""
        self._following = False

    def _follow(self, path: Path) -> None:
        collected: list[str] = []
        pending = ""
        with path.open(encoding="utf-8", errors="replace") as reader:
            while self._following:
                chunk = reader.readline()
                if chunk:
                    pending += chunk
                    if pending.endswith("\n"):
                        line = pending.rstrip("\r\n")
                        collected.append(line)
                        self._on_line(line)
                        pending = ""
                    continue
                if self._proc is not None and self._proc.poll() is not None:
                    rest = reader.read()
                    for line in (pending + rest).splitlines():
                        collected.append(line)
                        self._on_line(line)
                    self._on_exit(self._proc.returncode, "\n".join(collected) + "\n")
                    return
                time.sleep(self._poll)
