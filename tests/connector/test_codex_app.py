from types import SimpleNamespace
import json
import tomllib

import pytest

from whyline.connector import codex_app


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setattr(codex_app.shutil, "which", lambda name: f"/opt/bin/{name}")
    cfg = codex_app.config_path()
    cfg.parent.mkdir()
    return cfg


def test_add_uses_supported_cli_preserves_other_config_and_backs_up(config):
    before = '# keep my settings\nmodel = "chosen"\n[mcp_servers.other]\ncommand = "other"\n'
    config.write_text(before)
    calls = []
    def run(argv, **kw):
        calls.append((argv, kw))
        assert config.read_text() == before  # Codex, not our serializer, owns TOML updates.
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    message = codex_app.add("/opt/bin/whyline", "/nvm/bin:/usr/bin", runner=run)
    assert calls[0][0] == ["/opt/bin/codex", "mcp", "add", "whyline_connector", "--env",
                            "PATH=/nvm/bin:/usr/bin", "--", "/opt/bin/whyline",
                            "connector", "serve", "--workflows"]
    assert "Restart Codex" in message
    assert config.with_name("config.toml.whyline-backup").read_text() == before
    assert "shell" not in calls[0][1]


def test_malformed_toml_never_invokes_cli(config):
    config.write_text("not valid [ TOML")
    calls = []
    with pytest.raises(codex_app.CodexAppError):
        codex_app.add("/bin/whyline", "", runner=lambda *a, **k: calls.append(a))
    assert calls == []
    assert codex_app.status().state == "unreadable"


def test_status_validates_command_and_workflow_arguments(config, tmp_path, monkeypatch):
    exe = tmp_path / "whyline"
    exe.touch()
    monkeypatch.setattr(codex_app.shutil, "which", lambda name: str(exe))
    config.write_text('[mcp_servers.whyline_connector]\ncommand = ' + json.dumps(str(exe)) +
                      '\nargs = ["connector", "serve", "--workflows"]\n')
    assert tomllib.loads(config.read_text())
    assert codex_app.status().state == "added"
    config.write_text(config.read_text().replace(', "--workflows"', ''))
    assert codex_app.status().state == "points elsewhere"


def test_remove_only_names_our_server(config):
    config.write_text('[mcp_servers.whyline_connector]\ncommand = "whyline"\n')
    calls = []
    codex_app.remove(runner=lambda argv, **kw: calls.append(argv) or SimpleNamespace(returncode=0))
    assert calls == [["/opt/bin/codex", "mcp", "remove", "whyline_connector"]]


def test_cli_setup_codex_and_workflow_mode(monkeypatch, capsys):
    from whyline import cli
    from whyline.connector import serve
    calls = []
    monkeypatch.setattr("shutil.which", lambda n: "/bin/whyline")
    monkeypatch.setattr(codex_app, "add", lambda *a: calls.append(a) or "Added to Codex")
    assert cli.main(["connector", "setup", "--client", "codex"]) == 0
    assert "Added to Codex" in capsys.readouterr().out
    monkeypatch.setattr(serve, "serve", lambda **kw: calls.append(kw) or 0)
    assert cli.main(["connector", "serve", "--workflows"]) == 0
    assert calls[-1] == {"workflows": True}


def test_backup_failure_is_a_useful_error_and_never_runs_cli(config, monkeypatch):
    config.write_text('model = "chosen"\n')
    def denied(*a):
        raise PermissionError("cannot write backup")
    monkeypatch.setattr(codex_app.shutil, "copy2", denied)
    with pytest.raises(codex_app.CodexAppError, match="cannot write backup"):
        codex_app.add("/bin/whyline", "", runner=lambda *a, **k: pytest.fail("must not run"))
    assert config.read_text() == 'model = "chosen"\n'


def test_duplicate_setup_is_refused_by_os_lease(config):
    from whyline.connector import lease
    with lease.claim(config.with_name("whyline-connector-setup.lock")) as acquired:
        assert acquired
        with pytest.raises(codex_app.CodexAppError, match="already running"):
            codex_app.add("/bin/whyline", "", runner=lambda *a, **k: pytest.fail("must not run"))


def test_disabled_status_is_distinct_and_backup_is_not_replaced(config):
    config.write_text('[mcp_servers.whyline_connector]\nenabled = false\ncommand = "old"\n')
    assert codex_app.status().state == "disabled"
    backup = config.with_name("config.toml.whyline-backup")
    backup.write_text("original settings")
    codex_app.add("/bin/whyline", "", runner=lambda *a, **k: SimpleNamespace(returncode=0))
    assert backup.read_text() == "original settings"
