"""Tests for the built-in AST security code check and its scan gate."""

from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path

import pytest

from whyline.security import code, scan
from whyline.security import settings as st
from whyline.security.settings import SecuritySettings


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(root),
        check=True,
        capture_output=True,
        text=True,
    )


def _init_repo(root: Path) -> None:
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")


def _write_and_check(tmp_path: Path, source: str, rel: str = "app.py", **kw):
    target = tmp_path / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source, encoding="utf-8")
    return code.check(tmp_path, [rel], **kw)


def test_code_check_reads_syntax_not_text(tmp_path):
    """Patterns inside comments, docstrings, and string literals are not flagged;
    a syntax error produces one low `unparsed` finding and checking continues."""
    clean = textwrap.dedent('''\
        """
        subprocess.run(cmd, shell=True)
        eval(user_input)
        pickle.loads(data)
        yaml.load(data)
        requests.get(url, verify=False)
        ssl._create_unverified_context()
        cursor.execute(f"SELECT * FROM t WHERE id={x}")
        password_hash = hashlib.md5(b"x")
        tempfile.mktemp()
        app.run(host="0.0.0.0")
        assert user.is_admin
        """
        # subprocess.run(cmd, shell=True)
        # eval(user_input)
        # pickle.loads(data)
        # yaml.load(data)
        # requests.get(url, verify=False)
        # cursor.execute(f"SELECT {x}")
        # password_hash = hashlib.md5(b"x")
        # tempfile.mktemp()
        # app.run(host="0.0.0.0")
        # assert user.is_admin
        TEXT = """
        subprocess.run(cmd, shell=True)
        eval(user_input)
        pickle.loads(data)
        yaml.load(data)
        requests.get(url, verify=False)
        cursor.execute(f"SELECT {x}")
        password_hash = hashlib.md5(b"x")
        tempfile.mktemp()
        app.run(host="0.0.0.0")
        assert user.is_admin
        """
    ''')
    (tmp_path / "clean.py").write_text(clean, encoding="utf-8")
    (tmp_path / "broken.py").write_text("def oops(:\n    pass\n", encoding="utf-8")
    (tmp_path / "after.py").write_text("import tempfile\ntempfile.mktemp()\n", encoding="utf-8")

    findings = code.check(tmp_path, ["clean.py", "broken.py", "after.py"])
    assert [f.path for f in findings] == ["broken.py", "after.py"]
    unparsed = findings[0]
    assert unparsed.kind == "code"
    assert unparsed.rule == "unparsed"
    assert unparsed.severity == "low"
    assert unparsed.line == 1
    assert findings[1].rule == "mktemp"


@pytest.mark.parametrize(
    ("rule_id", "severity", "bad", "good"),
    [
        (
            "shell-true",
            "high",
            "import subprocess\nsubprocess.run(['ls'], shell=True)\n",
            "import subprocess\nsubprocess.run(['ls'], shell=False)\n",
        ),
        (
            "shell-true",
            "high",
            "import os\nos.system(cmd)\n",
            "import os\nos.system('echo hi')\n",
        ),
        (
            "eval-exec",
            "high",
            "eval(user_expr)\n",
            "eval('1 + 1')\n",
        ),
        (
            "eval-exec",
            "high",
            "exec(code_str)\n",
            "import ast\nast.literal_eval(code_str)\n",
        ),
        (
            "unsafe-load",
            "high",
            "import pickle\npickle.loads(raw)\n",
            "import json\njson.loads(raw)\n",
        ),
        (
            "unsafe-load",
            "high",
            "import marshal\nmarshal.loads(raw)\n",
            "import marshal\nmarshal.loads(b'literal')\n",
        ),
        (
            "unsafe-load",
            "high",
            "import yaml\nyaml.load(text)\n",
            "import yaml\nyaml.load(text, Loader=yaml.SafeLoader)\n",
        ),
        (
            "no-verify",
            "high",
            "requests.get(url, verify=False)\n",
            "requests.get(url, verify=True)\n",
        ),
        (
            "no-verify",
            "high",
            "import ssl\nssl._create_unverified_context()\n",
            "import ssl\nssl.create_default_context()\n",
        ),
        (
            "sql-format",
            "medium",
            'cursor.execute(f"SELECT * FROM u WHERE id = {uid}")\n',
            'cursor.execute("SELECT * FROM u WHERE id = ?", (uid,))\n',
        ),
        (
            "sql-format",
            "medium",
            'cursor.execute("SELECT * FROM u WHERE id = %s" % uid)\n',
            'cursor.execute("SELECT " + "1")\n',
        ),
        (
            "sql-format",
            "medium",
            'cursor.execute("SELECT * FROM u WHERE id = " + uid)\n',
            'cursor.execute("SELECT * FROM u")\n',
        ),
        (
            "weak-hash",
            "medium",
            "import hashlib\ndef hash_password(p):\n    return hashlib.md5(p)\n",
            "import hashlib\ndef checksum(data):\n    return hashlib.md5(data)\n",
        ),
        (
            "weak-hash",
            "medium",
            "import hashlib\ntoken_sig = hashlib.sha1(data)\n",
            "import hashlib\ntoken_sig = hashlib.sha256(data)\n",
        ),
        (
            "mktemp",
            "medium",
            "import tempfile\ntempfile.mktemp()\n",
            "import tempfile\ntempfile.mkstemp()\n",
        ),
        (
            "bind-all",
            "low",
            'app.run(host="0.0.0.0")\n',
            'app.run(host="127.0.0.1")\n',
        ),
        (
            "bind-all",
            "low",
            'sock.bind(("0.0.0.0", 8080))\n',
            'sock.bind(("127.0.0.1", 8080))\n',
        ),
        (
            "assert-auth",
            "low",
            "assert user.is_admin\n",
            "assert count > 0\n",
        ),
    ],
)
def test_each_rule_and_safe_twin(tmp_path, rule_id, severity, bad, good):
    bad_findings = _write_and_check(tmp_path, bad, "bad.py")
    assert len(bad_findings) == 1
    assert bad_findings[0].rule == rule_id
    assert bad_findings[0].severity == severity
    assert bad_findings[0].fix_hint

    good_findings = _write_and_check(tmp_path, good, "good.py")
    assert good_findings == []


def test_inline_allow_suppresses_matching_rule_only(tmp_path):
    src = (
        "import tempfile\n"
        "tempfile.mktemp()  # whyline: allow mktemp legacy test helper\n"
        "eval(x)  # whyline: allow mktemp wrong rule\n"
        "eval(y)  # whyline: allow eval-exec\n"  # missing reason
    )
    findings = _write_and_check(tmp_path, src)
    assert [(f.rule, f.line) for f in findings] == [("eval-exec", 3), ("eval-exec", 4)]


def test_fingerprint_survives_line_number_change_and_allowlist(tmp_path):
    f1 = _write_and_check(tmp_path, "eval(user_expr)\n", "mod.py")[0]
    f2 = _write_and_check(tmp_path, "\n\ndef f():\n    eval(user_expr)\n", "mod.py")[0]
    assert f1.line == 1 and f2.line == 4
    assert f1.fingerprint == f2.fingerprint

    st.allow(tmp_path, f1, "controlled input")
    assert st.is_allowed(tmp_path, f2)


def test_tests_and_skip_paths_are_left_out(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_bad.py").write_text("eval(x)\n", encoding="utf-8")
    (tmp_path / "gen").mkdir()
    (tmp_path / "gen" / "auto.py").write_text("eval(x)\n", encoding="utf-8")
    (tmp_path / "src.py").write_text("eval(x)\n", encoding="utf-8")

    findings = code.check(
        tmp_path,
        ["tests/test_bad.py", "gen/auto.py", "src.py"],
        skip_paths=("gen/**",),
    )
    assert [f.path for f in findings] == ["src.py"]


def test_large_file_skipped_with_note(tmp_path):
    big = tmp_path / "big.py"
    big.write_text("# " + ("a" * (code.MAX_FILE_BYTES + 10)) + "\neval(x)\n", encoding="utf-8")
    notes: list[str] = []
    findings = code.check(tmp_path, ["big.py"], notes=notes)
    assert findings == []
    assert any("big.py" in n and "1 MB" in n for n in notes)


def test_three_levels_in_gate_and_release_scope(tmp_path):
    _init_repo(tmp_path)
    (tmp_path / "old.py").write_text("eval(old_input)\n", encoding="utf-8")
    _git(tmp_path, "add", "old.py")
    _git(tmp_path, "commit", "-m", "initial")

    # No tag yet -> all tracked files checked.
    base_kw = dict(secrets="off", dependencies="off", contents="off", audit="off")

    warn_report = scan.run(tmp_path, "release", SecuritySettings(code="warn", **base_kw))
    assert not warn_report.blocks
    assert [f.rule for f in warn_report.decision.warnings] == ["eval-exec"]

    block_report = scan.run(tmp_path, "release", SecuritySettings(code="block-high", **base_kw))
    assert block_report.blocks
    assert [f.rule for f in block_report.decision.blocking] == ["eval-exec"]
    assert "code: 1" in scan.ready_text(block_report)[1]

    off_report = scan.run(tmp_path, "release", SecuritySettings(code="off", **base_kw))
    assert not off_report.blocks
    assert off_report.findings == []

    # Tag the initial commit, then add a new file with only a medium finding.
    _git(tmp_path, "tag", "v0.1.0")
    (tmp_path / "new.py").write_text("import tempfile\ntempfile.mktemp()\n", encoding="utf-8")
    _git(tmp_path, "add", "new.py")
    _git(tmp_path, "commit", "-m", "add new")

    tagged_report = scan.run(tmp_path, "release", SecuritySettings(code="block-high", **base_kw))
    # old.py is before the tag, so only new.py's medium finding is reported (as a warning).
    assert not tagged_report.blocks
    assert [(f.path, f.rule) for f in tagged_report.decision.warnings] == [("new.py", "mktemp")]


def test_dot_directory_tracked_files_are_scanned(tmp_path):
    _init_repo(tmp_path)
    dot_file = tmp_path / ".github" / "x.py"
    dot_file.parent.mkdir(parents=True)
    dot_file.write_text("eval(x)\n", encoding="utf-8")
    _git(tmp_path, "add", ".github/x.py")
    _git(tmp_path, "commit", "-m", "add dot dir script")

    findings = code.check(tmp_path)
    assert [(f.path, f.rule) for f in findings] == [(".github/x.py", "eval-exec")]
