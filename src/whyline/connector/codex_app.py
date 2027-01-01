"""Register the local Whyline connector through Codex's supported MCP CLI.

Codex owns its TOML serialization. We never rewrite unrelated settings or
credentials, and use a separate name from Whyline's per-agent tools server.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tomllib
from pathlib import Path

from whyline.connector.claude_app import AppStatus
from whyline.connector import lease

SERVER_NAME = "whyline_connector"


class CodexAppError(ValueError):
    pass


def config_path() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"


def _entry() -> dict:
    cfg = config_path()
    if not cfg.exists():
        return {}
    try:
        data = tomllib.loads(cfg.read_text(encoding="utf-8"))
        servers = data.get("mcp_servers", {})
        entry = servers.get(SERVER_NAME, {})
        if not isinstance(entry, dict):
            raise ValueError("server entry must be a table")
        return entry
    except (OSError, ValueError, AttributeError) as exc:
        raise CodexAppError(f"Cannot read Codex MCP settings: {cfg}") from exc


def status() -> AppStatus:
    try:
        entry = _entry()
    except CodexAppError:
        return AppStatus("unreadable")
    if not entry:
        return AppStatus("not added")
    command = entry.get("command")
    args = entry.get("args")
    correct = (
        isinstance(command, str)
        and command == shutil.which("whyline")
        and Path(command).is_file()
        and args == ["connector", "serve", "--workflows"]
        and entry.get("enabled", True)
    )
    if entry.get("enabled", True) is False:
        return AppStatus("disabled", command if isinstance(command, str) else None)
    return AppStatus("added" if correct else "points elsewhere", command if isinstance(command, str) else None)


def _change(arguments: list[str], *, runner=None) -> None:
    codex = shutil.which("codex")
    if codex is None:
        raise CodexAppError("Codex CLI isn't on your PATH. Install it before adding the connector.")
    cfg = config_path()
    try:
        with lease.claim(cfg.with_name("whyline-connector-setup.lock")) as acquired:
            if not acquired:
                raise CodexAppError("Another Whyline Codex setup is already running")
            _entry()  # A malformed settings file must never be changed.
            backup = cfg.with_name(cfg.name + ".whyline-backup")
            if cfg.is_file() and not backup.exists():
                shutil.copy2(cfg, backup)
                if os.name != "nt":
                    backup.chmod(0o600)
            result = (runner or subprocess.run)(
                [codex, "mcp", *arguments], capture_output=True, text=True,
                stdin=subprocess.DEVNULL, timeout=30, check=False,
            )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CodexAppError(f"Codex could not update its MCP settings: {exc}") from exc
    if result.returncode:
        raise CodexAppError((result.stderr or result.stdout or "Codex MCP setup failed").strip())


def add(whyline_path: str, path_env: str, *, runner=None) -> str:
    _change([
        "add", SERVER_NAME, "--env", f"PATH={path_env}", "--",
        str(whyline_path), "connector", "serve", "--workflows",
    ], runner=runner)
    return "Added. Restart Codex or open a new chat to load Whyline's workflow tools."


def remove(*, runner=None) -> str:
    if not _entry():
        return "Not added."
    _change(["remove", SERVER_NAME], runner=runner)
    return "Removed. Restart Codex or open a new chat to unload the connector."
