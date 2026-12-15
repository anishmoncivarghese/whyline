"""The plain-text summary of what a RAAID fix run changed, with no agent call."""

from __future__ import annotations

import subprocess
from pathlib import Path


def _git(worktree: Path | str, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(worktree), *args], capture_output=True, text=True, check=False
    )
    return (done.stdout or "").strip() if done.returncode == 0 else ""


def _identity(item) -> tuple[str, str]:
    if isinstance(item, str):
        return item, ""
    return str(getattr(item, "id", "")), str(getattr(item, "title", "") or "")


def _names(message: str, item_id: str) -> bool:
    """True when ``item_id`` appears in ``message`` as a whole token (ISS-1 is not ISS-12)."""
    start = message.find(item_id)
    while start != -1:
        end = start + len(item_id)
        before = message[start - 1] if start else " "
        after = message[end] if end < len(message) else " "
        if not (before.isalnum() or after.isalnum()):
            return True
        start = message.find(item_id, start + 1)
    return False


def summary(worktree: Path | str, base: str, head: str, items) -> str:
    """One entry per item with its commit subjects, the diff stat, then unnamed items."""
    log = _git(worktree, "log", "--format=%H%x1f%s%x1f%B%x1e", f"{base}..{head}")
    commits = []
    for record in log.split("\x1e"):
        parts = record.strip().split("\x1f")
        if len(parts) == 3:
            commits.append((parts[1], parts[2]))
    lines: list[str] = []
    unnamed: list[str] = []
    for item in items:
        item_id, title = _identity(item)
        if not item_id:
            continue
        lines.append(f"{item_id} · {title}" if title else item_id)
        subjects = [subject for subject, body in commits if _names(body, item_id)]
        lines.extend(f"  {subject}" for subject in subjects)
        if not subjects:
            unnamed.append(item_id)
    stat = _git(worktree, "diff", "--stat", f"{base}..{head}")
    if stat:
        lines.extend(["", stat])
    if unnamed:
        lines.append("")
        lines.extend(f"{item_id}: no commit names it" for item_id in unnamed)
    return "\n".join(lines)
