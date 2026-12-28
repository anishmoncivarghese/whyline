"""The optional pre-commit hook: `whyline security scan --staged --hook` on every commit."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Iterable
from pathlib import Path
from typing import Any

COMMAND = "whyline security scan --staged --hook"
MARKER = "# whyline security pre-commit hook"
MISSING_LINE = "whyline isn't on PATH; the secret check was skipped"
SCRIPT = (
    f"#!/bin/sh\n{MARKER}\n"
    f'command -v whyline >/dev/null 2>&1 || {{ echo "{MISSING_LINE}"; exit 0; }}\n'
    f"{COMMAND}\n"
)
STOP_LINE = "Commit stopped by whyline security. Review: whyline security scan --staged"
LAST_FILE = "whyline-security-last.json"


class HookError(RuntimeError):
    """The hook could not be installed or removed; the message says what to do."""


def hook_path(root: Path | str) -> Path:
    """`.git/hooks/pre-commit`, following `git rev-parse --git-path` for worktrees."""
    root = Path(root)
    try:
        done = subprocess.run(["git", "rev-parse", "--git-path", "hooks/pre-commit"], cwd=str(root),
                              capture_output=True, text=True, timeout=10)
        out = done.stdout.strip() if done.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        out = ""
    if not out:
        raise HookError(f"{root} is not a git repository")
    path = Path(out)
    return path if path.is_absolute() else root / path


def _text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _is_ours(text: str | None) -> bool:
    return text is not None and MARKER in text


def installed(root: Path | str) -> bool:
    try:
        return _is_ours(_text(hook_path(root)))
    except HookError:
        return False


def foreign(root: Path | str) -> bool:
    """A pre-commit hook exists that whyline did not write."""
    try:
        path = hook_path(root)
    except HookError:
        return False
    return path.exists() and not _is_ours(_text(path))


def install(root: Path | str) -> Path:
    """Write the hook. A hook that is not whyline's is kept and `HookError` names the line to add."""
    path = hook_path(root)
    if path.exists() and not _is_ours(_text(path)):
        raise HookError(f"{path} already exists and is not whyline's, so it was kept. "
                        f"Add this line to it yourself:\n{COMMAND}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(SCRIPT, encoding="utf-8")
        path.chmod(path.stat().st_mode | 0o111)
    except OSError as exc:
        raise HookError(f"could not write {path}: {exc}") from exc
    return path


def uninstall(root: Path | str) -> bool:
    """Remove whyline's hook only. True when something was removed."""
    if not installed(root):
        return False
    path = hook_path(root)
    try:
        os.unlink(path)
    except OSError as exc:
        raise HookError(f"could not remove {path}: {exc}") from exc
    return True


def set_installed(root: Path | str, on: bool) -> str:
    """What the console switch calls. Returns a one-line status."""
    try:
        if on:
            if installed(root):
                return "The commit check is already on."
            install(root)
            return "Commit check installed."
        return "Commit check removed." if uninstall(root) else ""
    except HookError as exc:
        return str(exc)


def last_path(root: Path | str) -> Path:
    """`.git/whyline-security-last.json`, following `git rev-parse --git-path` for worktrees."""
    root = Path(root)
    try:
        done = subprocess.run(
            ["git", "rev-parse", "--git-path", LAST_FILE],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=10,
        )
        out = done.stdout.strip() if done.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        out = ""
    if out:
        path = Path(out)
        return path if path.is_absolute() else root / path
    return root / ".git" / LAST_FILE


def is_allowable_rule(rule: str) -> bool:
    """Denied-file rules (such as `.env` -> `deny-env`) cannot be covered by the allowlist."""
    return not str(rule or "").startswith("deny-")


def write_last(root: Path | str, findings: Iterable[Any]) -> Path | None:
    """Write staged blocking findings (rule, file, line, fingerprint; no value) to `.git/whyline-security-last.json`."""
    path = last_path(root)
    if not path.parent.is_dir():
        return None
    items = [
        {
            "rule": str(getattr(f, "rule", "") or ""),
            "file": str(getattr(f, "path", "") or ""),
            "line": int(getattr(f, "line", 0) or 0),
            "fingerprint": str(getattr(f, "fingerprint", "") or ""),
        }
        for f in findings
    ]
    try:
        path.write_text(json.dumps(items, indent=2) + "\n", encoding="utf-8")
    except OSError:
        return None
    return path


def read_last(root: Path | str) -> list[dict[str, Any]]:
    """Read staged findings from `.git/whyline-security-last.json` (never includes secret values)."""
    path = last_path(root)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return []
    if not isinstance(data, list):
        return []
    items: list[dict[str, Any]] = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        items.append(
            {
                "rule": str(entry.get("rule") or ""),
                "file": str(entry.get("file") or ""),
                "line": int(entry.get("line") or 0),
                "fingerprint": str(entry.get("fingerprint") or ""),
            }
        )
    return items


def ready_item(root: Path | str):
    """Ready check item for the commit hook: warns when off, never blocks."""
    from whyline.release.ready import ReadyItem

    if installed(root):
        return ReadyItem("security-hook", True, "Pre-commit secret check is on")
    if foreign(root):
        return ReadyItem("security-hook", True,
                         f"Another pre-commit hook is installed (add: {COMMAND})")
    return ReadyItem(
        "security-hook",
        True,
        "Warning: pre-commit secret check is off — secrets are only checked at release",
    )
