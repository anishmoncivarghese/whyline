import json
from pathlib import Path

import pytest

from whyline.connector import claude_app, settings as connector_settings
from whyline.connector.claude_app import (
    AppStatus,
    ClaudeAppError,
    add,
    config_path,
    remove,
    status,
)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    return h


def _make_exe(tmp_path: Path, name: str = "whyline") -> Path:
    exe = tmp_path / "bin" / name
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    exe.chmod(0o755)
    return exe


def test_config_path(home):
    assert config_path() == (
        home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    )


def test_add_to_missing_file(tmp_path, monkeypatch):
    exe = _make_exe(tmp_path)
    monkeypatch.setattr("whyline.connector.claude_app.shutil.which", lambda _: str(exe))

    result = add(str(exe), "/usr/local/bin:/usr/bin")

    assert result == "Added. Restart the Claude app to load it."
    cfg = config_path()
    assert cfg.is_file()
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert data == {
        "mcpServers": {
            "whyline": {
                "command": str(exe),
                "args": ["connector", "serve"],
                "env": {"PATH": "/usr/local/bin:/usr/bin"},
            }
        }
    }
    saved = json.loads(connector_settings.path().read_text(encoding="utf-8"))
    assert isinstance(saved.get("path_saved_at"), str) and saved["path_saved_at"]
    assert status() == AppStatus(
        state="added",
        whyline_path=str(exe),
        path_saved_at=saved["path_saved_at"],
    )


def test_add_keeps_two_other_servers_and_top_level_key(tmp_path):
    cfg = config_path()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    original = {
        "globalShortcut": "Cmd+Shift+Space",
        "mcpServers": {
            "alpha": {"command": "/bin/alpha", "args": ["run"]},
            "beta": {"command": "/bin/beta", "args": []},
        },
    }
    cfg.write_text(json.dumps(original), encoding="utf-8")

    exe = _make_exe(tmp_path)
    add(str(exe), "/opt/bin")

    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert data["globalShortcut"] == "Cmd+Shift+Space"
    assert data["mcpServers"]["alpha"] == {"command": "/bin/alpha", "args": ["run"]}
    assert data["mcpServers"]["beta"] == {"command": "/bin/beta", "args": []}
    assert data["mcpServers"]["whyline"] == {
        "command": str(exe),
        "args": ["connector", "serve"],
        "env": {"PATH": "/opt/bin"},
    }


def test_backup_made_once(tmp_path):
    cfg = config_path()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    original_text = '{"top": 1, "mcpServers": {"other": {"command": "/bin/other"}}}\n'
    cfg.write_text(original_text, encoding="utf-8")

    exe1 = _make_exe(tmp_path, "whyline-1")
    exe2 = _make_exe(tmp_path, "whyline-2")
    add(str(exe1), "/path/one")

    backup = cfg.with_name("claude_desktop_config.json.whyline-backup")
    assert backup.is_file()
    assert backup.read_text(encoding="utf-8") == original_text

    add(str(exe2), "/path/two")
    assert backup.read_text(encoding="utf-8") == original_text


def test_invalid_json_untouched():
    cfg = config_path()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    bad = "{not valid json"
    cfg.write_text(bad, encoding="utf-8")

    with pytest.raises(ClaudeAppError) as err:
        add("/usr/local/bin/whyline", "/usr/local/bin")

    assert str(err.value) == (
        "The Claude app's settings file isn't valid JSON; "
        f"fix or remove it, then try again: {cfg}"
    )
    assert cfg.read_text(encoding="utf-8") == bad
    assert not cfg.with_name("claude_desktop_config.json.whyline-backup").exists()
    assert not connector_settings.path().exists()


def test_readding_updates_entry(tmp_path):
    exe1 = _make_exe(tmp_path, "whyline-old")
    exe2 = _make_exe(tmp_path, "whyline-new")

    add(str(exe1), "/old/path")
    add(str(exe2), "/new/path")

    data = json.loads(config_path().read_text(encoding="utf-8"))
    assert data["mcpServers"]["whyline"] == {
        "command": str(exe2),
        "args": ["connector", "serve"],
        "env": {"PATH": "/new/path"},
    }


def test_status_states(tmp_path, monkeypatch):
    # 1. not added (missing file)
    assert status() == AppStatus(state="not added", whyline_path=None, path_saved_at=None)

    # 2. not added (file exists without whyline entry)
    cfg = config_path()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps({"mcpServers": {"other": {"command": "/bin/x"}}}), encoding="utf-8")
    assert status() == AppStatus(state="not added", whyline_path=None, path_saved_at=None)

    # 3. added
    exe = _make_exe(tmp_path)
    monkeypatch.setattr("whyline.connector.claude_app.shutil.which", lambda _: str(exe))
    add(str(exe), "/usr/bin")
    st = status()
    assert st.state == "added"
    assert st.whyline_path == str(exe)
    assert st.path_saved_at is not None

    # 4. points elsewhere (different shutil.which)
    other_exe = _make_exe(tmp_path, "whyline-other")
    monkeypatch.setattr("whyline.connector.claude_app.shutil.which", lambda _: str(other_exe))
    assert status().state == "points elsewhere"

    # 5. points elsewhere (file no longer exists even if which matches)
    monkeypatch.setattr("whyline.connector.claude_app.shutil.which", lambda _: str(exe))
    exe.unlink()
    assert status().state == "points elsewhere"

    # 6. unreadable
    cfg.write_text("{broken", encoding="utf-8")
    st = status()
    assert st.state == "unreadable"
    assert st.whyline_path is None


def test_remove_keeps_others(tmp_path):
    cfg = config_path()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(
        json.dumps(
            {
                "theme": "dark",
                "mcpServers": {
                    "alpha": {"command": "/bin/alpha"},
                    "beta": {"command": "/bin/beta"},
                },
            }
        ),
        encoding="utf-8",
    )
    exe = _make_exe(tmp_path)
    add(str(exe), "/usr/bin")

    result = remove()

    assert result != "Not added."
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert data == {
        "theme": "dark",
        "mcpServers": {
            "alpha": {"command": "/bin/alpha"},
            "beta": {"command": "/bin/beta"},
        },
    }


def test_remove_with_no_entry():
    cfg = config_path()
    # Missing file
    assert remove() == "Not added."
    assert not cfg.exists()

    # File without whyline entry is not rewritten
    cfg.parent.mkdir(parents=True, exist_ok=True)
    raw = '{"mcpServers": {"alpha": {"command": "/bin/alpha"}}}'
    cfg.write_text(raw, encoding="utf-8")

    assert remove() == "Not added."
    assert cfg.read_text(encoding="utf-8") == raw
