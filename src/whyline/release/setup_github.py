"""GitHub setup for releases: sign in with gh, then create and link the repository."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from whyline import gitdir
from whyline.release.ready import default_run

Run = Callable[..., object]
# run_streaming(args, stdin, on_line) -> exit code
RunStreaming = Callable[[list[str], str, Callable[[str], None]], int]

NAME_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
SIGN_IN_ARGS = ["gh", "auth", "login", "--web", "--git-protocol", "https",
                "--hostname", "github.com"]
NETWORK_TIMEOUT = 120.0


class SetupError(RuntimeError):
    """Setup cannot go ahead; the message is shown to the user."""


@dataclass(frozen=True)
class GitHubStatus:
    gh_installed: bool
    signed_in: bool
    user: str
    origin_url: str
    origin_is_github: bool


def default_run_streaming(args: list[str], stdin: str, on_line: Callable[[str], None]) -> int:
    proc = subprocess.Popen(args, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT)
    assert proc.stdin is not None and proc.stdout is not None
    try:
        proc.stdin.write(stdin)
        proc.stdin.close()
    except OSError:
        pass
    for raw in proc.stdout:
        on_line(raw.rstrip("\n"))
    return proc.wait()


def _ok(proc: object) -> bool:
    return getattr(proc, "returncode", 1) == 0


def _out(proc: object, name: str = "stdout") -> str:
    return (getattr(proc, name, "") or "").strip()


def _try(run: Run, args: list[str], **kwargs) -> object | None:
    try:
        return run(args, **kwargs)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None


def _is_github(url: str) -> bool:
    return bool(re.match(r"^(https?://([^/@]+@)?github\.com/|(ssh://)?git@github\.com[:/])", url))


def _origin(root: Path, run: Run) -> str:
    proc = _try(run, ["git", "remote", "get-url", "origin"], cwd=root)
    return _out(proc) if proc is not None and _ok(proc) else ""


def status(root: Path, *, run: Run = default_run) -> GitHubStatus:
    origin = _origin(root, run)
    installed = _try(run, ["gh", "--version"], cwd=root)
    if installed is None or not _ok(installed):
        return GitHubStatus(False, False, "", origin, _is_github(origin))
    auth = _try(run, ["gh", "auth", "status", "--hostname", "github.com"], cwd=root)
    if auth is None or not _ok(auth):
        return GitHubStatus(True, False, "", origin, _is_github(origin))
    who = _try(run, ["gh", "api", "user", "--jq", ".login"], cwd=root,
               timeout=NETWORK_TIMEOUT)
    user = _out(who) if who is not None and _ok(who) else ""
    return GitHubStatus(True, True, user, origin, _is_github(origin))


ON, OFF, UNAVAILABLE = "on", "off", "unavailable"
PROTECTIONS = ("secret_scanning", "secret_scanning_push_protection", "dependabot_alerts")
_ORIGIN_REPO = re.compile(r"github\.com[:/]([^/\s]+)/([^/\s]+?)(?:\.git)?/?$")


def owner_repo(origin_url: str) -> str:
    """'owner/repo' from a GitHub origin URL, or '' when it is not one."""
    found = _ORIGIN_REPO.search(origin_url) if _is_github(origin_url) else None
    return f"{found.group(1)}/{found.group(2)}" if found else ""


def _error_text(proc: object | None) -> str:
    if proc is None:
        return "gh could not run"
    return _out(proc, "stderr") or _out(proc) or "no output"


def branch_protection(
    owner_repo: str,
    branch: str,
    *,
    run: Run = default_run,
) -> dict | str | None:
    """Return the branch protection rule, None on 404, or UNAVAILABLE when GitHub refuses."""
    if not owner_repo:
        return None
    proc = _try(
        run,
        ["gh", "api", f"repos/{owner_repo}/branches/{branch}/protection"],
        timeout=NETWORK_TIMEOUT,
    )
    if proc is None:
        return UNAVAILABLE
    if _ok(proc):
        try:
            data = json.loads(_out(proc) or "null")
        except ValueError:
            return UNAVAILABLE
        return data if isinstance(data, dict) else None
    if "404" in _error_text(proc):
        return None
    return UNAVAILABLE


PROTECTION_BEFORE = "protection-before.json"


def protection_payload(checks: list[str]) -> dict:
    """The PUT payload for GitHub branch protection."""
    return {
        "required_status_checks": (
            {"strict": True, "contexts": list(checks)} if checks else None
        ),
        "enforce_admins": True,
        "required_pull_request_reviews": {
            "required_approving_review_count": 0,
        },
        "restrictions": None,
        "allow_force_pushes": False,
        "allow_deletions": False,
    }


def protection_summary(branch: str, checks: list[str]) -> str:
    """Plain-words description of what protecting the branch will set."""
    checks_text = ", ".join(checks) if checks else "none"
    return (
        f"Protect {branch} on GitHub:\n"
        f"- Pull request required (0 approvals)\n"
        f"- Required status checks: {checks_text}\n"
        f"- No force pushes, no deletions\n"
        f"- Administrators not exempt\n"
        f"With {branch} protected, releases go through a small pull request."
    )


def latest_branch_checks(
    owner_repo: str,
    branch: str,
    *,
    run: Run = default_run,
) -> list[str]:
    """Check names of the latest successful workflow run on branch."""
    if not owner_repo:
        return []
    runs_proc = _try(
        run,
        ["gh", "api", f"repos/{owner_repo}/actions/runs?branch={branch}&status=success&per_page=1"],
        timeout=NETWORK_TIMEOUT,
    )
    if runs_proc is None or not _ok(runs_proc):
        return []
    try:
        runs_data = json.loads(_out(runs_proc) or "{}")
    except ValueError:
        return []
    runs = runs_data.get("workflow_runs") if isinstance(runs_data, dict) else None
    if not isinstance(runs, list) or not runs:
        return []
    run_id = runs[0].get("id") if isinstance(runs[0], dict) else None
    if not run_id:
        return []
    jobs_proc = _try(
        run,
        ["gh", "api", f"repos/{owner_repo}/actions/runs/{run_id}/jobs"],
        timeout=NETWORK_TIMEOUT,
    )
    if jobs_proc is None or not _ok(jobs_proc):
        return []
    try:
        jobs_data = json.loads(_out(jobs_proc) or "{}")
    except ValueError:
        return []
    jobs = jobs_data.get("jobs") if isinstance(jobs_data, dict) else None
    if not isinstance(jobs, list):
        return []
    seen: list[str] = []
    for job in jobs:
        name = job.get("name") if isinstance(job, dict) else None
        if isinstance(name, str) and name and name not in seen:
            seen.append(name)
    return seen


def _put_json(owner_repo: str, branch: str, payload: dict, *, run: Run) -> object | None:
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(
            "w", suffix=".json", encoding="utf-8", delete=False
        ) as handle:
            json.dump(payload, handle)
            tmp_path = handle.name
        return _try(
            run,
            [
                "gh", "api", "-X", "PUT",
                f"repos/{owner_repo}/branches/{branch}/protection",
                "--input", tmp_path,
            ],
            timeout=NETWORK_TIMEOUT,
        )
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _restore_payload(rule: dict) -> dict:
    def enabled(key: str) -> bool:
        val = rule.get(key)
        return bool(val.get("enabled")) if isinstance(val, dict) else bool(val)

    rsc = rule.get("required_status_checks")
    status_checks = (
        {"strict": bool(rsc.get("strict", False)), "contexts": list(rsc.get("contexts") or [])}
        if isinstance(rsc, dict)
        else None
    )
    rpr = rule.get("required_pull_request_reviews")
    pr_reviews = (
        {
            "required_approving_review_count": int(rpr.get("required_approving_review_count", 0)),
            "dismiss_stale_reviews": bool(rpr.get("dismiss_stale_reviews", False)),
            "require_code_owner_reviews": bool(rpr.get("require_code_owner_reviews", False)),
            "require_last_push_approval": bool(rpr.get("require_last_push_approval", False)),
        }
        if isinstance(rpr, dict)
        else None
    )
    # GitHub answers with whole user, team and app objects but takes only their names.
    limits = rule.get("restrictions")
    restrictions = (
        {
            key: [
                item.get(name) if isinstance(item, dict) else item
                for item in limits.get(key) or []
            ]
            for key, name in (("users", "login"), ("teams", "slug"), ("apps", "slug"))
        }
        if isinstance(limits, dict)
        else None
    )
    return {
        "required_status_checks": status_checks,
        "enforce_admins": enabled("enforce_admins"),
        "required_pull_request_reviews": pr_reviews,
        "restrictions": restrictions,
        "allow_force_pushes": enabled("allow_force_pushes"),
        "allow_deletions": enabled("allow_deletions"),
        "required_linear_history": enabled("required_linear_history"),
        "required_conversation_resolution": enabled("required_conversation_resolution"),
        "block_creations": enabled("block_creations"),
        "lock_branch": enabled("lock_branch"),
        "allow_fork_syncing": enabled("allow_fork_syncing"),
    }


def _before_path(root: Path) -> Path:
    return gitdir.release_dir(root) / PROTECTION_BEFORE


def _saved_before(path: Path, branch: str) -> dict | None:
    """The saved record for `branch`, or None when there is none that can be read."""
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(saved, dict) or saved.get("branch") != branch or "before" not in saved:
        return None
    if saved["before"] is not None and not isinstance(saved["before"], dict):
        return None
    return saved


def protect_branch(
    owner_repo: str,
    branch: str,
    checks: list[str],
    *,
    root: Path | None = None,
    run: Run = default_run,
) -> str:
    """Save earlier branch protection state, then PUT the rule. Returns '' or the reason."""
    if not owner_repo:
        return "not a GitHub repository"
    before = branch_protection(owner_repo, branch, run=run)
    if before == UNAVAILABLE:
        # Writing now would replace a rule nobody could put back.
        proc = _try(run, ["gh", "api", f"repos/{owner_repo}/branches/{branch}/protection"],
                    timeout=NETWORK_TIMEOUT)
        return ("not available for this repository: couldn't read the current rule on "
                f"{branch}: {_error_text(proc)}")
    path = _before_path(root) if root is not None else None
    # A second run finds whyline's own rule; the first record is the one to go back to.
    new_record = path is not None and (before is None or _saved_before(path, branch) is None)
    if new_record:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"branch": branch, "before": before}, indent=2) + "\n",
            encoding="utf-8",
        )
    proc = _put_json(owner_repo, branch, protection_payload(checks), run=run)
    if proc is not None and _ok(proc):
        return ""
    if new_record:
        path.unlink(missing_ok=True)  # nothing was set, so there is nothing to undo
    detail = _error_text(proc)
    if proc is not None and re.search(r"\b(403|422)\b", detail):
        return f"not available for this repository: {detail}"
    return f"could not protect {branch}: {detail}"


def unprotect_branch(
    owner_repo: str,
    branch: str,
    *,
    root: Path | None = None,
    run: Run = default_run,
) -> str:
    """Restore the saved earlier state (deleting the rule if there was none before).

    Without a saved record it refuses: the rule may not be whyline's.
    """
    if not owner_repo:
        return "not a GitHub repository"
    path = _before_path(root) if root is not None else None
    saved = _saved_before(path, branch) if path is not None else None
    if saved is None:
        return (
            f"whyline has no record of protecting {branch}, so it won't remove a rule "
            "it may not have set; change it on GitHub"
        )
    before = saved["before"]
    if before is not None:
        proc = _put_json(owner_repo, branch, _restore_payload(before), run=run)
    else:
        proc = _try(
            run,
            ["gh", "api", "-X", "DELETE", f"repos/{owner_repo}/branches/{branch}/protection"],
            timeout=NETWORK_TIMEOUT,
        )
        if proc is not None and not _ok(proc) and "404" in _error_text(proc):
            if path is not None:
                path.unlink(missing_ok=True)
            return ""
    if proc is not None and _ok(proc):
        if path is not None:
            path.unlink(missing_ok=True)
        return ""
    detail = _error_text(proc)
    if proc is not None and re.search(r"\b(403|422)\b", detail):
        return f"not available for this repository: {detail}"
    return f"could not unprotect {branch}: {detail}"


def protection_status(owner_repo: str, *, run: Run = default_run) -> dict[str, str]:
    """Secret scanning, push protection and Dependabot alerts as on, off or unavailable."""
    states = {key: UNAVAILABLE for key in PROTECTIONS}
    proc = _try(run, ["gh", "api", f"repos/{owner_repo}", "--jq", ".security_and_analysis"],
                timeout=NETWORK_TIMEOUT)
    if proc is not None and _ok(proc):
        try:
            data = json.loads(_out(proc) or "null")
        except ValueError:
            data = None
        if isinstance(data, dict):
            for key in PROTECTIONS[:2]:
                section = data.get(key)
                value = section.get("status") if isinstance(section, dict) else None
                if value in ("enabled", "disabled"):
                    states[key] = ON if value == "enabled" else OFF
    alerts = _try(run, ["gh", "api", f"repos/{owner_repo}/vulnerability-alerts"],
                  timeout=NETWORK_TIMEOUT)
    if alerts is not None:
        if _ok(alerts):
            states["dependabot_alerts"] = ON
        elif "404" in _error_text(alerts):
            states["dependabot_alerts"] = OFF
    return states


def enable_protection(owner_repo: str, which: str, *, run: Run = default_run) -> str:
    """Turn one protection on; returns "" on success, else why it did not work."""
    if which == "dependabot_alerts":
        args = ["gh", "api", "-X", "PUT", f"repos/{owner_repo}/vulnerability-alerts"]
    elif which in PROTECTIONS:
        args = ["gh", "api", "-X", "PATCH", f"repos/{owner_repo}",
                "-f", f"security_and_analysis[{which}][status]=enabled"]
    else:
        return f"unknown protection: {which}"
    proc = _try(run, args, timeout=NETWORK_TIMEOUT)
    if proc is not None and _ok(proc):
        return ""
    detail = _error_text(proc)
    if proc is not None and re.search(r"\b(403|422)\b", detail):
        return f"not available for this repository: {detail}"
    return f"could not turn on {which}: {detail}"


def sign_in(*, run_streaming: RunStreaming = default_run_streaming,
            on_line: Callable[[str], None]) -> int:
    """Run the browser sign-in; the one-time code arrives through on_line."""
    return run_streaming(list(SIGN_IN_ARGS), "\n", on_line)


def create_repo(root: Path, name: str, *, private: bool = True, description: str = "",
                run: Run = default_run) -> str:
    """Create the GitHub repository and add it as origin. Never pushes."""
    if not NAME_PATTERN.match(name):
        raise SetupError(
            "A repository name is 1 to 100 letters, numbers, dots, dashes or underscores."
        )
    existing = _origin(root, run)
    if existing:
        raise SetupError(f"This project already has an origin: {existing}")
    args = ["gh", "repo", "create", name, "--private" if private else "--public",
            "--source", ".", "--remote", "origin"]
    if description:
        args += ["--description", description]
    proc = _try(run, args, cwd=root, timeout=NETWORK_TIMEOUT)
    if proc is None:
        raise SetupError("gh repo create could not run; is gh installed?")
    if not _ok(proc):
        detail = _out(proc, "stderr") or _out(proc) or "no output"
        raise SetupError(f"gh repo create failed: {detail}")
    url = _origin(root, run)
    if url:
        return url
    lines = _out(proc).splitlines()
    return lines[-1].strip() if lines else ""
