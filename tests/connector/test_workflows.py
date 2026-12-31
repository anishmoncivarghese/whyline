import io
import json
import os
import sys
import threading
from types import SimpleNamespace

import pytest

from whyline.connector import serve, settings, workflows
from whyline.console import auto_run, relay_ops


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "demo"
    root.mkdir()
    (root / ".git").mkdir()
    monkeypatch.setattr(settings, "projects", lambda: {"demo": root})
    monkeypatch.setattr(relay_ops, "live_run", lambda root: None)
    return root


def _call(name, args=None, **kw):
    return serve.Server(**kw).handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                    "params": {"name": name, "arguments": args or {}}})["result"]


def _tool_names(server):
    return [t["name"] for t in server.handle({"id": 1, "method": "tools/list"})["result"]["tools"]]


def test_workflows_are_explicit_and_child_cannot_reenter(monkeypatch):
    assert "run_workflow" not in _tool_names(serve.Server())
    assert "run_workflow" in _tool_names(serve.Server(workflows=True))
    assert _call("run_workflow")["isError"] is True
    monkeypatch.setenv(workflows.CHILD_ENV, "1")
    assert "run_workflow" not in _tool_names(serve.Server(workflows=True))
    with pytest.raises(workflows.WorkflowError, match="nested"):
        workflows.start("demo", "release_check", spawn=lambda a: None)


def test_durable_queue_get_and_resume_share_same_options(project, monkeypatch):
    spawned = []
    job = workflows.start("demo", "auto", {"name": "feature", "topic": "Build feature",
                                           "publish": True, "version": "1.2.3"}, spawn=spawned.append)
    assert spawned == [[sys.executable, "-m", "whyline", "connector", "_workflow", job["id"]]]
    assert workflows.get(job["id"])["state"] == "queued"
    job.update(state="paused", phase="spec", message="Which database?")
    workflows._save(job)
    resumed = workflows.resume(job["id"], answer="SQLite", spawn=spawned.append)
    assert resumed["resume_from"] == job["id"]
    assert resumed["options"]["answer"] == "SQLite"
    assert resumed["options"]["publish"] is True
    assert resumed["options"]["version"] == "1.2.3"


def test_release_phase_resumes_release_instead_of_restarting_auto(project):
    job = workflows.start("demo", "auto", {"name": "feature", "topic": "Build it",
                                           "publish": True, "version": "1.2.3"}, spawn=lambda a: None)
    job.update(state="failed", phase="release")
    workflows._save(job)
    resumed = workflows.resume(job["id"], spawn=lambda a: None)
    assert resumed["operation"] == "release_resume"
    assert "publish" not in resumed["options"]


@pytest.mark.parametrize(("operation", "options"), [
    ("shell", {}), ("release", {}), ("release", {"version": "1.0; git push"}),
    ("release_check", {"command": "rm -rf /"}), ("auto", {"name": "a"}),
    ("release_check", {"publish": "true"}), ("release_check", []),
])
def test_bad_request_never_spawns(project, operation, options):
    calls = []
    with pytest.raises(workflows.WorkflowError):
        workflows.start("demo", operation, options, spawn=calls.append)
    assert calls == []


def test_named_projects_and_plan_containment(project, tmp_path):
    calls = []
    outside = tmp_path / "outside.plan.md"
    outside.write_text("- [ ] FOO: do a thing")
    (project / "escape").symlink_to(outside)
    for plan in ("../outside.plan.md", str(outside), "escape"):
        with pytest.raises(workflows.WorkflowError):
            workflows.start("demo", "relay_start", {"plan": plan}, spawn=calls.append)
    with pytest.raises(ValueError):
        workflows.start(str(project), "release_check", spawn=calls.append)
    assert calls == []


def test_concurrent_workflows_and_external_relay_refused(project, monkeypatch):
    workflows.start("demo", "release_check", spawn=lambda a: None)
    with pytest.raises(workflows.WorkflowError, match="already running"):
        workflows.start("demo", "release_check", spawn=lambda a: None)
    monkeypatch.setattr(relay_ops, "live_run", lambda root: "SUBS-4, grok")
    with pytest.raises(workflows.WorkflowError, match="relay is already"):
        workflows.start("demo", "release", {"version": "1.2.3"}, spawn=lambda a: None)


def test_worker_claims_once_records_failure_and_bounds_progress(project, monkeypatch):
    job = workflows.start("demo", "release_check", spawn=lambda a: None)
    calls = []
    def run(job, log, cancel):
        calls.append(job["id"])
        print("x" * 40000, file=log)
        raise ValueError("check failed")
    monkeypatch.setattr(workflows, "execute", run)
    workflows.run_job(job["id"])
    status = workflows.get(job["id"])
    assert status["state"] == "failed"
    assert status["message"] == "check failed"
    assert len(status["progress"]) <= 16000
    with pytest.raises(workflows.WorkflowError, match="claimed"):
        workflows.run_job(job["id"])
    assert calls == [job["id"]]


def test_stop_before_worker_never_executes(project, monkeypatch):
    job = workflows.start("demo", "release_check", spawn=lambda a: None)
    assert workflows.stop(job["id"])["state"] == "stopping"
    monkeypatch.setattr(workflows, "execute", lambda *a: pytest.fail("must not run"))
    workflows.run_job(job["id"])
    assert workflows.get(job["id"])["state"] == "stopped"


def test_resume_does_not_replan_after_relay_started(project):
    job = workflows.start("demo", "auto", {"name": "feature", "topic": "Build it"}, spawn=lambda a: None)
    job.update(state="paused", phase="relay")
    workflows._save(job)
    resumed = workflows.resume(job["id"], allow_dirty=True, spawn=lambda a: None)
    assert resumed["operation"] == "relay_resume"
    assert resumed["options"]["allow_dirty"] is True


def test_auto_reuses_engine_and_publishes_only_when_requested(project, monkeypatch):
    from whyline.ideas import run as ideas_run
    monkeypatch.setattr(ideas_run, "check_repo_clean_and_idle", lambda *a: (True, None))
    monkeypatch.setattr(auto_run, "fingerprint", lambda *a: "checked")
    seen = []
    def auto(root, request, fingerprint, **kw):
        assert root == project and fingerprint == "checked"
        assert request.implementer == "claude" and request.tester == "grok"
        assert request.reviewer_role == "antigravity"
        assert request.release == "human"  # connector invokes release engine after review
        kw["launcher"](["start"])
        return {"phase": "relay"}
    monkeypatch.setattr(auto_run, "run", auto)
    monkeypatch.setattr(workflows, "_relay", lambda *a: seen.append("relay"))
    monkeypatch.setattr(workflows, "_relay_outcome", lambda root: ("done", "Reviewed"))
    monkeypatch.setattr(workflows, "_publish", lambda *a: seen.append("publish") or ("done", "Published"))
    for publish in (False, True):
        job = workflows.start("demo", "auto", {"name": "feature", "topic": "Build it",
                                               "publish": publish, "version": "1.2.3"}, spawn=lambda a: None)
        workflows.run_job(job["id"])
        assert workflows.get(job["id"])["state"] == "done"
    assert seen == ["relay", "relay", "publish"]


def test_planning_questions_pause_without_running_release(project, monkeypatch):
    from whyline.ideas import run as ideas_run
    monkeypatch.setattr(ideas_run, "check_repo_clean_and_idle", lambda *a: (True, None))
    monkeypatch.setattr(auto_run, "fingerprint", lambda *a: "checked")
    monkeypatch.setattr(auto_run, "run", lambda *a, **kw: {"phase": "spec", "pause": {"reason": "Which DB?"}})
    monkeypatch.setattr(workflows, "_publish", lambda *a: pytest.fail("paused"))
    job = workflows.start("demo", "auto", {"name": "feature", "topic": "Build it",
                                           "publish": True, "version": "1.2.3"}, spawn=lambda a: None)
    workflows.run_job(job["id"])
    assert workflows.get(job["id"])["state"] == "paused"
    assert "Which DB" in workflows.get(job["id"])["message"]


def test_publication_uses_release_engine_then_marks_exact_release_task(project, monkeypatch):
    calls = []
    monkeypatch.setattr(workflows, "_relay_outcome", lambda r: ("release_ready", "Ready"))
    monkeypatch.setattr(relay_ops, "release_task", lambda r: ("REL-9", ["publish"]))
    monkeypatch.setattr(workflows, "_command", lambda root, argv, *a: calls.append(argv))
    monkeypatch.setattr(workflows, "_relay", lambda root, args, *a: calls.append(args))
    job = workflows.start("demo", "release", {"version": "1.2.3"}, spawn=lambda a: None)
    workflows.run_job(job["id"])
    assert calls[0] == [sys.executable, "-m", "whyline", "release", "run", "--yes", "--mode", "auto", "--version", "1.2.3"]
    assert calls[1] == ["done", "REL-9"]


def test_failed_review_never_publishes(project, monkeypatch):
    monkeypatch.setattr(workflows, "_relay_outcome", lambda root: ("paused", "Review rejected"))
    monkeypatch.setattr(workflows, "_command", lambda *a: pytest.fail("must not publish"))
    job = workflows.start("demo", "release", {"version": "1.2.3"}, spawn=lambda a: None)
    workflows.run_job(job["id"])
    assert workflows.get(job["id"])["state"] == "paused"


def test_workflow_mcp_returns_errors_and_durable_ids(project, monkeypatch):
    monkeypatch.setattr("whyline.agents.tick.detached", lambda a: None)
    result = _call("run_workflow", {"project": "demo", "operation": "release_check"}, workflows=True)
    assert result["isError"] is False
    job = json.loads(result["content"][0]["text"])
    assert job["state"] == "queued"
    read = _call("get_workflow", {"job_id": job["id"]}, workflows=True)
    assert json.loads(read["content"][0]["text"])["id"] == job["id"]
    assert _call("run_workflow", {"project": "demo", "operation": "release"}, workflows=True)["isError"]


def test_connector_cli_runs_same_workflow_functions(monkeypatch, capsys):
    from whyline import cli
    calls = []
    monkeypatch.setattr(workflows, "start", lambda *a: calls.append(a) or {"id": "a" * 12})
    assert cli.main(["connector", "workflow", "start", "demo", "release", "--options", '{"version":"1.2.3"}']) == 0
    assert calls == [("demo", "release", {"version": "1.2.3"})]
    assert "aaaaaaaaaaaa" in capsys.readouterr().out


def test_real_command_receives_project_and_child_guard_and_reports_failure(project, tmp_path):
    log_path = tmp_path / "command.log"
    with log_path.open("w") as log:
        workflows._command(project, [sys.executable, "-c",
            "import os; print(os.getcwd()); print(os.environ['WHYLINE_CONNECTOR_CHILD'])"],
            log, threading.Event())
    assert log_path.read_text().splitlines() == [str(project), "1"]
    with log_path.open("a") as log:
        with pytest.raises(workflows.WorkflowError, match="exited 3"):
            workflows._command(project, [sys.executable, "-c", "raise SystemExit(3)"],
                               log, threading.Event())


def test_real_command_cancellation_terminates_its_child_group(project, tmp_path):
    cancel = threading.Event()
    cancel.set()
    with (tmp_path / "cancel.log").open("w") as log:
        with pytest.raises(workflows.WorkflowError, match="stopped"):
            workflows._command(project, [sys.executable, "-c", "import time; time.sleep(30)"], log, cancel)


def test_release_ready_only_when_release_is_the_first_unfinished_task(project, monkeypatch):
    from whyline_relay import state as relay_state
    plan = project / "plan.md"
    plan.write_text("- [ ] BUILD: unfinished implementation\n- [ ] REL-9: release\n")
    monkeypatch.setattr(relay_ops, "release_task", lambda root: ("REL-9", ["publish"]))
    monkeypatch.setattr(relay_state, "load", lambda root: SimpleNamespace(plan="plan.md", paused_reason="release task for you: REL-9"))
    assert workflows._relay_outcome(project)[0] == "paused"
    plan.write_text("- [x] BUILD: implementation reviewed\n- [ ] REL-9: release\n")
    assert workflows._relay_outcome(project)[0] == "release_ready"


def test_real_mcp_stdio_handshake_does_not_start_agents(monkeypatch):
    import subprocess
    payload = "\n".join(json.dumps(message) for message in [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]) + "\n"
    env = {**os.environ}
    env.pop(workflows.CHILD_ENV, None)
    proc = subprocess.run([sys.executable, "-m", "whyline", "connector", "serve", "--workflows"],
                          input=payload, capture_output=True, text=True, env=env, timeout=15)
    assert proc.returncode == 0, proc.stderr
    replies = [json.loads(line) for line in proc.stdout.splitlines()]
    assert "release engine" in replies[0]["result"]["instructions"]
    tools = {t["name"]: t for t in replies[1]["result"]["tools"]}
    assert set(tools) >= {"ask_agent", "run_workflow", "get_workflow", "resume_workflow", "stop_workflow"}
    assert tools["run_workflow"]["annotations"]["readOnlyHint"] is False
