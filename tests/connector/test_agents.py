import pytest

from whyline.agents import capabilities
from whyline.connector import agents
from whyline.connector.agents import (
    AGENTS,
    ALIASES,
    DEFAULT_BASE,
    AgentStatus,
    NoReadOnlyMode,
    UnknownAgent,
    command,
    normal,
    readiness,
)


@pytest.mark.parametrize("name", AGENTS)
def test_normal_accepts_each_name(name):
    assert normal(name) == name
    assert normal(name.upper()) == name


def test_gemini_is_antigravity():
    assert ALIASES == {"gemini": "antigravity"}
    assert normal("gemini") == "antigravity"
    assert normal("Gemini") == "antigravity"


def test_unknown_name_is_refused():
    with pytest.raises(UnknownAgent) as err:
        normal("cursor")
    assert str(err.value) == (
        "Unknown agent cursor; ask one of: claude, codex, grok, antigravity"
    )


def test_fallback_base_when_base_command_is_none(tmp_path, monkeypatch):
    monkeypatch.setattr("whyline.relaychat.ask.base_command", lambda folder, agent: None)
    seen = []
    real = capabilities.read_only_command

    def spy(agent, base):
        seen.append((agent, list(base)))
        return real(agent, base)

    monkeypatch.setattr("whyline.agents.capabilities.read_only_command", spy)
    for name in AGENTS:
        expected = real(name, list(DEFAULT_BASE[name]))
        if expected is None:
            with pytest.raises(NoReadOnlyMode):
                command(name, tmp_path)
        else:
            assert command(name, tmp_path) == expected
        assert seen[-1] == (name, DEFAULT_BASE[name])


_BASES = {
    "claude": ["claude", "-p", "--output-format", "json"],
    "codex": ["codex", "exec", "-s", "workspace-write", "--color", "never"],
    "grok": ["grok", "--output-format", "json", "-p"],
    "antigravity": ["agy", "-p"],
}


@pytest.mark.parametrize("name", AGENTS)
def test_command_is_the_read_only_form(name, tmp_path, monkeypatch):
    monkeypatch.setattr(
        "whyline.relaychat.ask.base_command",
        lambda folder, agent: list(_BASES[agent]),
    )
    expected = capabilities.read_only_command(name, list(_BASES[name]))
    assert expected is not None
    assert command(name, tmp_path) == expected


def test_no_read_only_mode_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr("whyline.relaychat.ask.base_command", lambda folder, agent: ["claude"])
    monkeypatch.setattr("whyline.agents.capabilities.read_only_command", lambda agent, base: None)
    with pytest.raises(NoReadOnlyMode):
        command("claude", tmp_path)


def test_readiness_not_installed():
    rows = readiness(which=lambda program: None, enabled=lambda: set(AGENTS))
    assert [row.name for row in rows] == list(AGENTS)
    assert all(isinstance(row, AgentStatus) for row in rows)
    assert all(not row.ready and row.why == "not installed" for row in rows)


def test_readiness_turned_off():
    rows = readiness(which=lambda program: program, enabled=lambda: set())
    assert all(not row.ready and row.why == "turned off in whyline" for row in rows)


def test_readiness_ready():
    rows = readiness(which=lambda program: program, enabled=lambda: set(AGENTS))
    assert all(row.ready and row.why == "" for row in rows)


def test_each_readiness_reason():
    def which(program):
        return None if program == "codex" else program

    rows = {row.name: row for row in readiness(which=which, enabled=lambda: {"claude", "codex"})}
    assert rows["claude"] == AgentStatus("claude", True, "")
    assert rows["codex"] == AgentStatus("codex", False, "not installed")
    assert rows["grok"] == AgentStatus("grok", False, "turned off in whyline")
    assert rows["antigravity"] == AgentStatus("antigravity", False, "turned off in whyline")


def test_a_missing_claude_settings_file_is_dropped(tmp_path, monkeypatch):
    # The relay's claude command names a settings file the empty no-project
    # folder lacks; claude would refuse to start ("Settings file not found").
    base = ["claude", "-p", "--settings", ".whyline/relay/claude-settings.json", "--output-format", "json"]
    monkeypatch.setattr(agents.ask, "base_command", lambda folder, cli: list(base))
    argv = agents.command("claude", tmp_path)
    assert "--settings" not in argv
    assert ".whyline/relay/claude-settings.json" not in argv
    assert argv[argv.index("--permission-mode") + 1] == "plan"


def test_a_present_claude_settings_file_is_kept(tmp_path, monkeypatch):
    settings = tmp_path / ".whyline" / "relay" / "claude-settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text("{}", encoding="utf-8")
    base = ["claude", "-p", "--settings", ".whyline/relay/claude-settings.json"]
    monkeypatch.setattr(agents.ask, "base_command", lambda folder, cli: list(base))
    assert "--settings" in agents.command("claude", tmp_path)
