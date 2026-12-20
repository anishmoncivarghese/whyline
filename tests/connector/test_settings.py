import json
from pathlib import Path

import pytest

from whyline.connector.settings import (
    WAIT_SECONDS,
    ConnectorSettings,
    SettingsError,
    UnknownProject,
    load,
    path,
    projects,
    resolve_project,
    save,
)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    return h


def _write(home: Path, data: object) -> None:
    file = home / ".whyline" / "connector" / "settings.json"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(data), encoding="utf-8")


def _repos(monkeypatch, mapping: dict[str, str]) -> None:
    monkeypatch.setattr("whyline.connector.settings.store.connect", lambda: object())
    monkeypatch.setattr(
        "whyline.connector.settings.setup.list_repos", lambda _conn: mapping
    )


def test_defaults_when_missing():
    assert WAIT_SECONDS == 50
    assert load() == ConnectorSettings()
    assert load() == ConnectorSettings(max_running=3, ask_minutes=10)


def test_defaults_for_missing_keys(home):
    _write(home, {})
    assert load() == ConnectorSettings()
    _write(home, {"max_running": 4})
    assert load() == ConnectorSettings(max_running=4, ask_minutes=10)
    _write(home, {"ask_minutes": 20})
    assert load() == ConnectorSettings(max_running=3, ask_minutes=20)


def test_round_trip():
    settings = ConnectorSettings(max_running=5, ask_minutes=20)
    save(settings)
    assert load() == settings
    assert path().is_file()


def test_bounds_are_accepted(home):
    _write(home, {"max_running": 1, "ask_minutes": 1})
    assert load() == ConnectorSettings(max_running=1, ask_minutes=1)
    _write(home, {"max_running": 6, "ask_minutes": 30})
    assert load() == ConnectorSettings(max_running=6, ask_minutes=30)


_BAD = [
    ("max_running", 0),
    ("max_running", 7),
    ("max_running", -1),
    ("max_running", 1.5),
    ("max_running", "3"),
    ("max_running", True),
    ("max_running", None),
    ("ask_minutes", 0),
    ("ask_minutes", 31),
    ("ask_minutes", -1),
    ("ask_minutes", 10.5),
    ("ask_minutes", "10"),
    ("ask_minutes", True),
    ("ask_minutes", None),
]


@pytest.mark.parametrize("key,value", _BAD)
def test_bad_value_names_the_key(home, key, value):
    _write(home, {key: value})
    with pytest.raises(SettingsError, match=key):
        load()


@pytest.mark.parametrize("key,value", _BAD)
def test_save_refuses_a_bad_value(home, key, value):
    settings = ConnectorSettings(
        max_running=value if key == "max_running" else 3,
        ask_minutes=value if key == "ask_minutes" else 10,
    )
    with pytest.raises(SettingsError, match=key):
        save(settings)
    assert not path().exists()


def test_projects_skips_missing_folder(tmp_path, monkeypatch):
    present = tmp_path / "present"
    present.mkdir()
    gone = tmp_path / "gone"
    _repos(monkeypatch, {"present": str(present), "gone": str(gone)})
    assert projects() == {"present": present}


def test_empty_name_is_no_project(monkeypatch):
    _repos(monkeypatch, {})
    assert resolve_project("") is None


def test_resolve_project_returns_the_folder(tmp_path, monkeypatch):
    present = tmp_path / "present"
    present.mkdir()
    gone = tmp_path / "gone"
    _repos(monkeypatch, {"present": str(present), "gone": str(gone)})
    assert resolve_project("present") == present


@pytest.mark.parametrize("name", ["/tmp", "foo/bar", "foo\\bar", "..", ".hidden", "~/x", "~"])
def test_path_is_refused(tmp_path, monkeypatch, name):
    alpha = tmp_path / "alpha"
    beta = tmp_path / "beta"
    alpha.mkdir()
    beta.mkdir()
    _repos(monkeypatch, {"beta": str(beta), "alpha": str(alpha)})
    with pytest.raises(UnknownProject) as err:
        resolve_project(name)
    assert str(err.value) == (
        "Name a project, not a path. Projects: alpha, beta"
    )


def test_unknown_name_is_refused(tmp_path, monkeypatch):
    alpha = tmp_path / "alpha"
    alpha.mkdir()
    _repos(monkeypatch, {"alpha": str(alpha)})
    with pytest.raises(UnknownProject) as err:
        resolve_project("gamma")
    assert str(err.value) == (
        "Unknown project gamma. Name a project, not a path. Projects: alpha"
    )


def test_missing_folder_is_unknown(tmp_path, monkeypatch):
    present = tmp_path / "present"
    present.mkdir()
    gone = tmp_path / "gone"
    _repos(monkeypatch, {"present": str(present), "gone": str(gone)})
    with pytest.raises(UnknownProject) as err:
        resolve_project("gone")
    assert str(err.value) == (
        "Unknown project gone. Name a project, not a path. Projects: present"
    )


def test_empty_list_hint(monkeypatch):
    _repos(monkeypatch, {})
    hint = "none yet; add one with whyline idea repos add <name> <path>"
    with pytest.raises(UnknownProject) as path_err:
        resolve_project("/tmp")
    assert str(path_err.value) == f"Name a project, not a path. Projects: {hint}"
    with pytest.raises(UnknownProject) as unknown_err:
        resolve_project("gamma")
    assert str(unknown_err.value) == (
        f"Unknown project gamma. Name a project, not a path. Projects: {hint}"
    )
