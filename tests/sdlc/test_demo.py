"""Tests for sdlc/demo.py, `whyline docs demo`, Docs Accept Demo, and evidence links."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from textual.app import App, ComposeResult

from whyline import cli as root_cli
from whyline.console.docs_screen import DocsScreen
from whyline.release import pullrequest
from whyline.sdlc import accept, demo, docset, evidence


def _make_set(tmp_path: Path, *, plan_text: str = "# Plan\n\n## Tasks\n- [ ] T1\n") -> tuple[Path, docset.DocSet]:
    created = docset.create(
        tmp_path,
        "Demo Feature",
        docset.Size.SMALL,
        docset.Mode.HUMAN,
        roles={"writer": "claude"},
    )
    plan_doc = created.document("plan")
    assert plan_doc is not None
    plan_path = tmp_path / plan_doc["path"]
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    plan_path.write_text(plan_text, encoding="utf-8")
    return tmp_path, created


def test_declared_parses_header_command_and_screen():
    plan = (
        "# Feature Plan\n"
        "Demo: python -m whyline --help\n"
        "Demo screen: docs\n\n"
        "## Tasks\n"
        "Demo: ignored-in-body\n"
    )
    found = demo.declared(plan)
    assert found == demo.Demo(command="python -m whyline --help", screen="docs")


def test_declared_returns_none_when_absent():
    assert demo.declared("# Feature Plan\n\n## Tasks\n- [ ] T1\n") is None


def test_demo_needs_approval_of_this_command(tmp_path: Path):
    root, created = _make_set(tmp_path)
    assert demo.approved(root, created.slug) is None

    with pytest.raises(demo.DemoError, match="not approved"):
        demo.capture_command(root, root, created.slug, "echo hello")

    demo.approve(root, created.slug, "echo hello")
    assert demo.approved(root, created.slug) == "echo hello"

    # A changed command is refused until approved again.
    with pytest.raises(demo.DemoError, match="not approved"):
        demo.capture_command(root, root, created.slug, "echo goodbye")


def test_demo_output_is_redacted(tmp_path: Path):
    root, created = _make_set(tmp_path)
    cmd = "echo secret"
    demo.approve(root, created.slug, cmd)

    secret = "sk-ant-api03-abcdefghijklmnopqrstuvwxyz1234567890"

    def fake_run(argv, *, cwd, timeout):
        assert argv == ["echo", "secret"]
        return SimpleNamespace(returncode=0, stdout=f"token={secret}\n", stderr="")

    out = demo.capture_command(root, root, created.slug, cmd, run=fake_run)
    assert out == evidence.folder(root, created.slug) / "demo.txt"
    text = out.read_text(encoding="utf-8")
    assert "Command: echo secret" in text
    assert "Exit code: 0" in text
    assert secret not in text


def test_demo_output_capped_to_1_mb(tmp_path: Path):
    root, created = _make_set(tmp_path)
    cmd = "emit-big"
    demo.approve(root, created.slug, cmd)

    big = "x" * (demo.MAX_OUTPUT_BYTES + 50_000)

    def fake_run(argv, *, cwd, timeout):
        return SimpleNamespace(returncode=0, stdout=big, stderr="")

    out = demo.capture_command(root, root, created.slug, cmd, run=fake_run)
    text = out.read_text(encoding="utf-8")
    assert "[truncated to 1 MB]" in text
    # Output section itself is at most 1 MB.
    body = text.split("\n\n", 1)[1]
    assert len(body.encode("utf-8")) <= demo.MAX_OUTPUT_BYTES


def test_demo_command_timeout(tmp_path: Path):
    root, created = _make_set(tmp_path)
    cmd = "slow-cmd"
    demo.approve(root, created.slug, cmd)

    def fake_run(argv, *, cwd, timeout):
        raise subprocess.TimeoutExpired(argv, timeout, output="partial output")

    out = demo.capture_command(root, root, created.slug, cmd, run=fake_run, timeout_seconds=5)
    text = out.read_text(encoding="utf-8")
    assert "Exit code: timeout" in text
    assert "Timed out after 5s." in text
    assert "partial output" in text


def test_unknown_screen_is_refused(tmp_path: Path):
    root, created = _make_set(tmp_path)
    with pytest.raises(demo.DemoError, match="Unknown demo screen"):
        demo.capture_screen(root, root, created.slug, "not-a-screen")


def test_capture_screen_unrunnable_repo_returns_reason_and_writes_nothing(tmp_path: Path):
    root, created = _make_set(tmp_path)
    result = demo.capture_screen(root, root, created.slug, "docs")
    assert isinstance(result, str)
    assert "Cannot capture screen" in result
    assert not (evidence.folder(root, created.slug) / "demo.svg").exists()


def test_capture_screen_writes_svg_with_driver(tmp_path: Path):
    root, created = _make_set(tmp_path)
    result = demo.capture_screen(
        root,
        root,
        created.slug,
        "docs",
        driver=lambda _root, _screen: "<svg>ok</svg>",
    )
    assert isinstance(result, Path)
    assert result == evidence.folder(root, created.slug) / "demo.svg"
    assert result.read_text(encoding="utf-8") == "<svg>ok</svg>"


def test_cli_no_demo_declared_shows_message(tmp_path: Path, monkeypatch, capsys):
    root, created = _make_set(tmp_path)
    monkeypatch.setattr("whyline.sdlc.cli._root", lambda: root)
    monkeypatch.setattr("whyline.sdlc.cli._docs", lambda _r: root)

    code = root_cli.main(["docs", "demo", created.slug])
    assert code == 0
    assert capsys.readouterr().out.strip() == "No demo for this feature."


def test_cli_demo_yes_approves_and_runs(tmp_path: Path, monkeypatch, capsys):
    plan = "# Plan\nDemo: echo hi\n\n## Tasks\n- [ ] T1\n"
    root, created = _make_set(tmp_path, plan_text=plan)
    monkeypatch.setattr("whyline.sdlc.cli._root", lambda: root)
    monkeypatch.setattr("whyline.sdlc.cli._docs", lambda _r: root)

    code = root_cli.main(["docs", "demo", created.slug, "--yes"])
    assert code == 0
    out = capsys.readouterr().out
    assert "Demo command: echo hi" in out
    assert "hi" in out
    assert demo.approved(root, created.slug) == "echo hi"


def test_build_record_and_pr_body_link_evidence_files(tmp_path: Path, monkeypatch):
    plan = "# Demo Plan\n\n- [x] T1: Do thing\n"
    root, created = _make_set(tmp_path, plan_text=plan)
    ev_dir = evidence.folder(root, created.slug)
    ev_dir.mkdir(parents=True, exist_ok=True)
    (ev_dir / "demo.txt").write_text("Command: echo hi\nExit code: 0\n\nhi\n", encoding="utf-8")
    (ev_dir / "demo.svg").write_text("<svg/>", encoding="utf-8")

    section = accept.acceptance_markdown(root, root, created)
    assert "### Evidence" in section
    assert f"docs/sdlc/{created.slug}/evidence/demo.txt" in section
    assert f"docs/sdlc/{created.slug}/evidence/demo.svg" in section

    monkeypatch.setattr("whyline.release.pullrequest.workspace.docs_root", lambda _r: root)
    plan_doc = created.document("plan")
    assert plan_doc is not None
    pr_body = pullrequest.body(root, plan_path=plan_doc["path"], docset=created)
    assert "## Evidence" in pr_body
    assert f"[demo.txt](docs/sdlc/{created.slug}/evidence/demo.txt)" in pr_body
    assert f"[demo.svg](docs/sdlc/{created.slug}/evidence/demo.svg)" in pr_body


class _Host(App):
    def __init__(self, screen, root: Path) -> None:
        super().__init__()
        self._initial = screen
        self.session = SimpleNamespace(root=root, agent="claude")
        self._attach_session = SimpleNamespace(files=[])

    def compose(self) -> ComposeResult:
        from textual.widgets import Static

        yield Static("host")

    def on_mount(self) -> None:
        self.push_screen(self._initial)


def _make_accept_set(tmp_path: Path, *, plan_text: str) -> docset.DocSet:
    found = docset.create(
        tmp_path, "Billing", docset.Size.SMALL, docset.Mode.HUMAN, roles={"writer": "claude"}
    )
    spec_text = (
        "# Spec\n\n## Requirements\n\n"
        "- R1: Charge cards\n\n"
        "## Acceptance criteria\n\n"
        "- R1.A1: Returns receipt on success\n"
    )
    docset.add_version(tmp_path, found, "spec", spec_text, author="claude", note="v1")
    docset.approve(tmp_path, found, "spec", approver="human")
    docset.add_version(tmp_path, found, "plan", plan_text, author="claude", note="v1")
    docset.approve(tmp_path, found, "plan", approver="human")
    docset.add_version(tmp_path, found, "build-record", "# Build record\n\nBuilt.\n", author="claude", note="v1")
    docset.approve(tmp_path, found, "build-record", approver="human")
    return docset.load(tmp_path, found.slug)


@pytest.mark.asyncio
async def test_docs_screen_accept_demo_no_demo_declared(tmp_path: Path):
    from textual.widgets import Button, Static

    created = _make_accept_set(
        tmp_path,
        plan_text="<!-- whyline-plan v1 -->\n- [x] B-1: Implement charge (covers R1)\n",
    )
    screen = DocsScreen(
        tmp_path,
        docs=tmp_path,
        set_slug=created.slug,
        kind="accept",
        check=lambda _r: None,
        evidence=SimpleNamespace(load=lambda _d, _s: None, stale=lambda _r, _res: False, run_checks=lambda *a, **k: SimpleNamespace(per_criterion={})),
    )
    async with _Host(screen, tmp_path).run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        screen.query_one("#docs-accept-demo", Button).press()
        await pilot.pause()
        status = screen.query_one("#docs-status", Static)
        assert "No demo for this feature." in str(status.render())


def test_a_secret_on_the_cut_line_or_in_the_command_is_redacted(tmp_path: Path):
    root, created = _make_set(tmp_path)
    secret = "sk-ant-api03-abcdefghijklmnopqrstuvwxyz1234567890"
    cmd = f"tool --token={secret}"
    demo.approve(root, created.slug, cmd)
    filler = "x " * (demo.MAX_OUTPUT_BYTES // 2 - 20)

    def fake_run(argv, *, cwd, timeout):
        return SimpleNamespace(returncode=0, stdout=filler + secret + " end\n" + "y " * 100, stderr="")

    text = demo.capture_command(root, root, created.slug, cmd, run=fake_run).read_text(encoding="utf-8")
    assert "sk-ant" not in text


@pytest.mark.asyncio
async def test_every_allowed_screen_can_be_drawn(tmp_path: Path):
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    for screen in demo.ALLOWED_SCREENS:
        assert "<svg" in await demo._export_whyline_screen(tmp_path, screen), screen


def test_screen_is_drawn_by_the_repositorys_code_with_an_empty_home(tmp_path: Path, monkeypatch):
    seen = {}

    def fake_run(argv, *, cwd, timeout):
        seen.update(argv=argv, cwd=cwd)
        Path(argv[-1]).write_text("<svg/>", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(demo.proc, "run", fake_run)
    assert demo._drive_console(tmp_path, "docs") == "<svg/>"
    assert seen["argv"][:4] == ["uv", "run", "python", "-c"] and seen["cwd"] == tmp_path
    assert "HOME=home" in seen["argv"][4]
