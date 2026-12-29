"""Built-in AST-based security code check for Python files."""

from __future__ import annotations

import ast
import re
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from whyline.security.contents import _pattern_regex
from whyline.security.findings import Finding, make_fingerprint

MAX_FILE_BYTES = 1024 * 1024  # 1 MB

_INLINE_ALLOW = re.compile(r"#\s*whyline:\s*allow\s+([A-Za-z0-9_-]+)\s+(\S.*)$")

_SAFE_YAML_LOADERS = frozenset({"SafeLoader", "CSafeLoader", "BaseLoader", "CBaseLoader"})
_SENSITIVE_HASH_NAMES = ("password", "token", "secret", "sign")
_AUTH_ASSERT_NAMES = ("user", "admin", "auth", "permission")
_SUBPROCESS_FUNCS = frozenset(
    {"run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput"}
)


@dataclass(frozen=True)
class _Rule:
    id: str
    severity: str
    title: str
    fix_hint: str


RULES: dict[str, _Rule] = {
    "shell-true": _Rule(
        "shell-true",
        "high",
        "Shell execution with shell=True or dynamic command string",
        "Pass an argument list with shell=False instead of invoking a shell.",
    ),
    "eval-exec": _Rule(
        "eval-exec",
        "high",
        "Dynamic eval/exec call",
        "Avoid eval/exec on non-literals; use ast.literal_eval or explicit dispatch.",
    ),
    "unsafe-load": _Rule(
        "unsafe-load",
        "high",
        "Unsafe deserialisation call",
        "Use json or yaml.safe_load (or SafeLoader) instead of unsafe loaders.",
    ),
    "no-verify": _Rule(
        "no-verify",
        "high",
        "TLS certificate verification disabled",
        "Keep TLS verification enabled using the default trusted certificate store.",
    ),
    "sql-format": _Rule(
        "sql-format",
        "medium",
        "SQL query built with string formatting or concatenation",
        "Use parameterised queries instead of formatting values into SQL strings.",
    ),
    "weak-hash": _Rule(
        "weak-hash",
        "medium",
        "Weak hash (MD5/SHA1) used for sensitive data",
        "Use a strong hash or KDF (e.g. hashlib.sha256, scrypt, or argon2) instead.",
    ),
    "mktemp": _Rule(
        "mktemp",
        "medium",
        "Insecure tempfile.mktemp usage",
        "Use tempfile.mkstemp or tempfile.NamedTemporaryFile instead of mktemp.",
    ),
    "bind-all": _Rule(
        "bind-all",
        "low",
        "Service bound to all interfaces (0.0.0.0)",
        "Bind to 127.0.0.1 unless public network exposure is intentional.",
    ),
    "assert-auth": _Rule(
        "assert-auth",
        "low",
        "Security check implemented with assert",
        "Use an explicit if-check and raise an exception instead of assert (stripped under -O).",
    ),
    "unparsed": _Rule(
        "unparsed",
        "low",
        "Could not parse Python file",
        "Fix the syntax error so the code check can inspect this file.",
    ),
}


def _normalise_line(line: str) -> str:
    return " ".join(line.strip().split())


def _is_inline_allowed(lines: list[str], lineno: int, rule_id: str, end_lineno: int | None = None) -> bool:
    for ln in {lineno, end_lineno or lineno}:
        if 1 <= ln <= len(lines):
            m = _INLINE_ALLOW.search(lines[ln - 1])
            if m and m.group(1) == rule_id:
                return True
    return False


def _make_finding(rule_id: str, rel: str, lineno: int, lines: list[str]) -> Finding:
    rule = RULES[rule_id]
    raw = lines[lineno - 1] if 1 <= lineno <= len(lines) else ""
    norm = _normalise_line(raw)
    return Finding(
        kind="code",
        rule=rule.id,
        title=rule.title,
        severity=rule.severity,
        path=rel,
        line=lineno,
        preview=norm[:120],
        fingerprint=make_fingerprint("code", rule.id, rel, norm),
        fix_hint=rule.fix_hint,
        source="builtin",
    )


def _is_test_path(rel: str) -> bool:
    return rel == "tests" or rel.startswith("tests/") or "/tests/" in rel


def _tracked_files(root: Path, run: Callable) -> list[str]:
    try:
        res = run(["git", "ls-files"], cwd=str(root), capture_output=True, text=True)
    except (OSError, subprocess.SubprocessError):
        return []
    if getattr(res, "returncode", 1) != 0:
        return []
    return [line.strip() for line in (getattr(res, "stdout", "") or "").splitlines() if line.strip()]


def _is_str_literal(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _is_literal(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant)


def _has_non_literal(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return False
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _has_non_literal(node.left) or _has_non_literal(node.right)
    return True


def _is_dynamic_string(node: ast.AST) -> bool:
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Mod, ast.Add)):
        return _has_non_literal(node)
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "format"
        and _is_str_literal(node.func.value)
    ):
        return True
    return False


def _contains_0000(node: ast.AST) -> bool:
    if _is_str_literal(node) and node.value == "0.0.0.0":
        return True
    if isinstance(node, (ast.Tuple, ast.List)) and node.elts:
        return _is_str_literal(node.elts[0]) and node.elts[0].value == "0.0.0.0"
    return False


class _Checker(ast.NodeVisitor):
    def __init__(self, rel: str, lines: list[str]) -> None:
        self.rel = rel
        self.lines = lines
        self.findings: list[Finding] = []
        self._aliases: dict[str, str] = {}
        self._from_imports: dict[str, tuple[str, str]] = {}
        self._func_stack: list[str] = []
        self._assign_stack: list[list[str]] = []

    def _emit(self, rule_id: str, node: ast.AST) -> None:
        lineno = getattr(node, "lineno", 1)
        end_lineno = getattr(node, "end_lineno", lineno)
        if _is_inline_allowed(self.lines, lineno, rule_id, end_lineno):
            return
        self.findings.append(_make_finding(rule_id, self.rel, lineno, self.lines))

    def _resolve_call(self, func: ast.AST) -> tuple[str | None, str | None]:
        """Return (module_name, attr_name) for a call target."""
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            mod = self._aliases.get(func.value.id, func.value.id)
            return mod, func.attr
        if isinstance(func, ast.Name):
            if func.id in self._from_imports:
                return self._from_imports[func.id]
            return None, func.id
        return None, None

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self._aliases[alias.asname or alias.name] = alias.name
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        mod = node.module or ""
        for alias in node.names:
            self._from_imports[alias.asname or alias.name] = (mod, alias.name)
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._func_stack.append(node.name)
        self.generic_visit(node)
        self._func_stack.pop()

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._func_stack.append(node.name)
        self.generic_visit(node)
        self._func_stack.pop()

    def _target_names(self, target: ast.AST) -> list[str]:
        names: list[str] = []
        for n in ast.walk(target):
            if isinstance(n, ast.Name):
                names.append(n.id)
            elif isinstance(n, ast.Attribute):
                names.append(n.attr)
        return names

    def visit_Assign(self, node: ast.Assign) -> None:
        names: list[str] = []
        for t in node.targets:
            names.extend(self._target_names(t))
        self._assign_stack.append(names)
        self.generic_visit(node)
        self._assign_stack.pop()

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._assign_stack.append(self._target_names(node.target))
        self.generic_visit(node)
        self._assign_stack.pop()

    def visit_Assert(self, node: ast.Assert) -> None:
        for child in ast.walk(node.test):
            name = ""
            if isinstance(child, ast.Name):
                name = child.id.lower()
            elif isinstance(child, ast.Attribute):
                name = child.attr.lower()
            if name and any(tok in name for tok in _AUTH_ASSERT_NAMES):
                self._emit("assert-auth", node)
                break
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        mod, attr = self._resolve_call(node.func)
        self._check_shell_true(node, mod, attr)
        self._check_eval_exec(node, mod, attr)
        self._check_unsafe_load(node, mod, attr)
        self._check_no_verify(node, mod, attr)
        self._check_sql_format(node)
        self._check_weak_hash(node, mod, attr)
        self._check_mktemp(node, mod, attr)
        self._check_bind_all(node)
        self.generic_visit(node)

    def _check_shell_true(self, node: ast.Call, mod: str | None, attr: str | None) -> None:
        if mod == "os" and attr in ("system", "popen"):
            if node.args and not _is_str_literal(node.args[0]):
                self._emit("shell-true", node)
            return
        if mod == "subprocess" and attr in _SUBPROCESS_FUNCS:
            for kw in node.keywords:
                if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                    self._emit("shell-true", node)
                    return
            cmd_arg = node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg == "args"), None)
            if cmd_arg is not None and _is_dynamic_string(cmd_arg):
                self._emit("shell-true", node)

    def _check_eval_exec(self, node: ast.Call, mod: str | None, attr: str | None) -> None:
        if mod in (None, "builtins") and attr in ("eval", "exec"):
            if node.args and not _is_literal(node.args[0]):
                self._emit("eval-exec", node)

    def _check_unsafe_load(self, node: ast.Call, mod: str | None, attr: str | None) -> None:
        if mod in ("pickle", "marshal") and attr in ("load", "loads"):
            if node.args and not _is_literal(node.args[0]):
                self._emit("unsafe-load", node)
            return
        if mod == "yaml" and attr == "load":
            loader = next((kw.value for kw in node.keywords if kw.arg == "Loader"), None)
            if loader is None and len(node.args) >= 2:
                loader = node.args[1]
            if loader is None or not self._is_safe_yaml_loader(loader):
                self._emit("unsafe-load", node)

    def _is_safe_yaml_loader(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return node.id in _SAFE_YAML_LOADERS
        if isinstance(node, ast.Attribute):
            return node.attr in _SAFE_YAML_LOADERS
        return False

    def _check_no_verify(self, node: ast.Call, mod: str | None, attr: str | None) -> None:
        if mod == "ssl" and attr == "_create_unverified_context":
            self._emit("no-verify", node)
            return
        for kw in node.keywords:
            if kw.arg == "verify" and isinstance(kw.value, ast.Constant) and kw.value.value is False:
                self._emit("no-verify", node)
                return

    def _check_sql_format(self, node: ast.Call) -> None:
        if not (isinstance(node.func, ast.Attribute) and node.func.attr == "execute" and node.args):
            return
        first = node.args[0]
        if isinstance(first, ast.JoinedStr):
            self._emit("sql-format", node)
        elif isinstance(first, ast.BinOp) and isinstance(first.op, ast.Mod):
            self._emit("sql-format", node)
        elif isinstance(first, ast.BinOp) and isinstance(first.op, ast.Add) and _has_non_literal(first):
            self._emit("sql-format", node)

    def _check_weak_hash(self, node: ast.Call, mod: str | None, attr: str | None) -> None:
        is_weak = mod == "hashlib" and attr in ("md5", "sha1")
        if (
            not is_weak
            and mod == "hashlib"
            and attr == "new"
            and node.args
            and _is_str_literal(node.args[0])
            and node.args[0].value.lower() in ("md5", "sha1")
        ):
            is_weak = True
        if not is_weak:
            return
        context_names = [
            *self._func_stack,
            *(n for group in self._assign_stack for n in group),
        ]
        if any(tok in name.lower() for name in context_names for tok in _SENSITIVE_HASH_NAMES):
            self._emit("weak-hash", node)

    def _check_mktemp(self, node: ast.Call, mod: str | None, attr: str | None) -> None:
        if mod == "tempfile" and attr == "mktemp":
            self._emit("mktemp", node)

    def _check_bind_all(self, node: ast.Call) -> None:
        for kw in node.keywords:
            if kw.arg and any(k in kw.arg.lower() for k in ("host", "bind")) and _contains_0000(kw.value):
                self._emit("bind-all", node)
                return
        if isinstance(node.func, ast.Attribute) and node.func.attr == "bind" and node.args:
            if _contains_0000(node.args[0]):
                self._emit("bind-all", node)


def check(
    root: Path | str,
    files: list[str] | None = None,
    *,
    skip_paths: Iterable[str] = (),
    run: Callable = subprocess.run,
    notes: list[str] | None = None,
) -> list[Finding]:
    """Parse tracked Python files with `ast` and return code-security findings."""
    root = Path(root)
    patterns = [_pattern_regex(p.strip().lstrip("/")) for p in skip_paths if p.strip()]
    candidates = _tracked_files(root, run) if files is None else list(files)
    findings: list[Finding] = []
    for raw_rel in candidates:
        rel = raw_rel.replace("\\", "/")
        while rel.startswith("./"):
            rel = rel[2:]
        rel = rel.lstrip("/")
        if not rel.endswith(".py"):
            continue
        if _is_test_path(rel):
            continue
        if any(p.match(rel) for p in patterns):
            continue
        path = root / rel
        if not path.is_file():
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size > MAX_FILE_BYTES:
            if notes is not None:
                notes.append(f"{rel}: skipped (over 1 MB)")
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lines = text.splitlines()
        try:
            tree = ast.parse(text, filename=rel)
        except (SyntaxError, ValueError, RecursionError) as exc:
            # ValueError: a null byte on Python 3.11
            lineno = getattr(exc, "lineno", None) or 1
            if not _is_inline_allowed(lines, lineno, "unparsed"):
                findings.append(_make_finding("unparsed", rel, lineno, lines))
            continue
        checker = _Checker(rel, lines)
        try:
            checker.visit(tree)
        except RecursionError:
            findings.append(_make_finding("unparsed", rel, 1, lines))
            continue
        findings.extend(checker.findings)
    return findings
