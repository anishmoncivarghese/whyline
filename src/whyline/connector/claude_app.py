"""Manage the whyline MCP server entry in the Claude desktop app config."""
from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from whyline.connector import settings as connector_settings
from whyline.state import atomic_write_json


class ClaudeAppError(ValueError):
    """The Claude app's settings file cannot be safely updated."""


@dataclass(frozen=True)
class AppStatus:
    state: str
    whyline_path: str | None = None
    path_saved_at: str | None = None


def config_path() -> Path:
    return (
        Path.home()
        / "Library"
        / "Application Support"
        / "Claude"
        / "claude_desktop_config.json"
    )


def _backup_path(cfg: Path) -> Path:
    return cfg.with_name(f"{cfg.name}.whyline-backup")


def _invalid_json_message(cfg: Path) -> str:
    return (
        "The Claude app's settings file isn't valid JSON; "
        f"fix or remove it, then try again: {cfg}"
    )


def _read_config(cfg: Path) -> dict[str, object]:
    try:
        data = json.loads(cfg.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ClaudeAppError(_invalid_json_message(cfg)) from exc
    if not isinstance(data, dict):
        raise ClaudeAppError(_invalid_json_message(cfg))
    return data


def _read_path_saved_at() -> str | None:
    file = connector_settings.path()
    if not file.is_file():
        return None
    try:
        loaded = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(loaded, dict):
        return None
    value = loaded.get("path_saved_at")
    return value if isinstance(value, str) else None


def _record_path_saved_at(timestamp: str) -> None:
    file = connector_settings.path()
    data: dict[str, object] = {}
    if file.is_file():
        try:
            loaded = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            loaded = None
        if isinstance(loaded, dict):
            data = dict(loaded)
    data["path_saved_at"] = timestamp
    atomic_write_json(file, data)


def status() -> AppStatus:
    cfg = config_path()
    saved_at = _read_path_saved_at()
    if not cfg.exists():
        return AppStatus(state="not added", whyline_path=None, path_saved_at=saved_at)
    try:
        data = _read_config(cfg)
    except ClaudeAppError:
        return AppStatus(state="unreadable", whyline_path=None, path_saved_at=saved_at)

    servers = data.get("mcpServers")
    if not isinstance(servers, dict) or "whyline" not in servers:
        return AppStatus(state="not added", whyline_path=None, path_saved_at=saved_at)

    entry = servers["whyline"]
    cmd = entry.get("command") if isinstance(entry, dict) else None
    whyline_path = cmd if isinstance(cmd, str) else None
    current = shutil.which("whyline")
    if (
        whyline_path
        and current is not None
        and whyline_path == current
        and Path(whyline_path).exists()
    ):
        state = "added"
    else:
        state = "points elsewhere"
    return AppStatus(state=state, whyline_path=whyline_path, path_saved_at=saved_at)


def add(whyline_path: str, path_env: str) -> str:
    cfg = config_path()
    existed = cfg.exists()
    if existed:
        data = _read_config(cfg)
    else:
        data = {}

    servers = data.get("mcpServers")
    if servers is None:
        servers = {}
        data["mcpServers"] = servers
    elif not isinstance(servers, dict):
        raise ClaudeAppError(_invalid_json_message(cfg))

    if existed:
        backup = _backup_path(cfg)
        if not backup.exists():
            shutil.copy2(cfg, backup)

    servers["whyline"] = {
        "command": str(whyline_path),
        "args": ["connector", "serve"],
        "env": {"PATH": str(path_env)},
    }
    atomic_write_json(cfg, data)
    _record_path_saved_at(datetime.now(timezone.utc).isoformat(timespec="seconds"))
    return "Added. Restart the Claude app to load it."


def remove() -> str:
    cfg = config_path()
    if not cfg.exists():
        return "Not added."
    data = _read_config(cfg)
    servers = data.get("mcpServers")
    if not isinstance(servers, dict) or "whyline" not in servers:
        return "Not added."
    del servers["whyline"]
    atomic_write_json(cfg, data)
    return "Removed. Restart the Claude app to unload it."
