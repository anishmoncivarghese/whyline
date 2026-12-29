"""Tests for whyline.release.pins."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from whyline.release import pins
from whyline.release.pins import Change, PinApplyError

SHA_CHECKOUT = "a5ac7e51b41094c92402da3b24376905380afc29"
SHA_PYTHON = "82c7e631bb3cdc910f68e0081d67478d79c6982d"
SHA_SUBPATH = "1111111111111111111111111111111111111111"
SHA_ALREADY = "2222222222222222222222222222222222222222"


def _fake_run(mapping: dict[tuple[str, str], str | None]):
    calls: list[list[str]] = []

    def run(cmd: list[str], **_kwargs: object) -> SimpleNamespace:
        calls.append(list(cmd))
        # cmd: ["gh", "api", "repos/<owner>/<repo>/commits/<ref>", "--jq", ".sha"]
        endpoint = cmd[2]
        prefix, _, ref = endpoint.partition("/commits/")
        slug = prefix.removeprefix("repos/")
        sha = mapping.get((slug, ref))
        if sha is None:
            return SimpleNamespace(returncode=1, stdout="", stderr="Not Found")
        return SimpleNamespace(returncode=0, stdout=f"{sha}\n", stderr="")

    return run, calls


def _write_workflow(root: Path, name: str, content: bytes | str) -> Path:
    wf_dir = root / ".github" / "workflows"
    wf_dir.mkdir(parents=True, exist_ok=True)
    path = wf_dir / name
    if isinstance(content, str):
        path.write_bytes(content.encode("utf-8"))
    else:
        path.write_bytes(content)
    return path


def test_pin_touches_only_uses_lines(tmp_path: Path) -> None:
    content = (
        "# Top comment\r\n"
        "name: CI\r\n"
        "x-defaults: &defaults\r\n"
        "  timeout-minutes:   15\r\n"
        "on: [push]\r\n"
        "jobs:\r\n"
        "  build:\r\n"
        "    <<: *defaults\r\n"
        "    runs-on: ubuntu-latest\r\n"
        "    steps:\r\n"
        "      -   uses:   actions/checkout@v4   # keep trailing note\r\n"
        "      - name: Setup Python\r\n"
        "        uses:  actions/setup-python@v5\r\n"
        "      - name: Run\r\n"
        "        run:   echo   hello\r\n"
    )
    wf = _write_workflow(tmp_path, "ci.yml", content)

    run, _ = _fake_run(
        {
            ("actions/checkout", "v4"): SHA_CHECKOUT,
            ("actions/setup-python", "v5"): SHA_PYTHON,
        }
    )
    changes = pins.plan(tmp_path, run=run)
    assert len(changes) == 2

    unified = pins.diff(tmp_path, changes)
    assert f"a/.github/workflows/ci.yml" in unified
    assert f"b/.github/workflows/ci.yml" in unified
    assert f"+      -   uses: actions/checkout@{SHA_CHECKOUT} # v4 keep trailing note" in unified
    assert f"+        uses: actions/setup-python@{SHA_PYTHON} # v5" in unified

    pins.apply(tmp_path, changes)

    updated = wf.read_bytes().decode("utf-8")
    before_lines = content.splitlines(keepends=True)
    after_lines = updated.splitlines(keepends=True)
    assert len(after_lines) == len(before_lines)

    changed_indices = {c.line - 1 for c in changes}
    for idx, (old_line, new_line) in enumerate(zip(before_lines, after_lines)):
        assert new_line.endswith("\r\n")
        if idx not in changed_indices:
            assert new_line == old_line

    assert after_lines[10] == (
        f"      -   uses: actions/checkout@{SHA_CHECKOUT} # v4 keep trailing note\r\n"
    )
    assert after_lines[12] == (
        f"        uses: actions/setup-python@{SHA_PYTHON} # v5\r\n"
    )


def test_unresolved_tag_is_left(tmp_path: Path) -> None:
    content = (
        "jobs:\n"
        "  test:\n"
        "    steps:\n"
        "      - uses: actions/checkout@v4\n"
        "      - uses: acme/missing-action@v99\n"
    )
    wf = _write_workflow(tmp_path, "ci.yaml", content)

    run, _ = _fake_run({("actions/checkout", "v4"): SHA_CHECKOUT})
    changes = pins.plan(tmp_path, run=run)
    assert [c.action for c in changes] == ["actions/checkout"]

    pins.apply(tmp_path, changes)
    after = wf.read_text(encoding="utf-8")
    assert f"      - uses: actions/checkout@{SHA_CHECKOUT} # v4\n" in after
    assert "      - uses: acme/missing-action@v99\n" in after


def test_already_pinned_line_is_left_alone(tmp_path: Path) -> None:
    content = (
        "jobs:\n"
        "  test:\n"
        "    steps:\n"
        f"      - uses: actions/checkout@{SHA_ALREADY} # v4\n"
    )
    wf = _write_workflow(tmp_path, "pinned.yml", content)

    uses = pins.scan(tmp_path)
    assert len(uses) == 1
    assert uses[0].pinned is True
    assert uses[0].applicable is True

    run, calls = _fake_run({})
    changes = pins.plan(tmp_path, run=run)
    assert changes == []
    assert calls == []
    assert pins.diff(tmp_path, changes) == ""
    assert wf.read_text(encoding="utf-8") == content


def test_local_and_docker_uses_are_not_applicable_and_skipped(tmp_path: Path) -> None:
    content = (
        "jobs:\n"
        "  test:\n"
        "    steps:\n"
        "      - uses: ./.github/actions/local-helper\n"
        "      - uses: docker://alpine:3.18\n"
        "      - uses: actions/checkout@v4\n"
    )
    wf = _write_workflow(tmp_path, "mixed.yml", content)

    uses = pins.scan(tmp_path)
    assert len(uses) == 3
    assert uses[0].action == "./.github/actions/local-helper"
    assert uses[0].applicable is False
    assert uses[0].pinned is False
    assert uses[1].action == "docker://alpine:3.18"
    assert uses[1].applicable is False
    assert uses[1].pinned is False
    assert uses[2].action == "actions/checkout"
    assert uses[2].applicable is True
    assert uses[2].pinned is False

    run, _ = _fake_run({("actions/checkout", "v4"): SHA_CHECKOUT})
    changes = pins.plan(tmp_path, run=run)
    assert [c.action for c in changes] == ["actions/checkout"]

    pins.apply(tmp_path, changes)
    after = wf.read_text(encoding="utf-8")
    assert "      - uses: ./.github/actions/local-helper\n" in after
    assert "      - uses: docker://alpine:3.18\n" in after
    assert f"      - uses: actions/checkout@{SHA_CHECKOUT} # v4\n" in after


def test_uses_inside_string_or_comment_not_touched(tmp_path: Path) -> None:
    content = (
        "# uses: actions/checkout@v1\n"
        "jobs:\n"
        "  test:\n"
        "    steps:\n"
        "      # - uses: actions/checkout@v2\n"
        "      - name: Script with fake uses\n"
        "        run: |\n"
        "          uses: actions/checkout@v3\n"
        "          - uses: actions/setup-python@v4\n"
        "      - name: Inline string\n"
        '        run: "uses: actions/checkout@v3"\n'
        "      - name: Multiline quoted string\n"
        '        env:\n'
        '          NOTE: "line one\n'
        '            uses: actions/checkout@v3"\n'
        "      - uses: actions/checkout@v4\n"
    )
    wf = _write_workflow(tmp_path, "strings.yml", content)

    uses = pins.scan(tmp_path)
    assert len(uses) == 1
    assert uses[0].action == "actions/checkout"
    assert uses[0].ref == "v4"
    assert uses[0].line == 16

    run, _ = _fake_run({("actions/checkout", "v4"): SHA_CHECKOUT})
    changes = pins.plan(tmp_path, run=run)
    assert len(changes) == 1
    pins.apply(tmp_path, changes)

    after = wf.read_text(encoding="utf-8")
    assert "# uses: actions/checkout@v1\n" in after
    assert "      # - uses: actions/checkout@v2\n" in after
    assert "          uses: actions/checkout@v3\n" in after
    assert '        run: "uses: actions/checkout@v3"\n' in after
    assert '            uses: actions/checkout@v3"\n' in after
    assert f"      - uses: actions/checkout@{SHA_CHECKOUT} # v4\n" in after


def test_apostrophe_in_plain_scalar_or_comment_does_not_hide_uses(tmp_path: Path) -> None:
    content = (
        "jobs:\n"
        "  test:\n"
        "    steps:\n"
        "      - name: Don't skip this step\n"
        "        run: echo ok # won't break scanning\n"
        "      - uses: actions/checkout@v4\n"
        "      - name: 'Escaped ''single'' quote\n"
        "          uses: actions/checkout@v3'\n"
        "      - uses: actions/setup-python@v5\n"
    )
    wf = _write_workflow(tmp_path, "apostrophe.yml", content)

    uses = pins.scan(tmp_path)
    assert [(u.action, u.ref, u.line) for u in uses] == [
        ("actions/checkout", "v4", 6),
        ("actions/setup-python", "v5", 9),
    ]

    run, _ = _fake_run(
        {
            ("actions/checkout", "v4"): SHA_CHECKOUT,
            ("actions/setup-python", "v5"): SHA_PYTHON,
        }
    )
    changes = pins.plan(tmp_path, run=run)
    assert len(changes) == 2
    pins.apply(tmp_path, changes)

    after = wf.read_text(encoding="utf-8")
    assert f"      - uses: actions/checkout@{SHA_CHECKOUT} # v4\n" in after
    assert f"      - uses: actions/setup-python@{SHA_PYTHON} # v5\n" in after
    assert "          uses: actions/checkout@v3'\n" in after


def test_subpath_action_resolves_against_owner_repo(tmp_path: Path) -> None:
    content = (
        "jobs:\n"
        "  test:\n"
        "    steps:\n"
        "      - uses: github/codeql-action/init@v3\n"
    )
    wf = _write_workflow(tmp_path, "codeql.yml", content)

    run, calls = _fake_run({("github/codeql-action", "v3"): SHA_SUBPATH})
    changes = pins.plan(tmp_path, run=run)
    assert len(changes) == 1
    assert calls == [
        ["gh", "api", "repos/github/codeql-action/commits/v3", "--jq", ".sha"]
    ]
    pins.apply(tmp_path, changes)
    assert (
        f"      - uses: github/codeql-action/init@{SHA_SUBPATH} # v3\n"
        in wf.read_text(encoding="utf-8")
    )


def test_resolve_returns_none_on_error_or_bad_sha() -> None:
    def boom(_cmd: list[str]) -> SimpleNamespace:
        raise OSError("gh missing")

    def bad_sha(_cmd: list[str]) -> SimpleNamespace:
        return SimpleNamespace(returncode=0, stdout="not-a-sha\n", stderr="")

    assert pins.resolve("actions/checkout", "v4", run=boom) is None
    assert pins.resolve("actions/checkout", "v4", run=bad_sha) is None
    assert pins.resolve("invalid", "v4", run=bad_sha) is None


def test_apply_restores_file_on_post_write_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = (
        "jobs:\n"
        "  test:\n"
        "    steps:\n"
        "      - uses: actions/checkout@v4\n"
        "      - run: echo ok\n"
    )
    wf = _write_workflow(tmp_path, "restore.yml", original)

    run, _ = _fake_run({("actions/checkout", "v4"): SHA_CHECKOUT})
    changes = pins.plan(tmp_path, run=run)
    assert len(changes) == 1

    real_write_bytes = Path.write_bytes
    corrupted_once = False

    def corrupting_write(self: Path, data: bytes) -> int:
        nonlocal corrupted_once
        if self == wf and not corrupted_once:
            corrupted_once = True
            # Corrupt a non-target line during write to trigger verification failure.
            tampered = data.replace(b"echo ok", b"echo TAMPERED")
            return real_write_bytes(self, tampered)
        return real_write_bytes(self, data)

    monkeypatch.setattr(Path, "write_bytes", corrupting_write)

    with pytest.raises(PinApplyError):
        pins.apply(tmp_path, changes)

    # Original file bytes must be restored.
    assert wf.read_text(encoding="utf-8") == original


def test_apply_rejects_stale_plan_without_modifying_file(tmp_path: Path) -> None:
    original = "jobs:\n  test:\n    steps:\n      - uses: actions/checkout@v4\n"
    wf = _write_workflow(tmp_path, "stale.yml", original)
    stale_change = Change(
        file=Path(".github/workflows/stale.yml"),
        line=4,
        old="      - uses: actions/checkout@v3",
        new=f"      - uses: actions/checkout@{SHA_CHECKOUT} # v3",
        action="actions/checkout",
        ref="v3",
        sha=SHA_CHECKOUT,
    )

    with pytest.raises(PinApplyError):
        pins.apply(tmp_path, [stale_change])

    assert wf.read_text(encoding="utf-8") == original


def test_permissions_insert_position(tmp_path: Path) -> None:
    content = (
        "name: CI\n"
        "on: [push]\n"
        "\n"
        "jobs:\n"
        "  test:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: echo ok\n"
    )
    wf = _write_workflow(tmp_path, "ci.yml", content)

    findings = pins.permissions(tmp_path)
    assert len(findings) == 1
    assert findings[0].file == Path(".github/workflows/ci.yml")
    assert findings[0].message == "ci.yml has no permissions set"

    change = pins.add_permissions(tmp_path, findings[0].file)
    assert change.line == 4
    unified = pins.diff(tmp_path, [change])
    assert "+permissions:" in unified
    assert "+  contents: read" in unified

    pins.apply(tmp_path, [change])
    after = wf.read_text(encoding="utf-8")
    expected = (
        "name: CI\n"
        "on: [push]\n"
        "\n"
        "permissions:\n"
        "  contents: read\n"
        "jobs:\n"
        "  test:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: echo ok\n"
    )
    assert after == expected
    assert pins.permissions(tmp_path) == []


def test_per_job_permissions_reported_fine(tmp_path: Path) -> None:
    per_job = (
        "name: PerJob\n"
        "on: [push]\n"
        "jobs:\n"
        "  build:\n"
        "    runs-on: ubuntu-latest\n"
        "    permissions:\n"
        "      contents: read\n"
        "    steps:\n"
        "      - run: echo build\n"
        "  lint:\n"
        "    permissions: read-all\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: echo lint\n"
    )
    _write_workflow(tmp_path, "per_job.yml", per_job)
    assert pins.permissions(tmp_path) == []

    partial = (
        "name: Partial\n"
        "on: [push]\n"
        "jobs:\n"
        "  build:\n"
        "    permissions:\n"
        "      contents: read\n"
        "    runs-on: ubuntu-latest\n"
        "  lint:\n"
        "    runs-on: ubuntu-latest\n"
    )
    _write_workflow(tmp_path, "partial.yml", partial)
    findings = pins.permissions(tmp_path)
    assert [f.file.name for f in findings] == ["partial.yml"]


def test_dependabot_new_and_extended(tmp_path: Path) -> None:
    from whyline.release import workflows

    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
    (tmp_path / "package.json").write_text('{"name": "demo"}\n', encoding="utf-8")

    text = workflows.dependabot_text(tmp_path)
    assert "version: 2" in text
    assert 'package-ecosystem: "github-actions"' in text
    assert 'package-ecosystem: "pip"' in text
    assert 'package-ecosystem: "npm"' in text

    # With uv.lock present, uv is offered instead of pip
    (tmp_path / "uv.lock").write_text("", encoding="utf-8")
    text_uv = workflows.dependabot_text(tmp_path)
    assert 'package-ecosystem: "uv"' in text_uv
    assert 'package-ecosystem: "pip"' not in text_uv

    # Existing dependabot.yml is extended with only missing ecosystems, not replaced
    dep = tmp_path / ".github" / "dependabot.yml"
    dep.parent.mkdir(parents=True, exist_ok=True)
    existing = (
        "# custom header\n"
        "version: 2\n"
        "updates:\n"
        '  - package-ecosystem: "github-actions"\n'
        '    directory: "/"\n'
        "    schedule:\n"
        '      interval: "monthly"\n'
    )
    dep.write_text(existing, encoding="utf-8")

    append_block = workflows.dependabot_text(tmp_path)
    assert "version: 2" not in append_block
    assert "github-actions" not in append_block
    assert 'package-ecosystem: "uv"' in append_block
    assert 'package-ecosystem: "npm"' in append_block

    workflows.apply_dependabot(tmp_path)
    final = dep.read_text(encoding="utf-8")
    assert final.startswith(existing)
    assert 'interval: "monthly"' in final
    assert 'package-ecosystem: "uv"' in final
    assert 'package-ecosystem: "npm"' in final
    assert workflows.dependabot_text(tmp_path) == ""


def test_ready_item_warns_never_blocks(tmp_path: Path) -> None:
    from whyline.release import config as release_config
    from whyline.release import ready as release_ready

    _write_workflow(
        tmp_path,
        "ci.yml",
        "jobs:\n  test:\n    steps:\n      - uses: actions/checkout@v4\n",
    )

    def ok_run(cmd: list[str], **_kwargs: object) -> SimpleNamespace:
        if cmd[:2] == ["git", "remote"]:
            return SimpleNamespace(returncode=0, stdout="https://github.com/acme/demo.git\n", stderr="")
        if cmd[:2] == ["git", "rev-parse"] and "--verify" in cmd:
            return SimpleNamespace(returncode=1, stdout="", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    items = release_ready.check(
        tmp_path,
        release_config.ReleaseConfig(),
        "0.1.0",
        run=ok_run,
        fetch=lambda _r, _b: None,
    )
    pin_items = [i for i in items if i.key == "unpinned-actions"]
    assert len(pin_items) == 1
    assert pin_items[0].ok is True
    assert "1 action is not pinned" in pin_items[0].text
    assert release_ready.ok(pin_items) is True


def test_nothing_written_before_yes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from whyline.release import cli as release_cli
    from whyline.release import ready as release_ready

    original_wf = (
        "name: CI\n"
        "on: [push]\n"
        "jobs:\n"
        "  test:\n"
        "    steps:\n"
        "      - uses: actions/checkout@v4\n"
    )
    wf = _write_workflow(tmp_path, "ci.yml", original_wf)
    dep = tmp_path / ".github" / "dependabot.yml"

    run, _ = _fake_run({("actions/checkout", "v4"): SHA_CHECKOUT})
    monkeypatch.setattr(release_cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(release_cli, "_interactive", lambda: True)
    monkeypatch.setattr(release_ready, "default_run", run)

    # Findings listing writes nothing
    assert release_cli.main(["setup", "workflows"]) == release_cli.EXIT_OK
    out = capsys.readouterr().out
    assert "1 action is not pinned" in out
    assert "ci.yml has no permissions set" in out
    assert "No Dependabot file" in out
    assert wf.read_text(encoding="utf-8") == original_wf
    assert not dep.exists()

    # Answering "n" to each of --pin, --permissions, --dependabot writes nothing
    monkeypatch.setattr("builtins.input", lambda _prompt: "n")
    for flag in ("--pin", "--permissions", "--dependabot"):
        rc = release_cli.main(["setup", "workflows", flag])
        assert rc == release_cli.EXIT_ERROR
        out = capsys.readouterr().out
        assert "--- " in out and "+++ " in out
        assert wf.read_text(encoding="utf-8") == original_wf
        assert not dep.exists()

    # --yes applies each of --pin, --permissions, --dependabot
    assert release_cli.main(["setup", "workflows", "--pin", "--yes"]) == release_cli.EXIT_OK
    assert SHA_CHECKOUT in wf.read_text(encoding="utf-8")

    assert release_cli.main(["setup", "workflows", "--permissions", "--yes"]) == release_cli.EXIT_OK
    assert "permissions:\n  contents: read\njobs:\n" in wf.read_text(encoding="utf-8")

    assert release_cli.main(["setup", "workflows", "--dependabot", "--yes"]) == release_cli.EXIT_OK
    assert dep.is_file()
    assert 'package-ecosystem: "github-actions"' in dep.read_text(encoding="utf-8")
