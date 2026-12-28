from __future__ import annotations

from whyline.sdlc import docset, trace

SPEC = """# Spec

## Requirements covered

- R1: Log in
- **R2** — Log out
- R3 — gone, removed in v2

## Other

R9 is not a requirement.
"""

PLAN = """# Plan

- [ ] T-1: Login
  covers: R1, R2
  Edit `a.py`.
- [ ] T-2: Docs
  covers: none (docs only)
- [ ] T-3: Extra
  covers: R7
- [ ] T-4: Bare
  Edit `b.py`.
"""

TESTS = """# Test plan

- [ ] S-1: [R1] Login works
  covers: T-1
  kind: auto
  steps:
    - Run it.
  expected:
    - Passes.
- [ ] S-2: [R2, R7] Logout works
  covers: T-3
  kind: auto
  steps:
    - Run it.
  expected:
    - Passes.
"""


def test_requirements_reads_section_and_skips_removed():
    assert trace.requirements(SPEC) == ["R1", "R2"]
    assert trace.requirements("## Requirements\n\nR4\nR5: x\n") == ["R4", "R5"]
    assert trace.requirements("# Nothing") == []


def test_plan_covers():
    assert trace.plan_covers(PLAN) == {
        "T-1": ["R1", "R2"],
        "T-2": [],
        "T-3": ["R7"],
    }


def test_test_covers_reads_title_tags():
    assert trace.test_covers(TESTS) == {"S-1": ["R1"], "S-2": ["R2", "R7"]}


def test_test_plan_stays_valid_with_requirement_tags():
    from whyline_relay import testplan

    plan = "- [ ] T-1: Login\n  covers: R1\n- [ ] T-3: Extra\n  covers: R7\n"
    assert testplan.validate(TESTS, plan) == []


def _set(tmp_path, spec=SPEC):
    made = docset.create(tmp_path, "Login", "small", "human", roles={"writer": "claude"})
    docset.add_version(tmp_path, made, "spec", spec, author="claude", note="")
    docset.approve(tmp_path, made, "spec", approver="anish")
    docset.add_version(tmp_path, made, "plan", PLAN, author="claude", note="")
    history = docset._history_path(tmp_path, made.slug, "plan", 1)
    docset._write(history.with_name("plan-v1.tests.md"), TESTS)
    return made


def test_coverage_gaps_of_all_four_kinds(tmp_path):
    made = _set(tmp_path)
    found = trace.coverage(tmp_path, made)
    assert found.total == 2
    assert found.unbuilt == []
    assert found.untested == []
    assert found.out_of_scope == ["T-3:R7"]
    assert found.uncovered_tasks == ["T-4"]


def test_coverage_unbuilt_and_untested(tmp_path):
    spec = SPEC.replace("- R1: Log in", "- R1: Log in\n- R4: Audit\n- R5: Export")
    found = trace.coverage(tmp_path, _set(tmp_path, spec))
    assert found.unbuilt == ["R4", "R5"]
    assert found.untested == ["R4", "R5"]


def test_line_text():
    found = trace.Coverage(total=8, untested=["R5"])
    assert found.line() == "Covers 7 of 8 requirements · R5 has no test"
    assert trace.Coverage(total=2).line() == "Covers 2 of 2 requirements"
    full = trace.Coverage(
        total=3, unbuilt=["R2"], out_of_scope=["T-3:R7"], uncovered_tasks=["T-4"]
    )
    assert full.line() == (
        "Covers 2 of 3 requirements · R2 has no task · T-3 covers R7, not in scope"
        " · T-4 has no covers line"
    )
    with_crit = trace.Coverage(
        total=3, criteria=["R1.A1", "R1.A2", "R2.A1"], no_criteria=["R3"]
    )
    assert with_crit.line() == (
        "Covers 3 of 3 requirements · 3 criteria · R3 has no criterion"
    )
    one_crit = trace.Coverage(total=1, criteria=["R1.A1"])
    assert one_crit.line() == "Covers 1 of 1 requirements · 1 criterion"


def test_criteria_several_per_requirement_and_orphan():
    doc = """# Spec

## Requirements covered

- R1: Log in
- R2: Log out

## Acceptance criteria

- R1.A1: Given valid creds, when user submits, then signed in.
- **R1.A2**: Given bad creds, when user submits, then error shown.
R2.A1: Given signed in, when user clicks logout, then signed out.
- R9.A1: Given orphan, when checked, then under empty key.
"""
    parsed = trace.criteria(doc)
    assert set(parsed.keys()) == {"R1", "R2", ""}
    assert parsed["R1"] == [
        trace.Criterion(
            id="R1.A1",
            requirement="R1",
            text="Given valid creds, when user submits, then signed in.",
        ),
        trace.Criterion(
            id="R1.A2",
            requirement="R1",
            text="Given bad creds, when user submits, then error shown.",
        ),
    ]
    assert parsed["R2"] == [
        trace.Criterion(
            id="R2.A1",
            requirement="R2",
            text="Given signed in, when user clicks logout, then signed out.",
        )
    ]
    assert parsed[""] == [
        trace.Criterion(
            id="R9.A1",
            requirement="R9",
            text="Given orphan, when checked, then under empty key.",
        )
    ]


def test_coverage_tracks_criteria_and_no_criteria(tmp_path):
    spec = SPEC + "\n## Acceptance criteria\n\n- R1.A1: Given x, when y, then z.\n- R1.A2: Given a, when b, then c.\n"
    found = trace.coverage(tmp_path, _set(tmp_path, spec))
    assert found.criteria == ["R1.A1", "R1.A2"]
    assert found.no_criteria == ["R2"]
    assert "2 criteria" in found.line()
    assert "R2 has no criterion" in found.line()


def test_checks_parses_several_tests_and_manual(tmp_path):
    first = tmp_path / "tests" / "x" / "test_y.py"
    second = tmp_path / "tests" / "x" / "test_z.py"
    first.parent.mkdir(parents=True)
    first.write_text("def test_one(): pass\ndef test_two(): pass\n")
    second.write_text("def test_three(): pass\n")
    tests_text = """# Test plan

- [ ] S-1: [R1] Login works
  covers: T-1
  kind: auto
  Checks: R1.A1, R1.A2
  Test: tests/x/test_y.py::test_one, tests/x/test_y.py::test_two, tests/x/test_z.py::test_three
  steps:
    - Run it.
  expected:
    - Passes.
- [ ] S-2: [R2] Visual check
  covers: T-1
  kind: manual
  Checks: R2.A1
  steps:
    - Look at it.
  expected:
    - Looks good.
"""
    found = trace.checks(tests_text, tmp_path)
    assert set(found.keys()) == {"R1.A1", "R1.A2", "R2.A1"}
    expected_tests = (
        "tests/x/test_y.py::test_one",
        "tests/x/test_y.py::test_two",
        "tests/x/test_z.py::test_three",
    )
    assert found["R1.A1"] == [
        trace.Check(scenario="S-1", kind="auto", tests=expected_tests, problem="")
    ]
    assert found["R1.A2"] == [
        trace.Check(scenario="S-1", kind="auto", tests=expected_tests, problem="")
    ]
    assert found["R2.A1"] == [
        trace.Check(scenario="S-2", kind="manual", tests=(), problem="")
    ]


def test_bad_test_ids_are_refused(tmp_path):
    good = tmp_path / "tests" / "test_ok.py"
    good.parent.mkdir(parents=True)
    good.write_text("def test_ok(): pass\n")
    bad_ids = [
        "tests/test_ok.py::test_ok; rm -rf /",
        "tests/test_ok.py::$(whoami)",
        "tests/test_ok.py::`id`",
        "../outside/test_evil.py::test_x",
        "/etc/passwd",
        "tests/test_missing.py::test_missing",
    ]
    for bad in bad_ids:
        text = f"""# Test plan

- [ ] S-1: [R1] Bad
  covers: T-1
  kind: auto
  Checks: R1.A1
  Test: {bad}
  steps:
    - Run it.
  expected:
    - Passes.
"""
        found = trace.checks(text, tmp_path)
        assert len(found["R1.A1"]) == 1
        check = found["R1.A1"][0]
        assert check.tests == ()
        assert check.problem != ""


def test_coverage_unchecked_and_manual_only(tmp_path):
    spec = (
        SPEC
        + "\n## Acceptance criteria\n\n"
        "- R1.A1: Given a, when b, then c.\n"
        "- R1.A2: Given d, when e, then f.\n"
        "- R2.A1: Given g, when h, then i.\n"
    )
    tests_text = """# Test plan

- [ ] S-1: [R1] Auto check
  covers: T-1
  kind: auto
  Checks: R1.A1
  Test: tests/test_ok.py::test_ok
  steps:
    - Run it.
  expected:
    - Passes.
- [ ] S-2: [R2] Manual check
  covers: T-1
  kind: manual
  Checks: R2.A1
  steps:
    - Inspect it.
  expected:
    - Looks right.
"""
    made = docset.create(tmp_path, "Login", "small", "human", roles={"writer": "claude"})
    docset.add_version(tmp_path, made, "spec", spec, author="claude", note="")
    docset.approve(tmp_path, made, "spec", approver="anish")
    docset.add_version(tmp_path, made, "plan", PLAN, author="claude", note="")
    history = docset._history_path(tmp_path, made.slug, "plan", 1)
    docset._write(history.with_name("plan-v1.tests.md"), tests_text)

    found = trace.coverage(tmp_path, made)
    assert found.unchecked == ["R1.A2"]
    assert found.manual_only == ["R2.A1"]
