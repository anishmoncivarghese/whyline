"""Find and pin unpinned GitHub Actions in workflow files."""

from __future__ import annotations

import difflib
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from whyline.release import ready as release_ready
from whyline.release.ready import ReadyItem, Run, default_run

_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_TOP_PERMISSIONS_RE = re.compile(r"^permissions\s*:(?:\s|$)")
_TOP_JOBS_RE = re.compile(r"^jobs\s*:(?:\s*(?:#.*)?)?$")
_KEY_RE = re.compile(r"^(?P<indent>[ \t]*)(?P<key>[^:#\s][^:#]*?)\s*:(?:\s|$)")
_BLOCK_SCALAR_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?:-\s+)?(?:[^:#\n]+:\s*)?[|>][+-]?[1-9]?[+-]?\s*(?:#.*)?$"
)
_USES_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?P<prefix>-\s+)?uses\s*:\s*(?P<rest>.+?)\s*$"
)
_QUOTED_VALUE_RE = re.compile(
    r"^(?P<quote>['\"])(?P<val>[^'\"]+)(?P=quote)(?:\s+#(?P<comment>.*))?$"
)
_UNQUOTED_VALUE_RE = re.compile(
    r"^(?P<val>[^\s#]+)(?:\s+#(?P<comment>.*))?$"
)
_QUOTED_VALUE_START_RE = re.compile(
    r"^[ \t]*(?:(?:-\s+)?[^:#\n]+:[ \t]+|-\s+)(?P<val>['\"].*)$"
)


class PinApplyError(RuntimeError):
    """Raised when applying pin changes fails verification and the file is restored."""


@dataclass(frozen=True)
class Use:
    """A single ``uses:`` reference found in a workflow file."""

    file: Path
    line: int
    action: str
    ref: str
    pinned: bool
    applicable: bool = True


@dataclass(frozen=True)
class Finding:
    """A workflow file missing a top-level ``permissions:`` block."""

    file: Path
    message: str = ""


@dataclass(frozen=True)
class Change:
    """A planned rewrite in a workflow file (pinning ``uses:`` or adding ``permissions:``)."""

    file: Path
    line: int
    old: str
    new: str
    action: str = ""
    ref: str = ""
    sha: str = ""


def _split_line_ending(raw_line: str) -> tuple[str, str]:
    if raw_line.endswith("\r\n"):
        return raw_line[:-2], "\r\n"
    if raw_line.endswith("\n"):
        return raw_line[:-1], "\n"
    if raw_line.endswith("\r"):
        return raw_line[:-1], "\r"
    return raw_line, ""


def _indent_width(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def _parse_uses_line(line: str) -> tuple[str, str, str, str] | None:
    """Parse a ``uses:`` line into ``(indent, prefix, value, comment)`` or None."""
    m = _USES_RE.match(line)
    if not m:
        return None
    indent = m.group("indent")
    prefix = m.group("prefix") or ""
    rest = m.group("rest")

    qm = _QUOTED_VALUE_RE.match(rest)
    if qm:
        return indent, prefix, qm.group("val"), (qm.group("comment") or "").strip()

    um = _UNQUOTED_VALUE_RE.match(rest)
    if um:
        return indent, prefix, um.group("val"), (um.group("comment") or "").strip()

    return None


def _iter_workflow_files(root: Path) -> list[Path]:
    workflows_dir = root / ".github" / "workflows"
    if not workflows_dir.is_dir():
        return []
    files = [
        p for p in workflows_dir.iterdir()
        if p.is_file() and p.suffix.lower() in {".yml", ".yaml"}
    ]
    return sorted(files, key=lambda p: p.name)


def _has_closing_quote(text: str, quote: str) -> bool:
    """Return True if ``text`` contains an unescaped closing ``quote``."""
    if quote == '"':
        escaped = False
        for ch in text:
            if escaped:
                escaped = False
                continue
            if ch == "\\":
                escaped = True
                continue
            if ch == '"':
                return True
        return False

    # YAML single-quoted strings escape a literal quote as ''.
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "'":
            if i + 1 < n and text[i + 1] == "'":
                i += 2
                continue
            return True
        i += 1
    return False


def _find_unclosed_quote(line: str) -> str | None:
    """Return the opening quote if ``line`` starts an unclosed quoted YAML value."""
    m = _QUOTED_VALUE_START_RE.match(line)
    if not m:
        return None
    val = m.group("val")
    quote = val[0]
    if not _has_closing_quote(val[1:], quote):
        return quote
    return None


def _scan_file(root: Path, path: Path) -> list[tuple[Use, str, str, str, str]]:
    """Return ``(Use, raw_line_no_eol, indent, prefix, comment)`` entries for one file."""
    rel = path.relative_to(root)
    text = path.read_bytes().decode("utf-8")
    lines = text.splitlines(keepends=True)

    results: list[tuple[Use, str, str, str, str]] = []
    block_indent: int | None = None
    in_quote: str | None = None

    for lineno, raw_line in enumerate(lines, start=1):
        line, _ = _split_line_ending(raw_line)
        stripped = line.strip()

        # Inside a YAML block scalar (| or >): skip blank lines and deeper-indented lines.
        if block_indent is not None:
            if not stripped or _indent_width(line) > block_indent:
                continue
            block_indent = None

        # Inside a multi-line quoted string: skip until the closing quote.
        if in_quote is not None:
            if _has_closing_quote(line, in_quote):
                in_quote = None
            continue

        # Skip blank lines and full-line comments.
        if not stripped or stripped.startswith("#"):
            continue

        # Detect start of a block scalar.
        bm = _BLOCK_SCALAR_RE.match(line)
        if bm:
            block_indent = len(bm.group("indent"))
            continue

        parsed = _parse_uses_line(line)
        if parsed is not None:
            indent, prefix, value, comment = parsed
            if value.startswith("./") or value.startswith("docker://"):
                use = Use(
                    file=rel,
                    line=lineno,
                    action=value,
                    ref="",
                    pinned=False,
                    applicable=False,
                )
                results.append((use, line, indent, prefix, comment))
                continue
            if "@" in value:
                action, ref = value.rsplit("@", 1)
                if "/" in action and ref:
                    use = Use(
                        file=rel,
                        line=lineno,
                        action=action,
                        ref=ref,
                        pinned=bool(_SHA_RE.fullmatch(ref)),
                        applicable=True,
                    )
                    results.append((use, line, indent, prefix, comment))
                    continue

        # Track unclosed single/double quotes that open a YAML value and span lines.
        in_quote = _find_unclosed_quote(line)

    return results


def scan(root: Path | str) -> list[Use]:
    """Scan ``.github/workflows/*.yml`` and ``*.yaml`` for ``uses:`` references."""
    root_path = Path(root)
    uses: list[Use] = []
    for path in _iter_workflow_files(root_path):
        for use, *_ in _scan_file(root_path, path):
            uses.append(use)
    return uses


def _repo_slug(action: str) -> str | None:
    parts = [p for p in action.split("/") if p]
    if len(parts) < 2:
        return None
    return f"{parts[0]}/{parts[1]}"


def resolve(action: str, ref: str, *, run: Run = default_run) -> str | None:
    """Resolve an action's tag or branch ref to a 40-character commit SHA via ``gh api``."""
    slug = _repo_slug(action)
    if not slug or not ref:
        return None
    cmd = ["gh", "api", f"repos/{slug}/commits/{ref}", "--jq", ".sha"]
    try:
        proc = run(cmd)
    except Exception:
        return None
    if getattr(proc, "returncode", 1) != 0:
        return None
    sha = str(getattr(proc, "stdout", "") or "").strip()
    if not _SHA_RE.fullmatch(sha):
        return None
    return sha


def plan(root: Path | str, *, run: Run = default_run) -> list[Change]:
    """Plan pin rewrites for every unpinned, applicable ``uses:`` line."""
    root_path = Path(root)
    changes: list[Change] = []
    cache: dict[tuple[str, str], str | None] = {}

    for path in _iter_workflow_files(root_path):
        for use, raw_line, indent, prefix, comment in _scan_file(root_path, path):
            if not use.applicable or use.pinned:
                continue
            slug = _repo_slug(use.action)
            if not slug:
                continue
            key = (slug, use.ref)
            if key not in cache:
                cache[key] = resolve(use.action, use.ref, run=run)
            sha = cache[key]
            if sha is None:
                continue
            suffix = f" {comment}" if comment else ""
            new_line = f"{indent}{prefix}uses: {use.action}@{sha} # {use.ref}{suffix}"
            changes.append(
                Change(
                    file=use.file,
                    line=use.line,
                    old=raw_line,
                    new=new_line,
                    action=use.action,
                    ref=use.ref,
                    sha=sha,
                )
            )
    return changes


def _iter_active_lines(lines: list[str]):
    """Yield ``(lineno, line_no_eol, eol)`` for YAML lines outside comments/block scalars/quotes."""
    block_indent: int | None = None
    in_quote: str | None = None

    for lineno, raw_line in enumerate(lines, start=1):
        line, eol = _split_line_ending(raw_line)
        stripped = line.strip()

        if block_indent is not None:
            if not stripped or _indent_width(line) > block_indent:
                continue
            block_indent = None

        if in_quote is not None:
            if _has_closing_quote(line, in_quote):
                in_quote = None
            continue

        if not stripped or stripped.startswith("#"):
            continue

        bm = _BLOCK_SCALAR_RE.match(line)
        if bm:
            block_indent = len(bm.group("indent"))
            yield lineno, line, eol
            continue

        yield lineno, line, eol
        in_quote = _find_unclosed_quote(line)


def _has_permissions(lines: list[str]) -> bool:
    """Return True if the workflow sets top-level ``permissions:`` or every job sets its own."""
    in_jobs = False
    job_indent: int | None = None
    prop_indent: int | None = None
    jobs_seen = 0
    current_job_has_perm = False
    all_jobs_have_perm = True

    for _, line, _ in _iter_active_lines(lines):
        indent = _indent_width(line)
        if indent == 0:
            if _TOP_PERMISSIONS_RE.match(line):
                return True
            if in_jobs:
                if jobs_seen > 0 and not current_job_has_perm:
                    all_jobs_have_perm = False
                in_jobs = False
            if _TOP_JOBS_RE.match(line):
                in_jobs = True
                job_indent = None
                prop_indent = None
            continue

        if not in_jobs:
            continue

        if job_indent is None:
            job_indent = indent

        if indent == job_indent:
            m = _KEY_RE.match(line)
            if m:
                if jobs_seen > 0 and not current_job_has_perm:
                    all_jobs_have_perm = False
                jobs_seen += 1
                current_job_has_perm = False
                prop_indent = None
            continue

        if indent > job_indent:
            if prop_indent is None:
                prop_indent = indent
            if indent == prop_indent:
                m = _KEY_RE.match(line)
                if m and m.group("key") == "permissions":
                    current_job_has_perm = True

    if in_jobs and jobs_seen > 0 and not current_job_has_perm:
        all_jobs_have_perm = False

    return jobs_seen > 0 and all_jobs_have_perm


def permissions(root: Path | str) -> list[Finding]:
    """Return workflows with no top-level ``permissions:`` key (unless every job sets its own)."""
    root_path = Path(root)
    findings: list[Finding] = []
    for path in _iter_workflow_files(root_path):
        lines = path.read_bytes().decode("utf-8").splitlines(keepends=True)
        if not _has_permissions(lines):
            rel = path.relative_to(root_path)
            findings.append(Finding(file=rel, message=f"{rel.name} has no permissions set"))
    return findings


def add_permissions(root: Path | str, file: Path | str) -> Change:
    """Plan inserting ``permissions:\\n  contents: read\\n`` before the top-level ``jobs:`` line."""
    root_path = Path(root)
    file_path = Path(file)
    if file_path.is_absolute():
        rel = file_path.relative_to(root_path)
        full = file_path
    else:
        rel = file_path
        full = root_path / rel

    lines = full.read_bytes().decode("utf-8").splitlines(keepends=True)
    for lineno, line, eol in _iter_active_lines(lines):
        if _indent_width(line) == 0 and _TOP_JOBS_RE.match(line):
            line_eol = eol or "\n"
            return Change(
                file=rel,
                line=lineno,
                old=line,
                new=f"permissions:{line_eol}  contents: read{line_eol}{line}",
            )
    raise PinApplyError(f"{rel}: no top-level jobs: line found")


def _ready_unpinned_actions(root: Path, cfg, version: str, run: Run) -> ReadyItem | None:
    """Informational Ready item warning about unpinned actions; never blocks a release."""
    unpinned = [u for u in scan(root) if u.applicable and not u.pinned]
    if not unpinned:
        return None
    n = len(unpinned)
    noun = "action is" if n == 1 else "actions are"
    return ReadyItem(
        "unpinned-actions",
        True,
        f"Warning: {n} {noun} not pinned",
        "Run: whyline release setup workflows --pin",
    )


release_ready.register_ready("unpinned-actions", _ready_unpinned_actions)
release_ready._ALWAYS = release_ready._ALWAYS | {"unpinned-actions"}


def _group_changes(changes: list[Change]) -> dict[Path, list[Change]]:
    grouped: dict[Path, list[Change]] = defaultdict(list)
    for change in changes:
        grouped[change.file].append(change)
    return grouped


def _build_updated_lines(
    before_lines: list[str], file_changes: list[Change]
) -> tuple[list[str], dict[int, str]]:
    expected: dict[int, str] = {}
    after_lines = list(before_lines)
    for change in file_changes:
        idx = change.line - 1
        if idx < 0 or idx >= len(before_lines):
            raise PinApplyError(
                f"{change.file}:{change.line} is out of range (file has {len(before_lines)} lines)"
            )
        old_text, eol = _split_line_ending(before_lines[idx])
        if old_text != change.old:
            raise PinApplyError(
                f"{change.file}:{change.line} changed since plan was created"
            )
        replacement = f"{change.new}{eol}"
        after_lines[idx] = replacement
        expected[idx] = replacement
    return after_lines, expected


def diff(root: Path | str, changes: list[Change]) -> str:
    """Return a unified diff for the planned workflow changes."""
    root_path = Path(root)
    chunks: list[str] = []
    for rel_file, file_changes in _group_changes(changes).items():
        path = root_path / rel_file
        before_lines = path.read_bytes().decode("utf-8").splitlines(keepends=True)
        after_lines, _ = _build_updated_lines(before_lines, file_changes)
        after_split = "".join(after_lines).splitlines(keepends=True)
        rel_str = rel_file.as_posix()
        chunks.extend(
            difflib.unified_diff(
                before_lines,
                after_split,
                fromfile=f"a/{rel_str}",
                tofile=f"b/{rel_str}",
            )
        )
    return "".join(chunks)


def apply(root: Path | str, changes: list[Change]) -> None:
    """Rewrite only the planned lines, verifying every other line is unchanged.

    Restores the original file bytes if verification fails.
    """
    root_path = Path(root)
    for rel_file, file_changes in _group_changes(changes).items():
        path = root_path / rel_file
        raw_before = path.read_bytes()
        before_lines = raw_before.decode("utf-8").splitlines(keepends=True)
        after_lines, _ = _build_updated_lines(before_lines, file_changes)
        after_text = "".join(after_lines)
        expected_lines = after_text.splitlines(keepends=True)
        path.write_bytes(after_text.encode("utf-8"))
        try:
            written_lines = path.read_bytes().decode("utf-8").splitlines(keepends=True)
            if len(written_lines) != len(expected_lines):
                raise PinApplyError(
                    f"{rel_file}: line count changed after write "
                    f"({len(expected_lines)} -> {len(written_lines)})"
                )
            for idx, (exp_line, written_line) in enumerate(
                zip(expected_lines, written_lines)
            ):
                if written_line != exp_line:
                    raise PinApplyError(
                        f"{rel_file}:{idx + 1}: written line does not match planned change"
                    )
        except Exception:
            path.write_bytes(raw_before)
            raise
