"""GitHub Actions helpers for release targets: find a publishing workflow, write a
template, and wait for the run a tag push starts."""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from pathlib import Path

from whyline.release import github
from whyline.release.github import StepError
from whyline.release.ready import default_run

# release.yml's ci-passed job waits up to 150 minutes for ci before publishing.
TAG_RUN_TIMEOUT_SECONDS = 180 * 60

_PUSH = re.compile(r"^(\s*)push\s*:(.*)$")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _runs_on_tags(text: str) -> bool:
    """True when a `push:` trigger lists `tags:` (block or inline form)."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = _PUSH.match(line)
        if not match or line.lstrip().startswith("#"):
            continue
        rest = match.group(2).split("#", 1)[0]
        if re.search(r"\btags\s*:", rest):
            return True
        base = len(match.group(1))
        for inner in lines[index + 1:]:
            stripped = inner.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if _indent(inner) <= base:
                break
            if re.match(r"tags\s*:", stripped):
                return True
    return False


def find_publishing(root: Path | str, needle: str | tuple[str, ...]) -> Path | None:
    """The first workflow that mentions `needle` (or any of several) and runs when a
    tag is pushed."""
    needles = (needle,) if isinstance(needle, str) else needle
    folder = Path(root) / ".github" / "workflows"
    if not folder.is_dir():
        return None
    for path in sorted([*folder.glob("*.yml"), *folder.glob("*.yaml")]):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if any(item in text for item in needles) and _runs_on_tags(text):
            return path
    return None


def write_template(root: Path | str, name: str, text: str) -> Path:
    """Write `.github/workflows/<name>`; never replaces a file that is already there."""
    path = Path(root) / ".github" / "workflows" / name
    if path.exists():
        raise FileExistsError(f"{path} already exists; it was not changed")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def wait_for_tag_run(
    root: Path | str,
    tag: str,
    workflow_file: str | Path,
    *,
    run: github.Run = default_run,
    sleep: github.Sleep = time.sleep,
    now: github.Now = time.monotonic,
    cancel_event: threading.Event | None = None,
    on_detail: Callable[[str], None] | None = None,
) -> bool | None:
    """Poll the workflow run for `tag` until it passes (None), is cancelled (False),
    or raise StepError if it fails or is still going after three hours."""
    root = Path(root)
    name = Path(workflow_file).name
    cancel = cancel_event or threading.Event()
    detail = on_detail or (lambda text: None)
    started = now()
    slow = github.SlowGh(detail)
    while True:
        if cancel.is_set():
            return False
        runs = slow.poll(root, run, [
            "run", "list", "--workflow", name, "--branch", tag, "--json",
            "status,conclusion,url,databaseId"])
        if runs is None:
            if now() - started >= TAG_RUN_TIMEOUT_SECONDS:
                raise _timeout(name, "")
            sleep(github.POLL_SECONDS)
            continue
        latest = runs[0] if runs else None
        if latest is None:
            detail(f"Waiting for {name} to start")
        elif latest.get("status") == "completed":
            if latest.get("conclusion") in github._FAILED:
                raise github.failed_error(
                    root, run, latest.get("databaseId"), name=name,
                    url=str(latest.get("url", "")), kind="publish-failed")
            detail(f"{name} finished")
            return None
        else:
            detail(f"{name} is {latest.get('status', 'running')}")
        if now() - started >= TAG_RUN_TIMEOUT_SECONDS:
            raise _timeout(name, str((latest or {}).get("url", "")))
        sleep(github.POLL_SECONDS)


def _timeout(name: str, url: str) -> StepError:
    """The publish run has not failed, only not finished: Resolve offers to keep waiting."""
    minutes = TAG_RUN_TIMEOUT_SECONDS // 60
    return StepError(f"{name} is still running after {minutes} minutes; resume to keep waiting",
                     kind="publish-timeout", data={"url": url, "minutes": minutes})
