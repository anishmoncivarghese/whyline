"""Generate SECURITY.md and CHANGELOG.md for a project."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date
from pathlib import Path

from whyline.release import notes as release_notes
from whyline.release.config import ReleaseConfig
from whyline.release.ready import default_run

Run = Callable[..., object]

CHANGELOG_MARKER = "<!-- whyline:changelog -->"
SECURITY_PATH = Path("SECURITY.md")
CHANGELOG_PATH = Path("CHANGELOG.md")
ALT_CHANGELOG_PATH = Path("CHANGELOG.whyline.md")


def security_text(contact: str, *, private_reporting: bool) -> str:
    """Return a short SECURITY.md with supported versions, reporting, and expectations."""
    if private_reporting:
        report_line = (
            "Please report security vulnerabilities using GitHub's private vulnerability "
            "reporting (Security tab -> Advisories -> Report a vulnerability)."
        )
    else:
        target = contact.strip() or "the project maintainers"
        report_line = f"Please report security vulnerabilities to {target}."

    return (
        "# Security Policy\n"
        "\n"
        "## Supported Versions\n"
        "\n"
        "Only the latest release is supported with security updates.\n"
        "\n"
        "## Reporting a Vulnerability\n"
        "\n"
        f"{report_line}\n"
        "\n"
        "## What to Expect\n"
        "\n"
        "We will acknowledge your report within a few days, investigate the issue, "
        "and work with you on a fix and coordinated disclosure.\n"
    )


def has_security_md(root: Path) -> bool:
    """True when SECURITY.md already exists at the repo root or under .github/."""
    root = Path(root)
    return (root / SECURITY_PATH).is_file() or (root / ".github" / SECURITY_PATH).is_file()


def write_security_md(root: Path, text: str) -> Path:
    """Write SECURITY.md at the repository root and return its path."""
    path = Path(root) / SECURITY_PATH
    path.write_text(text, encoding="utf-8")
    return path


def is_whyline_changelog(path: Path) -> bool:
    """True when path exists and starts with the whyline changelog marker comment."""
    if not path.is_file():
        return False
    try:
        first_line = path.read_text(encoding="utf-8").splitlines()[0].strip()
    except (OSError, IndexError):
        return False
    return first_line == CHANGELOG_MARKER


def changelog_target(root: Path) -> tuple[Path, bool]:
    """Return (target_path, is_foreign_changelog).

    If CHANGELOG.md exists without the whyline marker, never overwrite it:
    return CHANGELOG.whyline.md and is_foreign=True instead.
    """
    root = Path(root)
    primary = root / CHANGELOG_PATH
    if primary.is_file() and not is_whyline_changelog(primary):
        return root / ALT_CHANGELOG_PATH, True
    return primary, False


def _git_tags_with_dates(root: Path, *, run: Run = default_run) -> list[tuple[str, str]]:
    """Return [(version, YYYY-MM-DD), ...] for v* tags, newest first."""
    proc = run(
        [
            "git",
            "tag",
            "--list",
            "v*",
            "--sort=-v:refname",
            "--format=%(refname:short)\t%(creatordate:short)",
        ],
        cwd=root,
    )
    if getattr(proc, "returncode", 1) != 0:
        return []
    out = str(getattr(proc, "stdout", "") or "")
    entries: list[tuple[str, str]] = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        tag, _, tag_date = line.partition("\t")
        version = tag.strip().removeprefix("v")
        if version:
            entries.append((version, tag_date.strip()))
    return entries


def _strip_version_title(text: str, version: str) -> str:
    """Remove a leading `# v<version>` (or `# <version>`) heading from a notes file."""
    lines = text.splitlines()
    idx = 0
    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    if idx < len(lines):
        pattern = re.compile(rf"^#\s+v?{re.escape(version)}(?:\b.*)?$")
        if pattern.match(lines[idx].strip()):
            idx += 1
            while idx < len(lines) and not lines[idx].strip():
                idx += 1
    return "\n".join(lines[idx:]).strip()


def changelog(
    root: Path,
    cfg: ReleaseConfig,
    *,
    extra_version: str | None = None,
    extra_date: str | None = None,
    run: Run = default_run,
) -> str:
    """Build CHANGELOG.md from release notes files, newest first."""
    root = Path(root)
    entries = _git_tags_with_dates(root, run=run)
    if extra_version:
        clean_extra = extra_version.strip().removeprefix("v")
        if clean_extra and not any(v == clean_extra for v, _ in entries):
            entries.insert(0, (clean_extra, extra_date or date.today().isoformat()))

    sections: list[str] = [CHANGELOG_MARKER, "# Changelog"]
    for version, tag_date in entries:
        heading = f"## v{version} — {tag_date}" if tag_date else f"## v{version}"
        notes_path = release_notes._notes_path(root, cfg, version)
        body = ""
        if notes_path is not None and notes_path.is_file():
            try:
                raw = notes_path.read_text(encoding="utf-8")
            except OSError:
                raw = ""
            body = _strip_version_title(raw, version)
        if not body:
            body = "No notes."
        sections.append(f"{heading}\n\n{body}")

    return "\n\n".join(sections) + "\n"


def write_changelog(
    root: Path,
    cfg: ReleaseConfig,
    *,
    extra_version: str | None = None,
    extra_date: str | None = None,
    run: Run = default_run,
) -> Path:
    """Write the changelog to CHANGELOG.md (or CHANGELOG.whyline.md if foreign)."""
    target, _ = changelog_target(root)
    text = changelog(
        root,
        cfg,
        extra_version=extra_version,
        extra_date=extra_date,
        run=run,
    )
    target.write_text(text, encoding="utf-8")
    return target
