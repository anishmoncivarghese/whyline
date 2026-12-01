import json
import subprocess
from types import SimpleNamespace as NS

from whyline.queue import installcheck
from whyline.release.config import ReleaseConfig, Targets

PY = '[project]\nname = "proj"\nversion = "1"\n[project.scripts]\nproj-cli = "x:main"\nother = "x:o"\n'


def cfg(**kw):
    targets = kw.pop("targets", Targets())
    return ReleaseConfig(targets=targets, **kw)


def uv(monkeypatch, found=True):
    monkeypatch.setattr(installcheck.shutil, "which", lambda n: "/bin/uv" if found else None)


def test_pypi_command(tmp_path, monkeypatch):
    uv(monkeypatch)
    (tmp_path / "pyproject.toml").write_text(PY)
    got = installcheck.command(tmp_path, cfg(targets=Targets(pypi=True)), "1.2.3")
    assert got == ["uvx", "--no-cache", "--from", "proj==1.2.3", "proj-cli", "--version"]


def test_pypi_needs_uv_and_scripts(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text(PY)
    uv(monkeypatch, found=False)
    assert installcheck.command(tmp_path, cfg(targets=Targets(pypi=True)), "1") is None
    uv(monkeypatch)
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "p"\n')
    assert installcheck.command(tmp_path, cfg(targets=Targets(pypi=True)), "1") is None


def test_npm_command(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({"name": "pkg", "bin": {"pkg": "a.js"}}))
    got = installcheck.command(tmp_path, cfg(targets=Targets(npm=True)), "2.0.0")
    assert got == ["npx", "--yes", "pkg@2.0.0", "--version"]
    (tmp_path / "package.json").write_text(json.dumps({"name": "pkg"}))
    assert installcheck.command(tmp_path, cfg(targets=Targets(npm=True)), "2.0.0") is None


def test_off_and_configured(tmp_path, monkeypatch):
    uv(monkeypatch)
    (tmp_path / "pyproject.toml").write_text(PY)
    t = Targets(pypi=True)
    assert installcheck.command(tmp_path, cfg(targets=t, install_check="off"), "1") is None
    got = installcheck.command(tmp_path, cfg(install_check='tool "a b" {version}'), "3.1")
    assert got == ["tool", "a b", "3.1"]


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def test_no_command_is_ok(tmp_path):
    out = installcheck.run(tmp_path, cfg(), "1", run=None, clock=Clock(), sleep=lambda s: None)
    assert out.ok and out.detail == "No install check for this target"


def test_retry_then_success(tmp_path):
    clock, calls = Clock(), []

    def run(argv, cwd=None, timeout=None):
        calls.append((argv, cwd, timeout))
        return NS(returncode=0 if len(calls) == 3 else 1, stdout="", stderr="not found")

    out = installcheck.run(tmp_path, cfg(install_check="t {version}"), "1.0", run=run,
                           clock=clock, sleep=clock.sleep)
    assert out.ok and len(calls) == 3 and clock.now == 60
    assert calls[0][0] == ["t", "1.0"] and calls[0][2] == 300
    assert calls[0][1] != str(tmp_path)


def test_hold_text_after_five_minutes(tmp_path):
    clock = Clock()

    def run(argv, cwd=None, timeout=None):
        return NS(returncode=1, stdout="", stderr="a\nb\nc\nd")

    out = installcheck.run(tmp_path, cfg(install_check="t"), "1.0", run=run,
                           clock=clock, sleep=clock.sleep)
    assert not out.ok and clock.now == 300
    assert out.hold == "v1.0 was published but doesn't install or start: b\nc\nd"


def test_timeout_counts_as_failure(tmp_path):
    clock = Clock()

    def run(argv, cwd=None, timeout=None):
        raise subprocess.TimeoutExpired(argv, timeout)

    out = installcheck.run(tmp_path, cfg(install_check="t"), "1", run=run,
                           clock=clock, sleep=clock.sleep)
    assert not out.ok and "doesn't install or start" in out.hold
