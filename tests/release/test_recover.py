"""Tests for release recovery (`whyline.release.recover`)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from whyline.release import record, recover
from whyline.release.config import ReleaseConfig, Targets


def _ok(stdout: str = "", stderr: str = "") -> SimpleNamespace:
    return SimpleNamespace(returncode=0, stdout=stdout, stderr=stderr)


def _fail(stderr: str = "error", stdout: str = "") -> SimpleNamespace:
    return SimpleNamespace(returncode=1, stdout=stdout, stderr=stderr)


def _git(root: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    )
    return proc.stdout.strip()


def _init_repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-b", "main")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")
    (tmp_path / "README.md").write_text("v1\n", encoding="utf-8")
    _git(tmp_path, "add", "README.md")
    _git(tmp_path, "commit", "-m", "init")
    return tmp_path


def test_status_github_pypi_npm(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "1.2.3"\n')
    (tmp_path / "package.json").write_text(json.dumps({"name": "demo-js", "version": "1.2.3"}))
    cfg = ReleaseConfig(targets=Targets(github=True, pypi=True, npm=True))

    def fake_run(cmd, cwd=None, **kwargs):
        if cmd[:3] == ["gh", "release", "view"]:
            return _ok(json.dumps({
                "isPrerelease": True,
                "body": "> **Do not use this version.** broken\n\nOriginal notes",
                "url": "https://github.com/org/demo/releases/tag/v1.2.3",
            }))
        if cmd[:2] == ["npm", "view"]:
            return _ok("broken build")
        return _fail()

    def fake_get(url: str):
        assert url == "https://pypi.org/pypi/demo/1.2.3/json"
        return 200, {"info": {"yanked": True, "yanked_reason": "bad wheel"}}

    st = recover.status(tmp_path, cfg, "1.2.3", run=fake_run, get=fake_get)
    assert st.version == "1.2.3"
    assert st.github.exists is True
    assert st.github.prerelease is True
    assert st.github.has_notice is True
    assert st.pypi.configured is True
    assert st.pypi.exists is True
    assert st.pypi.yanked is True
    assert st.pypi.reason == "bad wheel"
    assert st.npm.configured is True
    assert st.npm.exists is True
    assert st.npm.deprecated is True
    assert st.npm.reason == "broken build"


def test_warn_replaces_notice_never_stacks(tmp_path: Path) -> None:
    body = "Initial release notes.\n\n- Feature A\n"
    edits: list[tuple[list[str], str]] = []

    def fake_run(cmd, cwd=None, **kwargs):
        nonlocal body
        if cmd[:3] == ["gh", "release", "view"]:
            return _ok(json.dumps({"body": body}))
        if cmd[:3] == ["gh", "release", "edit"]:
            notes_idx = cmd.index("--notes-file") + 1
            written = Path(cmd[notes_idx]).read_text(encoding="utf-8")
            edits.append((list(cmd), written))
            body = written
            return _ok()
        if cmd[:2] == ["whyline", "note"]:
            return _ok()
        return _fail()

    recover.warn(tmp_path, "1.2.3", "first reason", prerelease=False, run=fake_run)
    recover.warn(tmp_path, "1.2.3", "updated reason", prerelease=True, run=fake_run)

    assert len(edits) == 2
    first_cmd, first_text = edits[0]
    second_cmd, second_text = edits[1]

    assert "--prerelease" not in first_cmd
    assert "--prerelease" in second_cmd
    assert first_text.startswith("> **Do not use this version.** first reason\n\nInitial release notes.")
    assert second_text.startswith("> **Do not use this version.** updated reason\n\nInitial release notes.")
    assert second_text.count("Do not use this version.") == 1
    assert "first reason" not in second_text


def test_yank_steps_url_and_instructions() -> None:
    steps = recover.yank_steps("whyline", "1.2.3", "crashes on startup")
    assert steps.url == "https://pypi.org/manage/project/whyline/release/1.2.3/"
    joined = "\n".join(steps.steps)
    assert steps.url in joined
    assert "Options" in joined and "Yank" in joined
    assert "crashes on startup" in joined


def test_wait_yanked_true_and_timeout(tmp_path: Path) -> None:
    responses = iter([
        (200, {"info": {"yanked": False}}),
        (200, {"info": {"yanked": True, "yanked_reason": "broken"}}),
    ])
    sleeps: list[float] = []
    notes: list[list[str]] = []

    def fake_run(cmd, cwd=None, **kwargs):
        notes.append(list(cmd))
        return _ok()

    ok = recover.wait_yanked(
        "demo",
        "1.2.3",
        get=lambda url: next(responses),
        sleep=sleeps.append,
        minutes=2,
        root=tmp_path,
        run=fake_run,
        reason="broken",
    )
    assert ok is True
    assert len(sleeps) == 1
    assert any(cmd[:2] == ["whyline", "note"] and "--role" in cmd for cmd in notes)

    # Timeout case
    timeout_sleeps: list[float] = []
    timed_out = recover.wait_yanked(
        "demo",
        "1.2.3",
        get=lambda url: (200, {"info": {"yanked": False}}),
        sleep=timeout_sleeps.append,
        minutes=1,
    )
    assert timed_out is False
    assert len(timeout_sleeps) > 0


def test_deprecate_npm_argv(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd, cwd=None, **kwargs):
        calls.append(list(cmd))
        return _ok()

    msg = recover.deprecate_npm("demo-pkg", "1.2.3", "security issue", run=fake_run, root=tmp_path)
    assert "demo-pkg@1.2.3" in msg
    assert calls[0] == ["npm", "deprecate", "demo-pkg@1.2.3", "security issue"]


def test_patch_base_reports_only(tmp_path: Path) -> None:
    root = _init_repo(tmp_path)
    _git(root, "tag", "v1.2.2")
    (root / "README.md").write_text("v1.2.3\n", encoding="utf-8")
    _git(root, "add", "README.md")
    _git(root, "commit", "-m", "release 1.2.3")
    _git(root, "tag", "v1.2.3")

    before_head = _git(root, "rev-parse", "HEAD")
    before_tags = _git(root, "tag", "--list")

    info = recover.patch_base(root, "1.2.3")
    assert info.previous_tag == "v1.2.2"
    assert info.branch_contains_bad_tag is True
    assert info.next_patch == "1.2.4"
    assert recover.patch_notes_hint("1.2.3", "bad build") == "Fixes a problem in v1.2.3: bad build"

    # Verify it only reports and does not mutate git
    assert _git(root, "rev-parse", "HEAD") == before_head
    assert _git(root, "tag", "--list") == before_tags

    # Checkout previous tag in a new branch that does NOT contain v1.2.3
    _git(root, "checkout", "-b", "hotfix", "v1.2.2")
    info_off = recover.patch_base(root, "1.2.3")
    assert info_off.previous_tag == "v1.2.2"
    assert info_off.branch_contains_bad_tag is False


def test_note_and_record_entries(tmp_path: Path) -> None:
    cfg = ReleaseConfig()
    recorded_cmds: list[list[str]] = []

    def fake_run(cmd, cwd=None, **kwargs):
        recorded_cmds.append(list(cmd))
        if cmd[:3] == ["gh", "release", "view"]:
            return _ok(json.dumps({"body": "Notes"}))
        return _ok()

    recover.warn(tmp_path, "1.2.3", "bad wheel", prerelease=True, run=fake_run, cfg=cfg)
    recover.deprecate_npm("demo", "1.2.3", "bad wheel", run=fake_run, root=tmp_path, cfg=cfg)
    recover.wait_yanked(
        "demo",
        "1.2.3",
        get=lambda url: (200, {"info": {"yanked": True}}),
        sleep=lambda _: None,
        root=tmp_path,
        cfg=cfg,
        run=fake_run,
        reason="bad wheel",
    )

    note_cmds = [c for c in recorded_cmds if c[:2] == ["whyline", "note"]]
    assert len(note_cmds) == 3
    for cmd in note_cmds:
        idx = cmd.index("--role")
        assert cmd[idx + 1] == "release"

    rec = record.load(tmp_path, cfg, "1.2.3")
    assert rec is not None
    assert [r.action for r in rec.recovery] == ["warn", "deprecate-npm", "yank-pypi"]
    assert all(r.reason == "bad wheel" for r in rec.recovery)


def test_recover_never_deletes(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "1.2.3"\n')
    (tmp_path / "package.json").write_text(json.dumps({"name": "demo", "version": "1.2.3"}))
    cfg = ReleaseConfig(targets=Targets(github=True, pypi=True, npm=True))
    recorded: list[list[str]] = []

    def fake_run(cmd, cwd=None, **kwargs):
        recorded.append(list(cmd))
        if cmd[:3] == ["gh", "release", "view"]:
            return _ok(json.dumps({"isPrerelease": False, "body": "Notes", "url": ""}))
        if cmd[:2] == ["git", "tag"]:
            return _ok("v1.2.3\nv1.2.2\n")
        return _ok()

    recover.status(tmp_path, cfg, "1.2.3", run=fake_run, get=lambda u: (200, {"info": {"yanked": False}}))
    recover.warn(tmp_path, "1.2.3", "broken", prerelease=True, run=fake_run, cfg=cfg)
    recover.wait_yanked("demo", "1.2.3", get=lambda u: (200, {"info": {"yanked": True}}),
                        sleep=lambda _: None, root=tmp_path, cfg=cfg, run=fake_run, reason="broken")
    recover.deprecate_npm("demo", "1.2.3", "broken", run=fake_run, root=tmp_path, cfg=cfg)
    recover.patch_base(tmp_path, "1.2.3", run=fake_run)

    assert recorded, "expected commands to be recorded"
    forbidden_tokens = {"delete", "-d", "--delete"}
    for argv in recorded:
        assert not (set(argv) & forbidden_tokens), f"forbidden delete token in {argv}"
        joined = " ".join(argv)
        assert "push --force" not in joined, f"forbidden force push in {argv}"
        assert "tag -d" not in joined, f"forbidden tag delete in {argv}"
