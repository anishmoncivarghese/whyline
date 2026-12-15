"""The plain-text summary of what a RAAID fix run changed, with no agent call."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path

from whyline.raaid import fix, fixrun, guard


def _git(worktree: Path | str, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(worktree), *args], capture_output=True, text=True, check=False
    )
    return (done.stdout or "").strip() if done.returncode == 0 else ""


def _identity(item) -> tuple[str, str]:
    if isinstance(item, str):
        return item, ""
    return str(getattr(item, "id", "")), str(getattr(item, "title", "") or "")


def _names(message: str, item_id: str) -> bool:
    """True when ``item_id`` appears in ``message`` as a whole token (ISS-1 is not ISS-12)."""
    start = message.find(item_id)
    while start != -1:
        end = start + len(item_id)
        before = message[start - 1] if start else " "
        after = message[end] if end < len(message) else " "
        if not (before.isalnum() or after.isalnum()):
            return True
        start = message.find(item_id, start + 1)
    return False


def summary(worktree: Path | str, base: str, head: str, items) -> str:
    """One entry per item with its commit subjects, the diff stat, then unnamed items."""
    log = _git(worktree, "log", "--format=%H%x1f%s%x1f%B%x1e", f"{base}..{head}")
    commits = []
    for record in log.split("\x1e"):
        parts = record.strip().split("\x1f")
        if len(parts) == 3:
            commits.append((parts[1], parts[2]))
    lines: list[str] = []
    unnamed: list[str] = []
    for item in items:
        item_id, title = _identity(item)
        if not item_id:
            continue
        lines.append(f"{item_id} · {title}" if title else item_id)
        subjects = [subject for subject, body in commits if _names(body, item_id)]
        lines.extend(f"  {subject}" for subject in subjects)
        if not subjects:
            unnamed.append(item_id)
    stat = _git(worktree, "diff", "--stat", f"{base}..{head}")
    if stat:
        lines.extend(["", stat])
    if unnamed:
        lines.append("")
        lines.extend(f"{item_id}: no commit names it" for item_id in unnamed)
    return "\n".join(lines)


# ---- what the user does with a fix-ready change ------------------------------------

STALE = "This change was updated after you saw it. Review it again."
DISCARDED = "Discarded by you"
_FEEDBACK_CUT = 4000


@dataclass
class ApproveResult:
    state: str = "refused"  # pushed | not pushed | needs approval again | refused | no pull request
    pr: dict | None = None
    reason: str = ""


def _try(run, worktree: Path | str, *args: str):
    return run(["git", "-C", str(worktree), *args], capture_output=True, text=True, check=False)


def _why(done) -> str:
    text = (getattr(done, "stderr", "") or getattr(done, "stdout", "") or "").strip()
    return text.splitlines()[-1] if text else "git failed"


def _plan_file(root: Path, state) -> Path | None:
    for base in (root, Path(state.worktree) if state.worktree else None):
        if base is None:
            continue
        for suffix in (".plan.md", ".plan"):
            candidate = base / "plans" / f"{state.plan}{suffix}"
            if candidate.is_file():
                return candidate
    return None


def _title(plan_file: Path | None, fallback: str) -> str:
    if plan_file is not None:
        for line in plan_file.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("# "):
                return line[2:].strip()
    return fallback


def _items(root: Path, ids) -> list:
    wanted = set(ids)
    return [i for i in fixrun._store().load(root) if getattr(i, "id", "") in wanted]


def _fetch(worktree: Path, run, gitflow) -> None:
    if gitflow is None:
        try:
            from whyline import gitflow
        except ImportError:
            gitflow = None
    if gitflow is not None:
        gitflow.freshen(worktree, run=run)
    else:
        _try(run, worktree, "fetch", "origin")


def approve(root: Path | str, sha: str, *, by: str, run=None, gitflow=None, pullrequest=None,
            settings=None) -> ApproveResult:
    """Push the fix and open its pull request, for the exact commit the user saw."""
    root = Path(root)
    run = run or subprocess.run
    state = fixrun.load(root)
    if state is None or state.stage != "fix_ready" or not sha or sha != state.head_sha:
        return ApproveResult("refused", None, STALE)
    worktree = Path(state.worktree)
    branch = state.branch or f"relay/{state.plan}"
    default = fixrun._default_branch(root)
    _fetch(worktree, run, gitflow)
    tip = fixrun._git(run, str(worktree), "rev-parse", f"origin/{default}")
    if tip and tip != state.base_sha:
        return _rebase(root, state, worktree, tip, default, run, settings)
    pushed = _try(run, worktree, "push", "-u", "origin", branch)
    if pushed.returncode != 0:
        return ApproveResult("not pushed", None, _why(pushed))
    if pullrequest is None:
        try:
            from whyline.release import pullrequest
        except ImportError:
            return ApproveResult("no pull request", None, "Pull requests are not available here")
    plan_file = _plan_file(root, state)
    try:
        made = pullrequest.ensure(root, branch, default, _title(plan_file, state.plan),
                                  pullrequest.body(root, plan_path=plan_file), run=run)
    except Exception as exc:
        return ApproveResult("no pull request", None, f"Pushed, but the pull request failed: {exc}")
    state.pr = {"number": made.number, "url": made.url}
    state.stage, state.reason = "pr_open", ""
    fixrun.save(root, state)
    fixrun._log(root, f"{state.run_id} approved by {by}: pull request #{made.number}")
    return ApproveResult("pushed", state.pr, "")


def _rebase(root: Path, state, worktree: Path, tip: str, default: str, run, settings) -> ApproveResult:
    done = _try(run, worktree, "rebase", f"origin/{default}")
    if done.returncode != 0:
        _try(run, worktree, "rebase", "--abort")
        return ApproveResult("not pushed", None,
                             f"origin/{default} moved and the rebase conflicted: {_why(done)}")
    try:
        if settings is None:
            settings = fixrun.raaid_settings.load(root)
        refusals = guard.check(str(worktree), tip, _items(root, state.items), settings)
    except Exception as exc:
        refusals = [str(exc)]
    if refusals:
        _try(run, worktree, "reset", "--hard", state.head_sha)
        return ApproveResult("not pushed", None, "; ".join(refusals))
    state.base_sha = tip
    state.head_sha = fixrun._git(run, str(worktree), "rev-parse", "HEAD")
    fixrun.save(root, state)
    fixrun._log(root, f"{state.run_id} rebased onto origin/{default}: {state.head_sha}")
    return ApproveResult("needs approval again", None,
                         f"origin/{default} moved; the change was rebased onto it")


def _next_task_id(text: str) -> str:
    found = [int(m.group(1)) for m in re.finditer(r"^- \[.\] REV-(\d+)", text, re.M)]
    return f"REV-{max(found, default=0) + 1}"


def revise(root: Path | str, feedback: str, *, by: str, deps=None) -> fixrun.RunState:
    """Add the user's feedback to the fix plan as one task and run the fix again on the same branch."""
    root = Path(root)
    deps = deps or fixrun.Deps()
    run = deps.run or subprocess.run
    state = fixrun.load(root)
    if state is None or state.stage != "fix_ready":
        return state or fixrun.RunState(stage="done", reason="Nothing is waiting for changes")
    plan_file = _plan_file(root, state)
    if plan_file is None:
        return replace(state, reason=f"The fix plan {state.plan} was not found")
    try:
        fixrun.acquire(root, pid_alive=deps.pid_alive)
    except fixrun.FixBusy as exc:
        return replace(state, reason=str(exc))
    try:
        said = " ".join(feedback.split())[:_FEEDBACK_CUT]
        text = plan_file.read_text(encoding="utf-8")
        task = f"- [ ] {_next_task_id(text)}: Apply the reviewer's feedback: \"{said}\"\n"
        plan_file.write_text(text.rstrip("\n") + "\n\n" + task, encoding="utf-8", newline="\n")
        state.stage, state.pid, state.reason = "fixing", os.getpid(), ""
        fixrun._mark(root, state.items, "fixing")
        fixrun.save(root, state)
        fixrun._log(root, f"{state.run_id} revising for {by}")
        try:
            return _refix(root, state, plan_file, deps, run)
        except Exception as exc:
            fixrun._fail(root, state, f"The fix run crashed: {exc}")
            raise
    finally:
        fixrun.release(root)


def _refix(root: Path, state, plan_file: Path, deps, run) -> fixrun.RunState:
    settings = fixrun.raaid_settings.load(root)
    result = fix.run_fix(root, plan_file, popen=deps.popen, clock=deps.clock,
                         settings=settings, run=run)
    state.branch = result.branch or state.branch
    state.worktree = result.worktree or state.worktree
    if result.state != "done":
        return fixrun._fail(root, state, result.reason or f"The relay {result.state}")
    state.stage = "checking"
    fixrun.save(root, state)
    base = fixrun._git(run, state.worktree, "merge-base",
                       f"origin/{fixrun._default_branch(root)}", "HEAD")
    head = fixrun._git(run, state.worktree, "rev-parse", "HEAD")
    refusals = guard.check(state.worktree, base, _items(root, state.items), settings)
    if refusals:
        return fixrun._fail(root, state, "; ".join(refusals))
    state.base_sha, state.head_sha, state.stage = base, head, "fix_ready"
    fixrun._mark(root, state.items, "fix_ready")
    fixrun.save(root, state)
    fixrun._log(root, f"{state.run_id} fix_ready {head}")
    if deps.notify:
        deps.notify(root, state)
    return state


def discard(root: Path | str, *, by: str, run=None) -> fixrun.RunState | None:
    """Throw the change away: items Fix failed, local worktree and branch removed, nothing remote."""
    root = Path(root)
    run = run or subprocess.run
    state = fixrun.load(root)
    if state is None or state.stage in fixrun._ENDED or state.stage in fixrun._RUNNING:
        return state
    fixrun._fail(root, state, DISCARDED)
    fixrun._log(root, f"{state.run_id} discarded by {by}")
    if state.worktree:
        _try(run, root, "worktree", "remove", "--force", state.worktree)
        _try(run, root, "worktree", "prune")
    if state.branch:
        _try(run, root, "branch", "-D", state.branch)
    return state
