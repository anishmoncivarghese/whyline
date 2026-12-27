"""Merge a plan's pull request, fast-forward the default branch, and clean up."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from whyline import gitflow, worktrees
from whyline.gitflow import Fetch
from whyline.release import pullrequest
from whyline.release.ready import Run, default_run


@dataclass(frozen=True)
class MergeResult:
    number: int
    base: str
    merge_sha: str
    branch: str
    fast_forwarded: bool
    default_branch_note: str
    worktree_removed: bool
    worktree_kept_reason: str
    branch_deleted: bool
    branch_kept_reason: str

    def format_summary(self, *, automatic: bool = False) -> str:
        head = (
            f"Merged #{self.number} automatically"
            if automatic
            else f"Merged #{self.number} into {self.base}"
        )
        lines = [head]
        cleaned: list[str] = []
        kept: list[str] = []

        if self.fast_forwarded:
            cleaned.append(f"fast-forwarded {self.base}")
        elif self.default_branch_note:
            kept.append(self.default_branch_note)

        if self.worktree_removed:
            cleaned.append("removed worktree")
        elif self.worktree_kept_reason:
            kept.append(self.worktree_kept_reason)

        if self.branch_deleted and self.branch:
            cleaned.append(f"deleted branch {self.branch}")
        elif self.branch_kept_reason:
            kept.append(self.branch_kept_reason)

        if cleaned:
            lines.append("Cleaned up: " + ", ".join(cleaned))
        if kept:
            lines.extend(kept)
        return "\n".join(lines)


def _ok(proc: object) -> bool:
    return getattr(proc, "returncode", 1) == 0


def _out(proc: object, name: str = "stdout") -> str:
    return (getattr(proc, name, "") or "").strip()


def project_root(path: Path | str, *, run: Run = default_run) -> Path:
    """Resolve the main repository folder for `path` (which may be a linked worktree)."""
    target = Path(path).resolve()
    res = run(["git", "rev-parse", "--git-common-dir"], cwd=target)
    if _ok(res):
        common = _out(res)
        if common:
            common_path = Path(common)
            if not common_path.is_absolute():
                common_path = (target / common_path).resolve()
            else:
                common_path = common_path.resolve()
            if common_path.name == ".git":
                return common_path.parent
    return target


def _fetch_default(root: Path, base: str, run: Run, fetch: Fetch | None) -> bool:
    try:
        if fetch is not None:
            res = fetch(root, base)
            return res is None or _ok(res)
        res = run(["git", "fetch", "origin", base], cwd=root)
        return _ok(res)
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return False


def _current_branch(path: Path, run: Run) -> str:
    res = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=path)
    return _out(res) if _ok(res) else ""


def _is_clean(path: Path, run: Run) -> bool:
    """No changes, apart from the RAAID log, which whyline itself writes at any time.

    Ignoring the log is safe: `git merge --ff-only` refuses when it would touch it.
    """
    res = run(["git", "status", "--porcelain", "--", ".", ":(exclude).whyline/raaid.jsonl"],
              cwd=path)
    return _ok(res) and not _out(res)


def merge_plan(
    root: Path | str,
    worktree: Path | str | None,
    number: int,
    *,
    run: Run = default_run,
    fetch: Fetch | None = None,
    allow_no_checks: bool = False,
) -> MergeResult:
    """Merge PR `number`, fast-forward `root`'s default branch if safe, and clean up `worktree`.

    This is the single entry point called by the console Merge button,
    automatic merge when Who merges is Automatic, `whyline pr merge`,
    and the Telegram `merge` verb. `allow_no_checks` is only for a merge the user asked
    for by hand on a project without CI.
    """
    root_path = Path(root)
    wt_path = Path(worktree) if worktree is not None else None
    has_separate_wt = wt_path is not None and wt_path.resolve() != root_path.resolve()

    base = gitflow.default_branch(root_path, run=run)
    branch = _current_branch(wt_path, run) if wt_path is not None else ""
    if branch in ("", "HEAD", base):
        branch = ""

    # 1. Merge on GitHub (refuses unless checks pass).
    merge_sha = pullrequest.merge(
        wt_path or root_path, number, run=run, allow_no_checks=allow_no_checks
    )

    # 2. Fetch and fast-forward the project folder's default branch when checked out and clean.
    behind_msg = f"{base} is behind GitHub; pull when ready"
    fast_forwarded = False
    default_branch_note = behind_msg
    if _fetch_default(root_path, base, run, fetch):
        if _current_branch(root_path, run) == base and _is_clean(root_path, run):
            ff = run(["git", "merge", "--ff-only", f"origin/{base}"], cwd=root_path)
            if _ok(ff):
                fast_forwarded = True
                default_branch_note = f"fast-forwarded {base}"

    # 3. Remove the worktree with worktrees.remove (refuses on uncommitted changes).
    worktree_removed = False
    worktree_kept_reason = ""
    if has_separate_wt and wt_path is not None:
        try:
            worktrees.remove(root_path, wt_path)
            worktree_removed = True
        except worktrees.WorktreeError as exc:
            worktree_kept_reason = f"kept worktree {wt_path}: {exc}"

    # 4. Delete the local branch with `git branch -d` only when `worktrees.branch_merged`.
    branch_deleted = False
    branch_kept_reason = ""
    if branch:
        if has_separate_wt and not worktree_removed:
            branch_kept_reason = f"kept branch {branch}: worktree still checked out"
        elif not worktrees.branch_merged(root_path, branch, base):
            branch_kept_reason = f"kept branch {branch}: not merged into origin/{base}"
        else:
            deleted = run(["git", "branch", "-d", branch], cwd=root_path)
            if _ok(deleted):
                branch_deleted = True
            else:
                detail = _out(deleted, "stderr") or _out(deleted) or "git branch -d failed"
                branch_kept_reason = f"kept branch {branch}: {detail}"

    return MergeResult(
        number=number,
        base=base,
        merge_sha=merge_sha,
        branch=branch,
        fast_forwarded=fast_forwarded,
        default_branch_note=default_branch_note,
        worktree_removed=worktree_removed,
        worktree_kept_reason=worktree_kept_reason,
        branch_deleted=branch_deleted,
        branch_kept_reason=branch_kept_reason,
    )


__all__ = [
    "MergeResult",
    "merge_plan",
    "project_root",
]
