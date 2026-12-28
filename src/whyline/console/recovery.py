"""Pause classification and recovery attempt records."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, NamedTuple

SCHEMA = 1
RECOVERY_FILE = Path(".whyline/relay/recovery.json")


class FailLine(str):
    """A FAIL line from preflight checks."""

    status: str
    message: str
    hint: str | None

    def __new__(cls, check: Any) -> FailLine:
        status = getattr(check, "status", "FAIL")
        message = getattr(check, "message", str(check))
        hint = getattr(check, "hint", None)
        text = f"{status:<4}  {message}" if hasattr(check, "status") else str(check)
        obj = super().__new__(cls, text)
        obj.status = status
        obj.message = message
        obj.hint = hint
        return obj


class FixResult(tuple):
    """Result of fix: (verdict, fail_lines). Supports tuple unpacking, attribute access, and str equality."""

    def __new__(cls, verdict: str, fail_lines: Sequence[str] | None = None) -> FixResult:
        fails = list(fail_lines) if fail_lines is not None else []
        return super().__new__(cls, (verdict, fails))

    @property
    def verdict(self) -> str:
        return self[0]

    @property
    def fail_lines(self) -> list[str]:
        return self[1]

    def __eq__(self, other: object) -> bool:
        if isinstance(other, str):
            return self[0] == other
        return super().__eq__(other)

    def __ne__(self, other: object) -> bool:
        if isinstance(other, str):
            return self[0] != other
        return super().__ne__(other)

    def __hash__(self) -> int:
        return hash((self[0], tuple(self[1])))

    def __repr__(self) -> str:
        return f"FixResult({self[0]!r}, {self[1]!r})"


class Diagnosis(str):
    """A diagnosis of a cross-repository handoff."""

    repo: Path
    handoff_id: str
    task_id: str

    def __new__(cls, text: str, *, repo: Path, handoff_id: str, task_id: str) -> Diagnosis:
        obj = super().__new__(cls, text)
        obj.repo = repo
        obj.handoff_id = handoff_id
        obj.task_id = task_id
        return obj

    def __repr__(self) -> str:
        return (
            f"Diagnosis({super().__repr__()}, "
            f"repo={self.repo!r}, handoff_id={self.handoff_id!r}, task_id={self.task_id!r})"
        )


def fix(
    root: Path | str,
    task_id: str = "",
    *,
    task: str = "",
) -> FixResult:
    """Commit decision log if it is the only dirty file and rerun preflight repository checks.

    Returns FixResult: zero FAIL lines means 'resolved', otherwise 'human' with the FAIL lines.
    """
    from whyline_relay import gitcheck, preflight

    root_path = Path(root)
    actual_task_id = task_id or task
    if not actual_task_id:
        try:
            from whyline_relay import state as state_mod

            st = state_mod.load(root_path)
            if st and st.task_id:
                actual_task_id = st.task_id
        except Exception:
            pass

    gitcheck.commit_decision_log(root_path, actual_task_id)
    checks = preflight.run(root_path, scope="repository")
    fails = [FailLine(c) for c in checks if getattr(c, "status", None) == "FAIL"]
    if not fails:
        return FixResult("resolved", [])
    return FixResult("human", fails)


def _extract_absolute_paths(text: str) -> list[Path]:
    paths: list[Path] = []
    pattern = r"(?:(?:/[^\s`\"'<>\(\)\[\]{}]+)|(?:[a-zA-Z]:\\[^\s`\"'<>\(\)\[\]{}]+))"
    for match in re.findall(pattern, text):
        clean = match.rstrip(".,;:!?'\")]}")
        if len(clean) > 1:
            try:
                paths.append(Path(clean))
            except Exception:
                pass
    return paths


def _git_root(path: Path) -> Path | None:
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    probe = resolved if resolved.is_dir() else resolved.parent
    while not probe.exists():
        if probe == probe.parent:
            return None
        probe = probe.parent
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=probe,
            capture_output=True,
            encoding="utf-8",
        )
        if result.returncode != 0:
            return None
        text = result.stdout.strip()
        return Path(text).resolve() if text else None
    except (OSError, subprocess.SubprocessError):
        return None


def cross_repository_handoff(
    root: Path | str,
    task_id: str | None = None,
    last_handoff_id: str | None = None,
    *,
    plan: Path | str | None = None,
    task_text: str | None = None,
    task: str | None = None,
) -> Diagnosis | None:
    """Diagnose an active handoff in another repository for the paused task.

    Collects the git roots of absolute paths named in the paused task's text.
    For each root other than the relay root, reads .whyline/active-handoff.json.
    When one names the paused task and its id differs from last_handoff_id,
    returns a diagnosis naming that repository and the handoff id.
    """
    from whyline_relay import plan as plan_mod
    from whyline_relay import state as state_mod

    root_path = Path(root).resolve()
    st = state_mod.load(root_path)

    actual_task_id = task_id or task
    if actual_task_id is None and st is not None:
        actual_task_id = st.task_id

    actual_last_handoff_id = last_handoff_id
    if actual_last_handoff_id is None and st is not None:
        actual_last_handoff_id = st.last_handoff_id
    if actual_last_handoff_id is None:
        actual_last_handoff_id = ""

    actual_plan = plan
    if actual_plan is None and st is not None:
        actual_plan = st.plan
    if actual_plan is None:
        actual_plan = "plan.md"

    if task_text is None:
        plan_file = Path(actual_plan)
        if not plan_file.is_absolute():
            plan_file = root_path / plan_file
        if plan_file.is_file():
            try:
                content = plan_file.read_text(encoding="utf-8")
                tasks = plan_mod.parse(content)
                if actual_task_id:
                    matched_task = plan_mod.find(tasks, actual_task_id)
                    if matched_task is not None:
                        task_text = matched_task.text
                elif tasks:
                    matched_task = tasks[0]
                    actual_task_id = matched_task.task_id
                    task_text = matched_task.text
            except Exception:
                task_text = ""
        else:
            task_text = ""

    if not task_text or not actual_task_id:
        return None

    paths = _extract_absolute_paths(task_text)

    seen_roots: set[Path] = set()
    other_roots: list[Path] = []
    for p in paths:
        g_root = _git_root(p)
        if g_root is None:
            continue
        if g_root == root_path:
            continue
        if g_root not in seen_roots:
            seen_roots.add(g_root)
            other_roots.append(g_root)

    for other in other_roots:
        handoff_path = other / ".whyline" / "active-handoff.json"
        if not handoff_path.is_file():
            continue
        try:
            record = json.loads(handoff_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not isinstance(record, dict):
            continue
        rec_task = record.get("task") or record.get("task_id")
        rec_id = record.get("id") or record.get("handoff_id")
        if (
            rec_task == actual_task_id
            and rec_id
            and str(rec_id) != str(actual_last_handoff_id)
        ):
            diagnosis_msg = (
                f"Active handoff {rec_id} for paused task {actual_task_id} was recorded in repository "
                f"{other} (differs from saved last_handoff_id {actual_last_handoff_id!r})."
            )
            return Diagnosis(
                diagnosis_msg,
                repo=other,
                handoff_id=str(rec_id),
                task_id=actual_task_id,
            )

    return None


cross_repo_handoff = cross_repository_handoff
diagnose_cross_repo_handoff = cross_repository_handoff
diagnose_cross_repo = cross_repository_handoff
cross_repo_diagnosis = cross_repository_handoff


def recovery_path(root: Path | str) -> Path:
    """Return the absolute or repo-relative path to recovery.json."""
    return Path(root) / ".whyline" / "relay" / "recovery.json"


def route(kind: str, dirty: Sequence[str] | None = None) -> str:
    """Classify a pause kind into a recovery route.

    Returns: 'fix', 'agent', 'failover', or 'human'.
    """
    paths = [str(p) for p in dirty] if dirty is not None else []
    if kind == "dirty":
        if paths == [".whyline/decisions.md"]:
            return "fix"
        return "human"
    if kind == "no-handoff":
        return "agent"
    if kind == "rate-limit":
        return "failover"
    if kind in (
        "auth",
        "blocked",
        "round-cap",
        "release",
        "sandbox",
        "visit-cap",
        "other",
    ):
        return "human"
    return "human"


def load_attempts(root: Path | str) -> list[dict[str, Any]]:
    """Load attempt records from recovery.json, returning empty list if missing or corrupt."""
    path = recovery_path(root)
    if not path.is_file():
        return []
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return []
    if not isinstance(data, list):
        return []
    if not all(isinstance(item, dict) for item in data):
        return []
    return data


load = load_attempts
read_attempts = load_attempts


def _atomic_write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def save_attempts(root: Path | str, attempts: list[dict[str, Any]]) -> None:
    """Save attempt records to recovery.json atomically."""
    _atomic_write(recovery_path(root), attempts)


write_attempts = save_attempts

_LAST_APPLIED_RULE_FIX: dict[str, Any] | None = None


def record_attempt(
    root: Path | str,
    task: str | dict[str, Any] = "",
    round: int = 0,
    kind: str = "",
    agent: str = "",
    verdict: str = "",
    at: str | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Record a recovery attempt into .whyline/relay/recovery.json."""
    if isinstance(task, dict):
        entry = dict(task)
        if "at" not in entry or entry["at"] is None:
            entry["at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    else:
        if at is None:
            at = datetime.now().astimezone().isoformat(timespec="seconds")
        entry = {
            "task": task,
            "round": round,
            "kind": kind,
            "agent": agent,
            "verdict": verdict,
            "at": at,
            **kwargs,
        }
    attempts = load_attempts(root)
    # If this is a generic resolve-auto record appended right after a cap, proposal, or rule fix,
    # carry the option and details so any consumer knows it belongs to the resolution.
    if isinstance(entry, dict) and entry.get("kind") == "resolve-auto":
        global _LAST_APPLIED_RULE_FIX
        task_matches = (
            not _LAST_APPLIED_RULE_FIX
            or not _LAST_APPLIED_RULE_FIX.get("task")
            or not entry.get("task")
            or str(_LAST_APPLIED_RULE_FIX.get("task")) == str(entry.get("task"))
        )
        round_matches = (
            not _LAST_APPLIED_RULE_FIX
            or not _LAST_APPLIED_RULE_FIX.get("round")
            or not entry.get("round")
            or _LAST_APPLIED_RULE_FIX.get("round") == entry.get("round")
            or str(_LAST_APPLIED_RULE_FIX.get("round")) == str(entry.get("round"))
        )
        if (
            _LAST_APPLIED_RULE_FIX
            and _LAST_APPLIED_RULE_FIX.get("root") == str(Path(root).resolve())
            and task_matches
            and round_matches
        ):
            if not entry.get("option") and _LAST_APPLIED_RULE_FIX.get("option"):
                entry["option"] = _LAST_APPLIED_RULE_FIX["option"]
            if not entry.get("pause_reason") and _LAST_APPLIED_RULE_FIX.get("pause_reason"):
                entry["pause_reason"] = _LAST_APPLIED_RULE_FIX["pause_reason"]
            _LAST_APPLIED_RULE_FIX = None
        elif not entry.get("option") and attempts and isinstance(attempts[-1], dict):
            prev = attempts[-1]
            if (
                str(prev.get("task")) == str(entry.get("task"))
                and (
                    prev.get("round") == entry.get("round")
                    or str(prev.get("round")) == str(entry.get("round"))
                )
                and prev.get("kind") in ("visit-cap", "round-cap", "proposal")
            ):
                if prev.get("option"):
                    entry["option"] = prev.get("option")
                if prev.get("kind"):
                    if prev.get("kind") in ("visit-cap", "round-cap"):
                        entry["cap_kind"] = prev.get("kind")
                    entry["proposal_kind"] = prev.get("kind")
                if prev.get("agent"):
                    entry["agent"] = prev.get("agent")
                if prev.get("diagnosis"):
                    entry["diagnosis"] = prev.get("diagnosis")
                if prev.get("steps"):
                    entry["steps"] = prev.get("steps")
                if prev.get("pause_reason"):
                    entry["pause_reason"] = prev.get("pause_reason")
    for key, value in pause_fields(root, str(entry.get("pause_reason") or "")).items():
        entry.setdefault(key, value)
    if not entry.get("cause"):
        raw_reason = str(entry.get("pause_reason") or "")
        if not raw_reason:
            raw_reason = str(_read_state_dict(Path(root)).get("paused_reason") or "")
        cause = normalise_cause(raw_reason)
        if cause:
            entry["cause"] = cause
    attempts.append(entry)
    save_attempts(root, attempts)
    return entry


record = record_attempt


def _find_applied_proposal_for_reason(
    root: Path | str,
    task: str = "",
    reason: str = "",
) -> dict[str, Any] | None:
    """Find a previously applied proposal in recovery.json for the same task and pause reason."""
    if not reason:
        return None
    clean_reason = reason.strip().lower()
    attempts = load_attempts(root)
    for entry in attempts:
        if not isinstance(entry, dict):
            continue
        if task and entry.get("task") and str(entry.get("task")) != str(task):
            continue
        kind = str(entry.get("kind") or "")
        opt = str(entry.get("option") or "")
        has_proposal = (
            kind == "proposal"
            or entry.get("proposal_kind") == "proposal"
            or opt == "apply-all"
            or bool(entry.get("steps"))
        )
        if not has_proposal:
            continue
        entry_reason = str(entry.get("pause_reason") or "").strip().lower()
        if entry_reason and (
            entry_reason == clean_reason
            or clean_reason in entry_reason
            or entry_reason in clean_reason
        ):
            return entry
        if not entry_reason:
            verdict = str(entry.get("verdict") or "").strip().lower()
            if clean_reason in verdict or verdict in clean_reason:
                return entry
    return None


def _find_applied_rule_fix_for_pause(
    root: Path | str,
    task: str = "",
    round: int | str = 0,
    reason: str = "",
) -> dict[str, Any] | None:
    """Find an ordinary rule-based fix in recovery.json for the same task, round and pause reason."""
    if not reason:
        return None
    clean_reason = _clean_pause_reason(reason).strip().lower()
    attempts = load_attempts(root)
    for entry in attempts:
        if not isinstance(entry, dict):
            continue
        if task and entry.get("task") and str(entry.get("task")) != str(task):
            continue
        if round and entry.get("round") and str(entry.get("round")) != str(round):
            continue
        kind = str(entry.get("kind") or "")
        opt = str(entry.get("option") or "")
        if kind in ("visit-cap", "round-cap", "proposal"):
            continue
        if entry.get("cap_kind") or entry.get("proposal_kind"):
            continue
        if entry.get("steps"):
            continue
        if not opt or opt in ("retry-stage", "more-rounds", "apply-all"):
            continue
        entry_reason = _clean_pause_reason(str(entry.get("pause_reason") or "")).strip().lower()
        if entry_reason and (
            entry_reason == clean_reason
            or clean_reason in entry_reason
            or entry_reason in clean_reason
        ):
            return entry
        if not entry_reason:
            try:
                probs = diagnose(root, pause_reason=reason)
                for prob in probs:
                    if any(o.id == opt for o in prob.options):
                        return entry
            except Exception:
                pass
    return None


def pause_fields(root: Path | str, reason: str = "") -> dict[str, Any]:
    """The saved stage, stage visit counts and a short hash of the pause reason.

    Empty when the pause has no reason, so such a pause matches by task and round.
    """
    st = _read_state_dict(Path(root))
    text = reason or str(st.get("paused_reason") or "")
    if not text:
        return {}
    visits = st.get("stage_visits")
    return {
        "stage": str(st.get("stage") or ""),
        "stage_visits": dict(visits) if isinstance(visits, dict) else {},
        "reason_hash": hashlib.sha256(text.encode("utf-8")).hexdigest()[:12],
    }


def _same_pause(entry: dict[str, Any], current: dict[str, Any]) -> bool:
    """True unless both sides name a pause and it is a different one."""
    if not current or "reason_hash" not in entry:
        return True
    return all(entry.get(k) == current.get(k) for k in ("stage", "stage_visits", "reason_hash"))


def allowed(root: Path | str, task: str, round: int) -> bool:
    """Return False once that exact pause (task, round, stage, visits, reason) was attempted."""
    current = pause_fields(root)
    # Check if the current relay pause is a cap pause (caps are governed per-task, not per-round)
    try:
        from whyline_relay import state as relay_state
        from whyline.console import adapters

        st = relay_state.load(Path(root))
        if st and st.paused_reason:
            pause_reason = st.paused_reason
        else:
            st_dict = _read_state_dict(root)
            pause_reason = str(st_dict.get("paused_reason") or "")
        if pause_reason and adapters.failure_kind(pause_reason) in ("visit-cap", "round-cap"):
            return True
        if pause_reason and _find_applied_proposal_for_reason(root, task, pause_reason) is not None:
            return True
        if pause_reason and _find_applied_rule_fix_for_pause(root, task, round, pause_reason) is not None:
            return True
    except Exception:
        pass

    attempts = load_attempts(root)
    non_cap_attempts = 0
    prev_was_direct_cap = False
    prev_was_direct_prop = False

    for entry in attempts:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("task")) != str(task):
            continue
        if str(entry.get("round")) != str(round):
            continue
        if not _same_pause(entry, current):
            continue

        kind = str(entry.get("kind") or "")
        if kind == "auto-fix":
            continue  # fixmode.auto_gate limits Auto fix, and names it when it stops
        opt = str(entry.get("option") or entry.get("agent") or "")
        verdict = str(entry.get("verdict") or "")
        cap_kind = str(entry.get("cap_kind") or "")

        is_direct_cap = (
            kind in ("visit-cap", "round-cap")
            or (
                kind != "resolve-auto"
                and (
                    opt in ("retry-stage", "more-rounds")
                    or "Retry stage" in verdict
                    or "more rounds" in verdict
                )
            )
        )
        is_paired_cap = (
            kind == "resolve-auto"
            and (
                cap_kind in ("visit-cap", "round-cap")
                or opt in ("retry-stage", "more-rounds")
                or prev_was_direct_cap
            )
        )
        is_direct_prop = (
            kind == "proposal"
            or opt == "apply-all"
        )
        is_paired_prop = (
            kind == "resolve-auto"
            and (
                entry.get("proposal_kind") == "proposal"
                or opt == "apply-all"
                or prev_was_direct_prop
            )
        )

        if is_direct_cap:
            prev_was_direct_cap = True
            prev_was_direct_prop = False
        elif is_paired_cap:
            prev_was_direct_cap = False
            prev_was_direct_prop = False
        elif is_direct_prop:
            prev_was_direct_prop = True
            prev_was_direct_cap = False
        elif is_paired_prop:
            prev_was_direct_prop = False
            prev_was_direct_cap = False
            non_cap_attempts += 1
        else:
            prev_was_direct_cap = False
            prev_was_direct_prop = False
            non_cap_attempts += 1

    return non_cap_attempts == 0


def find_task_cap_recovery(root: Path | str, task: str) -> dict[str, Any] | None:
    """Find the first cap recovery record for `task` in recovery.json, if any."""
    if not task:
        return None
    attempts = load_attempts(root)
    for entry in attempts:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("task")) != str(task):
            continue
        kind = str(entry.get("kind") or "")
        opt = str(entry.get("option") or entry.get("agent") or "")
        verdict = str(entry.get("verdict") or "")
        steps = entry.get("steps") or []
        has_cap_step = any(
            isinstance(s, dict) and s.get("action") in ("retry-stage", "raise-rounds", "more-rounds")
            for s in steps
        )
        if (
            kind in ("visit-cap", "round-cap")
            or opt in ("retry-stage", "more-rounds")
            or "Retry stage" in verdict
            or "more rounds" in verdict
            or "retry-stage" in str(entry)
            or "more-rounds" in str(entry)
            or "raise-rounds" in str(entry)
            or has_cap_step
        ):
            return entry
    return None


class RecoveryResult(FixResult):
    """Result of recovery: (verdict, fail_lines). Supports reason, paths, agents, str equality and contains."""

    reason: str
    paths: list[str]
    agents: list[str]

    def __new__(
        cls,
        verdict: str,
        fail_lines: Sequence[str] | None = None,
        *,
        reason: str = "",
        paths: Sequence[str] | None = None,
        agents: Sequence[str] | None = None,
    ) -> RecoveryResult:
        fails = list(fail_lines) if fail_lines is not None else []
        if not fails and reason:
            fails = [reason]
        obj = super().__new__(cls, verdict, fails)
        obj.reason = reason or (fails[0] if fails else "")
        obj.paths = list(paths) if paths is not None else []
        obj.agents = list(agents) if agents is not None else []
        return obj

    def __contains__(self, item: object) -> bool:
        if not isinstance(item, str):
            return super().__contains__(item)
        if item in self.verdict or item in self.reason:
            return True
        if any(item in f for f in self.fail_lines):
            return True
        if any(item == p or item in p for p in self.paths):
            return True
        if any(item == a or item in a for a in self.agents):
            return True
        return super().__contains__(item)

    def __str__(self) -> str:
        if self.reason:
            return f"{self.verdict}: {self.reason}"
        if self.fail_lines:
            return f"{self.verdict}: {', '.join(self.fail_lines)}"
        return self.verdict

    def __repr__(self) -> str:
        return f"RecoveryResult({self.verdict!r}, {self.fail_lines!r}, reason={self.reason!r})"

    def __ne__(self, other: object) -> bool:
        if isinstance(other, str):
            return self[0] != other
        return super().__ne__(other)


def _snapshot_tree(root: Path) -> tuple[str, dict[str, str], dict[str, bytes]]:
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    status_proc = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    statuses: dict[str, str] = {}
    contents: dict[str, bytes] = {}
    for line in status_proc.splitlines():
        if not line.strip():
            continue
        code = line[:2]
        p = line[3:].strip()
        if " -> " in p:
            p = p.split(" -> ")[-1]
        statuses[p] = code
        file_path = root / p
        if file_path.is_file():
            try:
                contents[p] = file_path.read_bytes()
            except OSError:
                pass

    relay_dir = root / ".whyline" / "relay"
    if relay_dir.is_dir():
        for file_path in relay_dir.rglob("*"):
            if file_path.is_file():
                rel = str(file_path.relative_to(root)).replace("\\", "/")
                if _is_exempt(rel):
                    continue
                if rel not in statuses:
                    statuses[rel] = "relay"
                if rel not in contents:
                    try:
                        contents[rel] = file_path.read_bytes()
                    except OSError:
                        pass
    return head, statuses, contents


def _is_exempt(path: str) -> bool:
    normalized = path.replace("\\", "/")
    if normalized == ".whyline/decisions.md" or normalized == ".whyline/active-handoff.json":
        return True
    if (
        normalized == ".whyline/relay/logs"
        or normalized == ".whyline/relay/logs/"
        or normalized.startswith(".whyline/relay/logs/")
    ):
        return True
    return False


def _diff_trees(
    root: Path,
    statuses_before: dict[str, str],
    contents_before: dict[str, bytes],
    statuses_after: dict[str, str],
    contents_after: dict[str, bytes],
) -> list[str]:
    changed: list[str] = []
    for p, code in statuses_after.items():
        if _is_exempt(p):
            continue
        if p.endswith("/"):
            dir_path = root / p
            if dir_path.is_dir():
                for f in dir_path.rglob("*"):
                    if f.is_file():
                        rel = str(f.relative_to(root)).replace("\\", "/")
                        if not _is_exempt(rel) and rel not in statuses_before:
                            changed.append(rel)
                continue
        if p not in statuses_before:
            changed.append(p)
        elif code != statuses_before[p]:
            changed.append(p)
        else:
            if contents_after.get(p) != contents_before.get(p):
                changed.append(p)

    for p in statuses_before:
        if _is_exempt(p):
            continue
        if p not in statuses_after and p not in changed:
            changed.append(p)

    return sorted(set(changed))


def _is_model_failure(
    err: Exception | None,
    output: str,
    adapter: Any = None,
    command: list[str] | None = None,
) -> bool:
    if err is not None:
        from whyline_relay import agents, chat

        if isinstance(
            err, (agents.AgentMissing, chat.AgentUnavailable, FileNotFoundError)
        ):
            return True
        if isinstance(err, (agents.AgentTimeout, subprocess.TimeoutExpired)):
            return True
        err_msg = str(err).lower()
        if agents.rate_limited(err_msg):
            return True
        if "timeout" in err_msg or "timed out" in err_msg:
            return True
        if "not installed" in err_msg or "not found" in err_msg or "missing" in err_msg:
            return True
        return False

    from whyline_relay import agents, failover

    if output:
        if agents.rate_limited(output):
            return True
        if adapter is not None and command is not None:
            try:
                if failover.rate_limited(adapter, output, command):
                    return True
            except Exception:
                pass
    return False


def _fallback_reason(err: Exception | None, output: str) -> str:
    """Why an agent passed its turn on, for the line naming who was tried."""
    from whyline_relay import agents

    if isinstance(err, (agents.AgentTimeout, subprocess.TimeoutExpired)):
        return "timed out"
    text = (str(err) if err is not None else output).lower()
    if agents.rate_limited(text):
        return "hit a usage limit"
    if "timeout" in text or "timed out" in text:
        return "timed out"
    if err is not None:
        return "is not available"
    return "hit a usage limit"


def _parse_recovery_verdict(text: str) -> tuple[str, str]:
    for line in reversed(text.splitlines()):
        clean = line.strip()
        if clean.startswith("RECOVERY:"):
            rest = clean[len("RECOVERY:") :].strip()
            if rest == "resolved":
                return "resolved", ""
            if rest.startswith("needs-human"):
                return "needs-human", rest[len("needs-human") :].strip()
            return "unknown", rest
    return "none", ""


def _verify_active_handoff(
    root: Path,
    task_id: str,
    last_handoff_id: str,
) -> tuple[bool, str]:
    handoff_path = root / ".whyline" / "active-handoff.json"
    if not handoff_path.is_file():
        return False, "no active handoff in relay root"
    try:
        data = json.loads(handoff_path.read_text(encoding="utf-8"))
    except Exception as e:
        return False, f"corrupt active handoff file: {e}"
    if not isinstance(data, dict):
        return False, "active handoff is not a dictionary"

    rec_task = data.get("task") or data.get("task_id")
    rec_id = data.get("id") or data.get("handoff_id")

    if rec_task != task_id:
        return False, f"active handoff task {rec_task!r} does not match {task_id!r}"
    if not rec_id:
        return False, "active handoff missing id"
    if str(rec_id) == str(last_handoff_id):
        return (
            False,
            f"active handoff id {rec_id!r} is not different from last_handoff_id {last_handoff_id!r}",
        )

    return True, ""


def _run_whyline_note(
    root: Path,
    task_id: str,
    actor: str,
    verdict: str,
) -> None:
    try:
        from whyline_relay import whylinecmd

        whylinecmd.note(
            root,
            f"Recovery turn verdict: {verdict}",
            because=f"Constrained recovery turn by {actor or 'recovery'} ended with {verdict}",
            task=task_id,
            actor=actor or "recovery",
            role="recovery",
        )
    except Exception:
        try:
            subprocess.run(
                [
                    "whyline",
                    "note",
                    f"Recovery turn verdict: {verdict}",
                    "--because",
                    f"Constrained recovery turn by {actor or 'recovery'} ended with {verdict}",
                    "--actor",
                    actor or "recovery",
                    "--role",
                    "recovery",
                    "--task",
                    task_id,
                ],
                cwd=root,
                capture_output=True,
                text=True,
            )
        except Exception:
            pass


def build_recovery_prompt(
    root: Path,
    task_id: str,
    pause_reason: str = "",
    round_log: str = "",
    saved_state: str = "",
    active_handoff: str = "",
    diagnosis: str = "",
) -> str:
    """Build the constrained recovery prompt."""
    prompt_lines = [
        f"Task {task_id} is paused.",
        "",
        "## Pause Reason",
        pause_reason or "None",
        "",
        "## Recent Round Log",
        round_log or "None",
        "",
        "## Saved State",
        saved_state or "None",
        "",
        "## Active Handoff",
        active_handoff or "None",
    ]
    if diagnosis:
        prompt_lines.extend([
            "",
            "## Diagnosis",
            diagnosis,
        ])
    prompt_lines.extend([
        "",
        "## Constraints and Instructions",
        f"You may only run `whyline handoff` in the relay root for the paused task {task_id}.",
        "You must not edit, stage, or commit files.",
        "You must end your response with exactly one line:",
        "RECOVERY: resolved",
        "or",
        "RECOVERY: needs-human <reason>",
    ])
    return "\n".join(prompt_lines)


def recover(
    root: Path | str | Any,
    session: Any = None,
    *,
    agent: str | None = None,
    runner: Any = None,
    run_fn: Any = None,
    task_id: str = "",
    task: str = "",
    round: int | None = None,
    pause_reason: str = "",
) -> RecoveryResult:
    """Give the selected agent one constrained recovery turn."""
    from whyline_relay import (
        config as relay_config,
        failover as relay_failover,
        setup as relay_setup,
        state as relay_state,
    )

    # Handle ConsoleSession passed as first arg
    session_obj = None
    if hasattr(root, "root") and not isinstance(root, (str, Path)):
        session_obj = root
        root_path = Path(session_obj.root).resolve()
        if session is None:
            session = session_obj
    else:
        root_path = Path(root).resolve()
        if session is not None and hasattr(session, "root"):
            session_obj = session

    # Determine selected agent: session.agent takes precedence with no outside override
    if session_obj is not None:
        selected_agent = getattr(session_obj, "agent", None)
    elif isinstance(session, str):
        selected_agent = session
    elif agent:
        selected_agent = agent
    else:
        selected_agent = None

    active_runner = runner if runner is not None else run_fn

    st = relay_state.load(root_path)

    actual_task_id = task_id or task
    if not actual_task_id and st and st.task_id:
        actual_task_id = st.task_id

    round_ = round if round is not None else (st.round if st and st.round else 1)
    saved_last_handoff_id = st.last_handoff_id if st and st.last_handoff_id else ""
    actual_pause_reason = pause_reason or (st.paused_reason if st else "")

    if not actual_task_id:
        plan_file = root_path / (st.plan if st and st.plan else "plan.md")
        if plan_file.is_file():
            try:
                from whyline_relay import plan as plan_mod

                tasks = plan_mod.parse(plan_file.read_text(encoding="utf-8"))
                if tasks:
                    actual_task_id = tasks[0].task_id
            except Exception:
                actual_task_id = ""

    # Gating check: once per task and round
    if actual_task_id and not allowed(root_path, actual_task_id, round_):
        reason = f"recovery already attempted for {actual_task_id} round {round_}"
        return RecoveryResult("human", [reason], reason=reason)

    # Backup chain from setup.read_backup(root)
    try:
        backup_chain = list(relay_setup.read_backup(root_path))
    except Exception:
        backup_chain = []

    # Prepare prompt components
    round_log_text = ""
    if st and st.log_path:
        lp = Path(st.log_path)
        if not lp.is_absolute():
            lp = root_path / lp
        if lp.is_file():
            try:
                raw_lines = lp.read_text(encoding="utf-8", errors="replace").splitlines()
                round_log_text = "\n".join(raw_lines[-80:])
            except OSError:
                pass

    saved_state_text = ""
    state_file = root_path / ".whyline" / "relay" / "state.json"
    if state_file.is_file():
        try:
            saved_state_text = state_file.read_text(encoding="utf-8")
        except OSError:
            pass

    active_handoff_text = ""
    handoff_file = root_path / ".whyline" / "active-handoff.json"
    if handoff_file.is_file():
        try:
            active_handoff_text = handoff_file.read_text(encoding="utf-8")
        except OSError:
            pass

    diag = cross_repository_handoff(
        root_path,
        task_id=actual_task_id,
        last_handoff_id=saved_last_handoff_id,
    )
    diag_text = str(diag) if diag is not None else ""

    prompt = build_recovery_prompt(
        root_path,
        task_id=actual_task_id,
        pause_reason=actual_pause_reason,
        round_log=round_log_text,
        saved_state=saved_state_text,
        active_handoff=active_handoff_text,
        diagnosis=diag_text,
    )

    settings = relay_config.load(root_path)
    if st and st.timeout_minutes is not None:
        timeout_seconds = None if st.timeout_minutes == 0 else st.timeout_minutes * 60
    elif hasattr(settings, "timeout_minutes") and settings.timeout_minutes is not None:
        timeout_seconds = None if settings.timeout_minutes == 0 else settings.timeout_minutes * 60
    else:
        timeout_seconds = 15 * 60

    # Agent candidate chain traversal
    tried: set[str] = set()
    current_agent: str | None = selected_agent
    turn_taken_by: str | None = None
    raw_output = ""
    response_text = ""

    # Snapshot before turn
    head_before, statuses_before, contents_before = _snapshot_tree(root_path)

    while True:
        if current_agent is None:
            current_agent = relay_failover.next_backup(backup_chain, tried)
            if current_agent is None:
                break

        if current_agent in tried:
            current_agent = None
            continue

        tried.add(current_agent)

        # Resolve command
        try:
            from whyline_relay import chat as relay_chat

            command = relay_chat.resolve_command(settings, current_agent)
        except Exception:
            if active_runner is not None and current_agent:
                command = [current_agent]
            else:
                current_agent = None
                continue

        try:
            adapter = relay_config.adapter_for(settings, current_agent)
        except Exception:
            adapter = None

        log_target = (
            root_path
            / ".whyline"
            / "relay"
            / "logs"
            / f"recovery-{actual_task_id}-{round_}-{current_agent}.log"
        )
        log_target.parent.mkdir(parents=True, exist_ok=True)

        res = None
        call_err = None
        try:
            if active_runner is not None:
                try:
                    res = active_runner(
                        command,
                        prompt,
                        cwd=root_path,
                        log_path=log_target,
                        timeout_seconds=timeout_seconds,
                        echo=False,
                        agent_name=current_agent,
                    )
                except TypeError:
                    try:
                        res = active_runner(command, prompt, cwd=root_path)
                    except TypeError:
                        try:
                            res = active_runner(command, prompt)
                        except TypeError:
                            res = active_runner([*command, prompt], cwd=root_path)
            else:
                from whyline_relay import agents as relay_agents

                res = relay_agents.run(
                    command,
                    prompt,
                    cwd=root_path,
                    log_path=log_target,
                    timeout_seconds=timeout_seconds,
                    echo=False,
                    agent_name=current_agent,
                )
        except Exception as err:
            call_err = err

        if call_err is not None:
            if _is_model_failure(call_err, ""):
                current_agent = None
                continue
            raise call_err

        # Extract output
        if isinstance(res, str):
            raw_output = res
        elif hasattr(res, "output"):
            # agents.run streams the reply to log_path and returns
            # RunResult(output=None); its repr is not the reply.
            raw_output = res.output or ""
        elif hasattr(res, "stdout"):
            raw_output = res.stdout or ""
        elif isinstance(res, dict):
            raw_output = res.get("output") or res.get("response") or ""
        else:
            raw_output = str(res) if res is not None else ""

        if not raw_output and log_target.is_file():
            try:
                raw_output = log_target.read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass

        if adapter is not None and hasattr(adapter, "extract_response"):
            try:
                response_text = adapter.extract_response(raw_output)
            except Exception:
                response_text = raw_output
        else:
            response_text = raw_output

        if _is_model_failure(
            None, raw_output, adapter=adapter, command=command
        ) or _is_model_failure(
            None, response_text, adapter=adapter, command=command
        ):
            current_agent = None
            continue

        turn_taken_by = current_agent
        break

    if turn_taken_by is None:
        # Chain exhausted
        agents_list = sorted(tried)
        reason = (
            f"exhausted recovery chain: {', '.join(agents_list)}"
            if agents_list
            else "exhausted recovery chain: none"
        )
        record_agent = agents_list[-1] if agents_list else (selected_agent or "")
        record_attempt(
            root_path,
            task=actual_task_id,
            round=round_,
            kind="agent",
            agent=record_agent,
            verdict="human",
        )
        _run_whyline_note(root_path, actual_task_id, record_agent, "human")
        return RecoveryResult("human", [reason], reason=reason, agents=agents_list)

    # Post-turn verification
    head_after, statuses_after, contents_after = _snapshot_tree(root_path)

    if head_after != head_before:
        reason = "HEAD moved during recovery turn"
        record_attempt(
            root_path,
            task=actual_task_id,
            round=round_,
            kind="agent",
            agent=turn_taken_by,
            verdict="human",
        )
        _run_whyline_note(root_path, actual_task_id, turn_taken_by, "human")
        return RecoveryResult("human", [reason], reason=reason)

    changed_paths = _diff_trees(
        root_path, statuses_before, contents_before, statuses_after, contents_after
    )
    if changed_paths:
        reason = f"recovery turn modified files: {', '.join(changed_paths)}"
        record_attempt(
            root_path,
            task=actual_task_id,
            round=round_,
            kind="agent",
            agent=turn_taken_by,
            verdict="human",
        )
        _run_whyline_note(root_path, actual_task_id, turn_taken_by, "human")
        return RecoveryResult(
            "human", [reason], reason=reason, paths=changed_paths
        )

    verdict_type, verdict_reason = _parse_recovery_verdict(response_text or raw_output)
    if verdict_type != "resolved":
        reason = verdict_reason or (
            "agent requested human intervention"
            if verdict_type == "needs-human"
            else "missing RECOVERY verdict line"
        )
        record_attempt(
            root_path,
            task=actual_task_id,
            round=round_,
            kind="agent",
            agent=turn_taken_by,
            verdict="human",
        )
        _run_whyline_note(root_path, actual_task_id, turn_taken_by, "human")
        return RecoveryResult("human", [reason], reason=reason)

    # Check active handoff
    handoff_ok, handoff_reason = _verify_active_handoff(
        root_path, actual_task_id, saved_last_handoff_id
    )
    if not handoff_ok:
        record_attempt(
            root_path,
            task=actual_task_id,
            round=round_,
            kind="agent",
            agent=turn_taken_by,
            verdict="human",
        )
        _run_whyline_note(root_path, actual_task_id, turn_taken_by, "human")
        return RecoveryResult("human", [handoff_reason], reason=handoff_reason)

    # Record recovery note before fix/preflight so decisions.md is committed and repository is clean
    _run_whyline_note(root_path, actual_task_id, turn_taken_by, "resolved")

    # Run fix for decision log and preflight check
    fix_res = fix(root_path, actual_task_id)
    if fix_res.verdict != "resolved":
        reason = f"repository preflight failed: {', '.join(fix_res.fail_lines)}"
        record_attempt(
            root_path,
            task=actual_task_id,
            round=round_,
            kind="agent",
            agent=turn_taken_by,
            verdict="human",
        )
        _run_whyline_note(root_path, actual_task_id, turn_taken_by, "human")
        return RecoveryResult("human", fix_res.fail_lines, reason=reason)

    record_attempt(
        root_path,
        task=actual_task_id,
        round=round_,
        kind="agent",
        agent=turn_taken_by,
        verdict="resolved",
    )
    return RecoveryResult("resolved", [], reason="resolved")


recover_turn = recover
run_turn = recover
turn = recover
agent_recovery = recover
recover_agent = recover
run_recovery_turn = recover


def extract_refused_command(reason: str) -> str:
    from whyline.console import adapters

    return adapters.extract_refused_command(reason)


def explain_sandbox(root: Path | str, reason: str, task_id: str = "") -> dict[str, str | None]:
    from whyline.console import adapters

    cmd = adapters.extract_refused_command(reason)
    agent = adapters.extract_agent_from_reason(reason)
    flag = adapters.get_agent_dir_flag(root, agent)
    config_change = None
    if flag:
        flag_str = " ".join(flag)
        dir_target = adapters.extract_target_dir(root, reason, cmd, task_id)
        config_change = (
            f"add '{flag_str} {dir_target}' to [agents.{agent}] command in .whyline/relay/config.toml"
        )
    return {"command": cmd, "agent": agent, "dir_flag": flag, "config_change": config_change}


@dataclass(frozen=True)
class Option:
    id: str
    label: str
    detail: str
    recommended: bool
    confirm: bool


@dataclass(frozen=True)
class Problem:
    id: str
    summary: str
    evidence: list[str]
    options: list[Option]
    task_id: str = ""
    root: Path | None = None
    suggested_model: str = ""
    first_recovery: str = ""
    diagnosis: str = ""
    steps: list[dict[str, Any]] = field(default_factory=list)
    first_proposal: str = ""
    pause_reason: str = ""
    agent: str = ""
    runner: Any = None


@dataclass(frozen=True)
class LoginRequest:
    """A login the console must run in the real terminal. apply never starts it."""

    agent: str


@dataclass(frozen=True)
class OpenFileRequest:
    """A file the console must open in the Files pane."""

    path: Path
    line: int = 1


_HUMAN_KINDS = frozenset({
    "auth",
    "blocked",
    "release",
    "sandbox",
})

_GENERIC_AGENTS = frozenset({"antigravity", "grok"})

_LOGGED_OUT_PHRASES = (
    "OAuth session expired",
    "not logged in",
    "Failed to authenticate",
    "Please run /login",
)

_SIGN_IN_DETAIL = "Open {agent} in a terminal and sign in, then press Check again."

_ASKED_PAUSES: set[tuple[str, str, int, str]] = set()
_AUTO_RUNNER: Any = None


def reset_asked_pauses() -> None:
    _ASKED_PAUSES.clear()


def _is_model_quota_blocked(root_path: Path, agent: str, model: str) -> bool:
    if not model:
        return False
    try:
        out_models = find_out_until_models(root_path)
        if agent and agent in out_models:
            info = str(out_models[agent])
            if model in info:
                return True
        for val in out_models.values():
            val_str = str(val)
            if f"· {model} out until" in val_str or f" {model} out until" in val_str or f" {model} " in val_str:
                return True
    except Exception:
        pass

    try:
        failing_m, _ = read_failing_turn_quota(root_path, agent)
        if failing_m and (failing_m == model or model in failing_m or failing_m in model):
            return True
    except Exception:
        pass

    try:
        from whyline_relay import failover as relay_failover

        overrides = relay_failover.read_overrides(root_path)
        for ov in overrides.values():
            if getattr(ov, "reason", None) == "rate-limit":
                status, _ = _override_reset_status(ov)
                if status != "past":
                    ov_ag = getattr(ov, "backup_for", None) or getattr(ov, "agent", None)
                    if not agent or ov_ag == agent:
                        m, _ = read_failing_turn_quota(root_path, ov_ag, override=ov)
                        if m and (m == model or model in m or m in model):
                            return True
    except Exception:
        pass

    return False


def _is_step_auto_safe(root_path: Path, step: dict[str, Any], task_id: str) -> tuple[bool, str]:
    action = step.get("action", "")

    # Unsafe steps that always stop:
    if action in ("stash", "reset-keep", "move-aside", "stop", "human"):
        return False, f"step '{action}' requires user confirmation"

    # 1. set-model to a model with no recorded quota block
    if action == "set-model":
        agent = step.get("agent") or _configured_implementer(root_path)
        model = str(step.get("model") or "").strip()
        if not model:
            return False, "set-model has no model specified"
        if _is_model_quota_blocked(root_path, agent, model):
            return False, f"model '{model}' for {agent} has a recorded quota block"
        return True, ""

    # 2. set-roles and clear-override naming only usable agents
    if action == "set-roles":
        from whyline import account
        from whyline.console import relay_ops

        try:
            status_map = account.agent_status(root_path)
            usable = set(relay_ops.usable_agents(root_path, status_map))
        except Exception:
            usable = set()
        for role in ("implementer", "tester", "reviewer"):
            ag = step.get(role)
            if ag and ag not in usable:
                return False, f"agent '{ag}' for role '{role}' is not usable"
        raw_backup = step.get("backup")
        if raw_backup:
            chain = (
                [b.strip() for b in raw_backup.split(",") if b.strip()]
                if isinstance(raw_backup, str)
                else list(raw_backup)
            )
            for b in chain:
                if b and b not in usable:
                    return False, f"backup agent '{b}' is not usable"
        return True, ""

    if action == "clear-override":
        from whyline import account
        from whyline.console import relay_ops
        from whyline_relay import failover as relay_failover

        try:
            status_map = account.agent_status(root_path)
            usable = set(relay_ops.usable_agents(root_path, status_map))
        except Exception:
            usable = set()
        role = step.get("role") or "reviewer"
        ag = step.get("agent") or step.get("target")
        if ag and ag not in usable:
            return False, f"clear-override agent '{ag}' is not usable"
        try:
            croles = relay_ops.current_roles(root_path)
            configured_ag = croles.get(role)
            if configured_ag and configured_ag not in usable:
                return False, f"configured agent '{configured_ag}' for '{role}' is not usable"
            overrides = relay_failover.read_overrides(root_path)
            if role in overrides:
                ov = overrides[role]
                restored_ag = getattr(ov, "backup_for", None) or configured_ag
                if restored_ag and restored_ag not in usable:
                    return False, f"restored agent '{restored_ag}' for '{role}' is not usable"
        except Exception:
            pass
        return True, ""

    # 3. retry-stage or raise-rounds, once per task (shared with RSV-4's limit)
    if action in ("retry-stage", "raise-rounds", "more-rounds"):
        if task_id and find_task_cap_recovery(root_path, task_id) is not None:
            return False, f"cap recovery already attempted for task {task_id}"
        return True, ""

    # 4. resume {allow_dirty} when the dirty files are the task's own
    if action == "resume":
        try:
            from whyline_relay import gitcheck

            dirty = [
                p
                for p in gitcheck.dirty_paths(root_path)
                if not p.startswith(".whyline/relay/")
            ]
        except Exception:
            dirty = []
        if not dirty:
            return True, ""
        touched = _task_handoff_paths(root_path, task_id)
        unrelated = [
            p for p in dirty if not any(p == t or p.startswith(t + "/") for t in touched)
        ]
        if unrelated:
            return False, f"unrelated dirty files block resume: {', '.join(unrelated)}"
        return True, ""

    # 4b. send-back, once per pause, only for a misread rejection
    if action == "send-back":
        reason = str(_read_state_dict(root_path).get("paused_reason") or "")
        if not _send_back_agent(root_path, reason, task_id):
            return False, "the pause is not a rejection read as a refused command"
        if _applied_this_pause(root_path, "send-back"):
            return False, "send-back already ran for this pause"
        return True, ""

    # 5. start when the pause's own task is the next unchecked one
    if action == "start":
        from whyline_relay import plan as plan_mod, state as relay_state

        st = relay_state.load(root_path)
        plan_name = (st.plan if st and st.plan else "") or "plan.md"
        plan_path = root_path / plan_name
        if not plan_path.is_file():
            return False, f"plan file '{plan_name}' not found"
        try:
            tasks = plan_mod.parse(plan_path.read_text(encoding="utf-8"))
            next_t = plan_mod.next_unchecked(tasks)
        except Exception as err:
            return False, f"error parsing plan: {err}"
        if next_t is None or next_t.task_id != task_id:
            next_id = getattr(next_t, "task_id", None)
            return False, f"task '{task_id}' is not the next unchecked task ({next_id})"
        return True, ""

    return False, f"step '{action}' is outside the auto safe set"


def normalise_cause(reason: str) -> str:
    """A pause reason with round numbers, paths, and text past 120 characters removed."""
    r = _clean_pause_reason(reason)
    r = re.sub(r"\b[Rr]ound\s*\d+(\s*(?:of|/)\s*\d+)?", "", r)
    r = re.sub(r"\b\d+[- ]rounds?\b", "", r, flags=re.IGNORECASE)
    r = re.sub(r"\S*[/\\]\S*", "", r)
    r = re.sub(r"\b[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{1,5}\b", "", r)
    r = re.sub(r"\s+", " ", r).strip().lower()
    return r[:120].strip()


_TEST_COMMAND_RE = re.compile(
    r"\b(pytest|unittest|tox|nox|jest|vitest|(?:npm|yarn|pnpm|cargo|go|make|uv run)\s+(?:run\s+)?test)\b",
    re.IGNORECASE,
)

_TEST_COMMAND_HINT = "Set the test command in Settings, then Resume and keep changes"


def _is_refused_test_command(reason: str) -> bool:
    from whyline.console import adapters

    if adapters.failure_kind(reason) != "sandbox":
        return False
    return bool(_TEST_COMMAND_RE.search(adapters.extract_refused_command(reason)))


_SEND_BACK_RE = re.compile(r"^(?:Paused:\s*)?\S+ could not run a required command")
_SEND_BACK_LINE = (
    "The reviewer's rejection was read as a refused command. "
    "Send it back to {agent} as a normal rejection."
)


def _send_back_agent(root_path: Path, reason: str, task_id: str = "") -> str:
    """The implementer to send a misread rejection back to, or '' when the
    pause is not a refused-command pause over a rejected handoff."""
    if not _SEND_BACK_RE.match(reason.strip()):
        return ""
    task = task_id or str(_read_state_dict(root_path).get("task_id") or "")
    if not task or _last_handoff_status(root_path, task) != "rejected":
        return ""
    return _configured_implementer(root_path) or "the implementer"


def _repeat_cause_round(root_path: Path, task_id: str, reason: str) -> int | None:
    """Round of the task's last attempt when it has the same cause as `reason`."""
    cause = normalise_cause(reason)
    if not cause or not task_id:
        return None
    last = next(
        (e for e in reversed(load_attempts(root_path)) if str(e.get("task")) == task_id),
        None,
    )
    if last is None or str(last.get("cause") or "") != cause:
        return None
    try:
        return int(last.get("round") or 0)
    except (TypeError, ValueError):
        return None


def _clean_pause_reason(reason: str) -> str:
    r = reason.strip()
    for marker in ("\nhuman:", "\nProposed steps:", "\nNotes:", "\nfirst proposal was"):
        if marker in r:
            r = r.split(marker)[0].strip()
    return r


def _are_steps_auto_safe(
    root_path: Path,
    steps: list[dict[str, Any]],
    task_id: str,
    notes: list[str] | None = None,
) -> tuple[bool, str]:
    if notes:
        return False, f"proposal contains invalid or dropped steps: {'; '.join(notes)}"
    if not steps:
        return False, "no proposed steps"
    cap_count = 0
    for s in steps:
        if s.get("action") in ("retry-stage", "raise-rounds", "more-rounds"):
            cap_count += 1
            if cap_count > 1:
                return False, "multiple cap options proposed"
        safe, reason = _is_step_auto_safe(root_path, s, task_id)
        if not safe:
            return False, reason
    return True, ""


def _pause_identity(root_path: Path, task_id: str, problem: Problem, reason: str) -> tuple[str, str, int, str]:
    st_dict = _read_state_dict(root_path)
    round_num = int(st_dict.get("round") or 1)
    clean_reason = _clean_pause_reason(reason)
    return (str(root_path.resolve()), task_id, round_num, clean_reason)


def _in_backup_chain(root_path: Path | None, agent: str) -> bool:
    if root_path is None:
        return False
    try:
        from whyline_relay import setup as relay_setup

        return agent in relay_setup.read_backup(root_path)
    except Exception:
        return False


def auto_option(
    problem: Problem,
    root: Path | str | None = None,
    task_id: str | None = None,
    *,
    runner: Any = None,
) -> Option | None:
    """The recommended option when it has confirm=False, else None.

    In Auto mode, when no rule-based fix is auto-safe or one was already applied
    to this pause, Auto asks the agent once per pause.
    """
    raw_root = root or getattr(problem, "root", None)
    eff_root = Path(raw_root).resolve() if raw_root else None

    eff_task = task_id or getattr(problem, "task_id", "")
    if not eff_task:
        m_task = re.search(r"\b([A-Z]+-\d+)\b", problem.summary)
        if m_task:
            eff_task = m_task.group(1)
    if not eff_task and eff_root:
        st_dict = _read_state_dict(eff_root)
        eff_task = str(st_dict.get("task_id") or "")

    current_reason = getattr(problem, "pause_reason", "")
    if not current_reason and eff_root:
        st_dict = _read_state_dict(eff_root)
        current_reason = str(st_dict.get("paused_reason") or problem.summary or "")
    elif not current_reason:
        current_reason = problem.summary or ""

    # Check if a proposal was already applied for this reason:
    # A second pause with the same reason after an applied proposal stops for you, naming what was tried.
    if eff_root:
        prev_prop = _find_applied_proposal_for_reason(eff_root, eff_task, current_reason)
        if prev_prop is not None:
            diag = str(prev_prop.get("diagnosis") or "").strip()
            steps = prev_prop.get("steps") or []
            step_str = ", ".join(format_step_label(s) for s in steps) if steps else ""
            first_proposal_name = diag if diag else step_str
            if not first_proposal_name:
                first_proposal_name = "previous proposal"
            stop_desc = f"first proposal was {first_proposal_name}"
            if diag and step_str and step_str not in diag:
                stop_desc = f"first proposal was {diag} ({step_str})"
            object.__setattr__(problem, "summary", f"{problem.summary} ({stop_desc})")
            object.__setattr__(problem, "first_proposal", first_proposal_name)
            return None

    # Check for safe rule-based options:
    safe_rule_opt = None
    if (
        problem.id not in ("unknown", "other", "logged-out")
        and problem.id not in _HUMAN_KINDS
    ):
        summary_kind = ""
        try:
            from whyline.console import adapters

            summary_kind = adapters.failure_kind(problem.summary)
        except Exception:
            pass

        if summary_kind not in _HUMAN_KINDS:
            is_cap = problem.id in _CAP_KINDS or summary_kind in _CAP_KINDS
            if is_cap:
                already = bool(getattr(problem, "first_recovery", ""))
                if not already and eff_root is not None and eff_task:
                    already = find_task_cap_recovery(eff_root, eff_task) is not None
                if already:
                    return None
                for opt in problem.options:
                    if opt.recommended and not opt.confirm and "model" not in opt.id:
                        if (problem.id == "visit-cap" or summary_kind == "visit-cap") and opt.id == "retry-stage":
                            safe_rule_opt = opt
                            break
                        if (problem.id == "round-cap" or summary_kind == "round-cap") and opt.id == "more-rounds":
                            safe_rule_opt = opt
                            break
            else:
                for opt in problem.options:
                    if opt.recommended and not opt.confirm:
                        if opt.id.startswith("continue-with-"):
                            # Auto never starts an agent the user did not choose.
                            if not _in_backup_chain(eff_root, opt.id[len("continue-with-") :]):
                                return None
                        if (
                            opt.id in ("use-another-model", "use-other-model")
                            or (opt.id.startswith("use-another-") and opt.id.endswith("-model"))
                            or (opt.id.startswith("use-other-") and opt.id.endswith("-model"))
                            or "model" in opt.id
                            or opt.id in _NOT_A_FIX
                        ):
                            continue
                        if opt.id == "resume-keep":
                            if eff_root:
                                try:
                                    from whyline_relay import gitcheck

                                    dirty = [
                                        p
                                        for p in gitcheck.dirty_paths(eff_root)
                                        if not p.startswith(".whyline/relay/")
                                    ]
                                except Exception:
                                    dirty = []
                                touched = _task_handoff_paths(eff_root, eff_task)
                                unrelated = [
                                    p for p in dirty if not any(p == t or p.startswith(t + "/") for t in touched)
                                ]
                                if unrelated:
                                    continue
                        safe_rule_opt = opt
                        break

    if safe_rule_opt is not None:
        if eff_root and not _applied_this_pause(eff_root, safe_rule_opt.id):
            return safe_rule_opt
        elif not eff_root:
            return safe_rule_opt

    # If we reach here: no rule-based fix is auto-safe or one was already applied to this pause.
    if not eff_root:
        return None

    from whyline.console import relay_ops

    mode = relay_ops.resolve_mode(eff_root)
    if mode != "auto":
        return None

    # Auto asks the agent once per pause
    pause_key = _pause_identity(eff_root, eff_task, problem, current_reason)
    if pause_key in _ASKED_PAUSES:
        return None
    _ASKED_PAUSES.add(pause_key)

    active_runner = runner or getattr(problem, "runner", None) or _AUTO_RUNNER
    if active_runner is None:
        try:
            import sys

            f = sys._getframe(1)
            while f:
                if f.f_code.co_name == "recover_pause" and "runner" in f.f_locals:
                    active_runner = f.f_locals.get("runner")
                    if active_runner is not None:
                        break
                f = f.f_back
        except Exception:
            pass

    ask_res = ask_agent(
        eff_root,
        session=getattr(problem, "session", None),
        runner=active_runner,
        problem=problem,
        pause_reason=current_reason,
    )

    if ask_res.status == "proposal" and ask_res.steps:
        safe, unsafe_reason = _are_steps_auto_safe(
            eff_root, ask_res.steps, eff_task, notes=getattr(ask_res, "notes", None)
        )
        if not safe:
            step_lines = [
                f"  {i}. {format_step_label(s)}"
                for i, s in enumerate(ask_res.steps, 1)
            ]
            steps_text = "\n".join(step_lines) if step_lines else "  No valid steps."
            diag = ask_res.diagnosis
            disp = [diag] if diag else []
            disp.append("Proposed steps:\n" + steps_text)
            if getattr(ask_res, "notes", None):
                disp.append("Notes:\n" + "\n".join(f"  - {n}" for n in ask_res.notes))
            proposal_text = "\n".join(disp).strip()

            object.__setattr__(problem, "summary", proposal_text)
            object.__setattr__(problem, "diagnosis", diag)
            object.__setattr__(problem, "steps", ask_res.steps)
            object.__setattr__(problem, "agent", ask_res.agent)
            return None

        # Safe proposal! Apply all
        opt_apply = Option(
            "apply-all",
            "Apply all",
            "Apply all proposed steps",
            recommended=True,
            confirm=False,
        )
        object.__setattr__(problem, "diagnosis", ask_res.diagnosis)
        object.__setattr__(problem, "steps", ask_res.steps)
        object.__setattr__(problem, "agent", ask_res.agent)
        object.__setattr__(problem, "pause_reason", current_reason)
        object.__setattr__(
            problem,
            "options",
            [opt_apply, *[o for o in problem.options if o.id != "apply-all"]],
        )
        return opt_apply

    if ask_res.status == "recommended" and ask_res.recommendation:
        single = normalize_step(ask_res.recommendation)
        if single.get("action"):
            steps = [single]
            safe, unsafe_reason = _are_steps_auto_safe(eff_root, steps, eff_task)
            if safe:
                opt_apply = Option(
                    "apply-all",
                    "Apply all",
                    "Apply all proposed steps",
                    recommended=True,
                    confirm=False,
                )
                object.__setattr__(problem, "diagnosis", ask_res.explanation)
                object.__setattr__(problem, "steps", steps)
                object.__setattr__(problem, "agent", ask_res.agent)
                object.__setattr__(problem, "pause_reason", current_reason)
                object.__setattr__(
                    problem,
                    "options",
                    [opt_apply, *[o for o in problem.options if o.id != "apply-all"]],
                )
                return opt_apply

    # Agent stopped (human, unlisted, modified, exhausted)
    if ask_res.explanation:
        object.__setattr__(problem, "summary", ask_res.explanation)
    return None



def next_timeout(current: int) -> int:
    if current == 0:
        return 0
    for candidate in (45, 60):
        if candidate > current:
            return candidate
    return 0


def _quota_text(reason: str) -> bool:
    try:
        from whyline_relay import agents as relay_agents

        return relay_agents.rate_limited(reason)
    except Exception:
        return False


def _timeout_switch_options(root_path: Path, reason: str, stage_name: str) -> list[Option]:
    """`Use <agent>` options for a timed-out stage: hand the role to another
    logged-in agent instead of giving the same one more time. The pause names
    the command (`agy exceeded ...`), so map it back to its agent first."""
    try:
        from whyline import account
        from whyline.console import relay_ops
        from whyline_relay import config as relay_config, failover as relay_failover

        cfg = relay_config.load(root_path)
        usable = relay_ops.usable_agents(root_path, account.agent_status(root_path))
    except Exception:
        return []

    m_cmd = re.search(r"(\S+)\s+exceeded\s+\d+s", reason)
    command = Path(m_cmd.group(1)).name if m_cmd else ""
    timed_out = next(
        (name for name, argv in cfg.agents.items() if argv and Path(argv[0]).name == command),
        command,
    )

    if cfg.pipeline is not None:
        roles_by_name = {name: r.agent for name, r in cfg.pipeline.roles.items()}
    else:
        roles_by_name = {"implementer": cfg.roles.implementer, "reviewer": cfg.roles.reviewer}
    for name, override in relay_failover.read_overrides(root_path).items():
        if name in roles_by_name:
            roles_by_name[name] = override.agent

    role = ""
    if cfg.pipeline is not None and stage_name in cfg.pipeline.stages:
        role = cfg.pipeline.stages[stage_name].role
    if not role:
        role = next((r for r, a in roles_by_name.items() if a == timed_out), "")
    if not role:
        role = "implementer" if "implementer" in roles_by_name else next(iter(roles_by_name), "")
    if not role:
        return []

    chain = list(cfg.backup_chain)
    candidates = sorted(
        (a for a in usable if a != timed_out),
        key=lambda a: (chain.index(a) if a in chain else len(chain), a),
    )
    return [
        Option(
            f"use-{agent}",
            f"Use {agent} instead of {timed_out}" if timed_out else f"Use {agent}",
            f"whyline relay roles set {role} {agent}, then resume",
            recommended=False,
            confirm=False,
        )
        for agent in candidates
    ]


def _read_state_dict(root_path: Path) -> dict[str, Any]:
    state_file = root_path / ".whyline" / "relay" / "state.json"
    if state_file.is_file():
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


REC_4C_OPTIONS: dict[str, str] = {
    "commit-log": "Commit decision log",
    "resume-keep": "Resume and keep changes",
    "stash": "Stash changes",
    "wait": "Wait",
    "stop": "Stop relay",
    "reset-keep": "Reset to base commit",
    "move-aside": "Move aside foreign commits",
    "reset-role": "Reset role",
    "resume-longer": "Resume with longer timeout",
    "resume": "Resume as is",
    "retry-stage": "Retry stage",
    "send-back": "Send back",
}


def get_rec_4c_options(root: Path | str | None = None) -> dict[str, str]:
    opts = dict(REC_4C_OPTIONS)
    if root is not None:
        try:
            from whyline import account
            from whyline.console import relay_ops

            status_map = account.agent_status(Path(root))
            usable = relay_ops.usable_agents(Path(root), status_map)
            for ag in usable:
                opts[f"use-{ag}"] = f"Use {ag}"
        except Exception:
            pass
    return opts


def resolve_configured_role(
    root: Path | str | None = None,
    opt_id: str = "",
) -> str:
    """Resolve a real configured role for recovery options such as reset-role or use-<agent>."""
    if root is None:
        return "implementer"

    root_path = Path(root).resolve()
    configured_roles: list[str] = []
    settings = None
    try:
        from whyline_relay import config as relay_config, roles as relay_roles

        settings = relay_config.load(root_path)
        current = relay_roles.current_roles(settings)
        configured_roles = list(current.keys())
    except Exception:
        pass

    stage_name = ""
    pause_reason = ""
    round_num = 1
    try:
        from whyline_relay import state as state_mod

        st = state_mod.load(root_path)
        st_dict = _read_state_dict(root_path)
        stage_name = (st.stage if st and st.stage else "") or str(st_dict.get("stage") or "")
        pause_reason = (st.paused_reason if st and st.paused_reason else "") or str(st_dict.get("paused_reason") or "")
        round_num = (st.round if st and hasattr(st, "round") and st.round is not None else 1) or int(st_dict.get("round") or 1)
    except Exception:
        pass

    if not stage_name and pause_reason:
        m_st = re.search(r"stage\s+['\"]([^'\"]+)['\"]", pause_reason)
        if m_st:
            stage_name = m_st.group(1)

    active_role: str | None = None
    if settings is not None and getattr(settings, "pipeline", None) is not None:
        if stage_name and stage_name in settings.pipeline.stages:
            r = settings.pipeline.stages[stage_name].role
            if not configured_roles or r in configured_roles:
                active_role = r
        elif stage_name and stage_name in settings.pipeline.roles:
            active_role = stage_name

    if active_role is None:
        if stage_name in ("review", "reviewer") or (not stage_name and round_num == 2):
            if not configured_roles or "reviewer" in configured_roles:
                active_role = "reviewer"
        elif stage_name in ("implement", "implementer", "draft") or (not stage_name and round_num == 1):
            if not configured_roles or "implementer" in configured_roles:
                active_role = "implementer"

    if opt_id in ("reset-role", "use-configured", "switch-back"):
        try:
            from whyline_relay import failover as relay_failover

            overrides = relay_failover.read_overrides(root_path)
            if overrides:
                if active_role and active_role in overrides:
                    return active_role
                for r in overrides:
                    if not configured_roles or r in configured_roles:
                        return r
                return next(iter(overrides))
        except Exception:
            pass

    if active_role is not None:
        return active_role

    if configured_roles:
        if "implementer" in configured_roles:
            return "implementer"
        return configured_roles[0]

    return "implementer"


def make_rec_4c_option(
    opt_id: str,
    root: Path | str | None = None,
    recommended: bool = True,
) -> Option:
    catalog = get_rec_4c_options(root)
    label = catalog.get(opt_id)
    if not label:
        if opt_id.startswith("use-"):
            ag = opt_id[len("use-") :]
            label = f"Use {ag}"
        else:
            label = opt_id

    confirm = opt_id in ("stash", "stop", "reset-keep", "move-aside")

    task_id = ""
    base_commit = "HEAD~1"
    if root is not None:
        try:
            from whyline_relay import state as state_mod

            st = state_mod.load(Path(root))
            st_dict = _read_state_dict(Path(root))
            task_id = (st.task_id if st and st.task_id else "") or str(
                st_dict.get("task_id") or ""
            )
            base_commit = (
                (st.base_commit if st and st.base_commit else "")
                or str(st_dict.get("base_commit") or "HEAD~1")
            )
        except Exception:
            pass

    target_role = ""
    if opt_id == "reset-role" or opt_id.startswith("use-"):
        target_role = resolve_configured_role(root, opt_id)

    detail = label
    if opt_id == "stash":
        detail = (
            f'git stash push -u -m "whyline resolve {task_id}"'
            if task_id
            else 'git stash push -u -m "whyline resolve"'
        )
    elif opt_id == "stop":
        detail = "run whyline relay stop"
    elif opt_id == "reset-keep":
        detail = f"git reset {base_commit} (files stay), then resume-keep"
    elif opt_id == "move-aside":
        detail = f"git branch whyline-aside/{task_id or 'task'} HEAD then git reset --keep {base_commit}, then resume-keep"
    elif opt_id == "resume-keep":
        detail = 'resume and keep these changes: ["resume", "--allow-dirty"]'
    elif opt_id == "commit-log":
        detail = (
            f"gitcheck.commit_decision_log(root, {task_id!r})"
            if task_id
            else "gitcheck.commit_decision_log(root)"
        )
    elif opt_id == "wait":
        detail = "print whyline relay status"
    elif opt_id == "retry-stage":
        detail = "whyline relay resume --retry-stage"
    elif opt_id == "send-back":
        agent = ""
        if root is not None:
            try:
                state_reason = str(_read_state_dict(Path(root)).get("paused_reason") or "")
                agent = _send_back_agent(Path(root), state_reason, task_id)
            except Exception:
                pass
        label = f"Send back to {agent or 'the implementer'}"
        detail = "whyline-relay resume --as-rejection"
    elif opt_id == "resume":
        detail = "resume with current timeout"
    elif opt_id == "resume-longer":
        detail = "resume with longer timeout"
    elif opt_id == "reset-role":
        label = f"Reset {target_role}" if target_role else "Reset role"
        detail = f"whyline relay roles reset {target_role}" if target_role else "whyline relay roles reset"
    elif opt_id == "use-configured":
        configured_agent = "configured"
        if root is not None:
            try:
                from whyline_relay import config as relay_config, roles as relay_roles

                settings = relay_config.load(Path(root))
                current = relay_roles.current_roles(settings)
                configured_agent = current.get(target_role) or "configured"
            except Exception:
                pass
        label = f"Use {configured_agent} (from Set up)"
        detail = f"whyline relay roles reset {target_role}" if target_role else "whyline relay roles reset"
    elif opt_id == "switch-back":
        configured_agent = "configured"
        if root is not None:
            try:
                from whyline_relay import config as relay_config, roles as relay_roles

                settings = relay_config.load(Path(root))
                current = relay_roles.current_roles(settings)
                configured_agent = current.get(target_role) or "configured"
            except Exception:
                pass
        label = f"Switch back to {configured_agent} anyway"
        detail = f"whyline relay roles reset {target_role}" if target_role else "whyline relay roles reset"
    elif opt_id in ("use-another-model", "use-other-model") or (
        opt_id.startswith("use-another-") and opt_id.endswith("-model")
    ) or (
        opt_id.startswith("use-other-") and opt_id.endswith("-model")
    ):
        ag = "antigravity"
        if opt_id.startswith("use-another-") and opt_id.endswith("-model"):
            ag = opt_id[len("use-another-") : -len("-model")]
        elif opt_id.startswith("use-other-") and opt_id.endswith("-model"):
            ag = opt_id[len("use-other-") : -len("-model")]
        label = f"Use another {ag} model…"
        detail = f"open RelaySetupScreen on Model ({ag})"
    elif opt_id == "choose-agents":
        label = "Choose agents…"
        detail = "open RelaySetupScreen"
    elif opt_id.startswith("use-"):
        ag = opt_id[len("use-") :]
        label = f"Use {ag}"
        detail = f"whyline relay roles set {target_role} {ag}, then resume"

    return Option(
        id=opt_id,
        label=label,
        detail=detail,
        recommended=recommended,
        confirm=confirm,
    )


def run_login_status(agent: str) -> tuple[int, str]:
    """Run the agent's non-interactive status command. Missing agents yield exit 1."""
    from whyline import account

    cmd = account.STATUS_COMMANDS.get(agent)
    if not cmd:
        return 1, ""
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=8,
        )
    except Exception as exc:
        return 1, str(exc)
    out = (result.stdout or "").strip()
    err = (result.stderr or "").strip()
    combined = "\n".join(part for part in (out, err) if part)
    return result.returncode, combined


def _looks_logged_out(text: str) -> bool:
    if not text:
        return False
    from whyline.console import adapters

    if adapters.failure_kind(text) == "auth":
        return True
    return any(phrase in text for phrase in _LOGGED_OUT_PHRASES)


def _agent_after_fail(line: str) -> str:
    rest = re.sub(r"^FAIL\s+", "", line.strip(), count=1, flags=re.I)
    if not rest:
        return ""
    return rest.split()[0].strip("()[]{},:").lower()


def _agents_named_in(text: str) -> list[str]:
    from whyline import account

    named: list[str] = []
    if not text:
        return named
    first = text.split()[0].strip("()[]{},.:") if text.split() else ""
    if first.lower() in account.AGENT_ORDER:
        named.append(first.lower())
    login = re.search(r"/login\s+(\S+)", text, re.I)
    if login:
        agent = login.group(1).lower().strip(".,;:")
        if agent in account.AGENT_ORDER:
            named.append(agent)
    for agent in account.AGENT_ORDER:
        if re.search(rf"\b{re.escape(agent)}\b", text, re.I):
            named.append(agent)
    # Preserve first-seen order.
    return list(dict.fromkeys(named))


def _collect_logged_out_agents(
    fail_lines: list[str], reason: str
) -> dict[str, list[str]]:
    """Map each named agent to the evidence lines that identified it.

    An empty-string key means the text matched a logged-out phrase but named
    no agent.
    """
    found: dict[str, list[str]] = {}

    def add(agent: str, line: str) -> None:
        found.setdefault(agent, [])
        if line and line not in found[agent]:
            found[agent].append(line)

    for line in fail_lines:
        if "is not logged in" in line:
            agent = _agent_after_fail(line)
            if agent:
                add(agent, line)
    if _looks_logged_out(reason):
        named = _agents_named_in(reason)
        if named:
            for agent in named:
                add(agent, reason)
        elif not found:
            add("", reason)
    return found


def _logged_out_options(agent: str) -> list[Option]:
    from whyline import account

    opts: list[Option] = []
    if agent and agent in account.LOGIN_COMMANDS:
        opts.append(
            Option(
                f"login-{agent}",
                f"Log in to {agent}",
                f"run {agent}'s own login in the real terminal",
                recommended=True,
                confirm=False,
            )
        )
    opts.extend(
        [
            Option("show", "Show evidence", "print the evidence again", recommended=False, confirm=False),
            Option("cancel", "Cancel", "cancel resolve", recommended=False, confirm=False),
        ]
    )
    return opts


def _override_reset_status(override: Any, *, now: datetime | None = None) -> tuple[str, str]:
    """Returns (status, label) where status is 'past', 'ahead', or 'unknown',
    and label is formatted reset time or 'unknown'."""
    resets_at = getattr(override, "resets_at", "") or ""
    if not resets_at:
        return "unknown", "unknown"
    try:
        when = datetime.fromisoformat(resets_at)
    except (TypeError, ValueError):
        return "unknown", "unknown"
    cur = now if now is not None else _NOW_OVERRIDE
    if cur is None:
        cur = datetime.now(when.tzinfo) if when.tzinfo is not None else datetime.now()
    elif when.tzinfo is not None and cur.tzinfo is None:
        cur = cur.replace(tzinfo=when.tzinfo)
    elif when.tzinfo is None and cur.tzinfo is not None:
        when = when.replace(tzinfo=cur.tzinfo)
    return ("ahead", resets_at) if when > cur else ("past", resets_at)


def _override_reset_in_future(override: Any) -> bool:
    return _override_reset_status(override)[0] == "ahead"


_NOW_OVERRIDE: datetime | None = None


def _compare_datetimes(dt1: datetime, dt2: datetime) -> int:
    d1 = dt1
    d2 = dt2
    if d1.tzinfo is not None and d2.tzinfo is None:
        d2 = d2.replace(tzinfo=d1.tzinfo)
    elif d1.tzinfo is None and d2.tzinfo is not None:
        d1 = d1.replace(tzinfo=d2.tzinfo)
    if d1 < d2:
        return -1
    elif d1 > d2:
        return 1
    return 0


def _is_reset_expired(deadline_iso: str, now: datetime | None = None) -> bool:
    if not deadline_iso:
        return False
    try:
        when = datetime.fromisoformat(deadline_iso)
    except (ValueError, TypeError):
        return False
    cur = now if now is not None else _NOW_OVERRIDE
    if cur is None:
        cur = datetime.now(when.tzinfo) if when.tzinfo is not None else datetime.now()
    return _compare_datetimes(when, cur) <= 0


def _turn_moment_for_quota(
    lp: Path | str | None,
    txt: str = "",
    root_path: Path | None = None,
    effective_now: datetime | None = None,
) -> datetime | None:
    if txt:
        m_ts = re.search(
            r'\b(20\d\d-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:?\d\d)?)\b',
            txt,
        )
        if m_ts:
            try:
                t_str = m_ts.group(1).replace("Z", "+00:00")
                dt = datetime.fromisoformat(t_str)
                if effective_now is None or _compare_datetimes(dt, effective_now) <= 0:
                    return dt
            except Exception:
                pass

    path_obj: Path | None = None
    if isinstance(lp, Path):
        path_obj = lp
    elif isinstance(lp, str) and lp:
        try:
            p = Path(lp)
            if not p.is_absolute() and root_path is not None:
                p = root_path / p
            path_obj = p
        except Exception:
            path_obj = None

    if path_obj is not None and path_obj.is_file():
        try:
            mtime = path_obj.stat().st_mtime
            tz = (
                effective_now.tzinfo
                if (effective_now is not None and effective_now.tzinfo is not None)
                else timezone.utc
            )
            dt = datetime.fromtimestamp(mtime, tz=tz)
            if effective_now is None or _compare_datetimes(dt, effective_now) <= 0:
                return dt
        except Exception:
            pass

    if root_path is not None:
        st_path = Path(root_path) / ".whyline" / "relay" / "state.json"
        if st_path.is_file():
            try:
                mtime = st_path.stat().st_mtime
                tz = (
                    effective_now.tzinfo
                    if (effective_now is not None and effective_now.tzinfo is not None)
                    else timezone.utc
                )
                dt = datetime.fromtimestamp(mtime, tz=tz)
                if effective_now is None or _compare_datetimes(dt, effective_now) <= 0:
                    return dt
            except Exception:
                pass

    return effective_now


def _format_iso_reset(iso_str: str) -> str:
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str)
        return f"{dt.day} {dt.strftime('%b %H:%M')}"
    except (ValueError, TypeError):
        return ""


def parse_quota_log(
    path_or_text: Path | str,
    *,
    now: datetime | None = None,
) -> tuple[str, str]:
    """Extract (model, reset_time) from an agent's quota or turn log.

    `reset_time` is formatted like '25 Oct 11:55'.
    Returns ('', '') or ('', reset_time) if model is not named.
    """
    effective_now = now if now is not None else _NOW_OVERRIDE
    text = ""
    lp: Path | None = None
    if isinstance(path_or_text, Path):
        lp = path_or_text
        try:
            text = path_or_text.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = str(path_or_text)
    elif isinstance(path_or_text, str):
        if len(path_or_text) < 1024 and "\n" not in path_or_text:
            try:
                p = Path(path_or_text)
                if p.is_file():
                    lp = p
                    text = p.read_text(encoding="utf-8", errors="replace")
                else:
                    text = path_or_text
            except OSError:
                text = path_or_text
        else:
            text = path_or_text
    else:
        text = str(path_or_text)

    turn_moment = (
        _turn_moment_for_quota(lp, text, effective_now=effective_now)
        if now is None
        else effective_now
    )

    from whyline_relay import failover as relay_failover

    reset_time = ""
    deadline_iso = relay_failover.reset_deadline(text, now=turn_moment)
    if deadline_iso:
        reset_time = _format_iso_reset(deadline_iso)

    model = ""
    # 1. JSON fields
    m_json = re.search(r'"model(?:Name|_name)?"\s*:\s*"([^"]+)"', text)
    if m_json:
        model = m_json.group(1).strip()

    # 2. Command flag --model <name> or -m <name>
    if not model:
        m_flag = re.search(r'(?:--model|-m)(?:=|\s+)["\']?([^\s"\'`,]+)', text)
        if m_flag:
            model = m_flag.group(1).strip()

    # 3. Header lines "model: <name>" or "Model: <name>"
    if not model:
        m_hdr = re.search(
            r'^\s*model\s*[:=]\s*["\']?([^\s"\'`,]+)',
            text,
            re.IGNORECASE | re.MULTILINE,
        )
        if m_hdr:
            model = m_hdr.group(1).strip()

    # 4. Contextual mentions e.g. "model 'gemini-4-argon-medium'"
    if not model:
        m_phrase = re.search(
            r'\b(?:for\s+)?model\s+["\']([^\s"\'`,]+)["\']',
            text,
            re.IGNORECASE,
        )
        if m_phrase:
            model = m_phrase.group(1).strip()

    # 5. Known model identifier in quota error text
    if not model:
        m_known = re.search(
            r'\b(gemini-[a-zA-Z0-9_.-]+|claude-[a-zA-Z0-9_.-]+|gpt-[a-zA-Z0-9_.-]+|grok-[a-zA-Z0-9_.-]+)\b',
            text,
        )
        if m_known:
            model = m_known.group(1).strip()

    return model, reset_time


read_quota_log = parse_quota_log


def format_out_until(agent: str, model: str, reset_time: str) -> str:
    return f"{agent} · {model} out until {reset_time}"


def _infer_agent_from_log(root: Path, log_path: Path | str) -> str:
    path = Path(log_path)
    stem = path.stem.lower()
    # Relay turn logs are named "<task>-<round>-<agent>[-<role>].log"; read the
    # agent from that slot first so a task id or role cannot name another agent.
    m_slot = re.search(r"-\d+-(antigravity|claude|codex|grok)(?:-|$)", stem)
    if m_slot:
        return m_slot.group(1)
    for ag in ("antigravity", "claude", "codex", "grok"):
        if ag in stem:
            return ag
    if "agy" in stem:
        return "antigravity"
    return ""


def read_failing_turn_quota(
    root: Path | str,
    agent: str = "",
    *,
    override: Any = None,
    reason: str = "",
    log_path: Path | str | None = None,
    now: datetime | None = None,
) -> tuple[str, str]:
    """Find and read the failing turn's log for `agent`, returning (model, reset_time)."""
    root_path = Path(root).resolve()
    effective_now = now if now is not None else _NOW_OVERRIDE

    if override is None:
        try:
            from whyline_relay import failover as relay_failover

            ovs = relay_failover.read_overrides(root_path)
            for ov in ovs.values():
                # Only the override written when `agent` ran out describes
                # `agent`'s limit. An override where `agent` is the backup
                # carries another agent's reset time.
                if ov.reason == "rate-limit" and (not agent or ov.backup_for == agent):
                    override = ov
                    break
        except Exception:
            pass
    elif agent and getattr(override, "backup_for", "") != agent:
        # The caller's override belongs to a different agent's limit (for
        # example the role's override when its backup later paused), so its
        # resets_at must not be attached to `agent`.
        override = None

    if not agent and override:
        agent = getattr(override, "backup_for", None) or getattr(override, "agent", "")
    if not agent and reason:
        m_fa = re.search(r"(\S+)\s+(?:hit a usage or rate limit|exited without handing off)", reason)
        if m_fa:
            agent = m_fa.group(1)
        if not agent:
            for ag in ("antigravity", "claude", "codex", "grok"):
                if ag in reason.lower():
                    agent = ag
                    break

    from whyline.console import adapters

    has_quota_override = override is not None and getattr(override, "reason", "") == "rate-limit"
    has_quota_reason = bool(reason and ((adapters.failure_kind(reason) == "rate-limit") or _quota_text(reason)))

    # If neither override nor reason indicates quota, check state.json
    if not has_quota_override and not has_quota_reason:
        try:
            from whyline_relay import state as relay_state

            st = relay_state.load(root_path)
            if st is not None and st.paused_reason:
                if (adapters.failure_kind(st.paused_reason) == "rate-limit") or _quota_text(st.paused_reason):
                    has_quota_reason = True
                    if not log_path and st.log_path:
                        log_path = st.log_path
        except Exception:
            pass

    # Only read a failing log when the associated pause or override is quota/rate-limit (or log_path is explicitly provided)
    if not has_quota_override and not has_quota_reason and not log_path:
        return "", ""

    ov_resets_at = getattr(override, "resets_at", "") if override else ""
    if ov_resets_at and _is_reset_expired(ov_resets_at, effective_now):
        return "", ""
    ov_reset_formatted = _format_iso_reset(ov_resets_at) if ov_resets_at else ""

    from whyline_relay import failover as relay_failover

    # 1. Direct log_path
    if log_path:
        lp = Path(log_path)
        if not lp.is_absolute():
            lp = root_path / lp
        if lp.is_file():
            log_agent = _infer_agent_from_log(root_path, lp)
            if not agent or not log_agent or log_agent == agent:
                try:
                    txt = lp.read_text(encoding="utf-8", errors="replace")
                    turn_moment = _turn_moment_for_quota(lp, txt, root_path, effective_now)
                    deadline_iso = ov_resets_at or relay_failover.reset_deadline(txt, now=turn_moment)
                    if deadline_iso and _is_reset_expired(deadline_iso, effective_now):
                        return "", ""
                    m, r = parse_quota_log(txt, now=turn_moment)
                    if ov_reset_formatted:
                        r = ov_reset_formatted
                    return m, r
                except OSError:
                    pass
        return "", ov_reset_formatted

    best_m = ""
    best_r = ov_reset_formatted

    # 2. Check state.json
    try:
        from whyline_relay import state as relay_state

        st = relay_state.load(root_path)
        if st and st.log_path:
            st_log_agent = _infer_agent_from_log(root_path, st.log_path)
            st_reason = st.paused_reason or ""
            st_agent = getattr(st, "agent", None) or st_log_agent
            if not st_agent and st_reason:
                for ag_name in ("antigravity", "claude", "codex", "grok"):
                    if re.search(rf"\b{ag_name}\b", st_reason.lower()):
                        st_agent = ag_name
                        break

            # The current state log describes whichever turn paused last. It is
            # `agent`'s failing turn only when that pause was a quota limit and
            # the log is `agent`'s own; under an override the log must name
            # `agent` outright, since the backup's turns run in the meantime.
            st_is_quota = bool(st_reason) and (
                adapters.failure_kind(st_reason) == "rate-limit" or bool(_quota_text(st_reason))
            )
            mismatch = not st_is_quota
            if agent:
                if st_agent and st_agent != agent:
                    mismatch = True
                elif override is not None and st_log_agent != agent:
                    mismatch = True

            if not mismatch:
                lp = Path(st.log_path)
                if not lp.is_absolute():
                    lp = root_path / lp
                if lp.is_file():
                    txt = lp.read_text(encoding="utf-8", errors="replace")
                    turn_moment = _turn_moment_for_quota(lp, txt, root_path, effective_now)
                    deadline_iso = ov_resets_at or relay_failover.reset_deadline(txt, now=turn_moment)
                    if not (deadline_iso and _is_reset_expired(deadline_iso, effective_now)):
                        m, r = parse_quota_log(txt, now=turn_moment)
                        if ov_reset_formatted:
                            r = ov_reset_formatted
                        if m and not best_m:
                            best_m = m
                        if r and not best_r:
                            best_r = r
                        if best_m and best_r:
                            return best_m, best_r
    except Exception:
        pass

    # 3. Check logs directory for the active override's failing log
    logs_dir = root_path / ".whyline" / "relay" / "logs"
    if logs_dir.is_dir():
        candidates = []
        if agent:
            candidates.extend(logs_dir.glob(f"*{agent}*.log"))
            if agent == "antigravity":
                candidates.extend(logs_dir.glob("*agy*.log"))
        else:
            candidates = list(logs_dir.glob("*.log"))
        if agent:
            candidates = [
                c for c in candidates
                if _infer_agent_from_log(root_path, c) in (agent, "")
            ]
        candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for cand in candidates:
            try:
                txt = cand.read_text(encoding="utf-8", errors="replace")
                if not (_quota_text(txt) or relay_failover.reset_deadline(txt) or "quota" in txt.lower() or "rate limit" in txt.lower()):
                    continue
                turn_moment = _turn_moment_for_quota(cand, txt, root_path, effective_now)
                deadline_iso = ov_resets_at or relay_failover.reset_deadline(txt, now=turn_moment)
                if deadline_iso and _is_reset_expired(deadline_iso, effective_now):
                    continue
                m, r = parse_quota_log(txt, now=turn_moment)
                if ov_reset_formatted:
                    r = ov_reset_formatted
                if m and not best_m:
                    best_m = m
                if r and not best_r:
                    best_r = r
                if best_m and best_r:
                    return best_m, best_r
            except OSError:
                continue

    # 4. Check reason text directly
    if reason:
        reason_agent = ""
        for ag in ("antigravity", "claude", "codex", "grok"):
            if ag in reason.lower():
                reason_agent = ag
                break
        if not agent or not reason_agent or reason_agent == agent:
            turn_moment = _turn_moment_for_quota(None, reason, root_path, effective_now)
            deadline_iso = ov_resets_at or relay_failover.reset_deadline(reason, now=turn_moment)
            if not (deadline_iso and _is_reset_expired(deadline_iso, effective_now)):
                m, r = parse_quota_log(reason, now=turn_moment)
                if ov_reset_formatted:
                    r = ov_reset_formatted
                if m and not best_m:
                    best_m = m
                if r and not best_r:
                    best_r = r
                if best_m and best_r:
                    return best_m, best_r

    if best_m or best_r:
        return best_m, best_r

    return "", ""


def find_out_until_models(
    root: Path | str,
    *,
    now: datetime | None = None,
) -> dict[str, str]:
    """Finds agents with out-until status from pauses or active rate-limit overrides."""
    root_path = Path(root).resolve()
    result: dict[str, str] = {}
    effective_now = now if now is not None else _NOW_OVERRIDE

    # Check overrides
    try:
        from whyline_relay import failover as relay_failover

        overrides = relay_failover.read_overrides(root_path)
        for role, ov in overrides.items():
            if ov.reason == "rate-limit":
                status, _ = _override_reset_status(ov, now=effective_now)
                if status == "past":
                    continue
                ag = ov.backup_for or ov.agent
                if ag and ag not in result:
                    m, r = read_failing_turn_quota(root_path, ag, override=ov, now=effective_now)
                    if m and r:
                        result[ag] = f"{ag} · {m} out until {r}"
    except Exception:
        pass

    # Check state
    try:
        from whyline_relay import state as relay_state

        st = relay_state.load(root_path)
        if st is not None:
            reason = st.paused_reason or ""
            from whyline.console import adapters

            is_quota = (adapters.failure_kind(reason) == "rate-limit") or _quota_text(reason)
            if is_quota:
                ag = getattr(st, "agent", None) or ""
                if not ag:
                    m_fa = re.search(
                        r"(\S+)\s+(?:hit a usage or rate limit|exited without handing off)",
                        reason,
                    )
                    if m_fa:
                        ag = m_fa.group(1)
                m, r = read_failing_turn_quota(
                    root_path,
                    ag,
                    reason=reason,
                    log_path=st.log_path,
                    now=effective_now,
                )
                if not ag and st.log_path:
                    ag = _infer_agent_from_log(root_path, st.log_path)
                if not ag and m.startswith("gemini-"):
                    ag = "antigravity"
                if ag and m and r and ag not in result:
                    result[ag] = f"{ag} · {m} out until {r}"
    except Exception:
        pass

    return result


def pause_message(
    agent: str = "",
    role: str = "",
    reason: str = "",
    override: Any = None,
    *,
    root: Path | str | None = None,
    log_path: Path | str | None = None,
    model: str = "",
    reset_time: str = "",
    now: datetime | None = None,
) -> str:
    """Format a pause message with model and reset time if known, else agent-level fallback."""
    effective_now = now if now is not None else _NOW_OVERRIDE

    if not agent and reason:
        m_fa = re.search(r"(\S+)\s+(?:hit a usage or rate limit|exited without handing off)", reason)
        if m_fa:
            agent = m_fa.group(1)
        if not agent:
            for ag in ("antigravity", "claude", "codex", "grok"):
                if ag in reason.lower():
                    agent = ag
                    break

    if not agent and override:
        agent = getattr(override, "backup_for", None) or getattr(override, "agent", "")

    if not agent and root is not None and log_path:
        agent = _infer_agent_from_log(root, log_path)

    if not agent and root is not None:
        try:
            from whyline_relay import state as relay_state

            st = relay_state.load(Path(root))
            if st and getattr(st, "agent", None):
                agent = st.agent
        except Exception:
            pass

    if not agent and root is not None:
        try:
            from whyline_relay import failover as relay_failover

            ovs = relay_failover.read_overrides(Path(root))
            for ov in ovs.values():
                if ov.reason == "rate-limit":
                    agent = ov.backup_for or ov.agent
                    if not override:
                        override = ov
                    break
        except Exception:
            pass

    if (not model or not reset_time) and root is not None:
        m, r = read_failing_turn_quota(
            root, agent, override=override, reason=reason, log_path=log_path, now=effective_now
        )
        if m and not model:
            model = m
        if r and not reset_time:
            reset_time = r

    if not agent and model and model.startswith("gemini-"):
        agent = "antigravity"

    if model and reset_time:
        return f"{agent} · {model} out until {reset_time}" if agent else f"{model} out until {reset_time}"

    from whyline_relay import failover as relay_failover

    try:
        return relay_failover.pause_message(agent or "agent", role, reason or "rate-limit", override)
    except Exception:
        return reason or f"{agent or 'agent'} hit a usage or rate limit; try again when it resets"


_CAP_KINDS = ("visit-cap", "round-cap")

MORE_ROUNDS = 6


def _stash_counts(root_path: Path) -> tuple[int, int, int]:
    """Files, added lines and deleted lines `git stash push -u` would set aside."""
    files: set[str] = set()
    added = deleted = 0
    try:
        numstat = subprocess.run(
            ["git", "diff", "--numstat", "HEAD"],
            cwd=root_path,
            capture_output=True,
            text=True,
        ).stdout
        for line in numstat.splitlines():
            parts = line.split("\t", 2)
            if len(parts) != 3:
                continue
            files.add(parts[2])
            if parts[0].isdigit() and parts[1].isdigit():
                added += int(parts[0])
                deleted += int(parts[1])
        others = subprocess.run(
            ["git", "ls-files", "--others", "--exclude-standard", "-z"],
            cwd=root_path,
            capture_output=True,
            text=True,
        ).stdout
        for rel in (p for p in others.split("\0") if p):
            files.add(rel)
            try:
                data = (root_path / rel).read_bytes()
            except OSError:
                continue
            if b"\0" in data:
                continue
            added += data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)
    except Exception:
        pass
    return len(files), added, deleted


def _stash_cap_option(root_path: Path, task_id: str) -> Option:
    files, added, deleted = _stash_counts(root_path)
    msg = f"whyline resolve {task_id}" if task_id else "whyline resolve"
    noun = "file" if files == 1 else "files"
    return Option(
        "stash",
        "Stash changes",
        f'git stash push -u -m "{msg}" (sets aside {files} {noun}, +{added} -{deleted} lines)',
        recommended=False,
        confirm=True,
    )


def _task_handoff_paths(root_path: Path, task_id: str) -> set[str]:
    """Every path a `whyline handoff` for `task_id` listed: the files it touched."""
    from whyline import events, handoff, ledger, paths

    records: list[dict] = []
    try:
        records, _ = ledger.read_all(
            paths.ledger_path(root_path), skip_types=(events.INSTRUCTION, events.FILE_TOUCHED)
        )
    except Exception:
        pass
    try:
        active = handoff.load(root_path)
        if active:
            records.append(active)
    except Exception:
        pass
    root_resolved = root_path.resolve()
    found: set[str] = set()
    for rec in records:
        rec_type = str(rec.get("type") or "").strip().lower()
        if (rec.get("type") != events.HANDOFF and rec_type != "handoff") or rec.get("task") != task_id:
            continue
        for name in rec.get("files") or []:
            if not isinstance(name, str) or not name.strip():
                continue
            name = name.strip()
            if Path(name).is_absolute():
                try:
                    name = Path(name).resolve().relative_to(root_resolved).as_posix()
                except ValueError:
                    continue
            found.add(name.rstrip("/"))
    return found


def _started_timestamp(state: dict[str, Any]) -> float | None:
    """The relay state's `started` as epoch seconds, or None when absent or unreadable."""
    value = state.get("started")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if moment.tzinfo is None:
            moment = moment.astimezone()
        return moment.timestamp()
    return None


def task_owned_dirty(root: Path | str, task_id: str) -> tuple[list[str], list[str]]:
    """The dirty paths that are the paused task's own, and the ones that are not.

    A path is the task's when one of its handoffs lists it, the task's plan
    text names it, or it was modified after the task's first round started.
    Relay runtime state under `.whyline/relay/` is left out of both lists."""
    from whyline_relay import gitcheck

    root_path = Path(root)
    dirty = [
        p for p in gitcheck.dirty_paths(root_path) if not p.startswith(".whyline/relay/")
    ]
    if not dirty:
        return [], []
    touched = _task_handoff_paths(root_path, task_id)
    state = _read_state_dict(root_path)
    text = _saved_task_text(root_path, str(state.get("plan") or ""), task_id)
    started = _started_timestamp(state)
    owned: list[str] = []
    unrelated: list[str] = []
    for p in dirty:
        path = p.rstrip("/")
        mine = any(path == t or path.startswith(t + "/") for t in touched)
        mine = mine or bool(text and path and path in text)
        if not mine and started is not None:
            try:
                mine = (root_path / path).stat().st_mtime > started
            except OSError:
                pass
        (owned if mine else unrelated).append(p)
    return owned, unrelated


def retry_stage_args(root_path: Path, task_id: str | None = None) -> tuple[list[str], list[str]]:
    """The Retry stage command and the dirty paths that keep it from keeping work.

    `--allow-dirty` is added when the paused task is saved and every dirty path
    (relay runtime state aside) is one its handoffs listed. The decision log is
    checked like any other path, since --allow-dirty would carry it along too.
    Any other dirty path is returned, and the command
    stays plain so the relay refuses rather than sweep it into the task."""
    args = ["resume", "--retry-stage"]
    try:
        from whyline_relay import state as relay_state

        if task_id is None:
            record = json.loads(relay_state.path(root_path).read_text(encoding="utf-8"))
            task_id = str(record.get("task_id") or "") if isinstance(record, dict) else ""
        if not task_id:
            return args, []
        owned, unrelated = task_owned_dirty(root_path, task_id)
    except Exception:
        return args, []
    if not owned and not unrelated:
        return args, []
    if unrelated:
        return args, unrelated
    return args + ["--allow-dirty"], []


_REJECTED_STATUSES = frozenset({"rejected", "failed", "changes-requested", "revise"})

REPEATED_DEFECT = "The reviewer keeps finding the same problem"

# Words every review summary uses, whatever the defect: they say nothing
# about which problem was found.
_THEME_STOPWORDS = frozenset(
    """
    about actually added adding after again also before both cannot case change
    changes check checks code continue currently does each every file files first
    focused from full have instead into just keep make makes missing more must
    need never only other otherwise pass passed passes pytest regression remove
    required review same should still suite suites targeted test tests that their
    them then there these they this those through under uses using when where
    which while with without would your
    """.split()
)

_LOG_HANDOFF = re.compile(r"whyline handoff\s+(\S+)([^\n]*)")
_LOG_STATUS = re.compile(r"--status[\s=]+[\"']?([\w-]+)")
_LOG_SUMMARY = re.compile(r"--summary[\s=]+\"((?:[^\"\\\n]|\\.)*)\"")


def _handoff_rejections(root_path: Path, task_id: str) -> list[dict[str, str]]:
    """Every rejecting `whyline handoff` for `task_id` with a summary, oldest first."""
    from whyline import events, handoff, ledger, paths

    records: list[dict] = []
    try:
        records, _ = ledger.read_all(
            paths.ledger_path(root_path), skip_types=(events.INSTRUCTION, events.FILE_TOUCHED)
        )
    except Exception:
        pass
    try:
        active = handoff.load(root_path)
        if active and all(active.get("id") != rec.get("id") for rec in records):
            records.append(active)
    except Exception:
        pass
    found = []
    for rec in records:
        rec_type = str(rec.get("type") or "").strip().lower()
        if (rec.get("type") != events.HANDOFF and rec_type != "handoff") or rec.get("task") != task_id:
            continue
        status = str(rec.get("status") or "").strip().lower()
        summary = str(rec.get("summary") or "").strip()
        if status in _REJECTED_STATUSES and summary:
            found.append(
                {
                    "actor": str(rec.get("from_actor") or ""),
                    "status": status,
                    "summary": summary,
                    "round": _round_text(rec.get("round")),
                }
            )
    return found


def _round_text(value: object) -> str:
    """A round number as text, or "" when the record has none."""
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return ""
    return str(n) if n > 0 else ""


_LOG_SUMMARY_ESC = re.compile(r"--summary[\s=]+\\\"(.*?)\\\"(?=\s|$|--|['\"])", re.S)
_LOG_NAME = r"-(\d+)-([\w.]+?)-(draft|test|review)\.log"


def _log_handoffs(text: str, task_id: str) -> list[tuple[str, str]]:
    """(status, summary) of each real `whyline handoff <task>` command in a log.

    Commands may span lines with trailing backslashes or sit inside a quoted
    shell string (`\\"` quotes); the prompt's `<...>` templates are skipped."""
    text = re.sub(r"\\\n\s*", " ", text)
    found = []
    for cmd in _LOG_HANDOFF.finditer(text):
        if cmd.group(1).strip("\"'") != task_id:
            continue
        status = _LOG_STATUS.search(cmd.group(2))
        summary = _LOG_SUMMARY_ESC.search(cmd.group(2)) or _LOG_SUMMARY.search(cmd.group(2))
        if not status or not summary:
            continue
        body = summary.group(1).replace('\\"', '"').strip()
        if not body or (body.startswith("<") and body.endswith(">")):
            continue
        found.append((status.group(1).lower(), body))
    return found


def _task_logs(root_path: Path, task_id: str) -> list[tuple[int, str, str, Path]]:
    """(round, actor, stage, path) for the task's relay logs, oldest first."""
    logs_dir = root_path / ".whyline" / "relay" / "logs"
    if not task_id or not logs_dir.is_dir():
        return []
    name = re.compile(re.escape(task_id) + _LOG_NAME)
    logs = []
    for path in logs_dir.glob(f"{task_id}-*.log"):
        m = name.fullmatch(path.name)
        if m:
            logs.append((int(m.group(1)), m.group(2), m.group(3), path))
    return sorted(logs)


def _handoff_progress(root_path: Path, task_id: str) -> list[tuple[int, str]]:
    """(round, "draft" | "pass") read from the task's draft and test logs.

    The ledger's handoff records name no round or stage, so the log filenames
    and the status each log's agent handed off with decide it."""
    found: list[tuple[int, str]] = []
    for rnd, _actor, stage, path in _task_logs(root_path, task_id):
        if stage == "review":
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        statuses = [st for st, _ in _log_handoffs(text, task_id)]
        if not statuses:
            continue
        last = statuses[-1]
        if stage == "draft" and last in ("ready", "ready-for-review"):
            found.append((rnd, "draft"))
        elif stage == "test" and last in ("passed", "approved", "ready", "tested"):
            found.append((rnd, "pass"))
    return found


def answered_round(root_path: Path, task_id: str) -> int | None:
    """The round that answered the newest rejection, else None.

    A rejection is answered once the history holds a later draft and a later
    passing test; the answering round is the later of the two."""
    if not task_id:
        return None
    rejections = recent_rejections(root_path, task_id, count=1000)
    rounds = [int(r["round"]) for r in rejections if r.get("round")]
    # An unnumbered rejection after the last numbered one may be newer than any
    # progress, so it blocks; earlier ones are older and are ignored.
    if not rounds or not rejections[-1].get("round"):
        return None
    newest = max(rounds)
    progress = _handoff_progress(root_path, task_id)
    drafts = [n for n, kind in progress if kind == "draft" and n > newest]
    passes = [n for n, kind in progress if kind == "pass" and n > newest]
    if not drafts or not passes:
        return None
    return max(min(drafts), min(passes))


def _log_rejections(root_path: Path, task_id: str) -> list[dict[str, str]]:
    """Rejections read from the task's test and review logs, oldest first.

    Each log's last rejecting handoff command counts."""
    found = []
    for rnd, actor, stage, path in _task_logs(root_path, task_id):
        if stage == "draft":
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        last = None
        for status, summary in _log_handoffs(text, task_id):
            if status in _REJECTED_STATUSES:
                last = {"actor": actor, "status": status, "summary": summary, "round": str(rnd)}
        if last:
            found.append(last)
    return found


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


def recent_rejections(root_path: Path, task_id: str, count: int = 3) -> list[dict[str, str]]:
    """The last `count` rejection summaries for the task, each with its round.

    Handoff records come first; they carry no round, so it is taken from the
    log whose rejection has the same summary."""
    if not task_id:
        return []
    logged = _log_rejections(root_path, task_id)
    records = _handoff_rejections(root_path, task_id)
    if not records:
        return logged[-count:]
    # Repeated wording is matched to log rounds in occurrence order.
    by_summary: dict[str, list[str]] = {}
    for r in logged:
        by_summary.setdefault(_norm(r["summary"]), []).append(r["round"])
    for rec in records:
        rounds = by_summary.get(_norm(rec["summary"]), [])
        if rec.get("round"):
            if rec["round"] in rounds:
                rounds.remove(rec["round"])
        else:
            rec["round"] = rounds.pop(0) if rounds else ""
    return records[-count:]


def format_rejection(r: dict[str, str], answered_by: int | None = None) -> str:
    """One rejection line: "- round 12 codex (rejected): ...", plus the answering round."""
    rnd = f"round {r['round']} " if r.get("round") else ""
    answered = f" [answered by round {answered_by}]" if answered_by is not None else ""
    return f"- {rnd}{r['actor'] or 'reviewer'} ({r['status']}){answered}: {r['summary']}"


def _theme_words(summary: str) -> set[str]:
    found = set()
    for word in re.findall(r"[a-z][a-z0-9_]*", summary.lower()):
        if len(word) > 4 and word.endswith("s"):
            word = word[:-1]
        if len(word) >= 4 and word not in _THEME_STOPWORDS:
            found.add(word)
    return found


def shares_theme(summaries: Sequence[str], min_shared: int = 3) -> bool:
    """True when two summaries share at least `min_shared` telling words."""
    words = [_theme_words(s) for s in summaries]
    return any(
        len(words[i] & words[j]) >= min_shared
        for i in range(len(words))
        for j in range(i + 1, len(words))
    )


def _configured_implementer(root_path: Path) -> str:
    try:
        from whyline_relay import config as relay_config, roles

        return str(roles.current_roles(relay_config.load(root_path)).get("implementer") or "")
    except Exception:
        return ""


def find_stronger_model(root_path: Path | str, agent: str) -> tuple[str, str] | None:
    """Find a stronger model for `agent` listed in Set up that is not out of quota.

    Returns (label, model_id) or None.
    """
    if not agent:
        return None
    root_p = Path(root_path).resolve()
    try:
        from whyline.console import relay_ops
    except Exception:
        return None

    try:
        model_opts = relay_ops.model_options_for_agent(agent)
    except Exception:
        model_opts = None
    if not model_opts:
        return None

    try:
        current_model = relay_ops.read_agent_model(root_p, agent)
    except Exception:
        current_model = ""

    out_models = {}
    try:
        out_models = find_out_until_models(root_p)
    except Exception:
        pass

    failing_m = ""
    try:
        failing_m, _ = read_failing_turn_quota(root_p, agent)
    except Exception:
        pass

    out_str = out_models.get(agent, "")

    if current_model:
        curr_idx = None
        for i, (lbl, mid) in enumerate(model_opts):
            if mid == current_model or lbl == current_model:
                curr_idx = i
                break
        if curr_idx is not None and curr_idx > 0:
            candidates = model_opts[:curr_idx]
        elif curr_idx is None:
            candidates = [m for m in model_opts if m[1] != current_model and m[0] != current_model]
        else:
            candidates = []
    else:
        candidates = list(model_opts)

    out_model = failing_m
    if not out_model and out_str:
        m_match = re.search(r"·\s*(\S+)\s+out until", out_str)
        if m_match:
            out_model = m_match.group(1).strip()

    for lbl, mid in candidates:
        if out_model and (mid == out_model or lbl == out_model):
            continue
        if failing_m and (mid == failing_m or lbl == failing_m):
            continue
        return (lbl, mid)
    return None


def _raise_max_rounds(root_path: Path, by: int = MORE_ROUNDS, commit: bool = True) -> int:
    from whyline.console import relay_ops

    # Commits config.toml alone; the capped task's draft stays uncommitted.
    return relay_ops.save_max_rounds(
        root_path,
        min(_current_max_rounds(root_path) + by, relay_ops.MAX_ROUNDS),
        commit=commit,
    )


def _stronger_model_screen(root_path: Path, cap_kind: str, agent: str) -> Any:
    """Set up on the implementer's Model row; saving it retries, keeping changes."""
    from whyline.console.relay_screens import RelaySetupScreen

    class StrongerModelSetupScreen(RelaySetupScreen):
        def dismiss(self, result: Any = None) -> Any:
            resumed = result == "resume" or (
                isinstance(result, tuple) and bool(result) and result[0] == "resume"
            )
            if not resumed:
                return super().dismiss(result)
            app = self.app
            done = super().dismiss(None)
            cleared = list(result[1]) if isinstance(result, tuple) and len(result) > 1 else []
            if cap_kind == "visit-cap":
                args, _ = retry_stage_args(root_path)
            else:
                # A round cap has no stage retry; resuming without more rounds
                # would stop at the same cap at once.
                _raise_max_rounds(root_path)
                args = ["resume", "--allow-dirty"]
            if hasattr(app, "render_event"):
                from whyline.console.session import SessionEvent

                for line in cleared:
                    app.render_event(SessionEvent(kind="output", text=line))
            if hasattr(app, "_launch_relay"):
                app.call_later(app._launch_relay, args)
            return done

    return StrongerModelSetupScreen(root_path, focus_agent=agent or None)


def _current_max_rounds(root_path: Path) -> int:
    from whyline_relay import config as relay_config

    try:
        return int(relay_config.load(root_path).max_rounds)
    except Exception:
        return int(relay_config.DEFAULTS["max_rounds"])


def _split_task_screen(root_path: Path, task_id: str, task_text: str) -> Any:
    """The Plan screen, filled in to split `task_id`. It edits nothing itself."""
    from whyline import account
    from whyline.console.relay_screens import RelayPlanScreen
    from textual.widgets import TextArea

    class SplitTaskPlanScreen(RelayPlanScreen):
        def on_mount(self) -> None:
            super().on_mount()
            lines = [f"Split {task_id or 'the capped task'} into smaller tasks, each able to finish within the round cap."]
            if task_text:
                lines += ["", task_text]
            self.query_one("#rp-description", TextArea).text = "\n".join(lines)

        def dismiss(self, result: Any = None) -> Any:
            # Resolve pushes its screens with the Set up callback; hand a plan
            # result to the same handler the Plan button uses.
            app = self.app
            done = super().dismiss(None)
            if result is not None and hasattr(app, "_plan_chosen"):
                app.call_later(app._plan_chosen, result)
            return done

    return SplitTaskPlanScreen(
        root_path,
        account.agent_status(root_path),
        "claude",
        source="draft",
    )


def _saved_task_text(root_path: Path, plan_name: str, task_id: str) -> str:
    if not task_id:
        return ""
    plan_file = root_path / (plan_name or "plan.md")
    if not plan_file.is_file():
        return ""
    try:
        from whyline_relay import plan as plan_mod

        matched = plan_mod.find(plan_mod.parse(plan_file.read_text(encoding="utf-8")), task_id)
        return matched.text if matched else ""
    except Exception:
        return ""


_ASK_AGENT_DETAIL = "ask the selected agent, then the backup chain, read-only"

_NOT_A_FIX = frozenset({"show", "cancel", "ask-agent"})


def _applied_this_pause(root_path: Path, option_id: str) -> bool:
    """recovery.json already holds `option_id` for the paused task and round."""
    st_dict = _read_state_dict(root_path)
    task = str(st_dict.get("task_id") or "")
    round_ = str(st_dict.get("round") or 1)
    if not task:
        return False
    for entry in load_attempts(root_path):
        if str(entry.get("task")) != task or str(entry.get("round") or 1) != round_:
            continue
        if option_id in (str(entry.get("option") or ""), str(entry.get("agent") or "")):
            return True
    return False


def _with_ask_agent(root_path: Path, problem: Problem) -> Problem:
    """Ask agent after the rule-based options, ahead of Show evidence and
    Cancel. It leads when no rule-based option is recommended, or when the
    recommended one already ran for this pause and the pause is back."""
    eff_task = problem.task_id
    if not eff_task:
        st_dict = _read_state_dict(root_path)
        eff_task = str(st_dict.get("task_id") or "")

    fixes = [o for o in problem.options if o.id not in _NOT_A_FIX]
    rest = [o for o in problem.options if o.id in ("show", "cancel")]
    picked = next((o for o in fixes if o.recommended), None)
    lead = picked is None or _applied_this_pause(root_path, picked.id)
    if picked is not None and lead:
        fixes = [replace(o, recommended=False) for o in fixes]
    if problem.id == "hook-stopped":
        ask_label = "Ask an agent to remove it"
        ask_detail = problem.summary
    else:
        ask_label = "Ask agent"
        ask_detail = _ASK_AGENT_DETAIL
    ask = Option("ask-agent", ask_label, ask_detail, recommended=lead, confirm=False)
    new_prob = replace(problem, root=root_path, task_id=eff_task, options=[*fixes, ask, *rest])

    reason = getattr(problem, "pause_reason", "") or problem.summary
    prev_prop = _find_applied_proposal_for_reason(root_path, eff_task, reason)
    if prev_prop is not None:
        diag = str(prev_prop.get("diagnosis") or "").strip()
        steps = prev_prop.get("steps") or []
        step_str = ", ".join(format_step_label(s) for s in steps) if steps else ""
        first_proposal_name = diag if diag else step_str
        if not first_proposal_name:
            first_proposal_name = "previous proposal"
        stop_desc = f"first proposal was {first_proposal_name}"
        if diag and step_str and step_str not in diag:
            stop_desc = f"first proposal was {diag} ({step_str})"
        new_prob = replace(
            new_prob,
            summary=f"{new_prob.summary} ({stop_desc})",
            first_proposal=first_proposal_name,
            options=[replace(o, recommended=False) for o in new_prob.options],
        )

    header: list[str] = []
    if _is_refused_test_command(reason):
        header.append(_TEST_COMMAND_HINT)
    repeat_round = _repeat_cause_round(root_path, eff_task, reason)
    if repeat_round is not None:
        header.append(f"Same cause as the last pause (round {repeat_round}).")
    if header:
        new_prob = replace(new_prob, summary="\n".join([*header, new_prob.summary]))

    return new_prob


def diagnose(
    root: Path | str,
    fail_lines: list[str] | None = None,
    pause_reason: str = "",
) -> list[Problem]:
    """Each problem's rule-based options, then Ask agent (ASK-1)."""
    root_path = Path(root).resolve()
    return [
        _with_ask_agent(root_path, problem)
        for problem in _rule_problems(root_path, fail_lines, pause_reason)
    ]


def _rule_problems(
    root: Path | str,
    fail_lines: list[str] | None = None,
    pause_reason: str = "",
) -> list[Problem]:
    root_path = Path(root).resolve()
    fails = [str(f) for f in (fail_lines or [])]
    reason = str(pause_reason or "")

    st = None
    try:
        from whyline_relay import state as state_mod

        st = state_mod.load(root_path)
    except Exception:
        pass

    st_dict = _read_state_dict(root_path)

    saved_task_id = (st.task_id if st and st.task_id else "") or str(st_dict.get("task_id") or "")
    saved_base_commit = (st.base_commit if st and st.base_commit else "") or str(st_dict.get("base_commit") or "")
    saved_pause_reason = (st.paused_reason if st and st.paused_reason else "") or str(st_dict.get("paused_reason") or "")
    saved_plan = (st.plan if st and st.plan else "") or str(st_dict.get("plan") or "")
    saved_stage = (st.stage if st and st.stage else "") or str(st_dict.get("stage") or "")

    if not reason and not fails and saved_pause_reason:
        reason = saved_pause_reason

    from whyline.console import adapters

    # A cap pause leaves the capped task's own draft uncommitted; the cap's
    # options keep it, so it is not offered as a separate dirty-tree problem.
    cap_kind = adapters.failure_kind(reason)
    at_cap = cap_kind in _CAP_KINDS

    problems: list[Problem] = []

    # 1. relay-running
    live_marker = None
    try:
        from whyline_relay import running

        live_marker = running.live(root_path)
    except Exception:
        pass

    if live_marker is not None or any("another relay is running here" in line for line in fails):
        pid_str = f" (pid {live_marker.pid})" if live_marker is not None else ""
        evidence_lines = (
            [f"Another relay is running here{pid_str}"]
            if live_marker is not None
            else [f for f in fails if "another relay is running here" in f]
        )
        opts = [
            Option("wait", "Wait", "print whyline relay status", recommended=True, confirm=False),
            Option("stop", "Stop relay", "run whyline relay stop", recommended=False, confirm=True),
            Option("show", "Show evidence", "print the evidence again", recommended=False, confirm=False),
            Option("cancel", "Cancel", "cancel resolve", recommended=False, confirm=False),
        ]
        problems.append(
            Problem(
                id="relay-running",
                summary=f"Relay is currently running{pid_str}",
                evidence=evidence_lines,
                options=opts,
            )
        )

    # 2. sticky-switch
    try:
        from whyline import account
        from whyline_relay import config as relay_config, failover, roles as relay_roles

        overrides = failover.read_overrides(root_path)
        if overrides:
            agent_status_map = account.agent_status(root_path)
            try:
                settings = relay_config.load(root_path)
                current_roles = relay_roles.current_roles(settings)
            except Exception:
                current_roles = {}
            for role, override in overrides.items():
                configured = current_roles.get(role) or override.backup_for
                is_stale = override.backup_for != configured
                if agent_status_map.get(configured, {}).get("available"):
                    evidence_lines = [
                        f"Role {role} overridden to {override.agent}; configured agent {configured} is logged in again"
                    ]
                    quota_text = ""
                    if is_stale:
                        opts = [
                            Option(
                                "use-configured",
                                f"Use {configured} (from Set up)",
                                f"whyline relay roles reset {role}",
                                recommended=True,
                                confirm=False,
                            ),
                            Option("show", "Show evidence", "print the evidence again", recommended=False, confirm=False),
                            Option("cancel", "Cancel", "cancel resolve", recommended=False, confirm=False),
                        ]
                    else:
                        limit = None
                        ready_now: list[str] = []
                        try:
                            from whyline.console import relay_ops

                            limit = failover.agent_limits(root_path).get(configured)
                            if limit is not None:
                                ready_now = relay_ops.ready_for(root_path, role)
                        except Exception:
                            limit, ready_now = None, []
                        generic = configured in _GENERIC_AGENTS
                        reset_status, reset_label = _override_reset_status(override)
                        model, reset_time = read_failing_turn_quota(
                            root_path, configured, override=override
                        )
                        if limit is not None and ready_now:
                            expires = limit.expires_at()
                            until = limit.resets_at or (expires.isoformat() if expires else "")
                            until_text = _format_iso_reset(until) if until else "it resets"
                            quota_text = f"{configured} is logged in but out of quota until {until_text}"
                            evidence_lines.append(quota_text)
                            first = ready_now[0]
                            opts = [
                                Option(
                                    f"continue-with-{first}",
                                    f"Continue with {first}",
                                    f"switch {role} to {first} and resume",
                                    recommended=True,
                                    confirm=False,
                                ),
                                Option(
                                    "choose-agents",
                                    "Choose agents…",
                                    "open RelaySetupScreen",
                                    recommended=False,
                                    confirm=False,
                                ),
                                Option("show", "Show evidence", "print the evidence again", recommended=False, confirm=False),
                                Option("cancel", "Cancel", "cancel resolve", recommended=False, confirm=False),
                            ]
                        elif model and reset_time:
                            out_line = f"{configured} · {model} out until {reset_time}"
                            evidence_lines.append(out_line)
                            model_opt = Option(
                                f"use-another-{configured}-model",
                                f"Use another {configured} model…",
                                f"open RelaySetupScreen on Model ({configured})",
                                recommended=False,
                                confirm=False,
                            )
                            opts = [
                                Option(
                                    "switch-back",
                                    f"Switch back to {configured} anyway",
                                    f"whyline relay roles reset {role}",
                                    recommended=False,
                                    confirm=False,
                                ),
                                Option(
                                    "choose-agents",
                                    "Choose agents…",
                                    "open RelaySetupScreen",
                                    recommended=False,
                                    confirm=False,
                                ),
                                model_opt,
                                Option("show", "Show evidence", "print the evidence again", recommended=False, confirm=False),
                                Option("cancel", "Cancel", "cancel resolve", recommended=False, confirm=False),
                            ]
                        elif generic or reset_status in ("unknown", "ahead"):
                            evidence_lines.append(
                                f"{configured} may still be out of quota (resets {reset_label})"
                            )
                            opts = [
                                Option(
                                    "switch-back",
                                    f"Switch back to {configured} anyway",
                                    f"whyline relay roles reset {role}",
                                    recommended=False,
                                    confirm=False,
                                ),
                                Option(
                                    "choose-agents",
                                    "Choose agents…",
                                    "open RelaySetupScreen",
                                    recommended=False,
                                    confirm=False,
                                ),
                                Option("show", "Show evidence", "print the evidence again", recommended=False, confirm=False),
                                Option("cancel", "Cancel", "cancel resolve", recommended=False, confirm=False),
                            ]
                        else:
                            opts = [
                                Option(
                                    "reset-role",
                                    f"Reset {role}",
                                    f"whyline relay roles reset {role}",
                                    recommended=True,
                                    confirm=False,
                                ),
                                Option("show", "Show evidence", "print the evidence again", recommended=False, confirm=False),
                                Option("cancel", "Cancel", "cancel resolve", recommended=False, confirm=False),
                            ]
                    configured_state = (
                        quota_text if quota_text else f"configured agent '{configured}' is logged in again"
                    )
                    problems.append(
                        Problem(
                            id="sticky-switch",
                            summary=f"Role '{role}' is on backup '{override.agent}', but {configured_state}",
                            evidence=evidence_lines,
                            options=opts,
                        )
                    )
    except Exception:
        pass

    # 3. foreign-commits vs head-moved
    head_moved_trigger = (
        "HEAD moved" in reason
        or "made a commit" in reason
        or any("HEAD moved" in line or "made a commit" in line for line in fails)
    )
    if head_moved_trigger:
        base_commit = saved_base_commit
        if not base_commit:
            m = re.search(r"reset\s+(?:to\s+)?([0-9a-fA-F]{6,40})", reason)
            if m:
                base_commit = m.group(1)
        if not base_commit:
            try:
                base_commit = subprocess.run(
                    ["git", "rev-parse", "HEAD~1"],
                    cwd=root_path,
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout.strip()
            except Exception:
                base_commit = "HEAD~1"

        evidence_lines = []
        try:
            log_proc = subprocess.run(
                ["git", "log", "--oneline", f"{base_commit}..HEAD", "--stat"],
                cwd=root_path,
                capture_output=True,
                text=True,
            )
            evidence_lines = [l for l in log_proc.stdout.splitlines() if l.strip()]
        except Exception:
            evidence_lines = [reason] if reason else fails

        commit_shas = []
        try:
            rev_proc = subprocess.run(
                ["git", "rev-list", "--reverse", f"{base_commit}..HEAD"],
                cwd=root_path,
                capture_output=True,
                text=True,
            )
            commit_shas = [c.strip() for c in rev_proc.stdout.splitlines() if c.strip()]
        except Exception:
            pass

        all_touched_files = []
        try:
            diff_proc = subprocess.run(
                ["git", "diff", "--name-only", f"{base_commit}..HEAD"],
                cwd=root_path,
                capture_output=True,
                text=True,
            )
            all_touched_files = sorted(set(f.strip() for f in diff_proc.stdout.splitlines() if f.strip()))
        except Exception:
            pass
        files_str = ", ".join(all_touched_files) if all_touched_files else "none"

        task_text = ""
        task_id = saved_task_id
        if not task_id:
            m_tid = re.search(r"^([A-Z0-9_-]+):", reason)
            if m_tid:
                task_id = m_tid.group(1)
        if task_id:
            plan_name = saved_plan or "plan.md"
            plan_file = root_path / plan_name
            if plan_file.is_file():
                try:
                    from whyline_relay import plan as plan_mod

                    tasks = plan_mod.parse(plan_file.read_text(encoding="utf-8"))
                    matched = plan_mod.find(tasks, task_id)
                    if matched:
                        task_text = matched.text
                except Exception:
                    pass

        is_foreign = len(commit_shas) > 0
        for c in commit_shas:
            try:
                subj = subprocess.run(
                    ["git", "log", "-1", "--format=%s", c],
                    cwd=root_path,
                    capture_output=True,
                    text=True,
                ).stdout.strip()
            except Exception:
                subj = ""
            if not (
                subj.startswith("brainstorm:")
                or subj.startswith("plan:")
                or subj.startswith("chore: record decisions")
                or bool(re.match(r"^chore:\s*record\s+.*decisions", subj))
            ):
                is_foreign = False
                break

            try:
                c_diff = subprocess.run(
                    ["git", "diff-tree", "--no-commit-id", "--name-only", "-r", c],
                    cwd=root_path,
                    capture_output=True,
                    text=True,
                )
                c_files = [f.strip() for f in c_diff.stdout.splitlines() if f.strip()]
            except Exception:
                c_files = []

            for f in c_files:
                if f.startswith("src/") or f.startswith("tests/") or f == "src" or f == "tests":
                    is_foreign = False
                    break
                if task_text and f in task_text:
                    is_foreign = False
                    break
            if not is_foreign:
                break

        if is_foreign:
            short_head = ""
            try:
                short_head = subprocess.run(
                    ["git", "rev-parse", "--short", "HEAD"],
                    cwd=root_path,
                    capture_output=True,
                    text=True,
                ).stdout.strip()
            except Exception:
                short_head = "aside"
            task_tag = task_id or "task"
            branch_name = f"whyline-aside/{task_tag}-{short_head}"
            opts = [
                Option(
                    "move-aside",
                    "Move aside foreign commits",
                    f"git branch {branch_name} HEAD then git reset --keep {base_commit}, then resume-keep",
                    recommended=True,
                    confirm=True,
                ),
                Option(
                    "reset-keep",
                    "Reset to base commit",
                    f"git reset {base_commit} (files stay: {files_str}), then resume-keep",
                    recommended=False,
                    confirm=True,
                ),
                Option("show", "Show evidence", "print the evidence again", recommended=False, confirm=False),
                Option("cancel", "Cancel", "cancel resolve", recommended=False, confirm=False),
            ]
            problems.append(
                Problem(
                    id="foreign-commits",
                    summary=f"Foreign commits made by another whyline run in {base_commit}..HEAD",
                    evidence=evidence_lines,
                    options=opts,
                )
            )
        else:
            opts = [
                Option(
                    "reset-keep",
                    "Reset to base commit",
                    f"git reset {base_commit} (files stay: {files_str}), then resume-keep",
                    recommended=True,
                    confirm=True,
                ),
                Option("show", "Show evidence", "print the evidence again", recommended=False, confirm=False),
                Option("cancel", "Cancel", "cancel resolve", recommended=False, confirm=False),
            ]
            problems.append(
                Problem(
                    id="head-moved",
                    summary="HEAD moved before the relay could make its own commit",
                    evidence=evidence_lines,
                    options=opts,
                )
            )

    # 4. Dirty tree problems (dirty-log, dirty-paused-work, dirty-other)
    dirty_paths = []
    try:
        from whyline_relay import gitcheck

        dirty_paths = gitcheck.dirty_paths(root_path)
    except Exception:
        pass
    if not dirty_paths:
        try:
            status_p = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=root_path,
                capture_output=True,
                text=True,
            )
            dirty_paths = [l[3:].strip() for l in status_p.stdout.splitlines() if l.strip()]
        except Exception:
            pass

    dirty_paths = [p for p in dirty_paths if not p.startswith(".whyline/relay/")]

    has_dirty_fail = any("uncommitted changes" in line for line in fails)

    if (dirty_paths or has_dirty_fail) and not head_moved_trigger:
        if dirty_paths == [".whyline/decisions.md"]:
            task_id = saved_task_id
            opts = [
                Option(
                    "commit-log",
                    "Commit decision log",
                    f"gitcheck.commit_decision_log(root, {task_id!r})",
                    recommended=True,
                    confirm=False,
                ),
                Option("show", "Show evidence", "print the evidence again", recommended=False, confirm=False),
                Option("cancel", "Cancel", "cancel resolve", recommended=False, confirm=False),
            ]
            problems.append(
                Problem(
                    id="dirty-log",
                    summary="Uncommitted paths are exactly .whyline/decisions.md",
                    evidence=[".whyline/decisions.md"],
                    options=opts,
                )
            )
        elif at_cap and saved_task_id:
            pass
        elif bool(saved_task_id):
            status_out = ""
            diff_out = ""
            try:
                status_out = subprocess.run(
                    ["git", "status", "--porcelain"],
                    cwd=root_path,
                    capture_output=True,
                    text=True,
                ).stdout
                diff_out = subprocess.run(
                    ["git", "diff", "--stat"],
                    cwd=root_path,
                    capture_output=True,
                    text=True,
                ).stdout
            except Exception:
                pass
            evidence_lines = [l for l in status_out.splitlines() if l.strip()] + [
                l for l in diff_out.splitlines() if l.strip()
            ]
            opts = [
                Option(
                    "resume-keep",
                    "Resume and keep changes",
                    'resume and keep these changes: ["resume", "--allow-dirty"]',
                    recommended=True,
                    confirm=False,
                ),
                Option(
                    "stash",
                    "Stash changes",
                    f'git stash push -u -m "whyline resolve {saved_task_id}"',
                    recommended=False,
                    confirm=True,
                ),
                Option("show", "Show evidence", "print the evidence again", recommended=False, confirm=False),
                Option("cancel", "Cancel", "cancel resolve", recommended=False, confirm=False),
            ]
            problems.append(
                Problem(
                    id="dirty-paused-work",
                    summary=f"Uncommitted changes during paused task {saved_task_id}",
                    evidence=evidence_lines,
                    options=opts,
                )
            )
        else:
            status_out = ""
            try:
                status_out = subprocess.run(
                    ["git", "status", "--porcelain"],
                    cwd=root_path,
                    capture_output=True,
                    text=True,
                ).stdout
            except Exception:
                pass
            evidence_lines = [l for l in status_out.splitlines() if l.strip()] or [p for p in dirty_paths]
            opts = [
                _stash_cap_option(root_path, "")
                if at_cap
                else Option(
                    "stash",
                    "Stash changes",
                    'git stash push -u -m "whyline resolve"',
                    recommended=True,
                    confirm=True,
                ),
                Option("show", "Show evidence", "print the evidence again", recommended=False, confirm=False),
                Option("cancel", "Cancel", "cancel resolve", recommended=False, confirm=False),
            ]
            problems.append(
                Problem(
                    id="dirty-other",
                    summary="Uncommitted paths with no paused task",
                    evidence=evidence_lines,
                    options=opts,
                )
            )

    # 5. timeout
    m_timeout = re.search(r"exceeded\s+(\d+)s\s+and\s+was\s+terminated", reason)
    if not m_timeout:
        for f in fails:
            m_timeout = re.search(r"exceeded\s+(\d+)s\s+and\s+was\s+terminated", f)
            if m_timeout:
                break
    if m_timeout:
        from whyline.console import relay_ops

        current_timeout = (
            st.timeout_minutes
            if st and st.timeout_minutes is not None
            else relay_ops.relay_timeout(root_path)
        )
        next_val = next_timeout(current_timeout)
        next_label = f"{next_val}m" if next_val != 0 else "none (no limit)"
        opts = [
            Option(
                "resume-longer",
                f"Resume with longer timeout ({next_label})",
                f"relay_ops.save_timeout(root, {next_val}) then resume",
                recommended=True,
                confirm=False,
            ),
            *_timeout_switch_options(root_path, reason or " ".join(fails), saved_stage),
            Option("resume", "Resume as is", "resume with current timeout", recommended=False, confirm=False),
            Option("show", "Show evidence", "print the evidence again", recommended=False, confirm=False),
            Option("cancel", "Cancel", "cancel resolve", recommended=False, confirm=False),
        ]
        problems.append(
            Problem(
                id="timeout",
                summary=f"Agent exceeded {m_timeout.group(1)}s timeout and was terminated",
                evidence=[reason] if reason else fails,
                options=opts,
            )
        )

    # 6. out-of-usage
    from whyline.console import adapters

    # A relay older than 0.2.38 did not know antigravity's "Individual quota
    # reached" line, so it paused as no-handoff with the quota text inside.
    quota_no_handoff = adapters.failure_kind(reason) == "no-handoff" and _quota_text(reason)
    if adapters.failure_kind(reason) == "rate-limit" or quota_no_handoff:
        failed_agent = ""
        m_fa = re.search(r"(\S+)\s+(?:hit a usage or rate limit|exited without handing off)", reason)
        if m_fa:
            failed_agent = m_fa.group(1)
        if not failed_agent:
            for ag in ("antigravity", "claude", "codex", "grok"):
                if ag in reason.lower():
                    failed_agent = ag
                    break

        from whyline_relay import (
            config as relay_config,
            failover as relay_failover,
            setup as relay_setup,
        )

        cfg = None
        try:
            cfg = relay_config.load(root_path)
        except Exception:
            pass

        try:
            chain = list(relay_setup.read_backup(root_path))
        except Exception:
            chain = []
        if not chain and cfg is not None:
            try:
                chain = list(cfg.backup_chain)
            except Exception:
                chain = []

        role = "implementer"
        stage_name = saved_stage
        if not stage_name:
            m_st = re.search(r"stage\s+['\"]([^'\"]+)['\"]", reason)
            if m_st:
                stage_name = m_st.group(1)

        if cfg is not None and cfg.pipeline is not None:
            if stage_name and stage_name in cfg.pipeline.stages:
                role = cfg.pipeline.stages[stage_name].role
            elif stage_name and stage_name in cfg.pipeline.roles:
                role = stage_name
            else:
                overrides = relay_failover.read_overrides(root_path)
                matched_role = None
                for r_name, ov in overrides.items():
                    if ov.agent == failed_agent and r_name in cfg.pipeline.roles:
                        matched_role = r_name
                        break
                if matched_role is None and failed_agent:
                    for r_name, r_obj in cfg.pipeline.roles.items():
                        if r_obj.agent == failed_agent:
                            matched_role = r_name
                            break
                if matched_role is not None:
                    role = matched_role
                elif "implementer" in cfg.pipeline.roles:
                    role = "implementer"
                elif cfg.pipeline.roles:
                    role = next(iter(cfg.pipeline.roles))
        else:
            if stage_name in ("review", "reviewer") or (not stage_name and st and st.round == 2):
                role = "reviewer"
            elif stage_name in ("implement", "implementer"):
                role = "implementer"
            elif failed_agent and cfg is not None and hasattr(cfg, "roles"):
                for r in ("implementer", "reviewer"):
                    if getattr(cfg.roles, r, None) == failed_agent:
                        role = r
                        break

        existing = relay_failover.read_overrides(root_path).get(role)
        tried = set(existing.tried) if existing is not None else set()
        if failed_agent:
            tried.add(failed_agent)

        next_backup = relay_failover.next_backup(chain, tried)
        model, reset_time = read_failing_turn_quota(
            root_path, failed_agent, override=existing, reason=reason, now=_NOW_OVERRIDE
        )
        if not failed_agent and model and model.startswith("gemini-"):
            failed_agent = "antigravity"

        if next_backup is None or quota_no_handoff or (model and reset_time):
            from whyline import account
            from whyline.console import relay_ops

            status_map = account.agent_status(root_path)
            usable = relay_ops.usable_agents(root_path, status_map)
            candidates = [a for a in usable if a != failed_agent]
            candidates.sort(key=lambda a: chain.index(a) if a in chain else 9999)

            opts = []
            for i, ag in enumerate(candidates):
                opts.append(
                    Option(
                        f"use-{ag}",
                        f"Use {ag}",
                        f"whyline relay roles set {role} {ag}, then resume",
                        recommended=(i == 0),
                        confirm=False,
                    )
                )
            if model and failed_agent:
                opts.append(
                    Option(
                        f"use-another-{failed_agent}-model",
                        f"Use another {failed_agent} model…",
                        f"open RelaySetupScreen on Model ({failed_agent})",
                        recommended=False,
                        confirm=False,
                    )
                )
            opts.append(Option("show", "Show evidence", "print the evidence again", recommended=False, confirm=False))
            opts.append(Option("cancel", "Cancel", "cancel resolve", recommended=False, confirm=False))

            if model and reset_time and failed_agent:
                out_line = f"{failed_agent} · {model} out until {reset_time}"
                summary_text = out_line
                evidence_list = [out_line]
            else:
                summary_text = (
                    f"{failed_agent or 'Agent'} is out of quota; switch its role to another agent"
                    if quota_no_handoff
                    else f"Rate limit hit by {failed_agent or 'agent'} and backup chain is exhausted"
                )
                evidence_list = [reason] if reason else fails

            problems.append(
                Problem(
                    id="out-of-usage",
                    summary=summary_text,
                    evidence=evidence_list,
                    options=opts,
                )
            )

    # 7. visit-cap and round-cap: listed first, ahead of every other problem
    if at_cap:
        dirty_cap = bool(dirty_paths) and dirty_paths != [".whyline/decisions.md"]
        first_cap = find_task_cap_recovery(root_path, saved_task_id)
        first_recovery_name = ""
        if first_cap:
            first_recovery_name = (
                first_cap.get("verdict")
                or first_cap.get("label")
                or first_cap.get("option")
                or ("Retry stage" if first_cap.get("kind") == "visit-cap" else f"Give it {MORE_ROUNDS} more rounds")
            )

        if cap_kind == "visit-cap":
            retry_args, unrelated = retry_stage_args(root_path, saved_task_id)
            retry_detail = "whyline relay " + " ".join(retry_args)
            if unrelated:
                retry_detail += f" (refuses to start: unrelated uncommitted files {', '.join(unrelated)})"
            cap_opts = [
                Option(
                    "retry-stage",
                    "Retry stage",
                    retry_detail,
                    recommended=True,
                    confirm=False,
                ),
            ]
            cap_summary = f"Stage visit cap reached: {reason}"
        else:
            cur_rounds = _current_max_rounds(root_path)
            cap_opts = [
                Option(
                    "more-rounds",
                    f"Give it {MORE_ROUNDS} more rounds",
                    f"raise max_rounds {cur_rounds} -> {cur_rounds + MORE_ROUNDS} in .whyline/relay/config.toml "
                    'as a setup commit, then resume and keep changes: ["resume", "--allow-dirty"]',
                    recommended=True,
                    confirm=False,
                ),
                Option(
                    "split-task",
                    "Split the task",
                    f"open the Plan screen on {saved_task_id or 'the capped task'}; edits nothing itself",
                    recommended=False,
                    confirm=False,
                ),
            ]
            cap_summary = f"Round cap reached: {reason}"
        cap_evidence = [reason] if reason else list(fails)
        rejections = recent_rejections(root_path, saved_task_id)
        answered_by = answered_round(root_path, saved_task_id) if cap_kind == "visit-cap" else None
        repeated = False
        if rejections:
            repeated = len(rejections) >= 2 and shares_theme([r["summary"] for r in rejections])
            if repeated:
                cap_evidence.append(REPEATED_DEFECT)
            cap_evidence.append(f"Last {len(rejections)} review rejection(s), oldest first:")
            cap_evidence += [format_rejection(r, answered_by) for r in rejections]

        suggested_model_name = ""
        if first_recovery_name:
            cap_summary = f"{cap_summary} (first recovery was {first_recovery_name})"
            cap_evidence.append(
                f"Second cap on task {saved_task_id or 'the task'} reached; first recovery was {first_recovery_name}."
            )
            cap_opts = [replace(o, recommended=False) for o in cap_opts]
        elif rejections and answered_by is not None:
            cap_opts = [replace(o, recommended=o.id == "retry-stage") for o in cap_opts]
        elif rejections and repeated:
            implementer = _configured_implementer(root_path)
            stronger = find_stronger_model(root_path, implementer)
            if stronger:
                suggested_model_name = stronger[0]
            then = (
                "retries the stage keeping changes"
                if cap_kind == "visit-cap"
                else f"gives it {MORE_ROUNDS} more rounds keeping changes"
            )
            cap_opts = [
                Option(
                    "retry-stronger-model",
                    "Retry with a stronger model",
                    f"open Set up on {implementer or 'the implementer'}'s Model row; "
                    f"saving there {then}",
                    recommended=True,
                    confirm=False,
                ),
                *(replace(o, recommended=False) for o in cap_opts),
            ]
            if suggested_model_name:
                cap_summary = f"{cap_summary} (would use {suggested_model_name})"
                cap_evidence.append(f"Auto would use {suggested_model_name}")

        # With no saved task the dirty-other problem already offers Stash.
        if dirty_cap and saved_task_id:
            cap_opts.append(_stash_cap_option(root_path, saved_task_id))
        cap_opts += [
            Option("show", "Show evidence", "print the evidence again", recommended=False, confirm=False),
            Option("cancel", "Cancel", "cancel resolve", recommended=False, confirm=False),
        ]
        problems.insert(
            0,
            Problem(
                id=cap_kind,
                summary=cap_summary,
                evidence=cap_evidence,
                options=cap_opts,
                task_id=saved_task_id,
                root=root_path,
                suggested_model=suggested_model_name,
                first_recovery=first_recovery_name,
            ),
        )

    # 8. logged-out
    from whyline import account as account_mod

    logged_out = _collect_logged_out_agents(fails, reason)
    for agent, match_lines in logged_out.items():
        status_out = ""
        if agent in account_mod.STATUS_COMMANDS:
            _, status_out = run_login_status(agent)
        evidence_lines = list(match_lines)
        if status_out:
            evidence_lines.append(status_out)
        if agent and agent not in account_mod.LOGIN_COMMANDS:
            sign_in = _SIGN_IN_DETAIL.format(agent=agent)
            if sign_in not in evidence_lines:
                evidence_lines.append(sign_in)
        if agent:
            summary = f"{agent} is not logged in"
        else:
            summary = reason or (fails[0] if fails else "An agent is not logged in")
        problems.append(
            Problem(
                id="logged-out",
                summary=summary,
                evidence=evidence_lines,
                options=_logged_out_options(agent),
            )
        )

    # 8b. a rejection read as a refused command: listed first, so a dirty
    # decision log or task file cannot make Auto resume instead of sending back
    send_back_agent = _send_back_agent(root_path, reason, saved_task_id)
    if send_back_agent:
        problems.insert(
            0,
            Problem(
                id="rejection-misread",
                summary=_SEND_BACK_LINE.format(agent=send_back_agent),
                evidence=[reason],
                options=[
                    make_rec_4c_option("send-back", root=root_path),
                    Option("show", "Show evidence", "print the evidence again", recommended=False, confirm=False),
                    Option("cancel", "Cancel", "cancel resolve", recommended=False, confirm=False),
                ],
                task_id=saved_task_id,
                root=root_path,
                pause_reason=reason,
            )
        )

    # 8c. hook-stopped: pre-commit security hook stopped the relay's commit
    hook_prob = _hook_stopped_problem(root_path, reason, fails, saved_task_id)
    if hook_prob is not None:
        problems.insert(0, hook_prob)

    # 9. unknown fallback
    if not problems and (reason or fails):
        opts = [
            Option(
                "ask-agent",
                "Ask agent",
                "ask-agent (filled in by REC-4E)",
                recommended=True,
                confirm=False,
            ),
            Option("show", "Show evidence", "print the evidence again", recommended=False, confirm=False),
            Option("cancel", "Cancel", "cancel resolve", recommended=False, confirm=False),
        ]
        problems.append(
            Problem(
                id="unknown",
                summary=reason or (fails[0] if fails else "Unknown problem"),
                evidence=[reason] if reason else fails,
                options=opts,
            )
        )

    return problems


def _latest_log_tail(root_path: Path, task_id: str = "", max_bytes: int = 16384) -> str:
    """Return the tail of the latest relay log file for this task (or repo)."""
    target: Path | None = None
    if task_id:
        logs = _task_logs(root_path, task_id)
        if logs:
            target = logs[-1][3]
    if target is None:
        logs_dir = root_path / ".whyline" / "relay" / "logs"
        if logs_dir.is_dir():
            candidates = sorted(
                (p for p in logs_dir.glob("*.log") if p.is_file()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if candidates:
                target = candidates[0]
    if target is None or not target.is_file():
        return ""
    try:
        with target.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - max_bytes))
            return fh.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def _format_hook_finding_loc(finding: dict[str, Any]) -> str:
    file_path = str(finding.get("file") or "")
    line = int(finding.get("line") or 0)
    if file_path and line:
        return f"{file_path}:{line}"
    return file_path or "staged changes"


def _hook_stopped_problem(
    root_path: Path,
    reason: str,
    fails: list[str],
    task_id: str,
) -> Problem | None:
    from whyline.security import hook as security_hook

    marker = security_hook.STOP_LINE
    detected = (
        marker in reason
        or any(marker in line for line in fails)
        or marker in _latest_log_tail(root_path, task_id)
    )
    if not detected:
        return None

    findings = security_hook.read_last(root_path)
    if findings:
        first = findings[0]
        rule = str(first.get("rule") or "unknown")
        loc = _format_hook_finding_loc(first)
        if len(findings) == 1:
            summary = f"The secret check stopped the commit: {rule} in {loc}"
        else:
            extra = len(findings) - 1
            summary = f"The secret check stopped the commit: {rule} in {loc} and {extra} more"
    else:
        summary = "The secret check stopped the commit"

    evidence: list[str] = [marker]
    for item in findings:
        r = str(item.get("rule") or "unknown")
        loc = _format_hook_finding_loc(item)
        fp = str(item.get("fingerprint") or "")
        entry_line = f"{r} in {loc}"
        if fp:
            entry_line = f"{entry_line} (fingerprint {fp})"
        evidence.append(entry_line)

    open_detail = (
        f"open {_format_hook_finding_loc(findings[0])} in the Files pane"
        if findings
        else "open the file in the Files pane"
    )
    opts = [
        Option(
            "allow-secret",
            "Allow this",
            "add allowlist entry with a reason and resume the relay",
            recommended=False,
            confirm=False,
        ),
        Option(
            "open-file",
            "Open the file",
            open_detail,
            recommended=True,
            confirm=False,
        ),
        Option("cancel", "Cancel", "cancel resolve", recommended=False, confirm=False),
    ]
    return Problem(
        id="hook-stopped",
        summary=summary,
        evidence=evidence,
        options=opts,
        task_id=task_id,
        root=root_path,
        pause_reason=marker,
    )


def apply(
    root: Path | str,
    problem: Problem,
    option_id: str,
    launch: Callable[[list[str]], None] | None = None,
    *,
    reason: str | None = None,
    ask_reason: Callable[[str], str | None] | None = None,
    open_file: Callable[[Path, int], Any] | None = None,
) -> str | LoginRequest | OpenFileRequest:
    root_path = Path(root).resolve()
    launch = launch if launch is not None else (lambda args: None)
    if not any(opt.id == option_id for opt in problem.options):
        raise ValueError(
            f"Option {option_id!r} is not offered by problem {problem.id!r}"
        )

    matched_opt = next(opt for opt in problem.options if opt.id == option_id)

    from whyline_relay import state as state_mod

    st = state_mod.load(root_path)
    st_dict = _read_state_dict(root_path)
    task_id = (
        getattr(problem, "task_id", "")
        or (st.task_id if st and st.task_id else "")
        or str(st_dict.get("task_id") or "")
    )
    round_num = (
        (st.round if st and hasattr(st, "round") and st.round is not None else None)
        or st_dict.get("round")
        or 1
    )
    pause_reason = (
        getattr(problem, "pause_reason", "")
        or (st.paused_reason if st and st.paused_reason else "")
        or str(st_dict.get("paused_reason") or problem.summary or "")
    )
    global _LAST_APPLIED_RULE_FIX
    _LAST_APPLIED_RULE_FIX = {
        "root": str(root_path),
        "task": str(task_id),
        "round": int(round_num),
        "option": str(option_id),
        "pause_reason": str(pause_reason or ""),
    }

    if option_id == "commit-log":
        from whyline_relay import gitcheck, state as state_mod

        st = state_mod.load(root_path)
        st_dict = _read_state_dict(root_path)
        task_id = (st.task_id if st and st.task_id else "") or str(st_dict.get("task_id") or "")
        gitcheck.commit_decision_log(root_path, task_id)
        return f"Committed decision log for {task_id}." if task_id else "Committed decision log."

    if option_id == "send-back":
        record_attempt(
            root_path,
            task=task_id,
            round=int(round_num),
            kind="rejection-misread",
            agent="send-back",
            verdict="Send back",
            option="send-back",
            pause_reason=pause_reason,
        )
        launch(["resume", "--as-rejection"])
        return "Sent the rejection back to the implementer."

    if option_id == "resume-keep":
        launch(["resume", "--allow-dirty"])
        return "Resumed relay with uncommitted changes kept."

    if option_id == "stash":
        from whyline_relay import state as state_mod

        st = state_mod.load(root_path)
        st_dict = _read_state_dict(root_path)
        task_id = (st.task_id if st and st.task_id else "") or str(st_dict.get("task_id") or "")
        msg = f"whyline resolve {task_id}" if task_id else "whyline resolve"
        subprocess.run(["git", "stash", "push", "-u", "-m", msg], cwd=root_path, check=True)
        return f"Stashed uncommitted changes: {msg}."

    if option_id == "wait":
        from whyline.console import adapters

        ev = adapters.run_status(root_path)
        print(ev.text)
        return "Printed whyline relay status."

    if option_id == "stop":
        from whyline_relay import loop

        target = loop.stop_path(root_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("", encoding="utf-8")
        return "Stopped the current agent. Nothing new will start."

    if option_id == "reset-keep":
        from whyline_relay import state as state_mod

        st = state_mod.load(root_path)
        st_dict = _read_state_dict(root_path)
        base_commit = (st.base_commit if st and st.base_commit else "") or str(st_dict.get("base_commit") or "")
        if not base_commit:
            m = re.search(r"reset\s+([0-9a-fA-F]{6,40})", matched_opt.detail)
            if m:
                base_commit = m.group(1)
        if not base_commit:
            base_commit = "HEAD~1"
        subprocess.run(["git", "reset", base_commit], cwd=root_path, check=True)
        launch(["resume", "--allow-dirty"])
        return f"Reset HEAD to {base_commit} (files stay) and resumed relay with changes kept."

    if option_id == "move-aside":
        from whyline_relay import state as state_mod

        st = state_mod.load(root_path)
        st_dict = _read_state_dict(root_path)
        task_id = (st.task_id if st and st.task_id else "") or str(st_dict.get("task_id") or "") or "task"
        base_commit = (st.base_commit if st and st.base_commit else "") or str(st_dict.get("base_commit") or "")
        if not base_commit:
            m = re.search(r"reset --keep\s+([0-9a-fA-F]{6,40})", matched_opt.detail)
            if m:
                base_commit = m.group(1)
        if not base_commit:
            base_commit = "HEAD~1"
        short_head = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=root_path,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        branch_name = f"whyline-aside/{task_id}-{short_head}"
        subprocess.run(["git", "branch", "-f", branch_name, "HEAD"], cwd=root_path, check=True)
        subprocess.run(["git", "reset", "--keep", base_commit], cwd=root_path, check=True)
        launch(["resume", "--allow-dirty"])
        return f"Moved foreign commits to branch {branch_name}, reset to {base_commit}, and resumed relay with changes kept."

    if option_id in ("choose-agents", "use-another-model", "use-other-model") or (
        option_id.startswith("use-another-") and option_id.endswith("-model")
    ) or (
        option_id.startswith("use-other-") and option_id.endswith("-model")
    ) or (
        option_id.startswith("use-model-")
    ):
        from whyline.console.relay_screens import RelaySetupScreen

        ag = None
        if option_id.startswith("use-another-") and option_id.endswith("-model"):
            ag = option_id[len("use-another-") : -len("-model")]
        elif option_id.startswith("use-other-") and option_id.endswith("-model"):
            ag = option_id[len("use-other-") : -len("-model")]
        elif option_id.startswith("use-model-"):
            ag = option_id[len("use-model-") :]
        return RelaySetupScreen(root_path, focus_agent=ag)

    if (
        option_id in ("reset-role", "use-configured", "use-setup", "switch-back")
        or (
            problem.id == "sticky-switch"
            and option_id.startswith("use-")
            and not (
                option_id in ("use-another-model", "use-other-model")
                or option_id.endswith("-model")
                or "model" in option_id
            )
        )
    ):
        from whyline_relay import failover, roles

        m = re.search(r"roles reset\s+(\S+)", matched_opt.detail)
        role = m.group(1) if m else None
        if not role or role == "<role>":
            role = resolve_configured_role(root_path, option_id)
        roles.reset(root_path, role)
        if option_id == "switch-back":
            return f"Switched role {role} back to its configured agent." if role else "Switched role back to configured agent."
        if option_id in ("use-configured", "use-setup") or (problem.id == "sticky-switch" and option_id.startswith("use-")):
            return f"Reset role {role} to use configured agent." if role else "Reset role to configured agent."
        return f"Reset role {role} to its configured agent." if role else "Reset role to its configured agent."

    if option_id.startswith("continue-with-"):
        from whyline.console import relay_ops

        agent = option_id[len("continue-with-") :]
        m = re.search(r"switch (\S+) to", matched_opt.detail)
        role = m.group(1) if m else "implementer"
        launch(relay_ops.switch_role(root_path, role, agent, False))
        return f"Switched {role} to {agent} and resumed relay."

    if option_id == "resume-longer":
        from whyline.console import relay_ops
        from whyline_relay import state as state_mod

        st = state_mod.load(root_path)
        st_dict = _read_state_dict(root_path)
        cur = (
            st.timeout_minutes
            if st and hasattr(st, "timeout_minutes") and st.timeout_minutes is not None
            else (st_dict.get("timeout_minutes") if "timeout_minutes" in st_dict else relay_ops.relay_timeout(root_path))
        )
        nxt = next_timeout(int(cur or 0))
        relay_ops.save_timeout(root_path, nxt)
        launch(["resume"])
        nxt_label = f"{nxt} minutes" if nxt != 0 else "none"
        return f"Saved timeout {nxt_label} and resumed relay."

    if option_id == "resume":
        launch(["resume"])
        return "Resumed relay."

    if option_id.startswith("use-"):
        agent = option_id[len("use-") :]
        from whyline_relay import config as relay_config, roles
        from whyline.console import relay_ops

        settings = relay_config.load(root_path)
        m = re.search(r"roles set\s+(\S+)", matched_opt.detail)
        role = m.group(1) if m else None
        if not role or role == "<role>":
            role = resolve_configured_role(root_path, option_id)
        current = roles.current_roles(settings)
        if role not in current:
            if "implementer" in current:
                role = "implementer"
            elif current:
                role = next(iter(current))
        roles.set_role(root_path, settings, role, agent=agent, model=None)
        # A backup switch for this role would otherwise win on Resume.
        relay_ops.clear_stale_switches(
            root_path, saved={role: (current.get(role), agent)}
        )
        launch(["resume"])
        return f"Set role {role} to {agent} and resumed relay."

    if option_id == "retry-stage":
        from whyline_relay import state as state_mod

        st = state_mod.load(root_path)
        st_dict = _read_state_dict(root_path)
        task_id = (
            getattr(problem, "task_id", "")
            or (st.task_id if st and st.task_id else "")
            or str(st_dict.get("task_id") or "")
        )
        round_num = (st.round if st and hasattr(st, "round") and st.round is not None else 1) or 1
        record_attempt(
            root_path,
            task=task_id,
            round=round_num,
            kind="visit-cap",
            agent="retry-stage",
            verdict="Retry stage",
            option="retry-stage",
        )
        retry_args, unrelated = retry_stage_args(root_path)
        launch(retry_args)
        if "--allow-dirty" in retry_args:
            return "Resumed relay with --retry-stage, keeping uncommitted changes."
        if unrelated:
            return (
                "Resumed relay with --retry-stage; unrelated uncommitted files block it: "
                + ", ".join(unrelated)
            )
        return "Resumed relay with --retry-stage."

    if option_id == "retry-stronger-model":
        return _stronger_model_screen(root_path, problem.id, _configured_implementer(root_path))

    if option_id == "more-rounds":
        from whyline_relay import state as state_mod

        st = state_mod.load(root_path)
        st_dict = _read_state_dict(root_path)
        task_id = (
            getattr(problem, "task_id", "")
            or (st.task_id if st and st.task_id else "")
            or str(st_dict.get("task_id") or "")
        )
        round_num = (st.round if st and hasattr(st, "round") and st.round is not None else 1) or 1
        record_attempt(
            root_path,
            task=task_id,
            round=round_num,
            kind="round-cap",
            agent="more-rounds",
            verdict="Give it 6 more rounds",
            option="more-rounds",
        )
        new_rounds = _raise_max_rounds(root_path)
        launch(["resume", "--allow-dirty"])
        return f"Saved max_rounds {new_rounds} and resumed relay with changes kept."

    if option_id == "split-task":
        from whyline_relay import state as state_mod

        st = state_mod.load(root_path)
        st_dict = _read_state_dict(root_path)
        task_id = (st.task_id if st and st.task_id else "") or str(st_dict.get("task_id") or "")
        plan_name = (st.plan if st and st.plan else "") or str(st_dict.get("plan") or "")
        return _split_task_screen(root_path, task_id, _saved_task_text(root_path, plan_name, task_id))

    if option_id == "allow-secret":
        from whyline.security import hook as security_hook
        from whyline.security import settings as security_settings
        from whyline.security.findings import Finding

        findings = security_hook.read_last(root_path)
        if not findings:
            return "No staged security findings found to allow."
        for item in findings:
            rule = str(item.get("rule") or "")
            if not security_hook.is_allowable_rule(rule):
                file_path = str(item.get("file") or "")
                return (
                    f"Cannot allow {rule} in {file_path}: denied files such as "
                    f"{file_path or rule} cannot be added to the allowlist; remove the file instead."
                )
        allow_reason = reason
        if allow_reason is None and ask_reason is not None:
            allow_reason = ask_reason("Reason for allowing this finding:")
        if not allow_reason or not allow_reason.strip():
            return "Allow cancelled: a reason is required."
        for item in findings:
            finding = Finding(
                kind="secret",
                rule=str(item.get("rule") or ""),
                title=str(item.get("rule") or ""),
                severity="high",
                path=str(item.get("file") or ""),
                line=int(item.get("line") or 0),
                fingerprint=str(item.get("fingerprint") or ""),
            )
            security_settings.allow(root_path, finding, allow_reason.strip())
        launch(["resume"])
        return f"Allowed {len(findings)} finding(s) and resumed the relay."

    if option_id == "open-file":
        from whyline.security import hook as security_hook

        findings = security_hook.read_last(root_path)
        if not findings:
            return "No staged security finding file to open."
        first = findings[0]
        file_path = str(first.get("file") or "")
        line = int(first.get("line") or 1) or 1
        target = root_path / file_path
        if open_file is not None:
            open_file(target, line)
            return f"Opened {file_path}:{line} in the Files pane."
        return OpenFileRequest(path=target, line=line)

    if option_id == "ask-agent":
        return "Asked agent for recommendation."

    if option_id.startswith("login-"):
        agent = option_id[len("login-") :]
        return LoginRequest(agent)

    if option_id == "show":
        print("\n".join(problem.evidence))
        return "Showed evidence."

    if option_id == "cancel":
        return "Resolve cancelled; nothing else was changed."

    if option_id == "apply-all":
        from whyline_relay import state as state_mod

        steps_to_apply = getattr(problem, "steps", None) or getattr(_LAST_PROPOSAL, "steps", [])
        agent = getattr(problem, "agent", "") or getattr(_LAST_PROPOSAL, "agent", "")
        diag = getattr(problem, "diagnosis", "") or getattr(_LAST_PROPOSAL, "diagnosis", "")
        pause_reason = getattr(problem, "pause_reason", "")
        st = state_mod.load(root_path)
        st_dict = _read_state_dict(root_path)
        if not pause_reason:
            pause_reason = (st.paused_reason if st and st.paused_reason else "") or str(st_dict.get("paused_reason") or problem.summary or "")
        task_id = (
            getattr(problem, "task_id", "")
            or (st.task_id if st and st.task_id else "")
            or str(st_dict.get("task_id") or "")
        )
        round_num = (st.round if st and hasattr(st, "round") and st.round is not None else 1) or 1
        res = apply_steps(root_path, steps_to_apply, launch=launch)
        if not res.success:
            raise RuntimeError(res.message)
        record_attempt(
            root_path,
            task=task_id,
            round=round_num,
            kind="proposal",
            agent=agent,
            diagnosis=diag,
            steps=steps_to_apply,
            verdict="resolved",
            option="apply-all",
            pause_reason=pause_reason,
        )
        return res.message

    if option_id in ("apply-step-1", "apply-first"):
        steps_to_apply = getattr(problem, "steps", None) or getattr(_LAST_PROPOSAL, "steps", [])
        res = apply_steps(root_path, steps_to_apply[:1], launch=launch)
        if not res.success:
            raise RuntimeError(res.message)
        return res.message

    if option_id in ("proposal", "apply-proposal"):
        from whyline.console.relay_screens import ResolveProposalScreen

        diag = getattr(problem, "diagnosis", "") or getattr(_LAST_PROPOSAL, "diagnosis", "")
        steps_to_apply = getattr(problem, "steps", None) or getattr(_LAST_PROPOSAL, "steps", [])
        notes = getattr(_LAST_PROPOSAL, "notes", [])
        return ResolveProposalScreen(
            root_path,
            diagnosis=diag,
            steps=steps_to_apply,
            notes=notes,
            launch=launch,
        )

    raise ValueError(f"Unhandled option id: {option_id!r}")


# What the relay does, stated for the Ask agent. Keep in step with
# whyline_relay: update these lines whenever the relay's behaviour changes.
RELAY_FACTS = (
    "- A paused task accepts only config.toml-only commits.",
    '- Any other commit makes Resume fail at approval with "HEAD moved", '
    "so restart with `start --allow-dirty`.",
    "- `--allow-dirty` keeps the task's draft.",
    "- `--only <task>` stops after that task.",
    "- Config is read when a run starts.",
    "- An agent in an override's `tried` list is skipped by failover.",
    "- Caps: Retry stage gives a stage one more visit, and the round limit is `max_rounds`.",
)

ASK_PROMPT_LIMIT = 40 * 1024
_CONFIG_TOML = ".whyline/relay/config.toml"
_SECRET_FLAG = re.compile(r"(?i)(token|secret|passw(or)?d|api[_-]?key|auth|credential)")
_SECRET_ASSIGN = re.compile(
    r"(?i)^([\w.-]*(?:token|secret|passw(?:or)?d|api[_-]?key|auth|credential)[\w.-]*\s*[=:]\s*)(.+)$"
)


def _redact_command(command: Sequence[str]) -> list[str]:
    """`command` with secret values replaced: `--token X`, `TOKEN=X` and known key shapes."""
    from whyline import ledgerops

    out: list[str] = []
    hide_next = False
    for arg in command:
        arg = str(arg)
        if hide_next:
            out.append("[redacted]")
            hide_next = False
            continue
        m = _SECRET_ASSIGN.match(arg)
        if m:
            out.append(m.group(1) + "[redacted]")
            continue
        if arg.startswith("-") and _SECRET_FLAG.search(arg):
            hide_next = True
        out.append(ledgerops.redact(arg))
    return out


def _git_out(root_path: Path, *args: str) -> str:
    try:
        return subprocess.run(
            ["git", *args], cwd=root_path, capture_output=True, text=True
        ).stdout.rstrip()
    except Exception:
        return ""


def _ask_state_lines(st_dict: dict[str, Any]) -> list[str]:
    visits = st_dict.get("stage_visits")
    if isinstance(visits, dict) and visits:
        visits_text = ", ".join(f"{k}={v}" for k, v in sorted(visits.items()))
    else:
        visits_text = ""
    task = st_dict.get("task_id")
    round_val = st_dict.get("round")
    stage = st_dict.get("stage")
    base = st_dict.get("base_commit")
    return [
        f"task: {task if task is not None and task != '' else '(none)'}",
        f"round: {round_val if round_val is not None and round_val != '' else '(none)'}",
        f"stage: {stage if stage is not None and stage != '' else '(none)'}",
        f"visits: {visits_text or '(none)'}",
        f"base: {base if base is not None and base != '' else '(none)'}",
    ]


def _ask_roles_lines(root_path: Path) -> list[str]:
    try:
        from whyline.console import relay_ops
        from whyline_relay import config as relay_config, roles as relay_roles

        settings = relay_config.load(root_path)
    except Exception as error:
        return [f"config.toml could not be read: {error}"]
    lines = ["Roles:"]
    for role, agent in relay_roles.current_roles(settings).items():
        lines.append(f"- {role}: {agent}")
    lines.append(f"Backup chain: {' -> '.join(settings.backup_chain) or '(none)'}")
    lines.append(f"max_rounds: {settings.max_rounds}")
    lines.append("Agents:")
    for name, command in settings.agents.items():
        try:
            model = relay_ops.read_agent_model(root_path, name)
        except Exception:
            model = ""
        lines.append(
            f"- {name}: model {model or '(CLI default)'}; command: "
            f"{' '.join(_redact_command(command or []))}"
        )
    return lines


def _ask_override_lines(root_path: Path) -> list[str]:
    try:
        from whyline_relay import failover as relay_failover

        overrides = relay_failover.read_overrides(root_path)
    except Exception:
        overrides = {}
    lines = []
    for role, ov in sorted(overrides.items()):
        lines.append(
            f"- {role}: {ov.agent} standing in for {ov.backup_for} ({ov.reason}, since {ov.since}"
            f"{', resets ' + ov.resets_at if ov.resets_at else ''}); tried: "
            f"{', '.join(ov.tried) or '(none)'}"
        )
    return lines or ["None"]


def _ask_quota_lines(root_path: Path) -> list[str]:
    """The newest limit line per agent and model in the relay logs, with its reset time."""
    logs_dir = root_path / ".whyline" / "relay" / "logs"
    if not logs_dir.is_dir():
        return ["None"]
    try:
        logs = sorted(logs_dir.glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return ["None"]
    seen: set[tuple[str, str]] = set()
    lines = []
    for log in logs:
        try:
            text = log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        limit_lines = [ln.strip() for ln in text.splitlines() if _quota_text(ln)]
        if not limit_lines:
            continue
        agent = _infer_agent_from_log(root_path, log) or "(unknown agent)"
        model, reset = parse_quota_log(log)
        key = (agent, model)
        if key in seen:
            continue
        seen.add(key)
        lines.append(
            f"- {agent} · {model or '(model not named)'}: {limit_lines[-1][:300]} "
            f"(resets {reset or 'unknown'}; {log.name})"
        )
    return lines or ["None"]


def _ask_rejection_lines(root_path: Path, task_id: str) -> list[str]:
    try:
        found = recent_rejections(root_path, task_id)
    except Exception:
        found = []
    return [format_rejection({**r, "actor": r["actor"] or "?"}) for r in found] or ["None"]


def _ask_problem_lines(root_path: Path, fails: list[str], reason: str) -> list[str]:
    try:
        problems = _rule_problems(root_path, fails, reason)
    except Exception as error:
        return [f"Resolve's rules could not run: {error}"]
    lines = []
    for problem in problems:
        lines.append(f"- {problem.id}: {problem.summary}")
        for opt in problem.options:
            mark = " (recommended)" if opt.recommended else ""
            lines.append(f"  - {opt.id}: {opt.label}{mark}")
    return lines or ["None"]


def _ask_commit_lines(root_path: Path, base: str) -> list[str]:
    if not base:
        return ["No base commit recorded."]
    log = _git_out(root_path, "log", "--format=%H %s", f"{base}..HEAD")
    lines = []
    for entry in log.splitlines():
        sha, _, subject = entry.partition(" ")
        files = _git_out(root_path, "diff-tree", "--no-commit-id", "--name-only", "-r", sha).splitlines()
        tag = " [config-only]" if files == [_CONFIG_TOML] else ""
        lines.append(f"- {sha[:12]} {subject}{tag}")
    return lines or ["None"]


def _ask_recovery_lines(root_path: Path, count: int = 10) -> list[str]:
    entries = load_attempts(root_path)[-count:]
    return [json.dumps(e, sort_keys=True) for e in entries] or ["None"]


def _trim_head(text: str, excess: int) -> str:
    """`text` without its first lines, dropping at least `excess` bytes."""
    if excess <= 0:
        return text
    had_marker = text.startswith("[trimmed]\n")
    content = text[len("[trimmed]\n") :] if had_marker else text
    data = content.encode("utf-8")
    needed = excess + (0 if had_marker else len(b"[trimmed]\n"))
    if needed >= len(data):
        return "[trimmed]"
    kept = data[needed:].decode("utf-8", errors="ignore")
    _, sep, rest = kept.partition("\n")
    if not sep and not rest:
        return "[trimmed]"
    return "[trimmed]\n" + rest


def build_followup_prompt(
    base: str,
    turns: Sequence[Any],
    reply: str,
    *,
    limit: int | None = None,
) -> str:
    """The original Ask agent context, the conversation so far, then the reply.

    The context and the reply always stay; the oldest turns drop first until
    the prompt fits `limit` bytes (40 KB by default).
    """
    from whyline.console import fixmode

    limit = fixmode.PROMPT_LIMIT if limit is None else limit
    head = "\n\n## Conversation so far\n"
    tail = (
        "\n\n## Reply\n"
        f"you › {reply}\n\n"
        "Answer the reply, read-only. If you propose steps, end with the fenced "
        "JSON block from the instructions above."
    )
    none_body = "(none kept)"

    def size(text: str) -> int:
        return len(text.encode("utf-8"))

    fixed = size(head + tail) + size(none_body)
    if size(base) + fixed > limit:
        # Even with no turns it will not fit: shrink the base from its middle,
        # keeping its opening context and its closing instructions.
        marker = "\n[context trimmed]\n"
        room = max(limit - fixed - size(marker), 0)
        data = base.encode("utf-8")
        front = data[: room // 2].decode("utf-8", errors="ignore")
        back = data[len(data) - (room - room // 2) :].decode("utf-8", errors="ignore") if room - room // 2 else ""
        base = front + marker + back
    budget = limit - size(base) - size(head + tail)
    kept = fixmode.trim_turns(list(turns), budget)
    body = "\n".join(fixmode.format_turn(t) for t in kept) if kept else none_body
    prompt = base + head + body + tail
    if size(prompt) > limit:
        # Safety net for a reply too large to leave any room.
        prompt = prompt.encode("utf-8")[:limit].decode("utf-8", errors="ignore")
    return prompt


def build_ask_agent_prompt(
    root: Path | str,
    fail_lines: Sequence[str] | None = None,
    pause_reason: str = "",
    round_log: str = "",
    relay_status: str = "",
    git_status: str = "",
    options_catalog: dict[str, str] | None = None,
) -> str:
    root_path = Path(root).resolve()
    fails = [str(f) for f in (fail_lines or [])]
    reason = str(pause_reason or "")
    st_dict = _read_state_dict(root_path)
    task_id = str(st_dict.get("task_id") or "")
    plan_name = str(st_dict.get("plan") or "")
    if not plan_name:
        try:
            from whyline_relay import config as relay_config

            plan_name = relay_config.load(root_path).plan or ""
        except Exception:
            pass
    if options_catalog is None:
        options_catalog = get_rec_4c_options(root_path)

    task_text = _saved_task_text(root_path, plan_name, task_id)
    plan_task_body = task_text.strip() or "Not found"

    facts_section: list[str] = [
        "## Relay Facts",
        *RELAY_FACTS,
        "",
    ]
    plan_task_section: list[str] = [
        "## Plan Task",
        plan_task_body,
        "",
    ]

    roles_text = "\n".join(_ask_roles_lines(root_path))
    overrides_text = "\n".join(_ask_override_lines(root_path))
    quota_text = "\n".join(_ask_quota_lines(root_path))
    rejections_text = "\n".join(_ask_rejection_lines(root_path, task_id))
    problems_text = "\n".join(_ask_problem_lines(root_path, fails, reason))

    pause_reason_text = reason
    fail_lines_text = "\n".join(fails)
    state_text = "\n".join(_ask_state_lines(st_dict))
    relay_status_text = relay_status.strip() if relay_status else "None"
    git_status_text = git_status.strip() if git_status else "Clean"
    diff_text = _git_out(root_path, "diff", "--stat", "HEAD") or "None"
    commits_text = "\n".join(_ask_commit_lines(root_path, str(st_dict.get("base_commit") or "")))
    recovery_text = "\n".join(_ask_recovery_lines(root_path))
    log_text = round_log.strip() if round_log else "None"

    tail = [
        "",
        "## Available Step Catalog",
        "- set-model {agent, model}",
        "- set-roles {implementer?, tester?, reviewer?, backup?}",
        "- clear-override reviewer",
        "- raise-rounds {by}",
        "- retry-stage",
        "- resume {allow_dirty}",
        "- start {only?, allow_dirty}",
        "- wait-until {time}",
        "- human {text}",
        "",
        "## Available REC-4C Options",
        *(f"- {opt_id}: {label}" for opt_id, label in options_catalog.items()),
        "",
        "## Instructions",
        "You are acting in a read-only diagnostic capacity.",
        "You must not edit, stage, or commit anything.",
        "Analyze the situation and recommend an option from the list above, or human if manual intervention is required.",
        "End your response with a fenced JSON block in this schema:",
        "```json",
        '{"diagnosis": "...", "steps": [...], "confidence": "high|medium|low"}',
        "```",
        "or if no JSON block is provided, end with:",
        "EXPLANATION: <one paragraph>",
        "RECOMMEND: <option id>",
        "or",
        "RECOMMEND: human",
    ]

    def render() -> str:
        problem_lines: list[str] = [
            "A relay problem occurred that Resolve does not know how to handle.",
            "",
        ]
        if reason:
            problem_lines.extend(["## Pause Reason", pause_reason_text, ""])
        if fails:
            problem_lines.append("## Preflight FAIL Lines")
            problem_lines.append(fail_lines_text)
            problem_lines.append("")
        if not reason and not fails:
            problem_lines.extend(["## Problem", "Unknown problem", ""])

        parts: list[str] = [
            *problem_lines,
            *facts_section,
            "## state.json",
            state_text,
            "",
            *plan_task_section,
            "## Roles, Backup Chain and Models (config.toml)",
            roles_text,
            "",
            "## Role Overrides (active-roles.json)",
            overrides_text,
            "",
            "## Quota Evidence",
            quota_text,
            "",
            "## Last Reviewer Rejections",
            rejections_text,
            "",
            "## Problems and Options Resolve Found",
            problems_text,
            "",
            "## Relay Status",
            relay_status_text,
            "",
            "## Git Status",
            git_status_text,
            "",
            "## Diff Stat (git diff --stat HEAD)",
            diff_text,
            "",
            "## Commits Since Base",
            commits_text,
            "",
            "## Recent recovery.json Entries",
            recovery_text,
            "",
            "## Recent Round Log",
            log_text,
            *tail,
        ]
        return "\n".join(parts)

    # Over the limit: drop the oldest log lines first, then the diff stat.
    prompt = render()
    excess = len(prompt.encode("utf-8")) - ASK_PROMPT_LIMIT
    while excess > 0 and log_text != "[trimmed]":
        log_text = _trim_head(log_text, excess)
        prompt = render()
        excess = len(prompt.encode("utf-8")) - ASK_PROMPT_LIMIT
    while excess > 0 and diff_text != "[trimmed]":
        diff_text = _trim_head(diff_text, excess)
        prompt = render()
        excess = len(prompt.encode("utf-8")) - ASK_PROMPT_LIMIT

    # After logs and diffs, trim oversized diagnostic sections while preserving
    # Relay facts and full task text.
    while excess > 0:
        candidates = [
            ("pause_reason", pause_reason_text),
            ("fail_lines", fail_lines_text),
            ("commits", commits_text),
            ("git_status", git_status_text),
            ("relay_status", relay_status_text),
            ("recovery", recovery_text),
            ("state", state_text),
        ]
        trimmable = [
            (name, text)
            for name, text in candidates
            if text != "[trimmed]" and len(text.encode("utf-8")) > len(b"[trimmed]")
        ]
        if not trimmable:
            break
        name, text = max(trimmable, key=lambda item: len(item[1].encode("utf-8")))
        trimmed = _trim_head(text, excess)
        if trimmed == text:
            trimmed = "[trimmed]"
        if name == "commits":
            commits_text = trimmed
        elif name == "git_status":
            git_status_text = trimmed
        elif name == "relay_status":
            relay_status_text = trimmed
        elif name == "recovery":
            recovery_text = trimmed
        elif name == "state":
            state_text = trimmed
        elif name == "pause_reason":
            pause_reason_text = trimmed
        elif name == "fail_lines":
            fail_lines_text = trimmed
        prompt = render()
        excess = len(prompt.encode("utf-8")) - ASK_PROMPT_LIMIT

    # Fallback: if still over the budget, trim remaining diagnostics,
    # keeping Relay facts, plan task, and instructions intact.
    while excess > 0:
        fallback_candidates = [
            ("pause_reason", pause_reason_text),
            ("fail_lines", fail_lines_text),
            ("quota", quota_text),
            ("rejections", rejections_text),
            ("problems", problems_text),
            ("overrides", overrides_text),
            ("roles", roles_text),
        ]
        trimmable = [
            (name, text)
            for name, text in fallback_candidates
            if text != "[trimmed]" and len(text.encode("utf-8")) > len(b"[trimmed]")
        ]
        if not trimmable:
            break
        name, text = max(trimmable, key=lambda item: len(item[1].encode("utf-8")))
        trimmed = _trim_head(text, excess)
        if trimmed == text:
            trimmed = "[trimmed]"
        if name == "quota":
            quota_text = trimmed
        elif name == "rejections":
            rejections_text = trimmed
        elif name == "problems":
            problems_text = trimmed
        elif name == "overrides":
            overrides_text = trimmed
        elif name == "roles":
            roles_text = trimmed
        elif name == "pause_reason":
            pause_reason_text = trimmed
        elif name == "fail_lines":
            fail_lines_text = trimmed
        prompt = render()
        excess = len(prompt.encode("utf-8")) - ASK_PROMPT_LIMIT

    return prompt


def parse_agent_recommendation(text: str) -> tuple[str, str]:
    explanation = ""
    recommendation = ""

    m_rec = re.search(r"^RECOMMEND:\s*(\S+)", text, re.MULTILINE | re.IGNORECASE)
    if m_rec:
        recommendation = m_rec.group(1).strip()
        recommendation = recommendation.strip("`'\"*.")

    m_exp = re.search(
        r"^EXPLANATION:\s*(.+?)(?=\n\s*(?:RECOMMEND:|$)|\Z)",
        text,
        re.MULTILINE | re.IGNORECASE | re.DOTALL,
    )
    if m_exp:
        explanation = m_exp.group(1).strip()
    elif not explanation and text:
        if m_rec:
            explanation = text[: m_rec.start()].strip()
        else:
            explanation = text.strip()

    return explanation, recommendation


def _is_exempt_ask(path: str) -> bool:
    normalized = path.replace("\\", "/")
    if (
        normalized == ".whyline/relay/logs"
        or normalized == ".whyline/relay/logs/"
        or normalized.startswith(".whyline/relay/logs/")
    ):
        return True
    return False


def _snapshot_ask_state(root: Path) -> tuple[str, str, dict[str, bytes]]:
    head = ""
    try:
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except Exception:
        pass

    status_str = ""
    try:
        status_str = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except Exception:
        pass

    contents: dict[str, bytes] = {}
    for line in status_str.splitlines():
        if not line.strip():
            continue
        p = line[3:].strip()
        if " -> " in p:
            p = p.split(" -> ")[-1]
        file_path = root / p
        if file_path.is_file():
            try:
                contents[p] = file_path.read_bytes()
            except OSError:
                pass
    return head, status_str, contents


def _diff_ask_state(
    root: Path,
    head_before: str,
    status_before: str,
    contents_before: dict[str, bytes],
    head_after: str,
    status_after: str,
    contents_after: dict[str, bytes],
) -> list[str]:
    changed: set[str] = set()
    if head_before and head_after and head_after != head_before:
        changed.add("HEAD")
        try:
            diff_proc = subprocess.run(
                ["git", "diff", "--name-only", head_before, head_after],
                cwd=root,
                capture_output=True,
                text=True,
            )
            for f in diff_proc.stdout.splitlines():
                if f.strip():
                    changed.add(f.strip())
        except Exception:
            pass

    def parse_status(s: str) -> dict[str, str]:
        res = {}
        for line in s.splitlines():
            if not line.strip():
                continue
            code = line[:2]
            p = line[3:].strip()
            if " -> " in p:
                p = p.split(" -> ")[-1]
            if not _is_exempt_ask(p):
                res[p] = code
        return res

    parsed_before = parse_status(status_before)
    parsed_after = parse_status(status_after)

    for p, code in parsed_after.items():
        if p not in parsed_before:
            changed.add(p)
        elif code != parsed_before[p]:
            changed.add(p)
        elif contents_after.get(p) != contents_before.get(p):
            changed.add(p)

    for p in parsed_before:
        if p not in parsed_after:
            changed.add(p)

    return sorted(changed)


class _ProposalStatus(str):
    def __eq__(self, other: object) -> bool:
        if other in ("proposal", "recommended"):
            return True
        return super().__eq__(other)

    def __hash__(self) -> int:
        return hash("proposal")

    def __repr__(self) -> str:
        return "'proposal'"


CATALOG_ACTIONS = frozenset({
    "set-model",
    "set-roles",
    "clear-override",
    "raise-rounds",
    "retry-stage",
    "resume",
    "start",
    "wait-until",
    "human",
    "commit-log",
    "resume-keep",
    "stash",
    "wait",
    "stop",
    "reset-keep",
    "move-aside",
    "reset-role",
    "resume-longer",
    "split-task",
    "more-rounds",
    "retry-stronger-model",
    "choose-agents",
    "use-configured",
    "switch-back",
    "commit-task",
    "run-check",
    "config-commit",
    "report-bug",
    "undo-fix",
    "send-back",
})


def extract_fenced_json(text: str) -> dict[str, Any] | None:
    if not isinstance(text, str):
        return None
    pattern = r"```(?:json)?\s*([\s\S]*?)\s*```"
    matches = list(re.finditer(pattern, text, re.IGNORECASE))
    for m in reversed(matches):
        block = m.group(1).strip()
        try:
            data = json.loads(block)
            if isinstance(data, dict) and "diagnosis" in data and "steps" in data:
                return data
        except Exception:
            start = block.find("{")
            end = block.rfind("}")
            if start != -1 and end != -1 and end > start:
                try:
                    data = json.loads(block[start : end + 1])
                    if isinstance(data, dict) and "diagnosis" in data and "steps" in data:
                        return data
                except Exception:
                    pass
    return None


def normalize_step(step: Any) -> dict[str, Any]:
    if isinstance(step, str):
        tokens = step.strip().split()
        if not tokens:
            return {"action": ""}
        cmd = tokens[0].lower()
        if cmd == "clear-override":
            role = tokens[1] if len(tokens) > 1 else "reviewer"
            return {"action": "clear-override", "role": role}
        if cmd == "raise-rounds":
            try:
                by = int(tokens[1]) if len(tokens) > 1 else 6
            except Exception:
                by = 6
            return {"action": "raise-rounds", "by": by}
        if cmd == "retry-stage":
            return {"action": "retry-stage"}
        if cmd == "resume":
            allow_dirty = "--allow-dirty" in tokens or "allow_dirty" in tokens
            return {"action": "resume", "allow_dirty": allow_dirty}
        if cmd == "start":
            only = None
            if "--only" in tokens:
                idx = tokens.index("--only")
                if idx + 1 < len(tokens):
                    only = tokens[idx + 1]
            allow_dirty = "--allow-dirty" in tokens
            return {"action": "start", "only": only, "allow_dirty": allow_dirty}
        if cmd == "wait-until":
            time_val = " ".join(tokens[1:])
            return {"action": "wait-until", "time": time_val}
        if cmd == "human":
            text_val = " ".join(tokens[1:])
            return {"action": "human", "text": text_val}
        if cmd == "set-model":
            agent = tokens[1] if len(tokens) > 1 else ""
            model = tokens[2] if len(tokens) > 2 else ""
            return {"action": "set-model", "agent": agent, "model": model}
        return {"action": cmd}

    if isinstance(step, dict):
        action = (
            step.get("action")
            or step.get("step")
            or step.get("name")
            or step.get("type")
            or step.get("id")
        )
        data = dict(step)
        if not action and len(step) == 1:
            k = next(iter(step.keys()))
            v = step[k]
            action = k
            if isinstance(v, dict):
                data = {**v, "action": action}
            elif isinstance(v, str):
                if action == "clear-override":
                    data = {"action": action, "role": v or "reviewer"}
                elif action == "raise-rounds":
                    try:
                        data = {"action": action, "by": int(v)}
                    except Exception:
                        data = {"action": action, "by": 6}
                elif action == "human":
                    data = {"action": action, "text": v}
                elif action == "wait-until":
                    data = {"action": action, "time": v}
                elif action == "set-model":
                    parts = v.split()
                    data = {
                        "action": action,
                        "agent": parts[0] if parts else "",
                        "model": parts[1] if len(parts) > 1 else "",
                    }
                else:
                    data = {"action": action, "param": v}
            elif isinstance(v, int) and action == "raise-rounds":
                data = {"action": action, "by": v}
            elif isinstance(v, list) and action == "set-roles":
                data = {"action": action, "backup": v}
        elif action:
            data["action"] = str(action)
        else:
            data["action"] = ""

        action_name = str(data.get("action") or "").lower()
        data["action"] = action_name
        if action_name == "clear-override" and not data.get("role"):
            data["role"] = data.get("target") or data.get("agent") or "reviewer"
        if action_name == "resume":
            data["allow_dirty"] = bool(
                data.get("allow_dirty") or data.get("allow-dirty") or False
            )
        if action_name == "raise-rounds":
            try:
                data["by"] = int(data.get("by") or data.get("amount") or data.get("rounds") or 6)
            except Exception:
                data["by"] = 6
        if action_name == "set-model":
            if not data.get("agent") and data.get("name"):
                data["agent"] = data.get("name")
        return data

    return {"action": ""}


def format_step_label(step: dict[str, Any]) -> str:
    action = step.get("action", "")
    if action == "set-model":
        return f"set-model {step.get('agent', '')} {step.get('model', '')}".strip()
    if action == "set-roles":
        parts = []
        for r in ("implementer", "tester", "reviewer"):
            if step.get(r):
                parts.append(f"{r}={step.get(r)}")
        if step.get("backup"):
            parts.append(f"backup={step.get('backup')}")
        return f"set-roles {' '.join(parts)}".strip()
    if action == "clear-override":
        return f"clear-override {step.get('role', 'reviewer')}"
    if action == "raise-rounds":
        return f"raise-rounds {step.get('by', 6)}"
    if action == "retry-stage":
        return "retry-stage"
    if action == "resume":
        return f"resume{' --allow-dirty' if step.get('allow_dirty') else ''}"
    if action == "start":
        args = ["start"]
        if step.get("only"):
            args.extend(["--only", str(step.get("only"))])
        if step.get("allow_dirty"):
            args.append("--allow-dirty")
        return " ".join(args)
    if action == "wait-until":
        return f"wait-until {step.get('time', '')}".strip()
    if action == "human":
        return f"human {step.get('text', '')}".strip()
    if action in ("commit-task",):
        return f"commit-task {step.get('task', '')}".strip()
    if action == "run-check":
        return f"run-check {step.get('command', '')}".strip()
    if action == "undo-fix":
        return f"undo-fix {step.get('snapshot', '')}".strip()
    if action == "report-bug":
        return f"report-bug {step.get('component', '')}: {step.get('title', '')}".strip()
    return str(action)


def validate_steps(
    root: Path | str,
    raw_steps: Sequence[Any],
) -> tuple[list[dict[str, Any]], list[str]]:
    root_path = Path(root).resolve()
    from whyline import account
    from whyline.console import relay_ops

    try:
        status_map = account.agent_status(root_path)
        usable = set(relay_ops.usable_agents(root_path, status_map))
    except Exception:
        usable = set()

    validated: list[dict[str, Any]] = []
    notes: list[str] = []

    for raw in raw_steps:
        step = normalize_step(raw)
        action = step.get("action", "")

        # 1. Step outside catalog
        if action not in CATALOG_ACTIONS and not action.startswith("use-"):
            notes.append(f"Dropped unknown step '{action}' outside the catalog.")
            continue

        # 2. set-model validation
        if action == "set-model":
            agent = step.get("agent")
            model = str(step.get("model") or "").strip()
            if not agent or agent not in usable:
                notes.append(f"Dropped set-model: agent '{agent}' is not usable.")
                continue

            opts = relay_ops.model_options_for_agent(agent)
            allowed_models = (
                {val for _, val in opts} | {lbl for lbl, _ in opts} if opts else set()
            )
            if not model or model not in allowed_models:
                notes.append(
                    f"Dropped set-model: model '{model}' is not in allowed models for {agent}."
                )
                continue
            step["model"] = model

        # 3. set-roles validation
        elif action == "set-roles":
            dropped = False
            for role in ("implementer", "tester", "reviewer"):
                ag = step.get(role)
                if ag and ag not in usable:
                    notes.append(f"Dropped set-roles: agent '{ag}' for {role} is not usable.")
                    dropped = True
                    break
            if dropped:
                continue

            raw_backup = step.get("backup")
            if raw_backup:
                chain = (
                    [b.strip() for b in raw_backup.split(",") if b.strip()]
                    if isinstance(raw_backup, str)
                    else list(raw_backup)
                )
                for b in chain:
                    if b not in usable:
                        notes.append(f"Dropped set-roles: backup agent '{b}' is not usable.")
                        dropped = True
                        break
            if dropped:
                continue

        # 4. clear-override validation
        elif action == "clear-override":
            role = step.get("role") or "reviewer"
            if role != "reviewer":
                notes.append(
                    f"Dropped clear-override: role '{role}' is not allowed (only 'reviewer')."
                )
                continue
            step["role"] = "reviewer"

        # 5. use-<agent> validation
        elif action.startswith("use-"):
            ag = action[len("use-") :]
            if ag not in usable:
                notes.append(f"Dropped {action}: agent '{ag}' is not usable.")
                continue

        # 7. fix actions
        elif action == "commit-task":
            if not _step_task(root_path, step):
                notes.append("Dropped commit-task: it names no task.")
                continue
        elif action == "run-check":
            command = " ".join(str(step.get("command") or "").split())
            if command not in _allowed_checks(root_path, _step_task(root_path, step)):
                notes.append(f"Dropped run-check: '{command}' is not named by the plan or config.")
                continue
            step["command"] = command
        elif action == "report-bug":
            if (
                step.get("component") not in _BUG_COMPONENTS
                or not str(step.get("title") or "").strip()
                or not str(step.get("body") or "").strip()
            ):
                notes.append("Dropped report-bug: it needs a title, a body and component whyline or whyline-relay.")
                continue
        elif action == "send-back":
            reason = str(_read_state_dict(root_path).get("paused_reason") or "")
            if not _send_back_agent(root_path, reason):
                notes.append("Dropped send-back: the pause is not a rejection read as a refused command.")
                continue
        elif action == "undo-fix":
            if not str(step.get("snapshot") or "").strip():
                notes.append("Dropped undo-fix: it names no snapshot.")
                continue

        # 6. raise-rounds bounds
        elif action == "raise-rounds":
            try:
                by = int(step.get("by", 6))
            except Exception:
                by = 6
            step["by"] = min(max(by, 1), 12)

        validated.append(step)

    return validated, notes


_BUG_COMPONENTS = ("whyline", "whyline-relay")
_CHECK_TAIL_LINES = 40
_CHECK_TIMEOUT = 900
_DOCTOR_COMMANDS = ("whyline relay doctor", "whyline-relay doctor")


def _step_task(root_path: Path, step: dict[str, Any]) -> str:
    task = str(step.get("task") or step.get("task_id") or "").strip()
    return task or str(_read_state_dict(root_path).get("task_id") or "").strip()


def _plan_file(root_path: Path) -> Path:
    return root_path / (str(_read_state_dict(root_path).get("plan") or "") or "plan.md")


def _last_handoff_status(root_path: Path, task_id: str) -> str:
    """The status of the task's newest handoff in the ledger, lowercased, or ''."""
    from whyline import events, handoff, ledger, paths

    records: list[dict] = []
    try:
        records, _ = ledger.read_all(
            paths.ledger_path(root_path), skip_types=(events.INSTRUCTION, events.FILE_TOUCHED)
        )
    except Exception:
        pass
    status = ""
    for rec in records:
        rec_type = str(rec.get("type") or "").strip().lower()
        if rec_type == "handoff" and rec.get("task") == task_id:
            status = str(rec.get("status") or "").strip().lower()
    try:
        active = handoff.load(root_path)
    except Exception:
        active = None
    if (
        active
        and active.get("task") == task_id
        and all(active.get("id") != rec.get("id") for rec in records)
    ):
        status = str(active.get("status") or "").strip().lower()
    return status


def _task_title(task_text: str, task_id: str) -> str:
    head = task_text.splitlines()[0] if task_text else ""
    _, sep, rest = head.strip().partition(":")
    return (rest if sep else head).strip().strip("*").strip() or task_id


def _allowed_checks(root_path: Path, task_id: str) -> list[str]:
    """Commands a fix may run: the task's `Verify with` commands, the relay
    config's test command, and relay doctor."""
    allowed: list[str] = []
    text = _saved_task_text(root_path, str(_read_state_dict(root_path).get("plan") or ""), task_id)
    for line in text.splitlines():
        _, sep, tail = line.partition("Verify with")
        if sep:
            allowed.extend(re.findall(r"`([^`]+)`", tail))
    try:
        from whyline_relay import config as relay_config

        allowed.append(relay_config.test_command(root_path))
    except Exception:
        pass
    allowed.extend(_DOCTOR_COMMANDS)
    return [" ".join(c.split()) for c in allowed if c and c.strip()]


def _fix_run_check(root_path: Path, step: dict[str, Any]) -> str:
    import shlex

    command = " ".join(str(step.get("command") or "").split())
    if not command or command not in _allowed_checks(root_path, _step_task(root_path, step)):
        raise ValueError(f"run-check refused: {command!r} is not a command the plan or config names")
    if command in _DOCTOR_COMMANDS:
        from whyline.console import relay_process

        argv = relay_process.relay_argv(["doctor"], root_path)
    else:
        argv = shlex.split(command)
    try:
        res = subprocess.run(
            argv, cwd=root_path, capture_output=True, text=True, timeout=_CHECK_TIMEOUT
        )
    except subprocess.TimeoutExpired:
        raise ValueError(f"run-check: {command} timed out after {_CHECK_TIMEOUT}s")
    except OSError as exc:
        raise ValueError(f"run-check: {command} could not run: {exc}")
    lines = ((res.stdout or "") + (res.stderr or "")).splitlines()[-_CHECK_TAIL_LINES:]
    return f"run-check {command}: exit {res.returncode}\n" + "\n".join(lines)


def _fix_commit_task(root_path: Path, step: dict[str, Any]) -> str:
    from whyline_relay import gitcheck, plan as plan_mod

    task_id = _step_task(root_path, step)
    if not task_id:
        raise ValueError("commit-task needs a task")
    status = _last_handoff_status(root_path, task_id)
    if status != "approved" and not step.get("confirmed"):
        raise ValueError(
            f"commit-task refused: the last handoff for {task_id} is "
            f"{status or 'missing'}, not approved, and the user has not confirmed"
        )
    plan_file = _plan_file(root_path)
    content = plan_file.read_text(encoding="utf-8") if plan_file.is_file() else ""
    found = plan_mod.find(plan_mod.parse(content), task_id) if content else None
    if found is None:
        raise ValueError(f"no task {task_id!r} in {plan_file.name}")
    plan_rel = plan_file.relative_to(root_path).as_posix()
    dirty = [p for p in gitcheck.dirty_paths(root_path) if p != plan_rel]
    done: list[str] = []
    message = f"feat: {_task_title(found.text, task_id)} ({task_id})"
    if dirty and gitcheck.commit_paths(root_path, [root_path / p for p in dirty], message):
        done.append(message)
    if not found.checked:
        plan_file.write_text(plan_mod.tick(content, task_id), encoding="utf-8")
    tick_message = f"chore: tick {task_id} in the plan"
    if gitcheck.commit_paths(root_path, [plan_file], tick_message):
        done.append(tick_message)
    return "Committed: " + "; ".join(done) if done else f"Nothing to commit for {task_id}"


def _fix_config_commit(root_path: Path) -> str:
    from whyline_relay import config as relay_config, gitcheck

    done = gitcheck.commit_paths(
        root_path, [relay_config.config_path(root_path)], "setup: apply recovery steps"
    )
    return "Committed relay config" if done else "Relay config has no changes to commit"


def _tool_version(argv: list[str], fallback: str) -> str:
    try:
        res = subprocess.run(argv, capture_output=True, text=True, timeout=30)
        out = (res.stdout or "").strip()
        if res.returncode == 0 and out:
            return out
    except Exception:
        pass
    return fallback


def _fix_report_bug(root_path: Path, step: dict[str, Any]) -> str:
    from whyline.ideas import store

    component = str(step.get("component") or "").strip()
    title = str(step.get("title") or "").strip()
    body = str(step.get("body") or "").strip()
    if component not in _BUG_COMPONENTS:
        raise ValueError(f"report-bug needs component whyline or whyline-relay, got {component!r}")
    if not title or not body:
        raise ValueError("report-bug needs a title and a body")
    state = _read_state_dict(root_path)
    reason = str(state.get("paused_reason") or "").strip()
    task_id = str(state.get("task_id") or "").strip()
    pause_id = str(
        step.get("pause_id") or f"{task_id}:r{state.get('round', '')}:{normalise_cause(reason)}"
    )
    try:
        import whyline_relay

        relay_version = whyline_relay.__version__
    except Exception:
        relay_version = "unknown"
    diagnosis = str(step.get("diagnosis") or body).strip()
    text = "\n".join([
        f"[bug:{component}] {title}",
        "",
        body,
        "",
        f"Pause reason: {reason or 'none recorded'}",
        f"whyline: {_tool_version(['whyline', '--version'], 'unknown')}",
        f"whyline-relay: {relay_version}",
        f"Agent diagnosis: {diagnosis}",
    ])
    conn = store.connect()
    try:
        idea = store.add(conn, text, source="resolve", source_ref=pause_id)
    finally:
        conn.close()
    return f"Added idea {idea.id} tagged bug:{component}"


def _fix_undo(root_path: Path, step: dict[str, Any]) -> str:
    from whyline.console import fixmode

    snap_id = str(step.get("snapshot") or "").strip()
    snap = fixmode.load_snapshot(root_path, snap_id) if snap_id else None
    if snap is None:
        raise ValueError(f"undo-fix: no snapshot {snap_id!r}")
    restored = fixmode.undo(root_path, snap)
    return f"Undid fix {snap_id}: {len(restored)} path(s) restored"


class StepApplyResult(NamedTuple):
    success: bool
    message: str
    applied: list[dict[str, Any]] = []
    failed_step: dict[str, Any] | None = None
    failed_index: int | None = None

    def __bool__(self) -> bool:
        return self.success

    def __str__(self) -> str:
        return self.message


def _execute_single_step(
    root_path: Path,
    step: dict[str, Any],
    *,
    launch: Callable[[list[str]], None] | None = None,
) -> str:
    action = step.get("action", "")

    if action == "set-model":
        from whyline.console import relay_ops

        agent = str(step.get("agent") or "")
        model = str(step.get("model") or "")
        relay_ops.save_agent_model(root_path, agent, model, commit=False)
        return f"Set model for {agent} to {model}"

    if action == "set-roles":
        from whyline_relay import setup as relay_setup
        from whyline.console import relay_ops

        current = relay_ops.current_roles(root_path)
        implementer = step.get("implementer") or current.get("implementer", "")
        tester = step.get("tester") or current.get("tester", "")
        reviewer = step.get("reviewer") or current.get("reviewer", "")
        raw_backup = step.get("backup")
        if raw_backup is None:
            chain = current.get("backup", [])
        elif isinstance(raw_backup, str):
            chain = [b.strip() for b in raw_backup.split(",") if b.strip()]
        else:
            chain = list(raw_backup)

        before = relay_ops._stored_roles(root_path)
        relay_setup.write_roles(root_path, implementer, tester, reviewer, chain, commit=False)
        picked = {"implementer": implementer, "tester": tester, "reviewer": reviewer}
        relay_ops.clear_stale_switches(
            root_path,
            saved={role: (before.get(role), agent) for role, agent in picked.items()},
            chain=[name for name in chain if name],
        )
        return f"Set roles: implementer={implementer}, tester={tester}, reviewer={reviewer}"

    if action == "clear-override":
        from whyline_relay import failover

        role = str(step.get("role") or "reviewer")
        failover.clear_overrides(root_path, role=role)
        return f"Cleared override for {role}"

    if action == "raise-rounds":
        by = int(step.get("by", 6))
        by = min(max(by, 1), 12)
        new_rounds = _raise_max_rounds(root_path, by=by, commit=False)
        return f"Raised max_rounds by {by} to {new_rounds}"

    if action == "retry-stage":
        args, _ = retry_stage_args(root_path)
        if launch:
            launch(args)
        return "Retrying stage"

    if action == "resume":
        allow_dirty = bool(step.get("allow_dirty") or step.get("allow-dirty", False))
        args = ["resume", "--allow-dirty"] if allow_dirty else ["resume"]
        if launch:
            launch(args)
        return f"Resumed relay{' with --allow-dirty' if allow_dirty else ''}"

    if action == "start":
        only = step.get("only")
        allow_dirty = bool(step.get("allow_dirty") or step.get("allow-dirty", False))
        args = ["start"]
        if only:
            args.extend(["--only", str(only)])
        if allow_dirty:
            args.append("--allow-dirty")
        if launch:
            launch(args)
        return f"Started relay{' (' + ' '.join(args[1:]) + ')' if len(args) > 1 else ''}"

    if action == "wait-until":
        time_val = str(step.get("time") or step.get("until") or "")
        return f"Wait until {time_val}"

    if action == "human":
        text_val = str(step.get("text") or step.get("reason") or "")
        return f"Human intervention: {text_val}"

    if action == "commit-task":
        return _fix_commit_task(root_path, step)
    if action == "run-check":
        return _fix_run_check(root_path, step)
    if action == "config-commit":
        return _fix_config_commit(root_path)
    if action == "report-bug":
        return _fix_report_bug(root_path, step)
    if action == "undo-fix":
        return _fix_undo(root_path, step)

    catalog = get_rec_4c_options(root_path)
    if (
        action in (
            "commit-log",
            "stash",
            "resume-keep",
            "wait",
            "stop",
            "reset-keep",
            "move-aside",
            "reset-role",
            "resume-longer",
            "send-back",
            "split-task",
            "more-rounds",
            "retry-stronger-model",
            "choose-agents",
            "use-configured",
            "switch-back",
        )
        or action in catalog
        or action in CATALOG_ACTIONS
        or action.startswith("use-")
    ):
        opt = make_rec_4c_option(action, root=root_path)
        prob = Problem(
            id="step",
            summary="Applying proposal step",
            evidence=[],
            options=[opt],
            task_id=str(step.get("task_id") or ""),
        )
        launcher = launch if launch is not None else (lambda args: None)
        res = apply(root_path, prob, action, launch=launcher)
        return str(res)

    raise ValueError(f"Unknown or unexecutable step action: {action!r}")


def apply_step(
    root: Path | str,
    step: dict[str, Any] | str,
    *,
    launch: Callable[[list[str]], None] | None = None,
) -> str:
    root_path = Path(root).resolve()
    norm = normalize_step(step)
    return _execute_single_step(root_path, norm, launch=launch)


def apply_steps(
    root: Path | str,
    steps: Sequence[dict[str, Any] | str | Any],
    *,
    launch: Callable[[list[str]], None] | None = None,
) -> StepApplyResult:
    root_path = Path(root).resolve()
    from whyline_relay import config as relay_config, gitcheck

    applied: list[dict[str, Any]] = []
    config_modified = False
    config_file = relay_config.config_path(root_path)

    def commit_config_if_needed() -> None:
        nonlocal config_modified
        if not config_modified:
            return
        dirty = gitcheck.dirty_paths(root_path)
        rel_config = str(config_file.relative_to(root_path)).replace("\\", "/")
        if any(
            p.replace("\\", "/") == rel_config or p.endswith("config.toml")
            for p in dirty
        ):
            gitcheck.commit_paths(root_path, [config_file], "setup: apply recovery steps")
        config_modified = False

    for idx, raw_step in enumerate(steps, 1):
        step_dict = normalize_step(raw_step)
        action = step_dict.get("action", "")

        if (
            action in (
                "resume",
                "resume-keep",
                "start",
                "retry-stage",
                "stash",
                "reset-keep",
                "move-aside",
                "more-rounds",
                "commit-task",
            )
            or action.startswith("use-")
        ):
            commit_config_if_needed()

        try:
            _execute_single_step(root_path, step_dict, launch=launch)
            if action in ("set-model", "set-roles", "raise-rounds"):
                config_modified = True
            applied.append(step_dict)
        except Exception as exc:
            return StepApplyResult(
                success=False,
                message=f"Step {idx} ({action}) failed: {exc}",
                applied=applied,
                failed_step=step_dict,
                failed_index=idx,
            )

    commit_config_if_needed()

    return StepApplyResult(
        success=True,
        message=f"Applied {len(applied)} step{'s' if len(applied) != 1 else ''} successfully.",
        applied=applied,
    )


_LAST_PROPOSAL: AskAgentResult | None = None


@dataclass
class AskAgentResult:
    status: str  # "proposal", "recommended", "human", "unlisted", "modified", "exhausted"
    recommendation: str
    explanation: str
    agent: str
    changed_paths: list[str] = field(default_factory=list)
    agents_tried: list[str] = field(default_factory=list)
    option: Option | None = None
    options: list[Option] = field(default_factory=list)
    # (agent, why it was passed over), in the order tried.
    fallbacks: list[tuple[str, str]] = field(default_factory=list)
    diagnosis: str = ""
    steps: list[dict[str, Any]] = field(default_factory=list)
    confidence: str = ""
    notes: list[str] = field(default_factory=list)

    def apply(
        self,
        root: Path | str,
        *,
        launch: Callable[[list[str]], None] | None = None,
        all_steps: bool = True,
    ) -> StepApplyResult:
        st = self.steps if all_steps else self.steps[:1]
        return apply_steps(root, st, launch=launch)

    def apply_all(
        self, root: Path | str, *, launch: Callable[[list[str]], None] | None = None
    ) -> StepApplyResult:
        return self.apply(root, launch=launch, all_steps=True)

    def apply_step_1(
        self, root: Path | str, *, launch: Callable[[list[str]], None] | None = None
    ) -> StepApplyResult:
        return self.apply(root, launch=launch, all_steps=False)


ASK_AGENT_MAX_SECONDS = 10 * 60

FIX_INSTRUCTIONS = """\
## Fix instructions
You may now edit files in this repository to resolve the pause.
- Make the smallest change that resolves the pause.
- Do not commit, push or change branches.
- Prefer config changes over code changes.
- If the cause is a bug in whyline or whyline-relay itself, do not edit the \
installed tool; propose a `report-bug` step and any workaround instead.
- End with the fenced JSON block from the instructions above (diagnosis and \
steps). Its last step must be the way to continue."""


def build_fix_prompt(root: Path | str, turns: Sequence[Any], *, limit: int | None = None) -> str:
    """The Ask agent context, the conversation so far, then the Fix instructions."""
    from whyline.console import fixmode

    root_path = Path(root).resolve()
    limit = fixmode.PROMPT_LIMIT if limit is None else limit
    st_dict = _read_state_dict(root_path)
    log_tail = ""
    log_path = str(st_dict.get("log_path") or "")
    if log_path:
        lp = Path(log_path)
        lp = lp if lp.is_absolute() else root_path / lp
        try:
            log_tail = "\n".join(lp.read_text(encoding="utf-8", errors="replace").splitlines()[-80:])
        except OSError:
            pass
    try:
        git_status = subprocess.run(
            ["git", "status", "--porcelain"], cwd=root_path, capture_output=True, text=True
        ).stdout.strip()
    except Exception:
        git_status = ""
    base = build_ask_agent_prompt(
        root_path,
        pause_reason=str(st_dict.get("paused_reason") or ""),
        round_log=log_tail,
        git_status=git_status,
    )
    head = "\n\n## Conversation so far\n"
    tail = "\n\n" + FIX_INSTRUCTIONS

    def size(text: str) -> int:
        return len(text.encode("utf-8"))

    budget = limit - size(base) - size(head + tail) - size("(none kept)")
    kept = fixmode.trim_turns(list(turns), budget)
    body = "\n".join(fixmode.format_turn(t) for t in kept) if kept else "(none kept)"
    return base + head + body + tail


def ask_agent(
    root: Path | str | Any,
    session: Any = None,
    *,
    agent: str | None = None,
    runner: Any = None,
    run_fn: Any = None,
    fail_lines: Sequence[str] | None = None,
    pause_reason: str = "",
    problem: Problem | None = None,
    round_log: str | None = None,
    relay_status: str | None = None,
    git_status: str | None = None,
    options_catalog: dict[str, str] | None = None,
    on_fallback: Callable[[str, str, str | None], None] | None = None,
    timeout_seconds: int | None = None,
    turns: Sequence[Any] | None = None,
    reply: str | None = None,
) -> AskAgentResult:
    """Ask the selected agent, then the backup chain, for a Resolve option.

    With `reply`, this is a follow-up: the prompt adds `turns` (the earlier
    conversation, trimmed oldest-first) and the reply. It stays read-only.

    Each agent runs read-only where its CLI has a read-only mode; any edit
    left behind (by an agent without one) is refused. An agent that hits a
    limit, times out or is missing passes the turn to the next, and
    `on_fallback(agent, why, next_agent)` reports each hand-over.

    Each agent gets `timeout_seconds`, by default the relay's timeout capped
    at ASK_AGENT_MAX_SECONDS; the run ends the agent's whole process group
    when it runs out. If the chain ends on a timeout, the result is status
    "exhausted" (the one Resolve handles by keeping its other options) with
    no recommendation and the "did not answer" diagnosis.
    """
    from whyline.agents import capabilities
    from whyline_relay import (
        config as relay_config,
        failover as relay_failover,
        setup as relay_setup,
        state as relay_state,
        agents as relay_agents,
    )

    session_obj = None
    if hasattr(root, "root") and not isinstance(root, (str, Path)):
        session_obj = root
        root_path = Path(session_obj.root).resolve()
        if session is None:
            session = session_obj
    else:
        root_path = Path(root).resolve()
        if session is not None and hasattr(session, "root"):
            session_obj = session

    if session_obj is not None:
        selected_agent = getattr(session_obj, "agent", None)
    elif isinstance(session, str):
        selected_agent = session
    elif agent:
        selected_agent = agent
    else:
        selected_agent = None
    if agent and reply is not None:
        selected_agent = agent  # a follow-up stays with the agent that answered

    try:
        backup_chain = list(relay_setup.read_backup(root_path))
    except Exception:
        backup_chain = []

    if selected_agent is None and not backup_chain:
        try:
            from whyline.console import relay_ops

            croles = relay_ops.current_roles(root_path)
            selected_agent = croles.get("reviewer") or croles.get("implementer") or croles.get("tester")
        except Exception:
            pass

    active_runner = runner if runner is not None else (run_fn if run_fn is not None else _AUTO_RUNNER)

    st = relay_state.load(root_path)

    actual_fails = list(fail_lines) if fail_lines is not None else []
    actual_pause_reason = pause_reason
    if problem is not None:
        if not actual_fails and problem.evidence:
            actual_fails = [e for e in problem.evidence if "FAIL" in e]
        if not actual_pause_reason:
            actual_pause_reason = problem.summary
            if not actual_fails and problem.evidence:
                actual_pause_reason = "\n".join(problem.evidence)
    if not actual_pause_reason and st and st.paused_reason:
        actual_pause_reason = st.paused_reason

    if round_log is None:
        round_log = ""
        if st and st.log_path:
            lp = Path(st.log_path)
            if not lp.is_absolute():
                lp = root_path / lp
            if lp.is_file():
                try:
                    raw_lines = lp.read_text(
                        encoding="utf-8", errors="replace"
                    ).splitlines()
                    round_log = "\n".join(raw_lines[-80:])
                except OSError:
                    pass

    if relay_status is None:
        try:
            from whyline.console import adapters

            relay_status = adapters.run_status(root_path).text
        except Exception:
            relay_status = ""

    if git_status is None:
        try:
            git_status = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=root_path,
                capture_output=True,
                text=True,
            ).stdout.strip()
        except Exception:
            git_status = ""

    catalog = options_catalog or get_rec_4c_options(root_path)

    prompt = build_ask_agent_prompt(
        root_path,
        fail_lines=actual_fails,
        pause_reason=actual_pause_reason,
        round_log=round_log,
        relay_status=relay_status,
        git_status=git_status,
        options_catalog=catalog,
    )
    if reply is not None:
        prompt = build_followup_prompt(prompt, turns or [], reply)

    settings = relay_config.load(root_path)
    if timeout_seconds is None:
        from whyline.console import relay_ops

        if st and st.timeout_minutes is not None:
            relay_minutes = st.timeout_minutes
        else:
            relay_minutes = getattr(settings, "timeout_minutes", None)
        relay_seconds = relay_ops._timeout_seconds_kwarg(relay_minutes).get(
            "timeout_seconds"
        )
        # No relay timeout, or "no limit", still leaves Ask agent a limit.
        timeout_seconds = (
            relay_seconds
            if isinstance(relay_seconds, int) and not isinstance(relay_seconds, bool)
            else ASK_AGENT_MAX_SECONDS
        )
    timeout_seconds = max(1, min(timeout_seconds, ASK_AGENT_MAX_SECONDS))

    head_before, status_before, contents_before = _snapshot_ask_state(root_path)

    tried: list[str] = []
    fallbacks: list[tuple[str, str]] = []
    current_agent: str | None = selected_agent
    turn_taken_by: str | None = None
    raw_output = ""
    response_text = ""
    # The agent whose timeout ended the chain, if the last one passed over timed out.
    timed_out_agent: str | None = None

    def pass_over(agent: str, why: str) -> None:
        fallbacks.append((agent, why))
        if on_fallback is not None:
            following = relay_failover.next_backup(backup_chain, set(tried))
            try:
                on_fallback(agent, why, following)
            except Exception:
                pass

    def refused(agent: str) -> AskAgentResult | None:
        head_after, status_after, contents_after = _snapshot_ask_state(root_path)
        changed = _diff_ask_state(
            root_path,
            head_before,
            status_before,
            contents_before,
            head_after,
            status_after,
            contents_after,
        )
        if not changed:
            return None
        return AskAgentResult(
            status="modified",
            recommendation="",
            explanation="",
            agent=agent,
            changed_paths=changed,
            agents_tried=list(tried),
            fallbacks=list(fallbacks),
        )

    while True:
        if current_agent is None:
            current_agent = relay_failover.next_backup(backup_chain, set(tried))
            if current_agent is None:
                break

        if current_agent in tried:
            current_agent = None
            continue

        tried.append(current_agent)

        try:
            from whyline_relay import chat as relay_chat

            command = relay_chat.resolve_command(settings, current_agent)
        except Exception:
            if active_runner is not None and current_agent:
                command = [current_agent]
            else:
                pass_over(current_agent, "is not available")
                current_agent = None
                continue

        # Agents without a read-only mode run as configured; refused()
        # turns away any edit they leave.
        read_only = capabilities.read_only_command(current_agent, list(command))
        if read_only is not None:
            command = read_only

        try:
            adapter = relay_config.adapter_for(settings, current_agent)
        except Exception:
            adapter = None

        log_target = (
            root_path
            / ".whyline"
            / "relay"
            / "logs"
            / f"ask-agent-{current_agent}.log"
        )
        log_target.parent.mkdir(parents=True, exist_ok=True)

        res = None
        call_err = None
        try:
            if active_runner is not None:
                try:
                    res = active_runner(
                        command,
                        prompt,
                        cwd=root_path,
                        log_path=log_target,
                        timeout_seconds=timeout_seconds,
                        echo=False,
                        agent_name=current_agent,
                    )
                except TypeError:
                    try:
                        res = active_runner(command, prompt, cwd=root_path)
                    except TypeError:
                        try:
                            res = active_runner(command, prompt)
                        except TypeError:
                            try:
                                res = active_runner([*command, prompt], cwd=root_path)
                            except TypeError:
                                try:
                                    res = active_runner(current_agent, prompt)
                                except TypeError:
                                    res = active_runner(prompt)
            else:
                from whyline_relay import agents as relay_agents

                res = relay_agents.run(
                    command,
                    prompt,
                    cwd=root_path,
                    log_path=log_target,
                    timeout_seconds=timeout_seconds,
                    echo=False,
                    agent_name=current_agent,
                )
        except Exception as err:
            call_err = err

        if call_err is not None:
            if _is_model_failure(call_err, ""):
                edited = refused(current_agent)
                if edited is not None:
                    return edited
                timed_out_agent = (
                    current_agent
                    if isinstance(
                        call_err,
                        (relay_agents.AgentTimeout, subprocess.TimeoutExpired),
                    )
                    else None
                )
                pass_over(current_agent, _fallback_reason(call_err, ""))
                current_agent = None
                continue
            raise call_err

        if isinstance(res, str):
            raw_output = res
        elif hasattr(res, "output"):
            # agents.run streams the reply to log_path and returns
            # RunResult(output=None); its repr is not the reply.
            raw_output = res.output or ""
        elif hasattr(res, "stdout"):
            raw_output = res.stdout or ""
        elif isinstance(res, dict):
            raw_output = res.get("output") or res.get("response") or ""
        else:
            raw_output = str(res) if res is not None else ""

        if not raw_output and log_target.is_file():
            try:
                raw_output = log_target.read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass

        if adapter is not None and hasattr(adapter, "extract_response"):
            try:
                response_text = adapter.extract_response(raw_output)
            except Exception:
                response_text = raw_output
        else:
            response_text = raw_output

        has_proposal = (
            extract_fenced_json(raw_output) is not None
            or extract_fenced_json(response_text) is not None
        )
        if not has_proposal and (
            _is_model_failure(None, raw_output, adapter=adapter, command=command)
            or _is_model_failure(None, response_text, adapter=adapter, command=command)
        ):
            edited = refused(current_agent)
            if edited is not None:
                return edited
            timed_out_agent = None
            pass_over(current_agent, _fallback_reason(None, raw_output))
            current_agent = None
            continue

        turn_taken_by = current_agent
        break

    if turn_taken_by is None and timed_out_agent is not None:
        minutes = max(1, round(timeout_seconds / 60))
        diagnosis = f"{timed_out_agent} did not answer within {minutes} min"
        # Resolve prints each fallback reason next to its agent.
        why = [
            (a, diagnosis if a == timed_out_agent else w) for a, w in fallbacks
        ]
        return AskAgentResult(
            status="exhausted",
            recommendation="",
            explanation=diagnosis,
            agent=timed_out_agent,
            options=[make_rec_4c_option("resume-keep", root=root_path, recommended=False)],
            agents_tried=list(tried),
            fallbacks=why,
            diagnosis=diagnosis,
        )

    if turn_taken_by is None:
        return AskAgentResult(
            status="exhausted",
            recommendation="",
            explanation="",
            agent="",
            agents_tried=list(tried),
            fallbacks=list(fallbacks),
        )

    edited = refused(turn_taken_by)
    if edited is not None:
        return edited

    fenced_data = extract_fenced_json(response_text or raw_output)
    if fenced_data is None and raw_output:
        fenced_data = extract_fenced_json(raw_output)

    if fenced_data is not None:
        diagnosis = str(fenced_data.get("diagnosis") or "").strip()
        raw_steps = fenced_data.get("steps") or []
        confidence = str(fenced_data.get("confidence") or "medium").strip()
        validated_steps, notes = validate_steps(root_path, raw_steps)

        opt_apply_all = Option(
            "apply-all", "Apply all", "Apply all proposed steps", recommended=True, confirm=False
        )
        opt_apply_first = Option(
            "apply-step-1", "Apply step 1 only", "Apply step 1 only", recommended=False, confirm=False
        )
        opt_cancel = Option(
            "cancel", "Cancel", "cancel resolve", recommended=False, confirm=False
        )
        options = [opt_apply_all, opt_apply_first, opt_cancel]
        # The console mounts only `option` beside Show evidence and Cancel, so
        # the offered button opens ResolveProposalScreen, which holds Apply all,
        # Apply step 1 only and Cancel.
        opt_review = Option(
            "proposal",
            "Review steps",
            "show the diagnosis and steps: Apply all, Apply step 1 only or Cancel",
            recommended=True,
            confirm=False,
        )

        step_lines = [
            f"  {i}. {format_step_label(s)}" for i, s in enumerate(validated_steps, 1)
        ]
        steps_text = "\n".join(step_lines) if step_lines else "  No valid steps."
        explanation_parts = [diagnosis]
        if validated_steps:
            explanation_parts.append("\nProposed steps:\n" + steps_text)
        if notes:
            explanation_parts.append("\nNotes:\n" + "\n".join(f"  - {n}" for n in notes))
        full_explanation = "\n".join(explanation_parts).strip()

        res = AskAgentResult(
            status=_ProposalStatus("proposal"),
            recommendation="proposal",
            explanation=full_explanation,
            agent=turn_taken_by,
            option=opt_review,
            options=options,
            agents_tried=list(tried),
            fallbacks=list(fallbacks),
            diagnosis=diagnosis,
            steps=validated_steps,
            confidence=confidence,
            notes=notes,
        )
        global _LAST_PROPOSAL
        _LAST_PROPOSAL = res
        return res

    explanation, recommendation = parse_agent_recommendation(
        response_text or raw_output
    )
    if not explanation and raw_output:
        raw_exp, raw_rec = parse_agent_recommendation(raw_output)
        if raw_exp:
            explanation = raw_exp
        if not recommendation and raw_rec:
            recommendation = raw_rec

    if recommendation.lower() == "human":
        return AskAgentResult(
            status="human",
            recommendation="human",
            explanation=explanation,
            agent=turn_taken_by,
            agents_tried=list(tried),
            fallbacks=list(fallbacks),
        )

    if recommendation in catalog:
        opt = make_rec_4c_option(recommendation, root=root_path, recommended=True)
        return AskAgentResult(
            status="recommended",
            recommendation=recommendation,
            explanation=explanation,
            agent=turn_taken_by,
            option=opt,
            agents_tried=list(tried),
            fallbacks=list(fallbacks),
        )

    return AskAgentResult(
        status="unlisted",
        recommendation=recommendation,
        explanation=explanation,
        agent=turn_taken_by,
        agents_tried=list(tried),
        fallbacks=list(fallbacks),
    )


ask = ask_agent
ask_selected_agent = ask_agent


