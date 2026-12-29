"""GitHub Actions helpers for release targets: find a publishing workflow, write a
template, and wait for the run a tag push starts."""

from __future__ import annotations

import difflib
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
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


_ECOSYSTEM_RE = re.compile(r'package-ecosystem\s*:\s*["\']?([A-Za-z0-9_-]+)["\']?')


def dependabot_path(root: Path | str) -> Path:
    """Return the existing Dependabot config path, or `.github/dependabot.yml`."""
    root_path = Path(root)
    yml = root_path / ".github" / "dependabot.yml"
    yaml = root_path / ".github" / "dependabot.yaml"
    if not yml.exists() and yaml.exists():
        return yaml
    return yml


def _dependabot_entry(ecosystem: str, indent: str = "  ") -> str:
    return (
        f'{indent}- package-ecosystem: "{ecosystem}"\n'
        f'{indent}  directory: "/"\n'
        f"{indent}  schedule:\n"
        f'{indent}    interval: "weekly"\n'
    )


def _extend_dependabot(before: str, addition: str) -> str:
    """`before` with `addition` at the end of its `updates:` list, wherever that is."""
    lines = before.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    start = next((n for n, line in enumerate(lines) if re.match(r"updates\s*:", line)), None)
    if start is None:
        return "".join(lines) + "updates:\n" + addition
    if re.match(r"updates\s*:\s*\[\s*\]", lines[start]):
        lines[start] = "updates:\n"
    end = start + 1
    for n in range(start + 1, len(lines)):
        text = lines[n]
        if text.strip() and not text.startswith((" ", "-", "#")):
            break
        if text.strip() and not text.startswith("#"):
            end = n + 1
    return "".join([*lines[:end], addition, *lines[end:]])


def _wanted_ecosystems(root: Path) -> list[str]:
    ecosystems = ["github-actions"]
    if (root / "pyproject.toml").is_file():
        ecosystems.append("uv" if (root / "uv.lock").is_file() else "pip")
    if (root / "package.json").is_file():
        ecosystems.append("npm")
    return ecosystems


def dependabot_text(root: Path | str) -> str:
    """Return a `.github/dependabot.yml` for `root`, or an appended block for missing ecosystems."""
    root_path = Path(root)
    wanted = _wanted_ecosystems(root_path)
    path = dependabot_path(root_path)
    if path.is_file():
        existing = path.read_text(encoding="utf-8")
        present = {m.group(1).lower() for m in _ECOSYSTEM_RE.finditer(existing)}
        missing: list[str] = []
        for eco in wanted:
            if eco in present:
                continue
            if eco in ("pip", "uv") and ({"pip", "uv"} & present):
                continue
            missing.append(eco)
        if not missing:
            return ""
        item = re.search(r"^([ ]*)-\s*package-ecosystem", existing, re.MULTILINE)
        return "".join(_dependabot_entry(eco, item.group(1) if item else "  ") for eco in missing)
    body = "".join(_dependabot_entry(eco) for eco in wanted)
    return f"version: 2\nupdates:\n{body}"


def dependabot_diff(root: Path | str) -> str:
    """Return a unified diff for creating or extending `.github/dependabot.yml`."""
    root_path = Path(root)
    addition = dependabot_text(root_path)
    if not addition:
        return ""
    path = dependabot_path(root_path)
    rel = path.relative_to(root_path).as_posix()
    if path.is_file():
        before = path.read_text(encoding="utf-8")
        after = _extend_dependabot(before, addition)
        before_lines = before.splitlines(keepends=True)
        after_lines = after.splitlines(keepends=True)
        return "".join(
            difflib.unified_diff(before_lines, after_lines, fromfile=f"a/{rel}", tofile=f"b/{rel}")
        )
    after_lines = addition.splitlines(keepends=True)
    return "".join(
        difflib.unified_diff([], after_lines, fromfile="/dev/null", tofile=f"b/{rel}")
    )


def apply_dependabot(root: Path | str) -> Path | None:
    """Create or extend `.github/dependabot.yml`; returns the written path or None."""
    root_path = Path(root)
    addition = dependabot_text(root_path)
    if not addition:
        return None
    path = dependabot_path(root_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        before = path.read_text(encoding="utf-8")
        path.write_text(_extend_dependabot(before, addition), encoding="utf-8")
    else:
        path.write_text(addition, encoding="utf-8")
    return path


PYPI_PUBLISH_NEEDLES = ("pypa/gh-action-pypi-publish", "uv publish", "twine upload")
ATTEST_PROVENANCE_ACTION = (
    "actions/attest-build-provenance@c074443f1aee8d4aeeae555aebba3282517141b2 # v2.2.3"
)

# whyline isn't on a GitHub runner, and pipx is. The release may be made a moment after the
# tag that starts this workflow, so the upload waits for it (up to 5 minutes).
_SBOM_STEPS = (
    "- run: pipx run whyline release sbom --out dist-sbom/",
    "- run: |",
    '    for i in $(seq 1 20); do gh release view "$GITHUB_REF_NAME" > /dev/null 2>&1 && break; sleep 15; done',
    '    gh release upload "$GITHUB_REF_NAME" dist-sbom/*.cdx.json --clobber',
    "  env:",
    "    GH_TOKEN: ${{ github.token }}",
)
_PROVENANCE_STEP = (
    f"- uses: {ATTEST_PROVENANCE_ACTION}",
    "  with:",
    "    subject-path: dist/*",
)
# What the added steps need: the signing identity, the release upload and the attestation.
_PERMISSIONS = ("id-token", "contents", "attestations")

ATTESTATION_MANUAL_LINES = "\n".join((
    "permissions:",
    *(f"  {scope}: write" for scope in _PERMISSIONS),
    "",
    "steps:",
    *(f"  {line}" for line in (*_PROVENANCE_STEP, *_SBOM_STEPS)),
)) + "\n"


@dataclass(frozen=True)
class AttestationPlan:
    file: Path
    can_apply: bool
    before: str
    after: str
    diff: str
    manual_lines: str = ATTESTATION_MANUAL_LINES


def needs_attestation(text: str) -> bool:
    """True when a PyPI publish workflow is missing attestations or SBOM steps."""
    has_perm = bool(re.search(r"^\s*attestations\s*:\s*write\b", text, re.MULTILINE))
    has_provenance = "actions/attest-build-provenance" in text
    has_sbom = "whyline release sbom" in text
    needs_pypi_attest = (
        "pypa/gh-action-pypi-publish" in text
        and not re.search(r"^\s*attestations\s*:\s*true\b", text, re.MULTILINE)
    )
    return not (has_perm and has_provenance and has_sbom) or needs_pypi_attest


def _detect_eol(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _find_publish_job(lines: list[str]) -> tuple[int, int, int] | None:
    """Return (job_start, job_end, job_indent) for the job containing a PyPI publish step."""
    jobs_idx: int | None = None
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if _indent(line) == 0 and re.match(r"^jobs\s*:", stripped):
            jobs_idx = idx
            break
    if jobs_idx is None:
        return None

    jobs_end = len(lines)
    for idx in range(jobs_idx + 1, len(lines)):
        stripped = lines[idx].strip()
        if not stripped or stripped.startswith("#"):
            continue
        if _indent(lines[idx]) == 0:
            jobs_end = idx
            break

    job_starts: list[tuple[int, int]] = []
    job_indent: int | None = None
    for idx in range(jobs_idx + 1, jobs_end):
        stripped = lines[idx].strip()
        if not stripped or stripped.startswith("#"):
            continue
        ind = _indent(lines[idx])
        if job_indent is None:
            job_indent = ind
        if ind == job_indent and re.match(r"^[A-Za-z0-9_.-]+\s*:", stripped):
            job_starts.append((idx, ind))

    for i, (start, ind) in enumerate(job_starts):
        end = job_starts[i + 1][0] if i + 1 < len(job_starts) else jobs_end
        body = "".join(lines[start:end])
        if any(needle in body for needle in PYPI_PUBLISH_NEEDLES):
            return start, end, ind
    return None


def _top_level_permissions(lines: list[str]) -> set[str] | None:
    """The scopes the whole workflow sets (none when it sets no block); None if on one line."""
    scopes: set[str] = set()
    inside = False
    for line in lines:
        stripped = line.split("#")[0].strip()
        if not stripped:
            continue
        if _indent(line) == 0:
            inside = stripped.startswith("permissions")
            if inside and stripped.replace(" ", "") != "permissions:":
                return None
        elif inside:
            scopes.add(stripped.split(":")[0].strip())
    return scopes


def _patch_publish_workflow(text: str) -> str | None:
    """Return updated workflow text with attestations and SBOM added, or None if unplaceable."""
    eol = _detect_eol(text)
    lines = text.splitlines(keepends=True)
    job = _find_publish_job(lines)
    if job is None:
        return None
    job_start, job_end, job_indent = job

    steps_idx: int | None = None
    steps_indent: int | None = None
    perm_idx: int | None = None
    perm_indent: int | None = None
    for idx in range(job_start + 1, job_end):
        stripped = lines[idx].strip()
        if not stripped or stripped.startswith("#"):
            continue
        ind = _indent(lines[idx])
        if ind <= job_indent:
            break
        if steps_indent is None and re.match(r"^steps\s*:", stripped):
            steps_idx = idx
            steps_indent = ind
        elif perm_idx is None and re.match(r"^permissions\s*:", stripped):
            perm_idx = idx
            perm_indent = ind
    if steps_idx is None or steps_indent is None:
        return None

    steps_end = job_end
    for idx in range(steps_idx + 1, job_end):
        stripped = lines[idx].strip()
        if not stripped or stripped.startswith("#"):
            continue
        # `- ` items may sit at the same indent as `steps:` itself
        if _indent(lines[idx]) < steps_indent or (
                _indent(lines[idx]) == steps_indent and not stripped.startswith("- ")):
            steps_end = idx
            break

    job_text = "".join(lines[job_start:job_end])
    if "actions/checkout" not in job_text:
        return None  # no lockfile here to list, and no repository for `gh release`
    step_indent = steps_indent + 2
    for idx in range(steps_idx + 1, steps_end):
        stripped = lines[idx].strip()
        if stripped.startswith("- "):
            step_indent = _indent(lines[idx])
            break

    # Apply edits from bottom to top so earlier line indices stay valid.
    insertions: list[tuple[int, list[str]]] = []

    # 1. Append provenance and SBOM steps at the end of steps:
    extra_steps: list[str] = []
    si = " " * step_indent
    if "actions/attest-build-provenance" not in job_text:
        extra_steps.extend(f"{si}{line}{eol}" for line in _PROVENANCE_STEP)
    if "whyline release sbom" not in job_text:
        extra_steps.extend(f"{si}{line}{eol}" for line in _SBOM_STEPS)
    if extra_steps:
        insert_at = steps_end
        while insert_at > steps_idx + 1 and not lines[insert_at - 1].strip():
            insert_at -= 1
        insertions.append((insert_at, extra_steps))

    # 2. Add `attestations: true` to pypa/gh-action-pypi-publish if present without it
    if (
        "pypa/gh-action-pypi-publish" in job_text
        and not re.search(r"^\s*attestations\s*:\s*true\b", job_text, re.MULTILINE)
    ):
        for idx in range(steps_idx + 1, steps_end):
            if "pypa/gh-action-pypi-publish" in lines[idx]:
                uses_indent = _indent(lines[idx])
                prop_indent = uses_indent + 2 if lines[idx].lstrip().startswith("- ") else uses_indent
                with_idx: int | None = None
                for j in range(idx + 1, steps_end):
                    s = lines[j].strip()
                    if not s or s.startswith("#"):
                        continue
                    j_ind = _indent(lines[j])
                    if j_ind < prop_indent or (j_ind == uses_indent and s.startswith("- ")):
                        break
                    if j_ind == prop_indent and re.match(r"^with\s*:", s):
                        with_idx = j
                        break
                if with_idx is not None:
                    insertions.append((with_idx + 1, [f"{' ' * (prop_indent + 2)}attestations: true{eol}"]))
                else:
                    insertions.append(
                        (
                            idx + 1,
                            [
                                f"{' ' * prop_indent}with:{eol}",
                                f"{' ' * (prop_indent + 2)}attestations: true{eol}",
                            ],
                        )
                    )
                break

    # 3. The job's permissions. A block that isn't there, or that is written on one line
    # (`permissions: write-all`), can't be extended line by line.
    out = list(lines)
    if perm_idx is not None and perm_indent is not None:
        if lines[perm_idx].split("#")[0].strip() != "permissions:":
            return None
        perm_end = perm_idx + 1
        entry_indent = perm_indent + 2
        have: set[str] = set()
        for j in range(perm_idx + 1, job_end):
            s = lines[j].strip()
            if not s or s.startswith("#"):
                continue
            if _indent(lines[j]) <= perm_indent:
                break
            entry_indent = _indent(lines[j])
            perm_end = j + 1
            m = re.match(r"^([a-z-]+)\s*:\s*([a-z]+)", s)
            if m and m.group(1) in _PERMISSIONS:
                have.add(m.group(1))
                if m.group(2) != "write":
                    out[j] = re.sub(r":\s*[a-z]+", ": write", lines[j], count=1)
        missing = [scope for scope in _PERMISSIONS if scope not in have]
        if missing:
            insertions.append(
                (perm_end, [f"{' ' * entry_indent}{scope}: write{eol}" for scope in missing]))
    else:
        # A job's own block replaces the workflow's, so it must not drop anything set there.
        top = _top_level_permissions(lines)
        if top is None or top - set(_PERMISSIONS):
            return None
        pi = " " * steps_indent
        insertions.append((steps_idx, [
            f"{pi}permissions:{eol}", *(f"{pi}  {scope}: write{eol}" for scope in _PERMISSIONS)]))

    for pos, new_lines in sorted(insertions, key=lambda item: item[0], reverse=True):
        if pos > 0 and out[pos - 1] and not out[pos - 1].endswith(("\n", "\r")):
            out[pos - 1] = out[pos - 1] + eol
        out[pos:pos] = new_lines
    return "".join(out)


def plan_attestations(
    root: Path | str, workflow_path: Path | None = None
) -> AttestationPlan | None:
    """Inspect the PyPI publishing workflow and plan attestation/SBOM additions."""
    root_path = Path(root)
    path = workflow_path
    if path is None:
        path = find_publishing(root_path, PYPI_PUBLISH_NEEDLES)
        if path is None:
            ours = root_path / ".github" / "workflows" / "release-pypi.yml"
            if ours.is_file():
                path = ours
    if path is None or not path.is_file():
        return None
    try:
        before = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    if not needs_attestation(before):
        return None
    rel = path.relative_to(root_path) if path.is_absolute() else path
    after = _patch_publish_workflow(before)
    if after is None:
        return AttestationPlan(
            file=rel,
            can_apply=False,
            before=before,
            after="",
            diff="",
        )
    rel_str = rel.as_posix()
    diff_text = "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{rel_str}",
            tofile=f"b/{rel_str}",
        )
    )
    return AttestationPlan(
        file=rel,
        can_apply=True,
        before=before,
        after=after,
        diff=diff_text,
    )


def apply_attestations(root: Path | str, plan: AttestationPlan) -> Path:
    """Write the planned attestation additions to disk."""
    if not plan.can_apply:
        raise ValueError("Cannot apply an unplaceable attestation plan")
    target = Path(root) / plan.file
    target.write_text(plan.after, encoding="utf-8")
    return target
