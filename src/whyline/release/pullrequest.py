"""GitHub pull request helpers for relay delivery."""

from __future__ import annotations

import json
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from whyline.release.ready import Run, default_run
from whyline.sdlc import close as sdlc_close, workspace
from whyline.sdlc.docset import DocSet

_TASK_LINE = re.compile(r"^\s*[-*]\s+\[[ xX]\]\s+.*$")
_PR_URL_NUMBER = re.compile(r"/pull/(\d+)\b")
_RUN_URL = re.compile(r"/actions/runs/(\d+)\b")

_FAILED_BUCKETS = frozenset({"fail", "cancel"})
_PENDING_BUCKETS = frozenset({"pending"})
_FAILED_STATES = frozenset({
    "failure",
    "failed",
    "error",
    "cancelled",
    "timed_out",
    "startup_failure",
    "action_required",
    "stale",
})
_PENDING_STATES = frozenset({
    "pending",
    "queued",
    "in_progress",
    "waiting",
    "requested",
    "expected",
})
_PR_STATES = frozenset({"open", "merged", "closed"})


class PullRequestError(RuntimeError):
    """A GitHub pull request operation failed or was refused."""


@dataclass(frozen=True)
class PullRequest:
    number: int
    url: str


@dataclass(frozen=True)
class Checks:
    state: str
    failed: list[str] = field(default_factory=list)


def _ok(proc: object) -> bool:
    return getattr(proc, "returncode", 1) == 0


def _out(proc: object, name: str = "stdout") -> str:
    return (getattr(proc, name, "") or "").strip()


def _fail_text(proc: object) -> str:
    return _out(proc, "stderr") or _out(proc) or "no output"


def body(root: Path | str, *, plan_path: Path | str, docset: DocSet | None = None) -> str:
    """Build a pull request body from a plan's title, task lines, and optional docset links."""
    root_path = Path(root)
    plan_file = Path(plan_path)
    if not plan_file.is_absolute():
        plan_file = root_path / plan_file
    text = plan_file.read_text(encoding="utf-8")

    title = ""
    tasks: list[str] = []
    for line in text.splitlines():
        if not title and line.startswith("# "):
            title = line[2:].strip()
        if _TASK_LINE.match(line):
            tasks.append(line.strip())

    if not title:
        title = plan_file.stem

    parts = [f"# {title}"]
    if tasks:
        parts.extend(["", *tasks])

    if docset is not None:
        from whyline.sdlc import accept as sdlc_accept, demo as sdlc_demo

        docs = workspace.docs_root(root_path)
        try:
            lines = sdlc_accept.table(root_path, docs, docset)
        except Exception:  # information only: it never stops the pull request
            lines = []
        if lines:
            parts.extend(["", "## Acceptance", "", sdlc_accept.format_evidence_table(lines)])
        ev_files = sdlc_demo.evidence_files(docs, docset.slug)
        if ev_files:
            ev_links = [f"- [{Path(rel).name}]({rel})" for rel in ev_files]
            parts.extend(["", "## Evidence", "", *ev_links])
        links = sdlc_close.document_links(docs, docset)
        if links:
            parts.extend(["", "## Documents", "", *links])

    return "\n".join(parts).rstrip() + "\n"


def _write_temp_body(content: str) -> Path:
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", suffix=".md", delete=False
    ) as handle:
        handle.write(content)
        return Path(handle.name)


def ensure(
    root: Path | str,
    branch: str,
    base: str,
    title: str,
    body: str,
    *,
    run: Run = default_run,
) -> PullRequest:
    """Update the open pull request for `branch` -> `base`, or create one."""
    root_path = Path(root)
    listed = run(
        [
            "gh",
            "pr",
            "list",
            "--head",
            branch,
            "--base",
            base,
            "--state",
            "open",
            "--json",
            "number,url",
        ],
        cwd=root_path,
    )
    if not _ok(listed):
        raise PullRequestError(f"gh pr list failed: {_fail_text(listed)}")
    try:
        existing = json.loads(_out(listed) or "[]")
    except ValueError as exc:
        raise PullRequestError(f"gh pr list gave unreadable output: {exc}") from exc

    body_file = _write_temp_body(body)
    try:
        if existing:
            item = existing[0]
            number = int(item["number"])
            url = str(item["url"])
            edited = run(
                [
                    "gh",
                    "pr",
                    "edit",
                    str(number),
                    "--title",
                    title,
                    "--body-file",
                    str(body_file),
                ],
                cwd=root_path,
            )
            if not _ok(edited):
                raise PullRequestError(f"gh pr edit failed: {_fail_text(edited)}")
            return PullRequest(number=number, url=url)

        created = run(
            [
                "gh",
                "pr",
                "create",
                "--base",
                base,
                "--head",
                branch,
                "--title",
                title,
                "--body-file",
                str(body_file),
            ],
            cwd=root_path,
        )
        if not _ok(created):
            raise PullRequestError(f"gh pr create failed: {_fail_text(created)}")
        lines = [line.strip() for line in _out(created).splitlines() if line.strip()]
        url = lines[-1] if lines else ""
        match = _PR_URL_NUMBER.search(url)
        if not match:
            raise PullRequestError(f"gh pr create did not return a pull request URL: {url!r}")
        return PullRequest(number=int(match.group(1)), url=url)
    finally:
        body_file.unlink(missing_ok=True)


def checks(root: Path | str, number: int, *, run: Run = default_run) -> Checks:
    """Return the aggregate check state (`passing`, `failing`, `pending`, `none`) and failed names."""
    root_path = Path(root)
    proc = run(
        ["gh", "pr", "checks", str(number), "--json", "name,state,bucket"],
        cwd=root_path,
    )
    raw = _out(proc)
    if not raw:
        err = _out(proc, "stderr").lower()
        if _ok(proc) or "no checks" in err:
            return Checks(state="none", failed=[])
        raise PullRequestError(f"gh pr checks failed: {_fail_text(proc)}")
    try:
        items = json.loads(raw)
    except ValueError as exc:
        raise PullRequestError(f"gh pr checks gave unreadable output: {exc}") from exc
    if not items:
        return Checks(state="none", failed=[])

    failed: list[str] = []
    pending = False
    for item in items:
        name = str(item.get("name", ""))
        bucket = str(item.get("bucket", "")).strip().lower()
        check_state = str(item.get("state", "")).strip().lower()
        if bucket in _FAILED_BUCKETS or (not bucket and check_state in _FAILED_STATES):
            failed.append(name)
        elif bucket in _PENDING_BUCKETS or (not bucket and check_state in _PENDING_STATES):
            pending = True

    if failed:
        return Checks(state="failing", failed=failed)
    if pending:
        return Checks(state="pending", failed=[])
    return Checks(state="passing", failed=[])


def failed_run(root: Path | str, number: int, *, run: Run = default_run) -> str:
    """The GitHub Actions run id behind the pull request's first failed check, or ""."""
    proc = run(
        ["gh", "pr", "checks", str(number), "--json", "name,state,bucket,link"],
        cwd=Path(root),
    )
    try:
        items = json.loads(_out(proc) or "[]")
    except ValueError:
        return ""
    for item in items if isinstance(items, list) else []:
        bucket = str(item.get("bucket", "")).strip().lower()
        check_state = str(item.get("state", "")).strip().lower()
        if bucket in _FAILED_BUCKETS or (not bucket and check_state in _FAILED_STATES):
            match = _RUN_URL.search(str(item.get("link", "")))
            if match:
                return match.group(1)
    return ""


def _repo_flag(root: Path, run: Run) -> list[str]:
    """`--repo owner/name`, or nothing when origin isn't a GitHub address.

    With --repo, gh only merges and deletes the branch on GitHub. Without it, gh
    also switches branches and deletes the local one, which git refuses in a plan
    worktree, so a merge that worked would be reported as failed.
    """
    from whyline.release import setup_github

    owner_repo = setup_github.owner_repo(_out(run(["git", "remote", "get-url", "origin"], cwd=root)))
    return ["--repo", owner_repo] if owner_repo else []


def merge(
    root: Path | str, number: int, *, run: Run = default_run, allow_no_checks: bool = False
) -> str:
    """Merge pull request `number` when checks are passing; return the merge commit sha.

    `allow_no_checks` also accepts a pull request with no checks at all, for a project
    without CI. Failing or pending checks are always refused.
    """
    root_path = Path(root)
    current = checks(root_path, number, run=run)
    if current.state != "passing" and not (allow_no_checks and current.state == "none"):
        detail = f" ({', '.join(current.failed)})" if current.failed else ""
        raise PullRequestError(
            f"Refusing to merge pull request #{number}: checks are {current.state}{detail}."
        )

    merged = run(
        ["gh", "pr", "merge", str(number), "--merge", "--delete-branch",
         *_repo_flag(root_path, run)],
        cwd=root_path,
    )
    if not _ok(merged):
        # gh can fail after GitHub has merged; believe GitHub, not the exit code.
        try:
            already = state(root_path, number, run=run) == "merged"
        except PullRequestError:
            already = False
        if not already:
            raise PullRequestError(f"gh pr merge failed: {_fail_text(merged)}")

    viewed = run(
        ["gh", "pr", "view", str(number), "--json", "mergeCommit"],
        cwd=root_path,
    )
    if not _ok(viewed):
        raise PullRequestError(f"gh pr view failed: {_fail_text(viewed)}")
    try:
        data = json.loads(_out(viewed) or "{}")
    except ValueError as exc:
        raise PullRequestError(f"gh pr view gave unreadable output: {exc}") from exc

    commit = data.get("mergeCommit")
    if isinstance(commit, dict):
        sha = str(commit.get("oid") or commit.get("sha") or "").strip()
    elif isinstance(commit, str):
        sha = commit.strip()
    else:
        sha = ""
    if not sha:
        raise PullRequestError(f"gh pr view returned no merge commit sha for #{number}")
    return sha


def state(root: Path | str, number: int, *, run: Run = default_run) -> str:
    """Return the pull request state: `open`, `merged`, or `closed`."""
    root_path = Path(root)
    viewed = run(
        ["gh", "pr", "view", str(number), "--json", "state"],
        cwd=root_path,
    )
    if not _ok(viewed):
        raise PullRequestError(f"gh pr view failed: {_fail_text(viewed)}")
    try:
        data = json.loads(_out(viewed) or "{}")
    except ValueError as exc:
        raise PullRequestError(f"gh pr view gave unreadable output: {exc}") from exc

    pr_state = str(data.get("state", "")).strip().lower()
    if pr_state not in _PR_STATES:
        raise PullRequestError(f"gh pr view returned unexpected state: {pr_state!r}")
    return pr_state
