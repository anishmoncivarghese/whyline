"""Limits and named projects for the Claude connector."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from whyline import paths
from whyline.ideas import setup, store
from whyline.state import atomic_write_json

WAIT_SECONDS = 50


class SettingsError(ValueError):
    """A settings value is not one the connector accepts. The message names the key."""


class UnknownProject(ValueError):
    """The name is not a project on the whyline idea repos list."""


@dataclass(frozen=True)
class ConnectorSettings:
    max_running: int = 3
    ask_minutes: int = 10


def path() -> Path:
    return paths.global_whyline_dir() / "connector" / "settings.json"


def _bounded(key: str, value: object, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < low or value > high:
        raise SettingsError(f"{key} must be a whole number from {low} to {high}")
    return value


def load() -> ConnectorSettings:
    file = path()
    if not file.is_file():
        return ConnectorSettings()
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SettingsError(f"settings.json is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise SettingsError("settings.json must be an object")
    max_running = (
        _bounded("max_running", data["max_running"], 1, 6)
        if "max_running" in data
        else 3
    )
    ask_minutes = (
        _bounded("ask_minutes", data["ask_minutes"], 1, 30)
        if "ask_minutes" in data
        else 10
    )
    return ConnectorSettings(max_running=max_running, ask_minutes=ask_minutes)


def save(settings: ConnectorSettings) -> None:
    payload = {
        "max_running": _bounded("max_running", settings.max_running, 1, 6),
        "ask_minutes": _bounded("ask_minutes", settings.ask_minutes, 1, 30),
    }
    atomic_write_json(path(), payload)


def projects() -> dict[str, Path]:
    listed = setup.list_repos(store.connect())
    found: dict[str, Path] = {}
    for name, raw in listed.items():
        folder = Path(raw)
        if folder.is_dir():
            found[name] = folder
    return found


def _names(listed: dict[str, Path]) -> str:
    if not listed:
        return "none yet; add one with whyline idea repos add <name> <path>"
    return ", ".join(sorted(listed))


def resolve_project(name: str) -> Path | None:
    if not name:
        return None
    listed = projects()
    names = _names(listed)
    if "/" in name or "\\" in name or name.startswith((".", "~")):
        raise UnknownProject(f"Name a project, not a path. Projects: {names}")
    folder = listed.get(name)
    if folder is None:
        raise UnknownProject(
            f"Unknown project {name}. Name a project, not a path. Projects: {names}"
        )
    return folder
