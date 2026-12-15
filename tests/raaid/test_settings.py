import json
import subprocess
import sys
import types
from datetime import datetime

import pytest

from whyline.agents.schedule import next_due
from whyline.raaid import settings as S


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    return h


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    return r


def _write(repo, text):
    (repo / ".whyline").mkdir(exist_ok=True)
    (repo / ".whyline" / "raaid.toml").write_text(text, encoding="utf-8")


def test_defaults_when_missing(repo):
    s = S.load(repo)
    assert s == S.RaaidSettings()
    assert s.github.on is False and s.github.days == ("mon",) and s.github.at == "09:00"
    assert s.fix.days == ("sat",) and s.fix.max_items == 5 and s.fix.max_minutes == 180
    assert s.fix.agent_budget == 30 and s.fix.max_changed_lines == 400
    assert ".github/**" in s.fix.never_touch


def test_round_trip(repo):
    s = S.RaaidSettings(
        github=S.GithubSection(on=True, schedule="daily", days=("mon",), at="07:30", labels=("bug", "a\"b")),
        fix=S.FixSection(on=True, days=("sat", "sun"), max_items=10, never_touch=("x/**",)),
    )
    S.save(repo, s)
    assert S.load(repo) == s


@pytest.mark.parametrize("text,key", [
    ("[github]\non = 1", "github.on"),
    ("[github]\nschedule = \"monthly\"", "github.schedule"),
    ("[github]\ndays = [\"funday\"]", "github.days"),
    ("[github]\ndays = []", "github.days"),
    ("[github]\nat = \"9am\"", "github.at"),
    ("[github]\nat = \"25:00\"", "github.at"),
    ("[github]\nlabels = \"bug\"", "github.labels"),
    ("[fix]\nmax_items = 0", "fix.max_items"),
    ("[fix]\nmax_items = 11", "fix.max_items"),
    ("[fix]\nmax_items = true", "fix.max_items"),
    ("[fix]\nmax_minutes = 0", "fix.max_minutes"),
    ("[fix]\nagent_budget = \"many\"", "fix.agent_budget"),
    ("[fix]\nmax_changed_lines = -1", "fix.max_changed_lines"),
    ("[fix]\nnever_touch = [1]", "fix.never_touch"),
    ("[fix]\nschedule = 3", "fix.schedule"),
    ("github = 3", "github"),
])
def test_bad_value_names_the_key(repo, text, key):
    _write(repo, text)
    with pytest.raises(S.SettingsError, match=key.replace(".", r"\.")):
        S.load(repo)


def test_unparseable_file(repo):
    _write(repo, "[github\n")
    with pytest.raises(S.SettingsError):
        S.load(repo)


def test_save_refuses_bad_values(repo):
    with pytest.raises(S.SettingsError, match="fix.max_items"):
        S.save(repo, S.RaaidSettings(fix=S.FixSection(max_items=99)))
    assert not (repo / ".whyline" / "raaid.toml").exists()


def test_register_and_unregister(repo, tmp_path, home):
    other = tmp_path / "other"
    other.mkdir()
    S.save(repo, S.RaaidSettings(github=S.GithubSection(on=True)))
    S.save(other, S.RaaidSettings(fix=S.FixSection(on=True)))
    listed = json.loads((home / ".whyline" / "raaid" / "repos.json").read_text())
    assert listed == [str(repo.resolve()), str(other.resolve())]
    S.save(repo, S.RaaidSettings(github=S.GithubSection(on=True), fix=S.FixSection(on=True)))
    assert S.repos() == [str(other.resolve()), str(repo.resolve())]
    S.save(repo, S.RaaidSettings())
    assert S.repos() == [str(other.resolve())]
    S.save(other, S.RaaidSettings())
    assert S.repos() == []
    assert not list((home / ".whyline" / "raaid").glob("*.tmp"))


def test_unregister_with_no_registry_writes_nothing(repo, home):
    S.save(repo, S.RaaidSettings())
    assert not (home / ".whyline" / "raaid" / "repos.json").exists()


def _gh(code):
    def run(cmd, **kw):
        assert cmd == ["gh", "repo", "view", "--json", "nameWithOwner"]
        return subprocess.CompletedProcess(cmd, code, "{}", "")
    return run


def _delivery(monkeypatch, value):
    mod = types.ModuleType("whyline.delivery")
    mod.deliver_as = lambda root: value
    monkeypatch.setitem(sys.modules, "whyline.delivery", mod)


def test_fix_needs_github(repo, monkeypatch):
    _delivery(monkeypatch, "pr")
    assert S.fix_available(repo, run=_gh(1)) == (False, "Fixing needs this repository on GitHub")


def test_fix_needs_gh_installed(repo, monkeypatch):
    _delivery(monkeypatch, "pr")

    def run(cmd, **kw):
        raise FileNotFoundError("gh")
    assert S.fix_available(repo, run=run) == (False, "Fixing needs this repository on GitHub")


def test_fix_needs_pr_delivery(repo, monkeypatch):
    _delivery(monkeypatch, "merge")
    assert S.fix_available(repo, run=_gh(0)) == (
        False, "Fixing needs Deliver as Pull request (Relay → Set up)")


def test_fix_available(repo, monkeypatch):
    _delivery(monkeypatch, "pr")
    assert S.fix_available(repo, run=_gh(0)) == (True, "")


def test_weekly_trigger():
    t = S.trigger(S.FixSection())
    assert (t.kind, t.at, t.days) == ("weekly", "10:00", ("sat",))
    assert next_due(t, now=datetime(2026, 12, 15, 12, 0)) == datetime(2026, 12, 19, 10, 0)


def test_daily_trigger():
    t = S.trigger(S.GithubSection(schedule="daily", at="07:30"))
    assert (t.kind, t.at) == ("daily", "07:30")
    assert next_due(t, now=datetime(2026, 12, 15, 8, 0)) == datetime(2026, 12, 16, 7, 30)
