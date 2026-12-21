"""Which agents the Claude connector can ask, and the read-only command for each."""
from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from whyline import account
from whyline import cliargs
from whyline.agents import capabilities
from whyline.relaychat import ask

AGENTS = ("claude", "codex", "grok", "antigravity")
ALIASES = {"gemini": "antigravity"}
DEFAULT_BASE = {
    "claude": ["claude", "-p", "--output-format", "json"],
    "codex": ["codex", "exec", "--color", "never"],
    "grok": ["grok", "--output-format", "json", "-p"],
    "antigravity": ["agy", "-p"],
}


class UnknownAgent(ValueError):
    """The name is not one the connector can ask."""


class NoReadOnlyMode(ValueError):
    """This agent has no verified read-only command."""


@dataclass(frozen=True)
class AgentStatus:
    name: str
    ready: bool
    why: str


def normal(name: str) -> str:
    key = ALIASES.get(name.lower(), name.lower())
    if key not in AGENTS:
        raise UnknownAgent(
            f"Unknown agent {name}; ask one of: {', '.join(AGENTS)}"
        )
    return key


def command(agent: str, folder: Path) -> list[str]:
    base = ask.base_command(folder, agent)
    if base is None:
        base = list(DEFAULT_BASE[agent])
    argv = capabilities.read_only_command(agent, base)
    if argv is None:
        raise NoReadOnlyMode(f"{agent} has no verified read-only mode.")
    # The relay's claude command names .whyline/relay/claude-settings.json,
    # which a project without relay setup, or the empty no-project folder,
    # lacks; claude then refuses to start. Read-only comes from the
    # permission mode, not that file.
    return cliargs.without_missing_settings(argv, folder)


def readiness(*, which=shutil.which, enabled=account.enabled_agents) -> list[AgentStatus]:
    allowed = enabled()
    rows = []
    for name in AGENTS:
        if which(DEFAULT_BASE[name][0]) is None:
            rows.append(AgentStatus(name, False, "not installed"))
        elif name not in allowed:
            rows.append(AgentStatus(name, False, "turned off in whyline"))
        else:
            rows.append(AgentStatus(name, True, ""))
    return rows
