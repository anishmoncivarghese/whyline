"""RAAID settings: ``.whyline/raaid.toml`` and the repositories the heartbeat looks after."""
from __future__ import annotations

import importlib
import json
import os
import re
import subprocess
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from whyline.agents.definitions import DAYS, Trigger

SCHEDULES = ("daily", "weekly")
_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class SettingsError(ValueError):
    pass


@dataclass(frozen=True)
class GithubSection:
    on: bool = False
    schedule: str = "weekly"
    days: tuple[str, ...] = ("mon",)
    at: str = "09:00"
    labels: tuple[str, ...] = ()


@dataclass(frozen=True)
class FixSection:
    on: bool = False
    schedule: str = "weekly"
    days: tuple[str, ...] = ("sat",)
    at: str = "10:00"
    max_items: int = 5
    max_minutes: int = 180
    agent_budget: int = 30
    max_changed_lines: int = 400
    never_touch: tuple[str, ...] = (".github/**", ".whyline/**", "**/secrets*", "**/*.pem")


@dataclass(frozen=True)
class RaaidSettings:
    github: GithubSection = field(default_factory=GithubSection)
    fix: FixSection = field(default_factory=FixSection)


def path(root: Path) -> Path:
    return Path(root) / ".whyline" / "raaid.toml"


def repos_path() -> Path:
    return Path.home() / ".whyline" / "raaid" / "repos.json"


def _bad(key: str, why: str) -> SettingsError:
    return SettingsError(f"raaid.toml: {key} {why}")


def _text(section: str, data: dict, key: str, default: str) -> str:
    value = data.get(key, default)
    if not isinstance(value, str):
        raise _bad(f"{section}.{key}", "must be text")
    return value


def _strings(section: str, data: dict, key: str, default: tuple[str, ...]) -> tuple[str, ...]:
    value = data.get(key, list(default))
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise _bad(f"{section}.{key}", "must be a list of text")
    return tuple(value)


def _int(section: str, data: dict, key: str, default: int, low: int, high: int | None = None) -> int:
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < low or (high is not None and value > high):
        span = f"{low}..{high}" if high is not None else f"{low} or more"
        raise _bad(f"{section}.{key}", f"must be a whole number, {span}")
    return value


def _when(section: str, data: dict, default) -> dict:
    on = data.get("on", default.on)
    if not isinstance(on, bool):
        raise _bad(f"{section}.on", "must be true or false")
    schedule = _text(section, data, "schedule", default.schedule)
    if schedule not in SCHEDULES:
        raise _bad(f"{section}.schedule", "must be daily or weekly")
    days = _strings(section, data, "days", default.days)
    if schedule == "weekly" and (not days or any(d not in DAYS for d in days)):
        raise _bad(f"{section}.days", f"must list days from {', '.join(DAYS)}")
    at = _text(section, data, "at", default.at)
    if not _TIME.match(at):
        raise _bad(f"{section}.at", "must be a 24-hour time like 09:00")
    return {"on": on, "schedule": schedule, "days": days, "at": at}


def _table(data: dict, key: str) -> dict:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise _bad(key, "must be a table")
    return value


def load(root: Path) -> RaaidSettings:
    file = path(root)
    if not file.is_file():
        return RaaidSettings()
    try:
        data = tomllib.loads(file.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, OSError, UnicodeDecodeError) as exc:
        raise SettingsError(f"raaid.toml: cannot read it: {exc}") from exc
    gh, fx = _table(data, "github"), _table(data, "fix")
    d_gh, d_fx = GithubSection(), FixSection()
    github = GithubSection(**_when("github", gh, d_gh), labels=_strings("github", gh, "labels", d_gh.labels))
    fix = FixSection(
        **_when("fix", fx, d_fx),
        max_items=_int("fix", fx, "max_items", d_fx.max_items, 1, 10),
        max_minutes=_int("fix", fx, "max_minutes", d_fx.max_minutes, 1),
        agent_budget=_int("fix", fx, "agent_budget", d_fx.agent_budget, 1),
        max_changed_lines=_int("fix", fx, "max_changed_lines", d_fx.max_changed_lines, 1),
        never_touch=_strings("fix", fx, "never_touch", d_fx.never_touch),
    )
    return RaaidSettings(github=github, fix=fix)


def _validated(settings: RaaidSettings) -> None:
    """Refuse values load would refuse, so a saved file always loads again."""
    for name in ("github", "fix"):
        section = getattr(settings, name)
        _when(name, {"on": section.on, "schedule": section.schedule,
                     "days": list(section.days), "at": section.at}, section)
    fx = settings.fix
    _int("fix", {"max_items": fx.max_items}, "max_items", 5, 1, 10)
    for key in ("max_minutes", "agent_budget", "max_changed_lines"):
        _int("fix", {key: getattr(fx, key)}, key, 1, 1)


def _q(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def _list(values) -> str:
    return "[" + ", ".join(_q(v) for v in values) + "]"


def _render(settings: RaaidSettings) -> str:
    g, f = settings.github, settings.fix
    on = lambda flag: "true" if flag else "false"  # noqa: E731
    return "\n".join([
        "[github]",
        f"on = {on(g.on)}",
        f"schedule = {_q(g.schedule)}",
        f"days = {_list(g.days)}",
        f"at = {_q(g.at)}",
        f"labels = {_list(g.labels)}",
        "",
        "[fix]",
        f"on = {on(f.on)}",
        f"schedule = {_q(f.schedule)}",
        f"days = {_list(f.days)}",
        f"at = {_q(f.at)}",
        f"max_items = {f.max_items}",
        f"max_minutes = {f.max_minutes}",
        f"agent_budget = {f.agent_budget}",
        f"max_changed_lines = {f.max_changed_lines}",
        f"never_touch = {_list(f.never_touch)}",
        "",
    ])


def _write_atomic(file: Path, text: str) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=file.parent, prefix=f".{file.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(tmp, file)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def repos() -> list[str]:
    try:
        data = json.loads(repos_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [p for p in data if isinstance(p, str)] if isinstance(data, list) else []


def _register(root: Path, wanted: bool) -> None:
    here = str(Path(root).resolve())
    current = repos()
    updated = [p for p in current if p != here]
    if wanted:
        updated.append(here)
    if updated != current:
        _write_atomic(repos_path(), json.dumps(updated, indent=2) + "\n")


def save(root: Path, settings: RaaidSettings) -> None:
    _validated(settings)
    _write_atomic(path(root), _render(settings))
    _register(root, settings.github.on or settings.fix.on)


def fix_available(root: Path, *, run=subprocess.run) -> tuple[bool, str]:
    try:
        done = run(["gh", "repo", "view", "--json", "nameWithOwner"], cwd=str(root),
                   capture_output=True, text=True, timeout=30)
        on_github = done.returncode == 0
    except (OSError, subprocess.SubprocessError):
        on_github = False
    if not on_github:
        return False, "Fixing needs this repository on GitHub"
    delivery = importlib.import_module("whyline.delivery")
    if delivery.deliver_as(root) != "pr":
        return False, "Fixing needs Deliver as Pull request (Relay → Set up)"
    return True, ""


def trigger(section: GithubSection | FixSection) -> Trigger:
    if section.schedule == "daily":
        return Trigger(kind="daily", at=section.at)
    return Trigger(kind="weekly", at=section.at, days=tuple(section.days))


__all__ = ["SettingsError", "GithubSection", "FixSection", "RaaidSettings", "load", "save",
           "fix_available", "trigger", "repos"]
