"""Tests verifying that the Claude connector only runs agents in read-only mode
and never calls write/orchestration subsystems.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from whyline import cliargs

from whyline.agents import capabilities
from whyline.connector import agents
from whyline.relaychat import ask

REPO_ROOT = Path(__file__).resolve().parents[2]
CONNECTOR_DIR = REPO_ROOT / "src" / "whyline" / "connector"

FORBIDDEN_SINGLE_FLAGS = (
    "--dangerously-skip-permissions",
    "--yolo",
    "--always-approve",
)
FORBIDDEN_FLAG_PAIRS = (
    ("--mode", "accept-edits"),
    ("--mode", "auto"),
    ("-s", "workspace-write"),
)
FORBIDDEN_CALLEE_SEGMENTS = frozenset({
    "relay",
    "queue",
    "release",
    "pullrequest",
    "pull_request",
})


@pytest.mark.parametrize("agent", agents.AGENTS)
def test_agent_command_is_read_only_and_has_no_write_flags(agent, tmp_path):
    base = ask.base_command(tmp_path, agent)
    if base is None:
        base = list(agents.DEFAULT_BASE[agent])

    expected = capabilities.read_only_command(agent, base)
    assert expected is not None, f"{agent} has no verified read-only command"
    # A --settings file the folder lacks is dropped, or claude won't start.
    expected = cliargs.without_missing_settings(expected, tmp_path)

    argv = agents.command(agent, tmp_path)
    assert argv == expected

    for flag in FORBIDDEN_SINGLE_FLAGS:
        assert flag not in argv, f"{agent} argv must not contain {flag}: {argv}"

    for first, second in FORBIDDEN_FLAG_PAIRS:
        assert f"{first}={second}" not in argv, (
            f"{agent} argv must not contain {first}={second}: {argv}"
        )
        pairs = list(zip(argv, argv[1:]))
        assert (first, second) not in pairs, (
            f"{agent} argv must not contain {first} {second}: {argv}"
        )


def _dotted_name(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, ast.Attribute):
        return [*_dotted_name(node.value), node.attr]
    return []


def _contains_git_push(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return "git push" in node.value.lower()
    if isinstance(node, (ast.List, ast.Tuple)):
        tokens = [
            elt.value.lower()
            for elt in node.elts
            if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
        ]
        if any("git push" in tok for tok in tokens):
            return True
        if ("git", "push") in list(zip(tokens, tokens[1:])):
            return True
    return False


class _ConnectorCallScanner(ast.NodeVisitor):
    def __init__(self, module_name: str, file_path: Path) -> None:
        self.module_name = module_name
        self.file_path = file_path
        self.func_stack: list[str] = []
        self.violations: list[str] = []

    def _in_allowed_subprocess_scope(self) -> bool:
        if self.module_name in ("claude_app", "codex_app"):
            return True
        if self.module_name == "jobs" and "run_job" in self.func_stack:
            return True
        return False

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.func_stack.append(node.name)
        self.generic_visit(node)
        self.func_stack.pop()

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.func_stack.append(node.name)
        self.generic_visit(node)
        self.func_stack.pop()

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            segments = {part.lower() for part in alias.name.split(".")}
            bad = segments & FORBIDDEN_CALLEE_SEGMENTS
            if bad:
                self.violations.append(
                    f"{self.file_path.name}:{node.lineno}: forbidden import {alias.name}"
                )
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        mod_parts = [p.lower() for p in (node.module or "").split(".") if p]
        for alias in node.names:
            parts = [*mod_parts, alias.name.lower()]
            bad = set(parts) & FORBIDDEN_CALLEE_SEGMENTS
            if bad:
                self.violations.append(
                    f"{self.file_path.name}:{node.lineno}: forbidden import from "
                    f"{node.module}.{alias.name}"
                )
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        parts = [p.lower() for p in _dotted_name(node.func)]
        if parts:
            bad = set(parts) & FORBIDDEN_CALLEE_SEGMENTS
            if bad:
                self.violations.append(
                    f"{self.file_path.name}:{node.lineno}: forbidden call {'.'.join(parts)}"
                )
            if "subprocess" in parts and not self._in_allowed_subprocess_scope():
                scope = ".".join([self.module_name, *self.func_stack])
                self.violations.append(
                    f"{self.file_path.name}:{node.lineno}: subprocess call "
                    f"{'.'.join(parts)} outside jobs.run_job/claude_app (in {scope})"
                )

        for arg in node.args:
            if _contains_git_push(arg):
                self.violations.append(
                    f"{self.file_path.name}:{node.lineno}: forbidden git push argument"
                )
        for kw in node.keywords:
            if _contains_git_push(kw.value):
                self.violations.append(
                    f"{self.file_path.name}:{node.lineno}: forbidden git push keyword argument"
                )

        self.generic_visit(node)


def test_connector_ast_has_no_forbidden_calls():
    # Workflows are an explicitly enabled, separate write surface. The
    # original questions path must still never invoke orchestration.
    py_files = sorted(p for p in CONNECTOR_DIR.glob("*.py")
                      if p.stem not in ("workflows", "workflow_tools"))
    assert py_files, f"No Python files found in {CONNECTOR_DIR}"

    violations: list[str] = []
    for file_path in py_files:
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        scanner = _ConnectorCallScanner(file_path.stem, file_path)
        scanner.visit(tree)
        violations.extend(scanner.violations)

    assert not violations, "Forbidden calls found in src/whyline/connector/:\n" + "\n".join(
        violations
    )
