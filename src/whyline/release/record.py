"""Structured record of each release: working copy in .git/whyline-release/record.json,
final copy beside the release notes at docs/releases/v<version>.json.

Every string written is redacted with security.secrets.scan_text and has home paths
replaced by `~`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from whyline.gitdir import release_dir
from whyline.release import notes as release_notes
from whyline.release.config import ReleaseConfig
from whyline.release.ready import default_run
from whyline.security import secrets as security_secrets
from whyline.security.rules import RuleSet, load_rules

_HOME_PATH = re.compile(r"/(?:Users|home)/[^/\s\"']+(?:/[^\s\"']*)?|[A-Za-z]:\\Users\\[^\\\s\"']+(?:\\[^\s\"']*)*")
_HOME_PREFIX = re.compile(r"/(?:Users|home)/[^/\s\"']+|[A-Za-z]:\\Users\\[^\\\s\"']+")
_REDACTED = "[REDACTED]"
_CACHED_RULES: RuleSet | None = None


def _rules() -> RuleSet:
    global _CACHED_RULES
    if _CACHED_RULES is None:
        _CACHED_RULES = load_rules()
    return _CACHED_RULES


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sanitize_text(text: str, *, rules: RuleSet | None = None) -> str:
    """Replace home paths with `~` and redact any secret matched by scan_text."""
    if not text:
        return text
    home = str(Path.home())
    if home and home not in ("/", "\\"):
        text = text.replace(home, "~")
    text = _HOME_PREFIX.sub("~", text)

    ruleset = rules or _rules()
    findings = security_secrets.scan_text(text, "record.json", ruleset)
    if not findings:
        return text

    matched_ids = {f.rule for f in findings}
    out = text
    for rule in ruleset.rules:
        if rule.id not in matched_ids or rule.regex is None:
            continue
        spans: list[tuple[int, int]] = []
        for match in rule.regex.finditer(out):
            group = security_secrets._secret_group(rule, match)
            secret = match.group(group)
            if not secret:
                continue
            if rule.entropy is not None and security_secrets.entropy(secret) < rule.entropy:
                continue
            spans.append((match.start(group), match.end(group)))
        for start, end in reversed(spans):
            out = out[:start] + _REDACTED + out[end:]
    return out


def _sanitize_obj(obj: object, *, rules: RuleSet | None = None) -> object:
    if isinstance(obj, str):
        return sanitize_text(obj, rules=rules)
    if isinstance(obj, dict):
        return {
            (sanitize_text(k, rules=rules) if isinstance(k, str) else k): _sanitize_obj(v, rules=rules)
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_sanitize_obj(v, rules=rules) for v in obj]
    if isinstance(obj, tuple):
        return [_sanitize_obj(v, rules=rules) for v in obj]
    return obj


@dataclass(frozen=True)
class StepRecord:
    id: str
    title: str
    state: str
    started: str = ""
    finished: str = ""
    confirmed_by: str = ""

    def to_dict(self) -> dict[str, object]:
        data: dict[str, object] = {
            "id": self.id,
            "title": self.title,
            "state": self.state,
            "started": self.started,
            "finished": self.finished,
        }
        if self.confirmed_by:
            data["confirmed_by"] = self.confirmed_by
        return data

    @classmethod
    def from_dict(cls, data: dict) -> StepRecord:
        return cls(
            id=str(data.get("id", "")),
            title=str(data.get("title", "")),
            state=str(data.get("state", "")),
            started=str(data.get("started", "")),
            finished=str(data.get("finished", "")),
            confirmed_by=str(data.get("confirmed_by", "")),
        )


@dataclass(frozen=True)
class CheckRecord:
    command: str
    exit_code: int
    seconds: float

    def to_dict(self) -> dict[str, object]:
        return {
            "command": self.command,
            "exit_code": self.exit_code,
            "seconds": round(float(self.seconds), 3),
        }

    @classmethod
    def from_dict(cls, data: dict) -> CheckRecord:
        return cls(
            command=str(data.get("command", "")),
            exit_code=int(data.get("exit_code", 0)),
            seconds=float(data.get("seconds", 0.0)),
        )


@dataclass(frozen=True)
class SecurityRecord:
    counts: dict[str, dict[str, int]] = field(default_factory=dict)
    allowed: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "counts": {
                str(kind): {str(level): int(count) for level, count in levels.items()}
                for kind, levels in self.counts.items()
            },
            "allowed": int(self.allowed),
        }

    @classmethod
    def from_dict(cls, data: dict) -> SecurityRecord:
        raw_counts = data.get("counts") or {}
        counts: dict[str, dict[str, int]] = {}
        if isinstance(raw_counts, dict):
            for kind, levels in raw_counts.items():
                if isinstance(levels, dict):
                    counts[str(kind)] = {str(k): int(v) for k, v in levels.items()}
        return cls(counts=counts, allowed=int(data.get("allowed", 0) or 0))


@dataclass(frozen=True)
class ArtifactRecord:
    name: str
    size: int
    sha256: str

    def to_dict(self) -> dict[str, object]:
        return {"name": self.name, "size": self.size, "sha256": self.sha256}

    @classmethod
    def from_dict(cls, data: dict) -> ArtifactRecord:
        return cls(
            name=str(data.get("name", "")),
            size=int(data.get("size", 0)),
            sha256=str(data.get("sha256", "")),
        )


@dataclass(frozen=True)
class TargetRecord:
    name: str
    state: str
    url: str = ""

    def to_dict(self) -> dict[str, object]:
        return {"name": self.name, "state": self.state, "url": self.url}

    @classmethod
    def from_dict(cls, data: dict) -> TargetRecord:
        return cls(
            name=str(data.get("name", "")),
            state=str(data.get("state", "")),
            url=str(data.get("url", "")),
        )


@dataclass(frozen=True)
class CiRecord:
    workflow: str
    run_id: int | str = ""
    url: str = ""
    attempts: int = 1

    def to_dict(self) -> dict[str, object]:
        return {
            "workflow": self.workflow,
            "run_id": self.run_id,
            "url": self.url,
            "attempts": self.attempts,
        }

    @classmethod
    def from_dict(cls, data: dict) -> CiRecord:
        return cls(
            workflow=str(data.get("workflow", "")),
            run_id=data.get("run_id", ""),
            url=str(data.get("url", "")),
            attempts=int(data.get("attempts", 1) or 1),
        )


@dataclass(frozen=True)
class RecoveryRecord:
    action: str
    time: str = ""
    reason: str = ""
    detail: str = ""

    def to_dict(self) -> dict[str, object]:
        data: dict[str, object] = {
            "action": self.action,
            "time": self.time,
            "reason": self.reason,
        }
        if self.detail:
            data["detail"] = self.detail
        return data

    @classmethod
    def from_dict(cls, data: dict) -> RecoveryRecord:
        return cls(
            action=str(data.get("action", "")),
            time=str(data.get("time", "")),
            reason=str(data.get("reason", "")),
            detail=str(data.get("detail", "")),
        )


@dataclass(frozen=True)
class Record:
    version: str
    commit: str = ""
    branch: str = ""
    started: str = ""
    finished: str = ""
    mode: str = "ask"
    steps: tuple[StepRecord, ...] = ()
    checks: tuple[CheckRecord, ...] = ()
    security: SecurityRecord = field(default_factory=SecurityRecord)
    notes: str = ""
    artifacts: tuple[ArtifactRecord, ...] = ()
    targets: tuple[TargetRecord, ...] = ()
    ci: tuple[CiRecord, ...] = ()
    recovery: tuple[RecoveryRecord, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "version": self.version,
            "commit": self.commit,
            "branch": self.branch,
            "started": self.started,
            "finished": self.finished,
            "mode": self.mode,
            "steps": [s.to_dict() for s in self.steps],
            "checks": [c.to_dict() for c in self.checks],
            "security": self.security.to_dict(),
            "notes": self.notes,
            "artifacts": [a.to_dict() for a in self.artifacts],
            "targets": [t.to_dict() for t in self.targets],
            "ci": [c.to_dict() for c in self.ci],
            "recovery": [r.to_dict() for r in self.recovery],
        }

    @classmethod
    def from_dict(cls, data: dict) -> Record:
        return cls(
            version=str(data["version"]),
            commit=str(data.get("commit", "")),
            branch=str(data.get("branch", "")),
            started=str(data.get("started", "")),
            finished=str(data.get("finished", "")),
            mode=str(data.get("mode", "ask")),
            steps=tuple(
                StepRecord.from_dict(s) for s in (data.get("steps") or []) if isinstance(s, dict)
            ),
            checks=tuple(
                CheckRecord.from_dict(c) for c in (data.get("checks") or []) if isinstance(c, dict)
            ),
            security=SecurityRecord.from_dict(data.get("security") or {}),
            notes=str(data.get("notes", "")),
            artifacts=tuple(
                ArtifactRecord.from_dict(a)
                for a in (data.get("artifacts") or [])
                if isinstance(a, dict)
            ),
            targets=tuple(
                TargetRecord.from_dict(t)
                for t in (data.get("targets") or [])
                if isinstance(t, dict)
            ),
            ci=tuple(
                CiRecord.from_dict(c) for c in (data.get("ci") or []) if isinstance(c, dict)
            ),
            recovery=tuple(
                RecoveryRecord.from_dict(r)
                for r in (data.get("recovery") or [])
                if isinstance(r, dict)
            ),
        )


def path(root: Path, cfg: ReleaseConfig, version: str) -> Path:
    """Path for the committed release record, beside the release notes with `.json`."""
    notes_p = release_notes._notes_path(root, cfg, version)
    if notes_p is not None:
        return notes_p.with_suffix(".json")
    return Path(root) / "docs" / "releases" / f"v{version}.json"


def working_path(root: Path) -> Path:
    """Working record updated as the release runs: `.git/whyline-release/record.json`."""
    return release_dir(root) / "record.json"


def _write_json(target: Path, record: Record) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    sanitized = _sanitize_obj(record.to_dict())
    tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(sanitized, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def _read_json(target: Path) -> Record | None:
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        return Record.from_dict(data)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def load_working(root: Path) -> Record | None:
    return _read_json(working_path(root))


def load(root: Path, cfg: ReleaseConfig, version: str) -> Record | None:
    return _read_json(path(root, cfg, version))


def _version_sort_key(version: str) -> tuple[tuple[int, int, str], ...]:
    parts: list[tuple[int, int, str]] = []
    for token in re.split(r"[.\-+]", version):
        if token.isdigit():
            parts.append((1, int(token), ""))
        else:
            parts.append((0, 0, token))
    return tuple(parts)


def versions(root: Path, cfg: ReleaseConfig) -> list[str]:
    """Recorded release versions in `record.path`'s directory, newest first."""
    folder = path(root, cfg, "0").parent
    if not folder.is_dir():
        return []
    found: list[str] = []
    for item in folder.iterdir():
        if item.is_file() and item.name.startswith("v") and item.suffix == ".json":
            ver = item.stem[1:]
            if ver:
                found.append(ver)
    found.sort(key=_version_sort_key, reverse=True)
    return found


def hash_artifact(file_path: Path) -> ArtifactRecord:
    """Compute size and sha256 for a release artifact file."""
    p = Path(file_path)
    h = hashlib.sha256()
    size = 0
    with p.open("rb") as handle:
        while chunk := handle.read(65536):
            h.update(chunk)
            size += len(chunk)
    return ArtifactRecord(name=p.name, size=size, sha256=h.hexdigest())


def _git_info(root: Path, run: Callable[..., object] = default_run) -> tuple[str, str]:
    commit = ""
    branch = ""
    try:
        c = run(["git", "rev-parse", "HEAD"], cwd=root)
        if getattr(c, "returncode", 1) == 0:
            commit = (getattr(c, "stdout", "") or "").strip()
    except Exception:  # noqa: BLE001
        pass
    try:
        b = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=root)
        if getattr(b, "returncode", 1) == 0:
            branch = (getattr(b, "stdout", "") or "").strip()
    except Exception:  # noqa: BLE001
        pass
    return commit, branch


def start(
    root: Path,
    version: str,
    *,
    mode: str = "ask",
    started: str = "",
    commit: str = "",
    branch: str = "",
    resume: bool = False,
    run: Callable[..., object] = default_run,
) -> Record:
    """Start or resume `.git/whyline-release/record.json`."""
    if not commit or not branch:
        git_commit, git_branch = _git_info(root, run=run)
        commit = commit or git_commit
        branch = branch or git_branch
    existing = load_working(root) if resume else None
    if existing is not None and existing.version == version:
        rec = Record(
            version=existing.version,
            commit=commit or existing.commit,
            branch=branch or existing.branch,
            started=existing.started or started or _now_iso(),
            finished="",
            mode=mode or existing.mode,
            steps=existing.steps,
            checks=existing.checks,
            security=existing.security,
            notes=existing.notes,
            artifacts=existing.artifacts,
            targets=existing.targets,
            ci=existing.ci,
            recovery=existing.recovery,
        )
    else:
        rec = Record(
            version=version,
            commit=commit,
            branch=branch,
            started=started or _now_iso(),
            finished="",
            mode=mode,
        )
    _write_json(working_path(root), rec)
    return rec


def step(
    root: Path,
    step_id: str,
    title: str,
    state: str,
    *,
    started: str = "",
    finished: str = "",
    confirmed_by: str = "",
) -> Record | None:
    """Update a step's entry in `.git/whyline-release/record.json`."""
    existing = load_working(root)
    if existing is None:
        return None
    entry = StepRecord(
        id=step_id,
        title=title,
        state=state,
        started=started,
        finished=finished,
        confirmed_by=confirmed_by,
    )
    steps = list(existing.steps)
    for idx, prev in enumerate(steps):
        if prev.id == step_id:
            steps[idx] = entry
            break
    else:
        steps.append(entry)
    rec = Record(
        version=existing.version,
        commit=existing.commit,
        branch=existing.branch,
        started=existing.started,
        finished=existing.finished,
        mode=existing.mode,
        steps=tuple(steps),
        checks=existing.checks,
        security=existing.security,
        notes=existing.notes,
        artifacts=existing.artifacts,
        targets=existing.targets,
        ci=existing.ci,
    )
    _write_json(working_path(root), rec)
    return rec


def update(
    root: Path,
    *,
    check: CheckRecord | None = None,
    security: SecurityRecord | None = None,
    notes: str | None = None,
    artifact: ArtifactRecord | None = None,
    target: TargetRecord | None = None,
    ci: CiRecord | None = None,
) -> Record | None:
    """Attach structured details (checks, security, notes, artifacts, targets, ci) to the working record."""
    existing = load_working(root)
    if existing is None:
        return None
    checks = (*existing.checks, check) if check is not None else existing.checks
    artifacts = (*existing.artifacts, artifact) if artifact is not None else existing.artifacts
    targets = (*existing.targets, target) if target is not None else existing.targets
    ci_runs = (*existing.ci, ci) if ci is not None else existing.ci
    rec = Record(
        version=existing.version,
        commit=existing.commit,
        branch=existing.branch,
        started=existing.started,
        finished=existing.finished,
        mode=existing.mode,
        steps=existing.steps,
        checks=checks,
        security=security if security is not None else existing.security,
        notes=notes if notes is not None else existing.notes,
        artifacts=artifacts,
        targets=targets,
        ci=ci_runs,
        recovery=existing.recovery,
    )
    _write_json(working_path(root), rec)
    return rec


def finish(
    root: Path,
    *,
    finished: str = "",
    commit: str = "",
    branch: str = "",
    run: Callable[..., object] = default_run,
) -> Record | None:
    """Mark the working record finished in `.git/whyline-release/record.json`."""
    existing = load_working(root)
    if existing is None:
        return None
    if not commit or not branch:
        git_commit, git_branch = _git_info(root, run=run)
        commit = commit or git_commit or existing.commit
        branch = branch or git_branch or existing.branch
    rec = Record(
        version=existing.version,
        commit=commit,
        branch=branch,
        started=existing.started,
        finished=finished or _now_iso(),
        mode=existing.mode,
        steps=existing.steps,
        checks=existing.checks,
        security=existing.security,
        notes=existing.notes,
        artifacts=existing.artifacts,
        targets=existing.targets,
        ci=existing.ci,
    )
    _write_json(working_path(root), rec)
    return rec


def write_final(
    root: Path,
    cfg: ReleaseConfig,
    version: str,
    *,
    run: Callable[..., object] = default_run,
    artifact_paths: tuple[Path, ...] = (),
) -> Path | None:
    """Write the final record to `record.path` and commit it when `cfg.record` is True.

    Never pushes; the commit is pushed with the next release.
    """
    if not cfg.record:
        return None
    root = Path(root)
    rec = load_working(root)
    if rec is None:
        rec = start(root, version, mode=cfg.mode, run=run)
    for ap in artifact_paths:
        if ap.is_file():
            rec = update(root, artifact=hash_artifact(ap)) or rec
    rec = finish(root, run=run) or rec

    dest = path(root, cfg, version)
    _write_json(dest, rec)

    rel = dest.relative_to(root).as_posix() if dest.is_relative_to(root) else str(dest)
    run(["git", "add", rel], cwd=root)
    diff = run(["git", "diff", "--cached", "--quiet", "--", rel], cwd=root)
    if getattr(diff, "returncode", 1) != 0:
        run(["git", "commit", "-m", f"chore: record release v{version}", "--", rel], cwd=root)
    return dest


def append_recovery(
    root: Path,
    cfg: ReleaseConfig,
    version: str,
    entry: RecoveryRecord,
) -> Record:
    """Append a recovery action to the release record at `record.path`."""
    dest = path(root, cfg, version)
    existing = _read_json(dest)
    if existing is None:
        rec = Record(version=version, recovery=(entry,))
    else:
        rec = Record(
            version=existing.version,
            commit=existing.commit,
            branch=existing.branch,
            started=existing.started,
            finished=existing.finished,
            mode=existing.mode,
            steps=existing.steps,
            checks=existing.checks,
            security=existing.security,
            notes=existing.notes,
            artifacts=existing.artifacts,
            targets=existing.targets,
            ci=existing.ci,
            recovery=(*existing.recovery, entry),
        )
    _write_json(dest, rec)
    return rec
