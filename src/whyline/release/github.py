"""Release steps 4-9: commit, checks, push, CI, tag and GitHub release."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from collections.abc import Callable, Collection, Sequence
from pathlib import Path

from whyline import delivery, worktrees
from whyline.release import config as release_config, pullrequest, record as release_record, setup_github
from whyline.release.ci_failure import Failure, diagnose
from whyline.release.config import ReleaseConfig
from whyline.release.engine import Step
from whyline.release.ready import default_run

Run = Callable[..., object]
Sleep = Callable[[float], None]
Now = Callable[[], float]
OnProgress = Callable[[str], None]
# run_shell(command, root, on_line) -> (returncode, all output lines)
RunShell = Callable[[str, Path, Callable[[str], None]], "tuple[int, list[str]]"]

POLL_SECONDS = 15
NO_CI_SECONDS = 2 * 60
# ci.yml with Windows takes 65-75 minutes; two hours leaves room for a slow queue.
CI_TIMEOUT_SECONDS = 120 * 60
NETWORK_TIMEOUT = 300.0
GH_RETRIES = 5
_FAILED = {"failure", "cancelled", "timed_out", "startup_failure", "action_required", "stale"}


class StepError(RuntimeError):
    """A release step failed; the message is shown to the user."""

    def __init__(self, message: str, *, open_pr: bool = False,
                 failure: Failure | None = None, kind: str = "",
                 data: dict | None = None) -> None:
        super().__init__(message)
        self.open_pr = open_pr
        self.failure = failure
        self.kind = kind
        self.data = dict(data or {})


def _ci_timeout(sha: str, progress: str, runs: list[dict] | None = None) -> StepError:
    """CI has not failed, only not finished: Resolve offers to keep waiting."""
    minutes = CI_TIMEOUT_SECONDS // 60
    url = next((str(r.get("url", "")) for r in runs or []
                if r.get("status") != "completed" and r.get("url")), "")
    return StepError(
        f"CI is still running after {minutes} minutes{progress}; resume to keep waiting",
        kind="ci-timeout", data={"sha": sha, "url": url, "minutes": minutes})


def _out(proc: object, name: str = "stdout") -> str:
    return (getattr(proc, name, "") or "").strip()


def _tail(text: str, count: int = 20) -> str:
    return "\n".join(text.splitlines()[-count:])


def _fail_text(proc: object) -> str:
    return _tail(_out(proc, "stderr") or _out(proc)) or "no output"


def _ok(proc: object) -> bool:
    return getattr(proc, "returncode", 1) == 0


def _git(root: Path, run: Run, *args: str, timeout: float | None = None) -> object:
    if timeout is None:
        return run(["git", *args], cwd=root)
    return run(["git", *args], cwd=root, timeout=timeout)


def _head(root: Path, run: Run) -> str:
    proc = _git(root, run, "rev-parse", "HEAD")
    if not _ok(proc):
        raise StepError(f"git rev-parse HEAD failed: {_fail_text(proc)}")
    return _out(proc)


def gh_json(root: Path, run: Run, args: list[str]) -> object:
    """Run a `gh ... --json` command and return its parsed output."""
    proc = run(["gh", *args], cwd=root)
    name = " ".join(args[:2])
    if not _ok(proc):
        raise StepError(f"gh {name} failed: {_fail_text(proc)}")
    try:
        return json.loads(_out(proc) or "[]")
    except ValueError as exc:
        raise StepError(f"gh {name} gave unreadable output: {exc}") from exc


class SlowGh:
    """Counts gh polls in a row that got no answer; a good reply resets the count."""

    def __init__(self, detail: OnProgress, limit: int = GH_RETRIES) -> None:
        self.detail = detail
        self.limit = limit
        self.misses = 0

    def poll(self, root: Path, run: Run, args: list[str]) -> object | None:
        """gh_json, but a timeout, OSError or failing gh gives None until `limit` in a row."""
        try:
            proc = run(["gh", *args], cwd=root)
            if not _ok(proc):
                raise OSError(_fail_text(proc))
        except (subprocess.TimeoutExpired, OSError):
            self.misses += 1
            if self.misses >= self.limit:
                raise StepError(
                    f"GitHub didn't answer {self.limit} times in a row; "
                    "check your connection and resume"
                ) from None
            self.detail(f"GitHub is slow to answer ({self.misses} of {self.limit})")
            return None
        self.misses = 0
        name = " ".join(args[:2])
        try:
            return json.loads(_out(proc) or "[]")
        except ValueError as exc:
            raise StepError(f"gh {name} gave unreadable output: {exc}") from exc


_PASSED_RUN = {"success", "skipped", "neutral"}


def failed_error(root: Path, run: Run, run_id: object, *, name: str = "",
                 url: str = "", ignored: Collection[str] = (), kind: str = "") -> StepError:
    """A StepError saying why run `run_id` failed; name and url fill what gh couldn't."""
    failure = diagnose(root, run_id, run=run, ignore=ignored)
    failure.workflow = failure.workflow or name
    failure.url = failure.url or url
    data = {"workflow": failure.workflow, "url": failure.url} if kind else {}
    return StepError(failure.text(), failure=failure, kind=kind, data=data)


def _run_outcome(root: Path, run: Run, item: dict, ignored: set[str]) -> int | StepError:
    """1 when the run has passed, 0 while it is still going, a StepError when it failed.

    With nothing to ignore, or once a run has passed, the run's own result is
    used. Otherwise its jobs are read: jobs named in ci_ignore are left out, a
    failed job that is not ignored fails the release, and the run counts as
    passed once every other job has passed, even while an ignored one runs on.
    """
    name = item.get("name", "")
    done = item.get("status") == "completed"
    failed = done and item.get("conclusion") in _FAILED
    if not ignored or (done and not failed):
        if failed:
            return failed_error(root, run, item.get("databaseId", ""),
                                name=name, url=str(item.get("url", "")))
        return 1 if done else 0
    data = gh_json(root, run, ["run", "view", str(item.get("databaseId", "")), "--json", "jobs"])
    jobs = data.get("jobs", []) if isinstance(data, dict) else []
    kept = [j for j in jobs if j.get("name") not in ignored]
    for job in kept:
        if job.get("status") == "completed" and job.get("conclusion") in _FAILED:
            return failed_error(root, run, item.get("databaseId", ""),
                                name=name, url=str(item.get("url", "")), ignored=ignored)
    if not jobs:
        if failed:
            return failed_error(root, run, item.get("databaseId", ""),
                                name=name, url=str(item.get("url", "")))
        return 1 if done else 0
    return 1 if all(j.get("status") == "completed" for j in kept) else 0


def shell_runner(command: str, root: Path, on_line: Callable[[str], None]) -> tuple[int, list[str]]:
    proc = subprocess.Popen(
        command, shell=True, cwd=root, text=True, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    lines: list[str] = []
    assert proc.stdout is not None
    for raw in proc.stdout:
        line = raw.rstrip("\n")
        lines.append(line)
        on_line(line)
    return proc.wait(), lines


def open_pr(root: Path, branch: str, *, run: Run = default_run) -> str:
    """The Open PR action offered after a protected-branch rejection."""
    proc = run(["gh", "pr", "create", "--fill", "--base", branch], cwd=root)
    if not _ok(proc):
        raise StepError(f"gh pr create failed: {_fail_text(proc)}")
    return _out(proc)


def build_steps(
    root: Path,
    cfg: ReleaseConfig,
    version: str,
    *,
    changed_files: Callable[[], Sequence[Path]] = lambda: (),
    notes_path: Path | None = None,
    run: Run = default_run,
    run_shell: RunShell = shell_runner,
    sleep: Sleep = time.sleep,
    now: Now = time.monotonic,
    on_progress: OnProgress | None = None,
    protected: bool | None = None,
    who_merges: str | None = None,
) -> list[Step]:
    tag = f"v{version}"
    message = f"chore: release {tag}"
    branch = cfg.branch
    release_branch = f"release/{tag}"
    detail = on_progress or (lambda text: None)
    if protected is None:
        repo = setup_github.owner_repo(setup_github._origin(root, run))
        rule = setup_github.branch_protection(repo, branch, run=run) if repo else None
        is_protected = isinstance(rule, dict)
    else:
        is_protected = bool(protected)
    who = who_merges if who_merges is not None else delivery.run_who_merges(root)
    pr_state: dict[str, object] = {}

    def release_paths() -> list[str]:
        paths = [*changed_files(), *([notes_path] if notes_path else []),
                 *release_config.pending(root)]
        wanted: list[str] = []
        for path in paths:
            full = path if path.is_absolute() else root / path
            if full.exists() and str(full) not in wanted:
                wanted.append(str(full))
        return wanted

    def release_commit_in_history() -> bool:
        # The subject names the version, so a match anywhere in HEAD's history
        # is this release's commit, even with a merge of main on top of it.
        proc = _git(root, run, "log", "--format=%s", "--fixed-strings",
                    f"--grep={message}", "HEAD")
        return _ok(proc) and message in _out(proc).splitlines()

    def committed() -> bool:
        proc = _git(root, run, "log", "-1", "--format=%s")
        if _ok(proc) and _out(proc) == message:
            return True
        if not release_commit_in_history():
            return False
        wanted = release_paths()
        if not wanted:
            return True
        status = _git(root, run, "status", "--porcelain", "--", *wanted)
        return _ok(status) and not _out(status)

    def archive_plans() -> None:
        """Move finished plans to plans/done here when Bring in main, which does it, is skipped."""
        from whyline.release import source

        if (delivery.deliver_as(root, run=run) == "pr"
                and _out(_git(root, run, "rev-parse", "--abbrev-ref", "HEAD")) == branch):
            try:
                source.archive_finished_plans(root, run=run)
            except RuntimeError as exc:  # tidying up never stops a release
                detail(f"Could not move finished plans to plans/done: {exc}")

    def commit(cancel: threading.Event) -> None:
        archive_plans()
        wanted = release_paths()
        if wanted:
            proc = _git(root, run, "add", "--", *wanted)
            if not _ok(proc):
                raise StepError(f"git add failed: {_fail_text(proc)}")
        staged = _git(root, run, "diff", "--cached", "--quiet")
        if staged.returncode == 0 and release_commit_in_history():
            # Nothing new to commit and the release commit is already made
            # (main was merged after it): the step is done, not failed.
            release_config.clear_pending(root)
            return
        proc = _git(root, run, "commit", "-m", message)
        if not _ok(proc):
            raise StepError(f"git commit failed: {_fail_text(proc)}")
        release_config.clear_pending(root)

    def run_recorded(command: str) -> tuple[int, list[str]]:
        """Run a check and put its result in the release record."""
        started = time.monotonic()
        code, lines = run_shell(command, root, lambda line: detail(f"{command}: {line}"))
        release_record.update(root, check=release_record.CheckRecord(
            command=command, exit_code=code, seconds=time.monotonic() - started))
        return code, lines

    def checks(cancel: threading.Event) -> bool | None:
        for command in cfg.checks:
            if cancel.is_set():
                return False
            detail(f"Running {command}")
            code, lines = run_recorded(command)
            if code != 0:
                tail = _tail(chr(10).join(lines))
                raise StepError(f"Check failed: {command}\n{tail}", kind="check-failed",
                                data={"command": command,
                                      "tail": _tail(chr(10).join(lines), 40)})
        for command in cfg.warn_checks:
            if cancel.is_set():
                return False
            detail(f"Running {command} (warning only)")
            code, lines = run_recorded(command)
            if code != 0:
                tail = _tail(chr(10).join(lines))
                msg = f"Warning: check failed: {command}"
                if tail:
                    msg = f"{msg}\n{tail}"
                detail(msg)
        return None

    def push(cancel: threading.Event) -> None:
        _git(root, run, "fetch", "origin", branch, timeout=NETWORK_TIMEOUT)
        remote = f"origin/{branch}"
        if _ok(_git(root, run, "rev-parse", "--verify", "--quiet", remote)):
            if not _ok(_git(root, run, "merge-base", "--is-ancestor", remote, "HEAD")):
                raise StepError(f"{remote} has commits this branch doesn't; merge them first",
                                kind="push-behind")
        proc = _git(root, run, "push", "origin", f"HEAD:{branch}", timeout=NETWORK_TIMEOUT)
        if not _ok(proc):
            text = f"{_out(proc, 'stderr')}\n{_out(proc)}"
            if "protected branch" in text or "GH006" in text:
                raise StepError(
                    f"{branch} is protected; open a pull request instead", open_pr=True
                )
            raise StepError(f"git push failed: {_fail_text(proc)}")
        try:
            update_other_checkout()
        except Exception as exc:  # a warning, never a failed release
            detail(f"Could not update the other {branch} checkout: {exc}")

    def update_other_checkout() -> None:
        other = worktrees.default_branch_worktree(root)
        if other is None or other.resolve() == root.resolve():
            return
        status = _git(other, run, "status", "--porcelain")
        if not _ok(status):
            detail(f"Could not read the {branch} checkout at {other}: {_fail_text(status)}")
            return
        if _out(status):
            detail(f"Your {branch} checkout at {other} has changes; update it with git pull")
            return
        fetched = _git(other, run, "fetch", "origin", branch, timeout=NETWORK_TIMEOUT)
        merged = _git(other, run, "merge", "--ff-only", f"origin/{branch}")
        if not _ok(fetched) or not _ok(merged):
            detail(f"Could not update {other}: {_fail_text(merged if _ok(fetched) else fetched)}")
            return
        detail(f"Updated {other} to {tag}")

    def pushed() -> bool:
        proc = _git(root, run, "ls-remote", "origin", f"refs/heads/{branch}",
                    timeout=NETWORK_TIMEOUT)
        if not _ok(proc) or not _out(proc):
            return False
        return _out(proc).split()[0] == _head(root, run)

    def ci(cancel: threading.Event) -> bool | None:
        sha = _head(root, run)
        ignored = set(cfg.ci_ignore)
        started = now()
        slow = SlowGh(detail)
        while True:
            if cancel.is_set():
                return False
            runs = slow.poll(root, run, ["run", "list", "--commit", sha, "--json",
                                         "databaseId,name,status,conclusion,url,attempt"])
            if runs is None:
                if now() - started >= CI_TIMEOUT_SECONDS:
                    raise _ci_timeout(sha, "")
                sleep(POLL_SECONDS)
                continue
            # A name in ci_ignore is a whole workflow or one job inside one.
            runs = [r for r in runs if r.get("name") not in ignored]
            finished = 0
            for item in runs:
                outcome = _run_outcome(root, run, item, ignored)
                if isinstance(outcome, StepError):
                    raise outcome
                finished += outcome
            elapsed = now() - started
            if runs and finished == len(runs):
                detail(f"{finished} of {len(runs)} checks")
                for item in runs:
                    release_record.update(root, ci=release_record.CiRecord(
                        workflow=str(item.get("name") or ""),
                        run_id=item.get("databaseId") or "",
                        url=str(item.get("url") or ""),
                        attempts=int(item.get("attempt") or 1)))
                return None
            if not runs and elapsed >= NO_CI_SECONDS:
                if not pushed():
                    # CI only runs on pushed commits: without this, a commit made after
                    # the push step would be tagged untested as "no CI configured".
                    raise StepError(
                        f"{sha[:7]} is not on origin/{branch}, so no CI ran on it; "
                        f"push it to {branch}, then resume")
                detail("no CI configured")
                return None
            if elapsed >= CI_TIMEOUT_SECONDS:
                raise _ci_timeout(sha, f" ({finished} of {len(runs)} checks)", runs)
            detail(f"{finished} of {len(runs)} checks" if runs else "Waiting for CI to start")
            sleep(POLL_SECONDS)

    def _find_pr(*, state: str = "all") -> dict | None:
        proc = run(
            [
                "gh", "pr", "list",
                "--head", release_branch,
                "--base", branch,
                "--state", state,
                "--json", "number,url,state,mergeCommit",
            ],
            cwd=root,
        )
        if not _ok(proc):
            return None
        try:
            items = json.loads(_out(proc) or "[]")
        except ValueError:
            return None
        if not isinstance(items, list) or not items:
            return None
        return items[0]

    def _pr_number() -> int | None:
        if "number" in pr_state:
            return int(pr_state["number"])  # type: ignore[arg-type]
        item = _find_pr(state="open") or _find_pr(state="all")
        if item is not None and item.get("number") is not None:
            pr_state["number"] = int(item["number"])
            return int(item["number"])
        return None

    def branch_pushed() -> bool:
        proc = _git(root, run, "ls-remote", "origin", f"refs/heads/{release_branch}",
                    timeout=NETWORK_TIMEOUT)
        if _ok(proc) and _out(proc) and _out(proc).split()[0] == _head(root, run):
            return True
        return _find_pr(state="merged") is not None

    def push_branch(cancel: threading.Event) -> None:
        proc = _git(root, run, "push", "origin", f"HEAD:refs/heads/{release_branch}",
                    timeout=NETWORK_TIMEOUT)
        if not _ok(proc):
            raise StepError(f"git push of {release_branch} failed: {_fail_text(proc)}")

    def pr_opened() -> bool:
        item = _find_pr(state="all")
        if item is None:
            return False
        if str(item.get("state", "")).lower() in ("open", "merged"):
            pr_state["number"] = int(item["number"])
            commit_obj = item.get("mergeCommit")
            if isinstance(commit_obj, dict):
                sha = str(commit_obj.get("oid") or commit_obj.get("sha") or "").strip()
                if sha:
                    pr_state["merge_sha"] = sha
            return True
        return False

    def open_pr_step(cancel: threading.Event) -> None:
        pr_body = f"Release {tag}"
        if notes_path is not None:
            full = notes_path if notes_path.is_absolute() else root / notes_path
            if full.is_file():
                pr_body = full.read_text(encoding="utf-8")
        try:
            pr = pullrequest.ensure(
                root, release_branch, branch, f"Release {tag}", pr_body, run=run
            )
        except pullrequest.PullRequestError as exc:
            raise StepError(str(exc)) from exc
        pr_state["number"] = pr.number

    def pr_merged() -> bool:
        if pr_state.get("merge_sha"):
            return True
        item = _find_pr(state="merged")
        if item is None:
            return False
        commit_obj = item.get("mergeCommit")
        if isinstance(commit_obj, dict):
            sha = str(commit_obj.get("oid") or commit_obj.get("sha") or "").strip()
            if sha:
                pr_state["merge_sha"] = sha
        return True

    def ci_pr(cancel: threading.Event) -> bool | None:
        number = _pr_number()
        if number is None:
            raise StepError(f"No pull request found for {release_branch}")
        started = now()
        while True:
            if cancel.is_set():
                return False
            try:
                res = pullrequest.checks(root, number, run=run)
            except pullrequest.PullRequestError as exc:
                raise StepError(str(exc)) from exc
            if res.state == "passing":
                detail("Checks passed")
                return None
            if res.state == "failing":
                failed = f": {', '.join(res.failed)}" if res.failed else ""
                raise StepError(f"Pull request #{number} checks failed{failed}")
            elapsed = now() - started
            if res.state == "none" and elapsed >= NO_CI_SECONDS:
                detail("no CI configured")
                return None
            if elapsed >= CI_TIMEOUT_SECONDS:
                raise _ci_timeout(_head(root, run), "")
            detail("Waiting for pull request checks")
            sleep(POLL_SECONDS)

    def merge_pr(cancel: threading.Event) -> None:
        number = _pr_number()
        if number is None:
            raise StepError(f"No pull request found for {release_branch}")
        try:
            # The checks step has already passed, or found that this project has no CI.
            sha = pullrequest.merge(root, number, run=run, allow_no_checks=True)
        except pullrequest.PullRequestError as exc:
            raise StepError(str(exc)) from exc
        pr_state["merge_sha"] = sha
        _git(root, run, "fetch", "origin", branch, timeout=NETWORK_TIMEOUT)

    def tag_pushed() -> bool:
        proc = _git(root, run, "ls-remote", "--tags", "origin", f"refs/tags/{tag}",
                    timeout=NETWORK_TIMEOUT)
        return _ok(proc) and bool(_out(proc))

    def make_tag(cancel: threading.Event) -> None:
        if not _ok(_git(root, run, "rev-parse", "--verify", "--quiet", f"refs/tags/{tag}")):
            tag_args = ["tag", "-a", tag, "-m", tag]
            if is_protected:
                target_sha = str(pr_state.get("merge_sha") or "")
                if not target_sha:
                    pr_merged()
                    target_sha = str(pr_state.get("merge_sha") or "")
                if not target_sha:
                    raise StepError(f"No merge commit sha found for {release_branch}")
                tag_args.append(target_sha)
            proc = _git(root, run, *tag_args)
            if not _ok(proc):
                raise StepError(f"git tag failed: {_fail_text(proc)}")
        proc = _git(root, run, "push", "origin", f"refs/tags/{tag}", timeout=NETWORK_TIMEOUT)
        if not _ok(proc):
            text = f"{_out(proc, 'stderr')}\n{_out(proc)}"
            kind = "tag-exists" if "already exists" in text else ""
            raise StepError(f"git push of {tag} failed: {_fail_text(proc)}", kind=kind,
                            data={"tag": tag} if kind else None)

    def released() -> bool:
        return _ok(run(["gh", "release", "view", tag], cwd=root))

    def release(cancel: threading.Event) -> None:
        notes = ["--notes-file", str(notes_path)] if notes_path else ["--generate-notes"]
        proc = run(["gh", "release", "create", tag, "--title", tag, *notes],
                   cwd=root, timeout=NETWORK_TIMEOUT)
        if not _ok(proc):
            text = f"{_out(proc, 'stderr')}\n{_out(proc)}"
            kind = "release-exists" if "already exists" in text else ""
            raise StepError(f"gh release create failed: {_fail_text(proc)}", kind=kind,
                            data={"tag": tag} if kind else None)
        release_record.update(root, target=release_record.TargetRecord(
            "GitHub", "published", _out(proc).splitlines()[-1] if _out(proc) else ""))

    if is_protected:
        user_merges = who == "you"
        return [
            Step("commit", "Commit the release", False, committed, commit),
            Step("checks", "Run checks", False, lambda: False, checks),
            Step("push_branch", f"Push {release_branch}", True, branch_pushed, push_branch),
            Step("open_pr", f"Open pull request for {tag}", True, pr_opened, open_pr_step),
            Step("ci", "Wait for CI", False, pr_merged, ci_pr),
            Step(
                "merge",
                f"Merge pull request for {tag}",
                user_merges,
                pr_merged,
                merge_pr,
                always_confirm=user_merges,
            ),
            Step("tag", f"Tag {tag}", True, tag_pushed, make_tag),
            Step("github_release", f"Create GitHub release {tag}", True, released, release),
        ]

    return [
        Step("commit", "Commit the release", False, committed, commit),
        Step("checks", "Run checks", False, lambda: False, checks),
        Step("push", f"Push to {branch}", True, pushed, push),
        Step("ci", "Wait for CI", False, lambda: False, ci),
        Step("tag", f"Tag {tag}", True, tag_pushed, make_tag),
        Step("github_release", f"Create GitHub release {tag}", True, released, release),
    ]
