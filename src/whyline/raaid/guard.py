"""The guard on a RAAID fix: refusal lines for a diff that breaks the fix rules.

A tripwire for honest mistakes by the fixing agent, behind the relay's own
safeguards. It is not a proof against a hostile agent.
"""
from __future__ import annotations

import fnmatch
import re
import subprocess
from pathlib import Path

from whyline.security.rules import load_rules
from whyline.security.secrets import _secret_group, scan_text

ALWAYS_ALLOWED = (
    "docs/sdlc/raaid-fix-*",
    "plans/raaid-fix-*",
    ".whyline/decisions.md",
    ".whyline/raaid.jsonl",
)
_TEST_NAME = ("test_*.py", "*_test.py", "*.test.*", "*.spec.*")
_SKIPS = (
    "pytest.mark.skip",
    "pytest.skip(",
    "xfail",
    "@unittest.skip",
    ".only(",
    "it.skip",
    "describe.skip",
)
_COVERAGE = re.compile(r"(--cov-fail-under(?:=|\s+)|fail_under\s*=\s*)(\d+(?:\.\d+)?)")
_LOCKS = ("uv.lock", "poetry.lock", "package-lock.json", "pnpm-lock.yaml")
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_NOT_DEPS = {"version", "name", "description", "requires-python", "readme", "license", "python"}
_PY_REQ = re.compile(r"""^\s*["']([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*(?:[<>=!~;@,]|["'])""")
_POETRY = re.compile(r"""^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*=\s*(?:["'][\^~<>=!*\d]|\{[^}]*(?:version|git|path))""")
_REQ_TXT = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_NPM_DEP = re.compile(
    r"""^\s*"(@?[A-Za-z0-9][\w./-]*)"\s*:\s*"(?:[\^~<>=*]|\d|workspace:|npm:|git|https?:|file:|latest)""")
_LOCK_NAME = (
    re.compile(r'^\s*name = "([^"]+)"'),
    re.compile(r'^\s*"node_modules/((?:[^"/]*/)*[^"]+)"\s*:'),
    re.compile(r"^\s*'?/?((?:@[^/@']+/)?[^@/':\s]+)@[^:]*:\s*$"),
    re.compile(r"^\s*/((?:@[^/@]+/)?[^/@]+)/[^:]*:\s*$"),
)
_LOCK_META = re.compile(
    r"""^\s*"?(version|resolved|integrity|hash|url|size|sdist|wheels|upload-time|tarball|"""
    r"""specifier|dependencies|resolution|\{ ?url|\{ ?name)"?\s*[=:]?|^\s*\{ ?url""")


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _git(worktree, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=false", *args], cwd=str(worktree),
        capture_output=True, text=True, check=False, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:2])} failed: {proc.stderr.strip()[:200]}")
    return proc.stdout


def _match(path: str, patterns) -> bool:
    return any(fnmatch.fnmatchcase(path, p) for p in patterns)


def _allowed_path(path: str) -> bool:
    return _match(path, ALWAYS_ALLOWED)


def _is_test(path: str) -> bool:
    parts = path.split("/")
    return parts[0] in ("tests", "test") or any(p in ("tests", "test") for p in parts[:-1]) or any(
        fnmatch.fnmatchcase(parts[-1], g) for g in _TEST_NAME)


def _named_packages(items) -> set[str]:
    words: set[str] = set()
    for item in items:
        text = f"{getattr(item, 'title', '') or ''}\n{getattr(item, 'detail', '') or ''}"
        for word in re.findall(r"[A-Za-z0-9@][A-Za-z0-9._/@-]*", text):
            words.add(_norm(word.strip(".,;:@-_/")))
    return words


def _diff_files(diff: str):
    """(path, [(new line number or 0, sign, text)]) per file, from `git diff -U0`-style text."""
    path = ""
    lines: list[tuple[int, str, str]] = []
    files: dict[str, list[tuple[int, str, str]]] = {}
    new_no = 0
    for raw in diff.splitlines():
        if raw.startswith("diff --git "):
            path, lines = "", []
        elif raw.startswith("+++ "):
            target = raw[4:]
            path = target[2:] if target.startswith("b/") else ""
            if path:
                lines = files.setdefault(path, [])
        elif raw.startswith("--- "):
            continue
        elif (m := _HUNK.match(raw)):
            new_no = int(m.group(3))
        elif path and raw[:1] == "+":
            lines.append((new_no, "+", raw[1:]))
            new_no += 1
        elif path and raw[:1] == "-":
            lines.append((0, "-", raw[1:]))
        elif path and raw[:1] == " ":
            lines.append((new_no, " ", raw[1:]))
            new_no += 1
    return files


def _name_status(text: str) -> list[tuple[str, str, str]]:
    out = []
    for row in text.splitlines():
        cols = row.split("\t")
        if len(cols) >= 2 and cols[0]:
            out.append((cols[0][0], cols[1], cols[-1]))
    return out


def _dep_package(path: str, line: str) -> str | None:
    """The package a dependency line names, or None when it is not a dependency line."""
    base = path.rsplit("/", 1)[-1]
    if base.startswith("requirements") and base.endswith(".txt"):
        text = line.strip()
        if not text or text.startswith(("#", "-")):
            return None if not text or text.startswith("#") else ""
        m = _REQ_TXT.match(line)
        return _norm(m.group(1)) if m else ""
    if base == "pyproject.toml":
        m = _PY_REQ.match(line) or _POETRY.match(line)
        if m and m.group(1).lower() not in _NOT_DEPS:
            return _norm(m.group(1))
        return None
    if base == "package.json":
        m = _NPM_DEP.match(line)
        if m and m.group(1) not in _NOT_DEPS:
            return _norm(m.group(1))
    return None


def _lock_name(line: str) -> str | None:
    for rx in _LOCK_NAME:
        m = rx.match(line)
        if m:
            return _norm(m.group(1).split("node_modules/")[-1])
    return None


def _dependency_refusals(path: str, lines, named: set[str], worktree, base) -> list[str]:
    base_name = path.rsplit("/", 1)[-1]
    if base_name in _LOCKS:
        return _lock_refusals(path, named, worktree, base)
    out = []
    for _, sign, text in lines:
        if sign == " ":
            continue
        pkg = _dep_package(path, text)
        if pkg is None:
            continue
        if pkg and pkg in named:
            continue
        out.append(f"{path}: dependency line changed ({text.strip()[:60]}): "
                   "no item names that package")
    return out


def _lock_refusals(path: str, named: set[str], worktree, base) -> list[str]:
    """A lock file may change only inside the blocks of packages an item names."""
    try:
        diff = _git(worktree, "diff", "-U6", base, "--", path)
    except RuntimeError as err:
        return [f"{path}: lock file changed and could not be read ({err})"]
    bad: set[str] = set()
    for _, lines in _diff_files(diff).items():
        current: str | None = None
        for _, sign, text in lines:
            name = _lock_name(text)
            if name is not None and sign != "-":
                current = name
            if sign == " ":
                continue
            if name is not None:
                owner = name
            else:
                owner = current
            if owner is None or owner not in named:
                bad.add(owner or "unknown package")
            elif name is None and not _LOCK_META.match(text) and text.strip() not in ("{", "}", "},", "]", "],"):
                bad.add(owner)
    if not bad:
        return []
    return [f"{path}: lock file changed beyond the named packages ({', '.join(sorted(bad))[:80]})"]


def _secret_value(text: str, rule_id: str, rules) -> str:
    """The value the rule matched on this line, for masking; empty if not found."""
    for rule in rules.rules:
        if rule.id != rule_id or rule.regex is None:
            continue
        for match in rule.regex.finditer(text):
            value = match.group(_secret_group(rule, match))
            if value:
                return value
    return ""


def _secret_lines(path: str, lines, rules) -> list[str]:
    out = []
    for no, sign, text in lines:
        if sign != "+":
            continue
        for f in scan_text(text, path, rules, first_line=no):
            value = _secret_value(text, f.rule, rules)
            shown = f"{value[:4]}…{value[-2:]}" if len(value) > 8 else "****"
            out.append(f"{path}:{no}: {f.rule} {shown} ({len(value)} chars)")
    return out


def check(worktree, base, items, settings) -> list[str]:
    """Refusal lines for the changes on `worktree` since `base`; empty when clean."""
    fix = settings.fix
    spec = f"{base}...HEAD"
    status = _name_status(_git(worktree, "diff", "--name-status", spec))
    diff = _diff_files(_git(worktree, "diff", "-U0", spec))
    named = _named_packages(items)
    rules = load_rules()
    out: list[str] = []

    for letter, old, new in status:
        if letter in "DR" and _is_test(old):
            verb = "deleted" if letter == "D" else "renamed away"
            out.append(f"{old}: test file {verb}")

    changed = {new for _, _, new in status} | {old for _, old, _ in status}
    for path in sorted(p for p in changed if not _allowed_path(p) and _match(p, fix.never_touch)):
        out.append(f"{path}: matches never_touch")

    total = 0
    for path, lines in diff.items():
        if _allowed_path(path):
            continue
        total += sum(1 for _, sign, _ in lines if sign in "+-")
        for no, sign, text in lines:
            if sign != "+":
                continue
            hit = next((s for s in _SKIPS if s in text), None)
            if hit:
                out.append(f"{path}:{no}: added test skip ({hit})")
        out.extend(_coverage_refusals(path, lines))
        out.extend(_dependency_refusals(path, lines, named, worktree, spec))
        out.extend(_secret_lines(path, lines, rules))
    if total > fix.max_changed_lines:
        out.append(f"{total} changed lines is more than max_changed_lines ({fix.max_changed_lines})")
    return out


def _coverage_refusals(path: str, lines) -> list[str]:
    removed = [float(m.group(2)) for _, s, t in lines if s == "-" for m in [_COVERAGE.search(t)] if m]
    out = []
    for no, sign, text in lines:
        m = _COVERAGE.search(text) if sign == "+" else None
        if not m:
            continue
        value = float(m.group(2))
        if not removed or value < max(removed):
            out.append(f"{path}:{no}: lowered coverage threshold ({m.group(2)})")
    return out
