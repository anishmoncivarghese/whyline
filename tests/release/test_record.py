"""Tests for structured release records (`whyline.release.record`)."""

from __future__ import annotations

import hashlib
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from whyline.release import config as release_config
from whyline.release import engine, plan, record
from whyline.release.config import ReleaseConfig
from whyline.release.engine import Plan, Step
from whyline.security import secrets as security_secrets
from whyline.security.rules import load_rules


def _git(root: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    )
    return proc.stdout.strip()


def _init_repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-b", "main")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")
    (tmp_path / "README.md").write_text("hello\n", encoding="utf-8")
    _git(tmp_path, "add", "README.md")
    _git(tmp_path, "commit", "-m", "init")
    return tmp_path


def test_path_beside_notes(tmp_path: Path) -> None:
    cfg = ReleaseConfig(notes="docs/releases/v{version}.md")
    assert record.path(tmp_path, cfg, "1.2.3") == tmp_path / "docs/releases/v1.2.3.json"

    custom = ReleaseConfig(notes="changelog/{version}.md")
    assert record.path(tmp_path, custom, "2.0.0") == tmp_path / "changelog/2.0.0.json"

    empty = ReleaseConfig(notes="")
    assert record.path(tmp_path, empty, "0.1.0") == tmp_path / "docs/releases/v0.1.0.json"


def test_record_is_clean(tmp_path: Path) -> None:
    root = _init_repo(tmp_path)
    cfg = ReleaseConfig(record=True)
    # Construct a fake GitHub PAT at runtime so the test file itself has no literal secret.
    fake_token = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    home_str = str(Path.home())

    record.start(root, "1.0.0", mode="ask")
    record.update(
        root,
        check=record.CheckRecord(
            command=f"pytest {home_str}/project --token={fake_token}",
            exit_code=0,
            seconds=1.25,
        ),
        notes=f"Built in /Users/alice/work with token {fake_token}",
        target=record.TargetRecord(
            name="pypi",
            state="done",
            url="https://pypi.org/project/demo/1.0.0/",
        ),
        ci=record.CiRecord(
            workflow="ci.yml",
            run_id=42,
            url="https://github.com/octo/demo/actions/runs/42",
            attempts=1,
        ),
    )
    dest = record.write_final(root, cfg, "1.0.0")
    assert dest is not None and dest.is_file()

    raw = dest.read_text(encoding="utf-8")
    assert fake_token not in raw
    assert "/Users/alice" not in raw
    if home_str not in ("/", "\\"):
        assert home_str not in raw
    assert "~/" in raw
    assert "[REDACTED]" in raw
    assert security_secrets.scan_text(raw, "record.json", load_rules()) == []


def test_full_run_record_and_commit(tmp_path: Path) -> None:
    root = _init_repo(tmp_path)
    cfg = ReleaseConfig(record=True, mode="ask")
    t0 = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)

    steps = [
        Step("ready", "Check ready", False, lambda: False, lambda c: None),
        Step("push", "Push tag", True, lambda: False, lambda c: None),
        Step(
            "after",
            "Run after steps",
            False,
            lambda: False,
            lambda c: record.write_final(root, cfg, "1.0.0") and None,
        ),
    ]
    res = engine.run(
        root,
        Plan("1.0.0", steps),
        mode="ask",
        confirm=lambda s: True,
        confirm_source="console",
        now=lambda: t0,
    )
    assert res.status == engine.DONE

    loaded = record.load(root, cfg, "1.0.0")
    assert loaded is not None
    assert loaded.version == "1.0.0"
    assert loaded.mode == "ask"
    assert loaded.branch == "main"
    assert len(loaded.commit) == 40
    assert loaded.started == t0.isoformat(timespec="seconds")
    assert loaded.finished
    assert [s.id for s in loaded.steps] == ["ready", "push"]
    assert loaded.steps[0].state == "done"
    assert loaded.steps[0].confirmed_by == ""
    assert loaded.steps[1].state == "done"
    assert loaded.steps[1].confirmed_by == "console"

    # Committed with the expected message and not pushed
    assert _git(root, "log", "-1", "--format=%s") == "chore: record release v1.0.0"
    assert _git(root, "status", "--porcelain") == ""


def test_resumed_run_keeps_earlier_steps(tmp_path: Path) -> None:
    root = _init_repo(tmp_path)
    cfg = ReleaseConfig(record=True)

    fail_steps = [
        Step("a", "Step A", False, lambda: False, lambda c: None),
        Step("b", "Step B", True, lambda: False, lambda c: False),
        Step("c", "Step C", False, lambda: False, lambda c: None),
    ]
    res1 = engine.run(root, Plan("1.1.0", fail_steps), mode="auto")
    assert res1.status == engine.FAILED

    working = record.load_working(root)
    assert working is not None
    assert [(s.id, s.state) for s in working.steps] == [("a", "done"), ("b", "failed")]

    ok_steps = {
        "a": Step("a", "Step A", False, lambda: False, lambda c: None),
        "b": Step("b", "Step B", True, lambda: False, lambda c: None),
        "c": Step("c", "Step C", False, lambda: False, lambda c: None),
    }
    res2 = engine.resume(root, ok_steps, version="1.1.0", mode="auto")
    assert res2.status == engine.DONE

    working2 = record.load_working(root)
    assert working2 is not None
    assert [(s.id, s.state) for s in working2.steps] == [
        ("a", "done"),
        ("b", "done"),
        ("c", "done"),
    ]
    assert working2.finished != ""


@pytest.mark.parametrize(
    "mode,source,expected",
    [
        ("step", "terminal", ["", "terminal", "terminal"]),
        ("ask", "console", ["", "console", ""]),
        ("ask", "telegram", ["", "telegram", ""]),
        ("auto", "", ["", "auto", "auto"]),
    ],
)
def test_confirm_source_per_mode(
    tmp_path: Path, mode: str, source: str, expected: list[str]
) -> None:
    (tmp_path / ".git").mkdir()
    steps = [
        Step("a", "A", False, lambda: False, lambda c: None),
        Step("b", "B", True, lambda: False, lambda c: None),
        Step("c", "C", True, lambda: False, lambda c: None),
    ]
    res = engine.run(
        tmp_path,
        Plan("2.0.0", steps),
        mode=mode,
        confirm=lambda s: True,
        confirm_source=source,
    )
    assert res.status == engine.DONE
    working = record.load_working(tmp_path)
    assert working is not None
    assert [s.confirmed_by for s in working.steps] == expected


def test_artifacts_hashed(tmp_path: Path) -> None:
    root = _init_repo(tmp_path)
    cfg = ReleaseConfig(record=True)
    wheel = root / "dist" / "demo-1.0.0-py3-none-any.whl"
    wheel.parent.mkdir(parents=True)
    payload = b"wheel-binary-content-12345"
    wheel.write_bytes(payload)

    record.start(root, "1.0.0", mode="auto")
    dest = record.write_final(root, cfg, "1.0.0", artifact_paths=(wheel,))
    assert dest is not None

    loaded = record.load(root, cfg, "1.0.0")
    assert loaded is not None
    assert len(loaded.artifacts) == 1
    art = loaded.artifacts[0]
    assert art.name == "demo-1.0.0-py3-none-any.whl"
    assert art.size == len(payload)
    assert art.sha256 == hashlib.sha256(payload).hexdigest()


def test_record_false_writes_nothing(tmp_path: Path) -> None:
    root = _init_repo(tmp_path)
    cfg = ReleaseConfig(record=False)
    before_head = _git(root, "rev-parse", "HEAD")

    record.start(root, "1.0.0", mode="auto")
    dest = record.write_final(root, cfg, "1.0.0")
    assert dest is None
    assert not record.path(root, cfg, "1.0.0").exists()
    assert record.load(root, cfg, "1.0.0") is None
    assert _git(root, "rev-parse", "HEAD") == before_head

    # Config round-trip for record = false
    release_config.save(root, cfg)
    assert release_config.load(root).record is False


def test_versions_newest_first(tmp_path: Path) -> None:
    cfg = ReleaseConfig()
    for ver in ("1.0.0", "1.10.0", "1.2.0", "0.9.0", "2.0.0"):
        dest = record.path(tmp_path, cfg, ver)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(f'{{"version": "{ver}"}}\n', encoding="utf-8")
    # Non-record files are ignored
    (tmp_path / "docs/releases/v1.0.0.md").write_text("# notes\n", encoding="utf-8")
    (tmp_path / "docs/releases/other.json").write_text("{}\n", encoding="utf-8")

    assert record.versions(tmp_path, cfg) == ["2.0.0", "1.10.0", "1.2.0", "1.0.0", "0.9.0"]
