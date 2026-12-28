"""Run named tests from the test plan, parse JUnit XML, and store evidence results."""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from whyline.release import config as release_config
from whyline.sdlc import docset as docset_mod
from whyline.sdlc import proc, trace
from whyline.sdlc.docset import DocSet
from whyline.state import atomic_write_json

RESULTS_FILE = "results.json"
JUNIT_FILE = "results.xml"
_USAGE_ERROR = 4  # pytest's exit code when a named test doesn't exist
_NOT_FOUND = re.compile(r"^ERROR: (?:not found:|found no collectors for) (.+?)\s*$", re.MULTILINE)
_NOT_CODE = ("docs/", "plans/", ".whyline/")


@dataclass
class Results:
    per_test: dict[str, str] = field(default_factory=dict)
    per_criterion: dict[str, str] = field(default_factory=dict)
    ran_at: str = ""
    command: list[str] = field(default_factory=list)
    exit_code: int | None = None
    commit: str = ""
    reason: str = ""
    reasons: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "per_test": dict(self.per_test),
            "per_criterion": dict(self.per_criterion),
            "ran_at": self.ran_at,
            "command": list(self.command),
            "exit_code": self.exit_code,
            "commit": self.commit,
            "reason": self.reason,
            "reasons": dict(self.reasons),
        }

    @classmethod
    def from_dict(cls, data: dict) -> Results:
        return cls(
            per_test=dict(data.get("per_test") or {}),
            per_criterion=dict(data.get("per_criterion") or {}),
            ran_at=str(data.get("ran_at") or ""),
            command=list(data.get("command") or []),
            exit_code=data.get("exit_code"),
            commit=str(data.get("commit") or ""),
            reason=str(data.get("reason") or ""),
            reasons=dict(data.get("reasons") or {}),
        )


def folder(docs: Path, slug: str) -> Path:
    """Path to the evidence directory for a document set."""
    return docset_mod._folder(Path(docs), slug) / "evidence"


def _git_head(root: Path) -> str:
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(root),
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return ""
    if completed.returncode != 0:
        return ""
    return completed.stdout.strip()


def _base_command(root: Path) -> list[str]:
    """First entry of ReleaseConfig.checks starting with `uv run pytest` or `pytest`, else `uv run pytest`."""
    try:
        cfg = release_config.load(Path(root))
    except release_config.ConfigError:
        cfg = release_config.ReleaseConfig()
    for entry in cfg.checks:
        try:
            tokens = shlex.split(entry)
        except ValueError:
            continue
        if tokens[:3] == ["uv", "run", "pytest"] or tokens[:1] == ["pytest"]:
            return tokens
    return ["uv", "run", "pytest"]


def _not_found(completed: object, wanted: list[str]) -> set[str]:
    """The ids pytest says don't exist. It names them by full path."""
    text = "\n".join(str(getattr(completed, name, "") or "") for name in ("stdout", "stderr"))
    named = [match.replace("\\", "/") for match in _NOT_FOUND.findall(text)]
    return {tid for tid in wanted if any(name == tid or name.endswith("/" + tid) for name in named)}


def _testcase_status(elem: ET.Element) -> str:
    for child in elem:
        tag = child.tag.rsplit("}", 1)[-1]
        if tag in ("failure", "error"):
            return "failed"
    for child in elem:
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "skipped":
            return "skipped"
    return "passed"


def _matches(test_id: str, classname: str, name: str, file_attr: str) -> bool:
    parts = test_id.split("::")
    rel_path = parts[0].replace("\\", "/")
    node_parts = parts[1:]
    mod_name = rel_path[:-3].replace("/", ".") if rel_path.endswith(".py") else rel_path.replace("/", ".")
    norm_file = file_attr.replace("\\", "/") if file_attr else ""

    if not node_parts:
        return (
            norm_file == rel_path
            or classname == mod_name
            or classname.startswith(mod_name + ".")
            or classname.endswith("." + mod_name)
        )

    func_name = node_parts[-1]
    if not (name == func_name or name.startswith(func_name + "[")):
        return False

    class_parts = node_parts[:-1]
    if class_parts:
        expected = mod_name + "." + ".".join(class_parts)
        return classname == expected or classname.endswith("." + expected)

    return (
        norm_file == rel_path
        or classname == mod_name
        or classname.endswith("." + mod_name)
    )


def _parse_junit(xml_path: Path, test_ids: list[str]) -> dict[str, str]:
    cases: list[tuple[str, str, str, str]] = []
    if xml_path.is_file():
        try:
            tree = ET.parse(xml_path)
            root_elem = tree.getroot()
            for elem in root_elem.iter():
                if elem.tag.rsplit("}", 1)[-1] != "testcase":
                    continue
                cases.append(
                    (
                        elem.attrib.get("classname", ""),
                        elem.attrib.get("name", ""),
                        elem.attrib.get("file", ""),
                        _testcase_status(elem),
                    )
                )
        except (ET.ParseError, OSError):
            cases = []

    results: dict[str, str] = {}
    for tid in test_ids:
        matched = [
            status
            for classname, name, file_attr, status in cases
            if _matches(tid, classname, name, file_attr)
        ]
        if not matched:
            results[tid] = "missing"
        elif "failed" in matched:
            results[tid] = "failed"
        elif "skipped" in matched:
            results[tid] = "skipped"
        else:
            results[tid] = "passed"
    return results


def _evaluate_criteria(
    criteria_ids: list[str],
    by_check: dict[str, list[trace.Check]],
    per_test: dict[str, str],
    run_error: str = "",
) -> tuple[dict[str, str], dict[str, str]]:
    per_criterion: dict[str, str] = {}
    reasons: dict[str, str] = {}
    for cid in criteria_ids:
        entries = by_check.get(cid, [])
        if not entries:
            per_criterion[cid] = "uncovered"
            continue
        auto_entries = [entry for entry in entries if entry.kind != "manual"]
        if not auto_entries:
            per_criterion[cid] = "manual"
            continue
        if run_error:
            per_criterion[cid] = "failed"
            reasons[cid] = run_error
            continue
        problems: list[str] = []
        for entry in auto_entries:
            if entry.problem:
                problems.append(entry.problem)
            if not entry.tests and not entry.problem:
                problems.append(f"{entry.scenario} has no runnable tests")
            for tid in entry.tests:
                status = per_test.get(tid, "missing")
                if status != "passed":
                    problems.append(f"{tid}: {status}")
        if problems:
            per_criterion[cid] = "failed"
            reasons[cid] = "; ".join(problems)
        else:
            per_criterion[cid] = "passed"
    return per_criterion, reasons


def run_checks(
    root: Path,
    docs: Path,
    docset: DocSet,
    *,
    run: Callable[..., subprocess.CompletedProcess] = proc.run,
    timeout_minutes: int | float = 20,
) -> Results:
    """Run the runnable test ids from `trace.checks`, parse JUnit XML, and save `results.json`."""
    root = Path(root)
    docs = Path(docs)
    ev_dir = folder(docs, docset.slug)
    ev_dir.mkdir(parents=True, exist_ok=True)
    xml_path = ev_dir / JUNIT_FILE

    scope_text = trace._scope_text(docs, docset)
    wanted = trace.requirements(scope_text) if scope_text else []
    by_req = trace.criteria(scope_text) if scope_text else {}
    all_criteria = [crit.id for req in wanted for crit in by_req.get(req, [])]
    tests_text = trace._tests_text(docs, docset)
    by_check = trace.checks(tests_text, root)
    criteria_ids = list(dict.fromkeys([*all_criteria, *by_check.keys()]))

    runnable_ids: list[str] = []
    for cid in criteria_ids:
        for entry in by_check.get(cid, ()):
            if entry.kind != "manual":
                for tid in entry.tests:
                    if tid not in runnable_ids:
                        runnable_ids.append(tid)

    ran_at = datetime.now(timezone.utc).isoformat()
    commit = _git_head(root)
    cmd: list[str] = []
    exit_code: int | None = None
    run_error = ""
    per_test: dict[str, str] = {}

    if runnable_ids:
        base = _base_command(root)
        deadline = time.monotonic() + timeout_minutes * 60
        wanted = list(runnable_ids)
        try:
            while True:
                cmd = [*base, *wanted, "--maxfail=0", "--continue-on-collection-errors", f"--junitxml={xml_path}"]
                xml_path.unlink(missing_ok=True)
                completed = run(
                    cmd,
                    cwd=root,
                    capture_output=True,
                    text=True,
                    timeout=max(1.0, deadline - time.monotonic()),
                    check=False,
                )
                exit_code = completed.returncode
                absent = _not_found(completed, wanted) if exit_code == _USAGE_ERROR else set()
                left = [tid for tid in wanted if tid not in absent]
                if not absent or not left:
                    break
                wanted = left  # pytest runs nothing when one named test doesn't exist
        except subprocess.TimeoutExpired:
            run_error = f"timed out after {timeout_minutes} minutes"
            per_test = {tid: "missing" for tid in runnable_ids}
        except OSError as exc:
            run_error = f"could not run command: {exc}"
            per_test = {tid: "missing" for tid in runnable_ids}
        else:
            per_test = _parse_junit(xml_path, runnable_ids)
        # Read, then removed: it holds the computer's name and raw, unredacted test output.
        xml_path.unlink(missing_ok=True)

    per_criterion, reasons = _evaluate_criteria(criteria_ids, by_check, per_test, run_error)
    results = Results(
        per_test=per_test,
        per_criterion=per_criterion,
        ran_at=ran_at,
        command=cmd,
        exit_code=exit_code,
        commit=commit,
        reason=run_error,
        reasons=reasons,
    )
    atomic_write_json(ev_dir / RESULTS_FILE, results.to_dict())
    return results


def load(docs: Path, slug: str) -> Results | None:
    """Load saved evidence results, or None if absent or unreadable."""
    path = folder(docs, slug) / RESULTS_FILE
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return Results.from_dict(data)


def stale(root: Path, results: Results) -> bool:
    """Return True if code was committed since `results.commit`.

    Commits that only touch documents, plans or whyline's own files, such as the one
    that records the acceptance, don't make the results older than the code.
    """
    current = _git_head(Path(root))
    if not current:
        return False
    if not results.commit:
        return True
    if current == results.commit:
        return False
    try:
        listed = subprocess.run(
            ["git", "diff", "--name-only", "-z", results.commit, current],
            cwd=Path(root), capture_output=True, text=True, encoding="utf-8",
            errors="replace", check=False,
        )
    except OSError:
        return True
    if listed.returncode != 0:
        return True
    return any(name and not name.startswith(_NOT_CODE) for name in listed.stdout.split("\0"))
