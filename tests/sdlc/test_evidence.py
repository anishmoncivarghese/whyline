from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from whyline.release import config as release_config
from whyline.sdlc import docset, evidence

SPEC = """# Spec

## Requirements covered

- R1: Login
- R2: Logout

## Acceptance criteria

- R1.A1: Valid credentials log in
- R1.A2: Parametrised inputs work
- R2.A1: Manual check
- R2.A2: Uncovered criterion
"""

PLAN = """# Plan

- [ ] T-1: Login
  covers: R1, R2
  Edit `a.py`.
"""


def _make_docset(tmp_path: Path, tests_md: str, *, spec: str = SPEC) -> docset.DocSet:
    made = docset.create(tmp_path, "Auth", "small", "human", roles={"writer": "claude"})
    docset.add_version(tmp_path, made, "spec", spec, author="claude", note="")
    docset.approve(tmp_path, made, "spec", approver="anish")
    docset.add_version(tmp_path, made, "plan", PLAN, author="claude", note="")
    history = docset._history_path(tmp_path, made.slug, "plan", 1)
    docset._write(history.with_name("plan-v1.tests.md"), tests_md)
    return made


def _write_test_file(root: Path, rel: str = "tests/test_auth.py") -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("def test_placeholder():\n    assert True\n", encoding="utf-8")
    return path


def _junit_arg(cmd: list[str]) -> Path:
    for arg in cmd:
        if arg.startswith("--junitxml="):
            return Path(arg.split("=", 1)[1])
    raise AssertionError(f"no --junitxml= in {cmd}")


def _fake_runner(xml_text: str, returncode: int = 0):
    calls: list[dict] = []

    def _run(cmd, **kwargs):
        calls.append({"cmd": list(cmd), "kwargs": kwargs})
        xml_path = _junit_arg(cmd)
        xml_path.parent.mkdir(parents=True, exist_ok=True)
        xml_path.write_text(xml_text, encoding="utf-8")
        return subprocess.CompletedProcess(cmd, returncode, stdout="", stderr="")

    return _run, calls


def test_folder_and_load_roundtrip(tmp_path):
    _write_test_file(tmp_path)
    tests_md = """# Test plan

- [ ] S-1: [R1] Login works
  covers: T-1
  kind: auto
  Checks: R1.A1
  Test: tests/test_auth.py::test_login
- [ ] S-2: [R2] Manual check
  covers: T-1
  kind: manual
  Checks: R2.A1
"""
    made = _make_docset(tmp_path, tests_md)
    assert evidence.load(tmp_path, made.slug) is None
    assert evidence.folder(tmp_path, made.slug) == tmp_path / "docs/sdlc" / made.slug / "evidence"

    xml = """<testsuites><testsuite name="pytest">
      <testcase classname="tests.test_auth" name="test_login" time="0.01" />
    </testsuite></testsuites>"""
    runner, _ = _fake_runner(xml, returncode=0)
    res = evidence.run_checks(tmp_path, tmp_path, made, run=runner)

    assert res.per_test == {"tests/test_auth.py::test_login": "passed"}
    assert res.per_criterion == {
        "R1.A1": "passed",
        "R1.A2": "uncovered",
        "R2.A1": "manual",
        "R2.A2": "uncovered",
    }
    assert res.exit_code == 0
    assert res.ran_at

    loaded = evidence.load(tmp_path, made.slug)
    assert loaded == res


def test_missing_test_is_a_failure(tmp_path):
    _write_test_file(tmp_path)
    tests_md = """# Test plan

- [ ] S-1: [R1] Login works
  covers: T-1
  kind: auto
  Checks: R1.A1
  Test: tests/test_auth.py::test_login, tests/test_auth.py::test_not_collected
"""
    made = _make_docset(tmp_path, tests_md)
    xml = """<testsuites><testsuite name="pytest">
      <testcase classname="tests.test_auth" name="test_login" time="0.01" />
    </testsuite></testsuites>"""
    runner, _ = _fake_runner(xml, returncode=0)
    res = evidence.run_checks(tmp_path, tmp_path, made, run=runner)

    assert res.per_test["tests/test_auth.py::test_login"] == "passed"
    assert res.per_test["tests/test_auth.py::test_not_collected"] == "missing"
    assert res.per_criterion["R1.A1"] == "failed"


def test_parametrised_test_id_matched(tmp_path):
    _write_test_file(tmp_path)
    tests_md = """# Test plan

- [ ] S-1: [R1] Parametrised pass
  covers: T-1
  kind: auto
  Checks: R1.A1
  Test: tests/test_auth.py::test_cases
- [ ] S-2: [R1] Parametrised fail
  covers: T-1
  kind: auto
  Checks: R1.A2
  Test: tests/test_auth.py::test_mixed
"""
    made = _make_docset(tmp_path, tests_md)
    xml = """<testsuites><testsuite name="pytest">
      <testcase classname="tests.test_auth" name="test_cases[alpha]" time="0.01" />
      <testcase classname="tests.test_auth" name="test_cases[beta]" time="0.01" />
      <testcase classname="tests.test_auth" name="test_mixed[ok]" time="0.01" />
      <testcase classname="tests.test_auth" name="test_mixed[bad]" time="0.01">
        <failure message="boom">AssertionError</failure>
      </testcase>
    </testsuite></testsuites>"""
    runner, _ = _fake_runner(xml, returncode=1)
    res = evidence.run_checks(tmp_path, tmp_path, made, run=runner)

    assert res.per_test["tests/test_auth.py::test_cases"] == "passed"
    assert res.per_test["tests/test_auth.py::test_mixed"] == "failed"
    assert res.per_criterion["R1.A1"] == "passed"
    assert res.per_criterion["R1.A2"] == "failed"


def test_skipped_test_counted_as_failed(tmp_path):
    _write_test_file(tmp_path)
    tests_md = """# Test plan

- [ ] S-1: [R1] Login works
  covers: T-1
  kind: auto
  Checks: R1.A1
  Test: tests/test_auth.py::test_login
"""
    made = _make_docset(tmp_path, tests_md)
    xml = """<testsuites><testsuite name="pytest">
      <testcase classname="tests.test_auth" name="test_login" time="0.01">
        <skipped type="pytest.skip" message="not ready" />
      </testcase>
    </testsuite></testsuites>"""
    runner, _ = _fake_runner(xml, returncode=0)
    res = evidence.run_checks(tmp_path, tmp_path, made, run=runner)

    assert res.per_test["tests/test_auth.py::test_login"] == "skipped"
    assert res.per_criterion["R1.A1"] == "failed"


def test_command_chosen_from_release_config(tmp_path):
    _write_test_file(tmp_path)
    release_config.save(
        tmp_path,
        release_config.ReleaseConfig(checks=("ruff check .", "pytest -q -x", "uv run pytest")),
    )
    tests_md = """# Test plan

- [ ] S-1: [R1] Login works
  covers: T-1
  kind: auto
  Checks: R1.A1
  Test: tests/test_auth.py::test_login
"""
    made = _make_docset(tmp_path, tests_md)
    xml = """<testsuites><testsuite name="pytest">
      <testcase classname="tests.test_auth" name="test_login" time="0.01" />
    </testsuite></testsuites>"""
    runner, calls = _fake_runner(xml, returncode=0)
    res = evidence.run_checks(tmp_path, tmp_path, made, run=runner)

    expected_xml = evidence.folder(tmp_path, made.slug) / "results.xml"
    assert calls[0]["cmd"] == [
        "pytest",
        "-q",
        "-x",
        "tests/test_auth.py::test_login",
        "--maxfail=0",  # the check's own -x would leave later criteria without a result
        "--continue-on-collection-errors",
        f"--junitxml={expected_xml}",
    ]
    assert res.command == calls[0]["cmd"]


def test_command_falls_back_to_uv_run_pytest(tmp_path):
    _write_test_file(tmp_path)
    release_config.save(
        tmp_path,
        release_config.ReleaseConfig(checks=("ruff check .", "npm test")),
    )
    tests_md = """# Test plan

- [ ] S-1: [R1] Login works
  covers: T-1
  kind: auto
  Checks: R1.A1
  Test: tests/test_auth.py::test_login
"""
    made = _make_docset(tmp_path, tests_md)
    xml = """<testsuites><testsuite name="pytest">
      <testcase classname="tests.test_auth" name="test_login" time="0.01" />
    </testsuite></testsuites>"""
    runner, calls = _fake_runner(xml, returncode=0)
    evidence.run_checks(tmp_path, tmp_path, made, run=runner)

    assert calls[0]["cmd"][:3] == ["uv", "run", "pytest"]


def test_timeout_marks_automated_criteria_failed_with_reason(tmp_path):
    _write_test_file(tmp_path)
    tests_md = """# Test plan

- [ ] S-1: [R1] Login works
  covers: T-1
  kind: auto
  Checks: R1.A1
  Test: tests/test_auth.py::test_login
- [ ] S-2: [R2] Manual check
  covers: T-1
  kind: manual
  Checks: R2.A1
"""
    made = _make_docset(tmp_path, tests_md)

    def _timeout(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs["timeout"])

    res = evidence.run_checks(tmp_path, tmp_path, made, run=_timeout, timeout_minutes=5)
    assert res.exit_code is None
    assert "timed out" in res.reason
    assert res.per_criterion["R1.A1"] == "failed"
    assert "timed out" in res.reasons["R1.A1"]
    assert res.per_criterion["R2.A1"] == "manual"
    assert res.per_criterion["R2.A2"] == "uncovered"


def test_command_cannot_run_marks_automated_criteria_failed(tmp_path):
    _write_test_file(tmp_path)
    tests_md = """# Test plan

- [ ] S-1: [R1] Login works
  covers: T-1
  kind: auto
  Checks: R1.A1
  Test: tests/test_auth.py::test_login
"""
    made = _make_docset(tmp_path, tests_md)

    def _missing_bin(cmd, **kwargs):
        raise FileNotFoundError("uv not found")

    res = evidence.run_checks(tmp_path, tmp_path, made, run=_missing_bin)
    assert res.exit_code is None
    assert "uv not found" in res.reason
    assert res.per_criterion["R1.A1"] == "failed"
    assert "uv not found" in res.reasons["R1.A1"]


def test_stale_detects_head_movement(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, check=True)
    _write_test_file(tmp_path)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=tmp_path, check=True)

    tests_md = """# Test plan

- [ ] S-1: [R1] Login works
  covers: T-1
  kind: auto
  Checks: R1.A1
  Test: tests/test_auth.py::test_login
"""
    made = _make_docset(tmp_path, tests_md)
    xml = """<testsuites><testsuite name="pytest">
      <testcase classname="tests.test_auth" name="test_login" time="0.01" />
    </testsuite></testsuites>"""
    runner, _ = _fake_runner(xml, returncode=0)
    res = evidence.run_checks(tmp_path, tmp_path, made, run=runner)

    assert res.commit
    assert evidence.stale(tmp_path, res) is False

    (tmp_path / "extra.txt").write_text("changed\n", encoding="utf-8")
    subprocess.run(["git", "add", "extra.txt"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "second"], cwd=tmp_path, check=True)

    assert evidence.stale(tmp_path, res) is True


def test_document_commits_do_not_make_results_stale(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    _write_test_file(tmp_path)
    git("add", ".")
    git("commit", "-qm", "initial")
    res = evidence.Results(commit=evidence._git_head(tmp_path))
    (tmp_path / "docs").mkdir(exist_ok=True)
    (tmp_path / "docs" / "note.md").write_text("accepted\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "docs")
    assert evidence.stale(tmp_path, res) is False
    (tmp_path / "code.py").write_text("x = 1\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "code")
    assert evidence.stale(tmp_path, res) is True


def test_the_raw_report_is_not_kept(tmp_path):
    """JUnit XML names the computer and holds unredacted output; this folder is committed."""
    _write_test_file(tmp_path)
    made = _make_docset(tmp_path, """# Test plan

- [ ] S-1: [R1] Login works
  Checks: R1.A1
  Test: tests/test_auth.py::test_login
""")
    runner, _ = _fake_runner("""<testsuites><testsuite name="pytest" hostname="my-mac">
      <testcase classname="tests.test_auth" name="test_login" time="0.01" />
    </testsuite></testsuites>""", returncode=0)
    res = evidence.run_checks(tmp_path, tmp_path, made, run=runner)
    assert res.per_criterion["R1.A1"] == "passed"
    assert [p.name for p in evidence.folder(tmp_path, made.slug).iterdir()] == ["results.json"]


def test_one_missing_test_does_not_fail_the_others(tmp_path, monkeypatch):
    """Real pytest: it runs nothing at all when one named test doesn't exist."""
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_a.py").write_text("def test_bad(): assert 0\n\ndef test_ok(): pass\n", encoding="utf-8")
    (tests / "test_b.py").write_text("import nothing_like_this\n", encoding="utf-8")
    names = ("test_a.py::test_ok", "test_a.py::test_bad", "test_a.py::test_gone", "test_b.py::test_x")
    plan = "# Tests\n\n" + "".join(
        f"- [ ] S-{n}: [R1] x\n  Checks: R1.A{n}\n  Test: tests/{name}\n" for n, name in enumerate(names, 1))
    made = _make_docset(tmp_path, plan)
    monkeypatch.setattr(evidence, "_base_command",
                        lambda root: [sys.executable, "-m", "pytest", "-x", "-p", "no:cacheprovider"])
    res = evidence.run_checks(tmp_path, tmp_path, made)
    assert res.per_test == {
        "tests/test_a.py::test_ok": "passed", "tests/test_a.py::test_bad": "failed",
        "tests/test_a.py::test_gone": "missing", "tests/test_b.py::test_x": "missing",
    }
    assert [res.per_criterion[f"R1.A{n}"] for n in range(1, 5)] == ["passed", "failed", "failed", "failed"]
