"""Tests for dependency licence reading, normalisation, flagging, Ready item, CLI and Console."""

from __future__ import annotations

import argparse
import json
import subprocess
from email.message import Message
from pathlib import Path
from types import SimpleNamespace

import pytest
from textual.app import App

from whyline.console.security_screens import SecurityScreen
from whyline.release import config as release_config
from whyline.release import ready
from whyline.release.config import ReleaseConfig
from whyline.security import cli, licences, scan
from whyline.security import settings as st
from whyline.security.lockfiles import NPM, PYPI, Dependency
from whyline.security.settings import SecuritySettings


def _dep(name: str, version: str = "1.0.0", ecosystem: str = PYPI, source_file: str = "requirements.txt") -> Dependency:
    return Dependency(name=name, version=version, ecosystem=ecosystem, source_file=source_file, public=True)


def _msg(**headers: str) -> Message:
    m = Message()
    for k, v in headers.items():
        if k == "Classifier":
            for c in (v if isinstance(v, (list, tuple)) else [v]):
                m["Classifier"] = c
        else:
            m[k] = v
    return m


# --- metadata sources --------------------------------------------------------


def test_pypi_license_expression_takes_precedence(tmp_path: Path) -> None:
    meta = {
        "pkg": _msg(
            **{
                "License-Expression": "Apache-2.0",
                "License": "MIT License",
                "Classifier": "License :: OSI Approved :: GNU General Public License v3 (GPLv3)",
            }
        )
    }
    got = licences.read(tmp_path, [_dep("pkg")], metadata=meta)
    assert got == {"pkg": "Apache-2.0"}


def test_pypi_license_header_used_when_no_expression(tmp_path: Path) -> None:
    meta = {
        "pkg": {
            "License": "MIT License",
            "Classifier": ["License :: OSI Approved :: BSD License"],
        }
    }
    got = licences.read(tmp_path, [_dep("pkg")], metadata=meta)
    assert got == {"pkg": "MIT"}


def test_pypi_classifiers_used_when_license_missing_or_unknown(tmp_path: Path) -> None:
    meta = {
        "pkg": _msg(
            License="UNKNOWN",
            Classifier=[
                "Programming Language :: Python :: 3",
                "License :: OSI Approved :: GNU General Public License v3 (GPLv3)",
            ],
        )
    }
    got = licences.read(tmp_path, [_dep("pkg")], metadata=meta)
    assert got == {"pkg": "GPL-3.0"}


def test_npm_package_lock_license_field(tmp_path: Path) -> None:
    lock = {
        "name": "app",
        "lockfileVersion": 3,
        "packages": {
            "": {"name": "app", "version": "1.0.0"},
            "node_modules/left-pad": {"version": "1.3.0", "license": "MIT"},
            "node_modules/copyleft": {"version": "2.0.0", "license": "GPL-3.0-only"},
            "node_modules/mystery": {"version": "0.1.0"},
        },
    }
    (tmp_path / "package-lock.json").write_text(json.dumps(lock), encoding="utf-8")
    deps = [
        _dep("left-pad", "1.3.0", NPM, "package-lock.json"),
        _dep("copyleft", "2.0.0", NPM, "package-lock.json"),
        _dep("mystery", "0.1.0", NPM, "package-lock.json"),
    ]
    got = licences.read(tmp_path, deps)
    assert got == {"left-pad": "MIT", "copyleft": "GPL-3.0", "mystery": "unknown"}


def test_unreadable_metadata_returns_unknown(tmp_path: Path) -> None:
    def broken(_name: str):
        raise RuntimeError("boom")

    got = licences.read(tmp_path, [_dep("ghost")], metadata=broken)
    assert got == {"ghost": "unknown"}


# --- normalisation -----------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("MIT License", "MIT"),
        ("The MIT License (MIT)", "MIT"),
        ("Apache Software License", "Apache-2.0"),
        ("Apache License, Version 2.0", "Apache-2.0"),
        ("Apache 2.0", "Apache-2.0"),
        ("GNU General Public License v3 (GPLv3)", "GPL-3.0"),
        ("GPLv3", "GPL-3.0"),
        ("GPLv3+", "GPL-3.0-or-later"),
        ("GNU Lesser General Public License v2.1", "LGPL-2.1"),
        ("GNU Affero General Public License v3", "AGPL-3.0"),
        ("Server Side Public License", "SSPL-1.0"),
        ("New BSD License", "BSD-3-Clause"),
        ("Simplified BSD License", "BSD-2-Clause"),
        ("Mozilla Public License 2.0 (MPL 2.0)", "MPL-2.0"),
        ("Python Software Foundation License", "PSF-2.0"),
        ("ISC License (ISCL)", "ISC"),
        ("UNKNOWN", "unknown"),
        ("", "unknown"),
        (None, "unknown"),
    ],
)
def test_normalised_spellings(raw: str | None, expected: str) -> None:
    assert licences.normalise(raw) == expected


# --- prefix match and unknown flagging ---------------------------------------


def test_unknown_licence_is_flagged(tmp_path: Path) -> None:
    findings = licences.check(tmp_path, [_dep("mystery")], metadata={})
    assert len(findings) == 1
    assert findings[0].rule == "licence"
    assert findings[0].severity == "low"
    assert "unknown" in findings[0].title


def test_prefix_match() -> None:
    flags = SecuritySettings().flag_licences
    assert licences.is_flagged("GPL-3.0", flags)
    assert licences.is_flagged("GPL-2.0-or-later", flags)
    assert licences.is_flagged("AGPL-3.0", flags)
    assert licences.is_flagged("LGPL-2.1", flags)
    assert licences.is_flagged("SSPL-1.0", flags)
    assert licences.is_flagged("unknown", flags)
    assert not licences.is_flagged("MIT", flags)
    assert not licences.is_flagged("Apache-2.0", flags)
    assert licences.is_flagged("BSD-3-Clause", ("BSD",))


# --- scan and settings integration -------------------------------------------


def test_scan_adds_low_non_blocking_finding_per_flagged_licence(tmp_path: Path) -> None:
    (tmp_path / "requirements.txt").write_text("good==1.0.0\ncopyleft==2.0.0\n", encoding="utf-8")
    settings = SecuritySettings(
        secrets="off",
        contents="off",
        dependencies="block",  # even when dependencies=block, licences must never block
        code="off",
        audit="off",
        licences="warn",
    )
    meta = {"good": {"License": "MIT"}, "copyleft": {"License": "GPL-3.0"}}
    report = scan.run(
        tmp_path,
        "release",
        settings,
        fetch=lambda *a, **kw: {"results": [{"vulns": []}, {"vulns": []}]},
        which=lambda _: None,
        metadata=meta,
    )
    assert not report.blocks
    assert len(report.decision.blocking) == 0
    lic_warnings = [f for f in report.decision.warnings if f.rule == "licence"]
    assert len(lic_warnings) == 1
    assert lic_warnings[0].severity == "low"
    assert "copyleft" in lic_warnings[0].title


def test_settings_parse_and_set_licences(tmp_path: Path) -> None:
    parsed = st.parse({"licences": "off", "flag_licences": ["GPL", "CUSTOM"]})
    assert parsed.licences == "off"
    assert parsed.flag_licences == ("GPL", "CUSTOM")
    with pytest.raises(st.SettingsError):
        st.parse({"licences": "block"})

    release_config.save(tmp_path, ReleaseConfig())
    updated = st.set_licences(tmp_path, "off")
    assert updated.licences == "off"
    assert release_config.load(tmp_path).security.licences == "off"


# --- new_since and Ready item ------------------------------------------------


def test_new_since_with_fake_run(tmp_path: Path) -> None:
    (tmp_path / "requirements.txt").write_text("alpha==1.0.0\nbeta==2.0.0\n", encoding="utf-8")

    def fake_run(args, **_kw):
        if args[:2] == ["git", "show"] and args[2] == "v1.0.0:requirements.txt":
            return SimpleNamespace(returncode=0, stdout="alpha==1.0.0\n", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="")

    added = licences.new_since(tmp_path, "v1.0.0", run=fake_run)
    assert [d.name for d in added] == ["beta"]


def test_new_since_real_git_and_ready_item(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True, text=True)

    git("init")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    (tmp_path / "requirements.txt").write_text("alpha==1.0.0\n", encoding="utf-8")
    git("add", "requirements.txt")
    git("commit", "-m", "initial")
    git("tag", "v1.0.0")

    (tmp_path / "requirements.txt").write_text("alpha==1.0.0\nbeta==2.0.0\n", encoding="utf-8")
    git("add", "requirements.txt")
    git("commit", "-m", "add beta")

    added = licences.new_since(tmp_path, "v1.0.0")
    assert [d.name for d in added] == ["beta"]

    monkeypatch.setattr(licences, "read", lambda root, deps, **kw: {d.name: "MIT" for d in deps})
    item = ready._new_dependencies(tmp_path, ReleaseConfig(), "1.1.0", ready.default_run)
    assert item is not None
    assert item.ok is True
    assert item.text == "New dependencies since v1.0.0: beta (MIT)"


# --- CLI and Console ---------------------------------------------------------


def test_cli_licences_flagged_and_all(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    (tmp_path / "requirements.txt").write_text("good==1.0.0\nbad==2.0.0\n", encoding="utf-8")
    release_config.save(tmp_path, ReleaseConfig())
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(
        licences,
        "read",
        lambda root, deps, **kw: {"good": "MIT", "bad": "GPL-3.0"},
    )

    rc = cli.run(argparse.Namespace(security_command="licences", all=False))
    assert rc == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "bad 2.0.0: GPL-3.0" in out
    assert "good" not in out

    rc = cli.run(argparse.Namespace(security_command="licences", all=True))
    assert rc == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "good 1.0.0: MIT" in out
    assert "bad 2.0.0: GPL-3.0 [flagged]" in out


@pytest.mark.asyncio
async def test_console_security_screen_lists_flagged_licences_and_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "requirements.txt").write_text("good==1.0.0\nbad==2.0.0\n", encoding="utf-8")
    release_config.save(tmp_path, ReleaseConfig())
    monkeypatch.setattr(
        licences,
        "read",
        lambda root, deps, **kw: {"good": "MIT", "bad": "GPL-3.0"},
    )

    class _Host(App):
        pass

    app = _Host()
    async with app.run_test() as pilot:
        screen = SecurityScreen(tmp_path, scan_on_open=False)
        await app.push_screen(screen)
        await pilot.pause()
        lic_select = screen.query_one("#lic-setting")
        assert lic_select.value == "warn"
        rows = list(screen.query(".lic-row"))
        assert len(rows) == 1
        assert "bad 2.0.0: licence GPL-3.0" in str(rows[0].render())
