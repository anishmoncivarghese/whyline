import pytest

from whyline.release import cli as release_cli
from whyline.release import setup_github as sg
from whyline.release.ready import Result


class Runner:
    """Answers commands from a table keyed by the leading argv words."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append(list(args))
        for prefix, result in self.answers.items():
            if tuple(args[:len(prefix)]) == prefix:
                if isinstance(result, Exception):
                    raise result
                return result
        return Result(1, "", "unexpected")


def test_status_without_gh(tmp_path):
    run = Runner({("git",): Result(1, "", ""), ("gh", "--version"): FileNotFoundError()})
    got = sg.status(tmp_path, run=run)
    assert got == sg.GitHubStatus(False, False, "", "", False)


def test_status_gh_not_signed_in(tmp_path):
    run = Runner({("git",): Result(0, "git@github.com:a/b.git\n", ""),
                  ("gh", "--version"): Result(0, "gh 2", ""),
                  ("gh", "auth"): Result(1, "", "not logged in")})
    got = sg.status(tmp_path, run=run)
    assert got == sg.GitHubStatus(True, False, "", "git@github.com:a/b.git", True)


def test_status_signed_in_without_origin(tmp_path):
    run = Runner({("git",): Result(128, "", "no remote"),
                  ("gh", "--version"): Result(0, "gh 2", ""),
                  ("gh", "auth"): Result(0, "", ""),
                  ("gh", "api"): Result(0, "anish\n", "")})
    got = sg.status(tmp_path, run=run)
    assert got == sg.GitHubStatus(True, True, "anish", "", False)


def test_status_non_github_origin(tmp_path):
    run = Runner({("git",): Result(0, "https://gitlab.com/a/b.git\n", ""),
                  ("gh", "--version"): Result(0, "", ""),
                  ("gh", "auth"): Result(0, "", ""),
                  ("gh", "api"): Result(0, "me", "")})
    got = sg.status(tmp_path, run=run)
    assert got.origin_url == "https://gitlab.com/a/b.git" and not got.origin_is_github


def test_status_https_github_origin(tmp_path):
    run = Runner({("git",): Result(0, "https://github.com/a/b.git", ""),
                  ("gh", "--version"): FileNotFoundError()})
    assert sg.status(tmp_path, run=run).origin_is_github


def test_sign_in_streams_lines_and_passes_newline():
    seen = {}

    def streaming(args, stdin, on_line):
        seen.update(args=args, stdin=stdin)
        on_line("! First copy your one-time code: ABCD-1234")
        on_line("done")
        return 0

    lines = []
    assert sg.sign_in(run_streaming=streaming, on_line=lines.append) == 0
    assert seen["stdin"] == "\n"
    assert seen["args"] == ["gh", "auth", "login", "--web", "--git-protocol", "https",
                            "--hostname", "github.com"]
    assert lines == ["! First copy your one-time code: ABCD-1234", "done"]


def test_sign_in_returns_exit_code():
    assert sg.sign_in(run_streaming=lambda a, s, o: 4, on_line=print) == 4


def create_runner(origin_after="https://github.com/me/x"):
    state = {"created": False}

    def run(args, **kwargs):
        run.calls.append(list(args))
        if args[:2] == ["git", "remote"]:
            return Result(0, origin_after, "") if state["created"] else Result(2, "", "none")
        if args[:3] == ["gh", "repo", "create"]:
            state["created"] = True
            return Result(0, "https://github.com/me/x\n", "")
        return Result(1, "", "")

    run.calls = []
    return run


def test_create_private_argv(tmp_path):
    run = create_runner()
    assert sg.create_repo(tmp_path, "x", run=run) == "https://github.com/me/x"
    assert ["gh", "repo", "create", "x", "--private", "--source", ".", "--remote",
            "origin"] in run.calls


def test_create_public_with_description(tmp_path):
    run = create_runner()
    sg.create_repo(tmp_path, "x", private=False, description="hi", run=run)
    assert ["gh", "repo", "create", "x", "--public", "--source", ".", "--remote", "origin",
            "--description", "hi"] in run.calls


def test_create_never_pushes_and_uses_no_token(tmp_path):
    run = create_runner()
    sg.create_repo(tmp_path, "x", run=run)
    for call in run.calls:
        assert "push" not in call and "--push" not in call
        text = " ".join(call).lower()
        assert "token" not in text and "ghp_" not in text


def test_create_refuses_existing_origin(tmp_path):
    def run(args, **kwargs):
        run.calls.append(args)
        return Result(0, "https://github.com/a/b", "")

    run.calls = []
    with pytest.raises(sg.SetupError, match="already has an origin"):
        sg.create_repo(tmp_path, "x", run=run)
    assert not any(c[:3] == ["gh", "repo", "create"] for c in run.calls)


@pytest.mark.parametrize("name", ["", "a b", "a/b", "x" * 101, "né"])
def test_create_refuses_bad_name(tmp_path, name):
    run = create_runner()
    with pytest.raises(sg.SetupError):
        sg.create_repo(tmp_path, name, run=run)
    assert run.calls == []


def test_create_reports_gh_failure(tmp_path):
    def run(args, **kwargs):
        if args[:2] == ["git", "remote"]:
            return Result(2, "", "")
        return Result(1, "", "name already exists")

    with pytest.raises(sg.SetupError, match="name already exists"):
        sg.create_repo(tmp_path, "x", run=run)


@pytest.fixture
def root(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(release_cli, "_root", lambda: tmp_path)
    return tmp_path


def fake_status(monkeypatch, **fields):
    base = dict(gh_installed=True, signed_in=True, user="me", origin_url="", origin_is_github=False)
    monkeypatch.setattr(sg, "status", lambda r, **k: sg.GitHubStatus(**{**base, **fields}))


def test_cli_setup_prints_status(root, monkeypatch, capsys):
    fake_status(monkeypatch)
    assert release_cli.main(["setup", "github"]) == 0
    out = capsys.readouterr().out
    assert "Signed in as me" in out and "Origin: none" in out


def test_cli_setup_signs_in_on_a_terminal(root, monkeypatch, capsys):
    fake_status(monkeypatch, signed_in=False)
    monkeypatch.setattr(release_cli, "_interactive", lambda: True)
    monkeypatch.setattr(sg, "sign_in", lambda *, on_line, **k: (on_line("code ABCD"), 0)[1])
    assert release_cli.main(["setup", "github"]) == 0
    assert "code ABCD" in capsys.readouterr().out


def test_cli_setup_skips_sign_in_without_a_terminal(root, monkeypatch, capsys):
    fake_status(monkeypatch, signed_in=False)
    monkeypatch.setattr(release_cli, "_interactive", lambda: False)
    monkeypatch.setattr(sg, "sign_in", lambda **k: pytest.fail("must not sign in"))
    assert release_cli.main(["setup", "github"]) == 1
    assert "needs a terminal" in capsys.readouterr().err


def test_cli_setup_create(root, monkeypatch, capsys):
    fake_status(monkeypatch)
    got = {}

    def create(r, name, *, private=True, **k):
        got.update(name=name, private=private)
        return "https://github.com/me/x"

    monkeypatch.setattr(sg, "create_repo", create)
    assert release_cli.main(["setup", "github", "--create", "x", "--public"]) == 0
    assert got == {"name": "x", "private": False}
    assert "Created https://github.com/me/x" in capsys.readouterr().out


def test_cli_setup_create_error(root, monkeypatch, capsys):
    fake_status(monkeypatch)

    def create(*a, **k):
        raise sg.SetupError("already has an origin")

    monkeypatch.setattr(sg, "create_repo", create)
    assert release_cli.main(["setup", "github", "--create", "x"]) == 1
    assert "already has an origin" in capsys.readouterr().err


def test_cli_setup_without_gh(root, monkeypatch, capsys):
    fake_status(monkeypatch, gh_installed=False, signed_in=False)
    assert release_cli.main(["setup", "github"]) == 1
    assert "not installed" in capsys.readouterr().out


def _prot_run(security, alerts):
    return Runner({("gh", "api", "repos/o/r", "--jq"): security,
                   ("gh", "api", "repos/o/r/vulnerability-alerts"): alerts})


def test_owner_repo_from_origin():
    assert sg.owner_repo("git@github.com:a/b.git") == "a/b"
    assert sg.owner_repo("https://github.com/a/b") == "a/b"
    assert sg.owner_repo("https://gitlab.com/a/b.git") == ""


def test_protection_status_all_on():
    body = ('{"secret_scanning":{"status":"enabled"},'
            '"secret_scanning_push_protection":{"status":"enabled"}}')
    got = sg.protection_status("o/r", run=_prot_run(Result(0, body, ""), Result(0, "", "")))
    assert got == {"secret_scanning": "on", "secret_scanning_push_protection": "on",
                   "dependabot_alerts": "on"}


def test_protection_status_off_and_404():
    body = ('{"secret_scanning":{"status":"disabled"},'
            '"secret_scanning_push_protection":{"status":"disabled"}}')
    got = sg.protection_status(
        "o/r", run=_prot_run(Result(0, body, ""), Result(1, "", "gh: Not Found (HTTP 404)")))
    assert set(got.values()) == {"off"}


def test_protection_status_unavailable():
    got = sg.protection_status(
        "o/r", run=_prot_run(Result(0, "null", ""), Result(1, "", "HTTP 403")))
    assert set(got.values()) == {"unavailable"}


def test_enable_protection_argv():
    run = Runner({("gh",): Result(0, "", "")})
    assert sg.enable_protection("o/r", "secret_scanning", run=run) == ""
    assert sg.enable_protection("o/r", "secret_scanning_push_protection", run=run) == ""
    assert sg.enable_protection("o/r", "dependabot_alerts", run=run) == ""
    assert run.calls == [
        ["gh", "api", "-X", "PATCH", "repos/o/r",
         "-f", "security_and_analysis[secret_scanning][status]=enabled"],
        ["gh", "api", "-X", "PATCH", "repos/o/r",
         "-f", "security_and_analysis[secret_scanning_push_protection][status]=enabled"],
        ["gh", "api", "-X", "PUT", "repos/o/r/vulnerability-alerts"],
    ]


@pytest.mark.parametrize("code", ["403", "422"])
def test_enable_protection_unavailable_message(code):
    run = Runner({("gh",): Result(1, "", f"Not allowed (HTTP {code})")})
    got = sg.enable_protection("o/r", "secret_scanning", run=run)
    assert got == f"not available for this repository: Not allowed (HTTP {code})"


def test_enable_protection_gh_missing_does_not_crash():
    run = Runner({("gh",): FileNotFoundError()})
    assert "could not turn on" in sg.enable_protection("o/r", "dependabot_alerts", run=run)


def test_branch_protection_three_answers():
    rule = {"required_status_checks": {"strict": True}}
    ok_run = Runner({("gh", "api"): Result(0, '{"required_status_checks": {"strict": true}}', "")})
    assert sg.branch_protection("o/r", "main", run=ok_run) == rule
    assert ok_run.calls == [["gh", "api", "repos/o/r/branches/main/protection"]]

    not_found = Runner({("gh", "api"): Result(1, "", "gh: Branch not protected (HTTP 404)")})
    assert sg.branch_protection("o/r", "main", run=not_found) is None

    refused = Runner({("gh", "api"): Result(1, "", "gh: Forbidden (HTTP 403)")})
    assert sg.branch_protection("o/r", "main", run=refused) == sg.UNAVAILABLE

    missing = Runner({("gh", "api"): FileNotFoundError()})
    assert sg.branch_protection("o/r", "main", run=missing) == sg.UNAVAILABLE


def test_protect_branch_exact_put_payload_and_saves_before(tmp_path):
    import json
    from pathlib import Path
    from whyline import gitdir

    (tmp_path / ".git").mkdir()
    captured = {}

    def run(args, **kwargs):
        if args == ["gh", "api", "repos/o/r/branches/main/protection"]:
            return Result(1, "", "gh: Branch not protected (HTTP 404)")
        if args[:4] == ["gh", "api", "-X", "PUT"]:
            captured["args"] = list(args)
            captured["payload"] = json.loads(
                Path(args[args.index("--input") + 1]).read_text(encoding="utf-8")
            )
            return Result(0, "{}", "")
        if args[:4] == ["gh", "api", "-X", "DELETE"]:
            captured["deleted"] = list(args)
            return Result(0, "", "")
        return Result(1, "", "unexpected")

    assert sg.protect_branch("o/r", "main", ["test", "lint"], root=tmp_path, run=run) == ""
    assert captured["payload"] == {
        "required_status_checks": {"strict": True, "contexts": ["test", "lint"]},
        "enforce_admins": True,
        "required_pull_request_reviews": {"required_approving_review_count": 0},
        "restrictions": None,
        "allow_force_pushes": False,
        "allow_deletions": False,
    }
    before_file = gitdir.release_dir(tmp_path) / "protection-before.json"
    assert before_file.is_file()
    assert json.loads(before_file.read_text(encoding="utf-8")) == {
        "branch": "main",
        "before": None,
    }

    assert sg.unprotect_branch("o/r", "main", root=tmp_path, run=run) == ""
    assert captured["deleted"] == [
        "gh", "api", "-X", "DELETE", "repos/o/r/branches/main/protection"
    ]
    assert not before_file.exists()


def test_protect_branch_saves_and_restores_earlier_state(tmp_path):
    import json
    from pathlib import Path
    from whyline import gitdir

    (tmp_path / ".git").mkdir()
    earlier = {
        "required_status_checks": {"strict": False, "contexts": ["ci"]},
        "enforce_admins": {"enabled": False},
        "required_pull_request_reviews": {
            "required_approving_review_count": 1, "dismiss_stale_reviews": True},
        "restrictions": {"users": [{"login": "ann"}], "teams": [{"slug": "core"}], "apps": []},
        "allow_force_pushes": {"enabled": True},
        "allow_deletions": {"enabled": False},
        "required_linear_history": {"enabled": True},
    }
    puts = []

    def run(args, **kwargs):
        if args == ["gh", "api", "repos/o/r/branches/main/protection"]:
            return Result(0, json.dumps(earlier), "")
        if args[:4] == ["gh", "api", "-X", "PUT"]:
            puts.append(json.loads(
                Path(args[args.index("--input") + 1]).read_text(encoding="utf-8")
            ))
            return Result(0, "{}", "")
        return Result(1, "", "unexpected")

    assert sg.protect_branch("o/r", "main", ["test"], root=tmp_path, run=run) == ""
    before_file = gitdir.release_dir(tmp_path) / "protection-before.json"
    assert json.loads(before_file.read_text(encoding="utf-8"))["before"] == earlier

    assert sg.unprotect_branch("o/r", "main", root=tmp_path, run=run) == ""
    assert len(puts) == 2
    assert puts[1] == {
        "required_status_checks": {"strict": False, "contexts": ["ci"]},
        "enforce_admins": False,
        "required_pull_request_reviews": {
            "required_approving_review_count": 1,
            "dismiss_stale_reviews": True,
            "require_code_owner_reviews": False,
            "require_last_push_approval": False,
        },
        "restrictions": {"users": ["ann"], "teams": ["core"], "apps": []},
        "allow_force_pushes": True,
        "allow_deletions": False,
        "required_linear_history": True,
        "required_conversation_resolution": False,
        "block_creations": False,
        "lock_branch": False,
        "allow_fork_syncing": False,
    }
    assert not before_file.exists()


def _protection_run(rule, calls):
    """A gh whose repository has `rule` (None for no rule) and takes any change."""
    import json

    def run(args, **kwargs):
        calls.append(list(args))
        if args == ["gh", "api", "repos/o/r/branches/main/protection"]:
            if rule[0] is None:
                return Result(1, "", "gh: Branch not protected (HTTP 404)")
            return Result(0, json.dumps(rule[0]), "")
        if "PUT" in args:
            rule[0] = {"enforce_admins": {"enabled": True}}
        if "DELETE" in args:
            rule[0] = None
        return Result(0, "{}", "")

    return run


def test_unprotect_refuses_without_a_record_of_protecting(tmp_path):
    (tmp_path / ".git").mkdir()
    calls = []
    run = _protection_run([{"lock_branch": {"enabled": True}}], calls)
    got = sg.unprotect_branch("o/r", "main", root=tmp_path, run=run)
    assert "no record of protecting main" in got
    assert calls == []  # the user's own rule is never touched


def test_protecting_twice_keeps_the_first_record(tmp_path):
    (tmp_path / ".git").mkdir()
    calls = []
    rule = [None]
    run = _protection_run(rule, calls)
    assert sg.protect_branch("o/r", "main", ["test"], root=tmp_path, run=run) == ""
    assert sg.protect_branch("o/r", "main", ["test"], root=tmp_path, run=run) == ""
    assert sg.unprotect_branch("o/r", "main", root=tmp_path, run=run) == ""
    assert "DELETE" in calls[-1]  # back to no rule, not to whyline's own
    assert rule[0] is None


@pytest.mark.parametrize("code", ["403", "422"])
def test_protect_branch_unavailable_returns_reason(tmp_path, code):
    (tmp_path / ".git").mkdir()

    def run(args, **kwargs):
        assert "PUT" not in args  # never replace a rule that can't be read and put back
        return Result(1, "", f"Upgrade to GitHub Pro (HTTP {code})")

    got = sg.protect_branch("o/r", "main", ["test"], root=tmp_path, run=run)
    assert got.startswith("not available for this repository: ")
    assert f"Upgrade to GitHub Pro (HTTP {code})" in got


def test_latest_branch_checks():
    run = Runner({
        ("gh", "api", "repos/o/r/actions/runs?branch=main&status=success&per_page=1"): Result(
            0, '{"workflow_runs": [{"id": 42}]}', ""
        ),
        ("gh", "api", "repos/o/r/actions/runs/42/jobs"): Result(
            0, '{"jobs": [{"name": "test"}, {"name": "lint"}, {"name": "test"}]}', ""
        ),
    })
    assert sg.latest_branch_checks("o/r", "main", run=run) == ["test", "lint"]


def test_cli_setup_protect_and_unprotect(root, monkeypatch, capsys):
    fake_status(monkeypatch, origin_url="git@github.com:o/r.git", origin_is_github=True)
    monkeypatch.setattr(sg, "latest_branch_checks", lambda repo, branch, **k: ["test"])
    called = []
    monkeypatch.setattr(
        sg, "protect_branch",
        lambda repo, branch, checks, **k: (called.append(("protect", repo, branch, checks)), "")[1],
    )
    monkeypatch.setattr(
        sg, "unprotect_branch",
        lambda repo, branch, **k: (called.append(("unprotect", repo, branch)), "")[1],
    )
    # Without --yes and non-interactive: refuses
    monkeypatch.setattr(release_cli, "_interactive", lambda: False)
    assert release_cli.main(["setup", "protect"]) == 1
    assert "No terminal" in capsys.readouterr().err
    assert called == []

    # With --yes: runs without asking
    assert release_cli.main(["setup", "protect", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "Required status checks: test" in out
    assert "Protected main on o/r." in out
    assert called == [("protect", "o/r", "main", ["test"])]

    assert release_cli.main(["setup", "unprotect", "--yes"]) == 0
    assert called[-1] == ("unprotect", "o/r", "main")
