import subprocess
from types import SimpleNamespace

import pytest

from whyline.raaid import guard
from whyline.raaid.settings import FixSection, RaaidSettings


def git(root, *args):
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def item(title="Title", detail=""):
    return SimpleNamespace(id="ISS-1", title=title, detail=detail)


def settings(**kw):
    return RaaidSettings(fix=FixSection(**kw))


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.email", "t@t")
    git(tmp_path, "config", "user.name", "t")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("def test_a():\n    assert 1\n")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("x = 1\n")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "p"\nversion = "1.0"\ndependencies = [\n  "requests>=2.0",\n  "rich>=13",\n]\n'
        '[tool.coverage.report]\nfail_under = 80\n')
    (tmp_path / "uv.lock").write_text(
        '[[package]]\nname = "requests"\nversion = "2.0"\n\n[[package]]\nname = "rich"\nversion = "13.0"\n')
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "base")
    git(tmp_path, "checkout", "-qb", "fix")
    return tmp_path


def commit(root):
    git(root, "add", "-A")
    git(root, "commit", "-qm", "change")


def run(root, items=(), **kw):
    return guard.check(root, "main", list(items), settings(**kw))


def test_clean_diff_passes(repo):
    (repo / "src" / "a.py").write_text("x = 2\n")
    (repo / "tests" / "test_new.py").write_text("def test_n():\n    assert 2\n")
    commit(repo)
    assert run(repo) == []


def test_deleted_test_file(repo):
    (repo / "tests" / "test_a.py").unlink()
    commit(repo)
    out = run(repo)
    assert any("tests/test_a.py" in line and "deleted" in line for line in out)


def test_renamed_away_test_file(repo):
    git(repo, "mv", "tests/test_a.py", "src/b.py")
    commit(repo)
    out = run(repo)
    assert any("tests/test_a.py" in line and "renamed away" in line for line in out)


def test_deleted_spec_name(repo):
    git(repo, "checkout", "-q", "main")
    (repo / "web").mkdir()
    (repo / "web" / "x.spec.ts").write_text("it('a')\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "spec")
    git(repo, "checkout", "-qb", "fix2")
    (repo / "web" / "x.spec.ts").unlink()
    commit(repo)
    assert any("x.spec.ts" in line for line in run(repo))


@pytest.mark.parametrize("line", [
    "@pytest.mark.skip(reason='x')", "pytest.skip('x')", "@pytest.mark.xfail", "@unittest.skip('x')",
    "it.only('x')", "it.skip('x', f)", "describe.skip('x')",
])
def test_added_skip(repo, line):
    (repo / "tests" / "test_a.py").write_text(f"def test_a():\n    assert 1\n{line}\n")
    commit(repo)
    assert any("test skip" in x for x in run(repo))


def test_lowered_coverage(repo):
    text = (repo / "pyproject.toml").read_text().replace("fail_under = 80", "fail_under = 70")
    (repo / "pyproject.toml").write_text(text)
    commit(repo)
    assert any("coverage" in x for x in run(repo))


def test_raised_coverage_ok(repo):
    text = (repo / "pyproject.toml").read_text().replace("fail_under = 80", "fail_under = 85")
    (repo / "pyproject.toml").write_text(text)
    commit(repo)
    assert run(repo) == []


def test_never_touch(repo):
    (repo / ".github").mkdir()
    (repo / ".github" / "ci.yml").write_text("on: push\n")
    commit(repo)
    assert any(".github/ci.yml" in x and "never_touch" in x for x in run(repo))


def test_always_allowed_paths(repo):
    (repo / ".whyline").mkdir()
    (repo / ".whyline" / "raaid.jsonl").write_text("{}\n" * 600)
    (repo / "plans").mkdir()
    (repo / "plans" / "raaid-fix-2026-12-15.plan.md").write_text("plan\n")
    commit(repo)
    assert run(repo, max_changed_lines=10) == []


def test_dependency_line_refused(repo):
    text = (repo / "pyproject.toml").read_text().replace("rich>=13", "rich>=14")
    (repo / "pyproject.toml").write_text(text)
    commit(repo)
    assert any("pyproject.toml" in x and "dependency" in x for x in run(repo))


def test_named_package_allowed_other_refused(repo):
    text = (repo / "pyproject.toml").read_text().replace("rich>=13", "rich>=14").replace(
        "requests>=2.0", "requests>=2.1")
    (repo / "pyproject.toml").write_text(text)
    commit(repo)
    out = run(repo, [item("Bump requests for CVE-1")])
    assert out and all("rich" in x for x in out)


def test_project_version_not_a_dependency(repo):
    text = (repo / "pyproject.toml").read_text().replace('version = "1.0"', 'version = "1.1"')
    (repo / "pyproject.toml").write_text(text)
    commit(repo)
    assert run(repo) == []


def test_requirements_and_package_json(repo):
    (repo / "requirements.txt").write_text("flask==1\n")
    (repo / "package.json").write_text('{\n  "dependencies": {\n    "left-pad": "^1.0.0"\n  }\n}\n')
    commit(repo)
    out = run(repo)
    assert any("requirements.txt" in x for x in out)
    assert any("package.json" in x for x in out)
    assert run(repo, [item("update flask and left-pad")]) == []


def test_lock_file_refused_unless_named(repo):
    (repo / "uv.lock").write_text((repo / "uv.lock").read_text().replace('"13.0"', '"14.0"'))
    commit(repo)
    assert any("uv.lock" in x for x in run(repo))
    assert run(repo, [item("upgrade rich")]) == []


def test_lock_file_other_package_refused(repo):
    (repo / "uv.lock").write_text(
        (repo / "uv.lock").read_text().replace('"13.0"', '"14.0"').replace('"2.0"', '"2.5"'))
    commit(repo)
    out = run(repo, [item("upgrade rich")])
    assert len(out) == 1 and "requests" in out[0]


def test_too_many_lines(repo):
    (repo / "src" / "a.py").write_text("y = 1\n" * 20)
    commit(repo)
    out = run(repo, max_changed_lines=10)
    assert any("max_changed_lines" in x for x in out)
    assert run(repo, max_changed_lines=100) == []


def test_secret_masked(repo):
    secret = "ghp_" + "aB3dE5gH7jK9mN1pQ3sT5vW7yZ9bD1fH3jL5"
    (repo / "src" / "a.py").write_text(f'x = 1\ntoken = "{secret}"\n')
    commit(repo)
    out = run(repo)
    assert out
    assert all(x.startswith("src/a.py:2: ") and secret not in x for x in out)
    assert any(f"{secret[:4]}…{secret[-2:]} ({len(secret)} chars)" in x for x in out)
