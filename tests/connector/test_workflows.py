import io
import json
import os
import sys
import subprocess
import threading
from types import SimpleNamespace

import pytest

from whyline.connector import lease, serve, settings, workflows
from whyline.console import auto_run, relay_ops


@pytest.fixture
def project(tmp_path, monkeypatch):
    from whyline import account
    monkeypatch.setattr(account, "enabled_agents", lambda: {"claude", "grok", "codex", "antigravity"})
    root = tmp_path / "demo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    from whyline.console import relay_process
    monkeypatch.setattr(relay_process, "prepare_worktree_launch",
                        lambda root, args: relay_process.WorktreeLaunch(root, args))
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
    ("release_check", {"timeout_minutes": True}), ("relay_start", {"agents": "claude"}),
    ("release_check", {"reviewer": []}), ("release_check", {"topic": {}}),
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


def test_cross_repository_task_cannot_expand_the_named_project(project, tmp_path):
    selected = project / "feature.plan.md"
    selected.write_text(f"- [ ] BUILD: change another repo\n  relay-repo: {tmp_path / 'other'}\n")
    with pytest.raises(workflows.WorkflowError, match="Cross-repository"):
        workflows.start("demo", "relay_start", {"plan": selected.name},
                        spawn=lambda a: pytest.fail("must not spawn"))
    selected.write_text("No executable tasks\n")
    with pytest.raises(workflows.WorkflowError, match="no tasks"):
        workflows.start("demo", "relay_start", {"plan": selected.name}, spawn=lambda a: None)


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
    selected = project / "plan.md"
    selected.write_text("- [x] BUILD: reviewed\n- [ ] REL-9: release\n")
    monkeypatch.setattr(relay_ops, "configured_plan", lambda root: selected)
    monkeypatch.setattr(workflows, "_relay_outcome", lambda r: ("release_ready", "Ready"))
    monkeypatch.setattr(relay_ops, "release_task", lambda r: ("REL-9", ["publish"]))
    monkeypatch.setattr(workflows, "_command", lambda root, argv, *a: calls.append(argv))
    def done(root, args, *a):
        calls.append(args)
        selected.write_text(selected.read_text().replace("[ ]", "[x]"))
    monkeypatch.setattr(workflows, "_relay", done)
    monkeypatch.setattr(workflows, "_completed_release", lambda *a: bool(calls))
    job = workflows.start("demo", "release", {"version": "1.2.3"}, spawn=lambda a: None)
    workflows.run_job(job["id"])
    assert calls[0] == [sys.executable, "-m", "whyline", "release", "run", "--yes", "--mode", "auto", "--version", "1.2.3"]
    assert calls[1] == ["done", "REL-9"]
    assert workflows.get(job["id"])["publication"] == "verified"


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


def test_active_jobs_outside_recent_display_still_block(project):
    import time
    job = workflows.start("demo", "release_check", spawn=lambda a: None)
    for number in range(101):
        workflows._save({**job, "id": f"{number:012x}", "state": "done", "created": time.time() + number})
    assert len(workflows.recent()) == 100
    with pytest.raises(workflows.WorkflowError, match="already running"):
        workflows.start("demo", "release_check", spawn=lambda a: None)


def test_resume_refuses_project_remap_before_queueing(project, tmp_path, monkeypatch):
    job = workflows.start("demo", "release_check", spawn=lambda a: None)
    job["state"] = "failed"
    workflows._save(job)
    other = tmp_path / "other"
    other.mkdir()
    (other / ".git").mkdir()
    monkeypatch.setattr(settings, "projects", lambda: {"demo": other})
    with pytest.raises(workflows.WorkflowError, match="folder changed"):
        workflows.resume(job["id"], spawn=lambda a: pytest.fail("must not spawn"))
    assert len(workflows._all()) == 1


def test_pid_reuse_does_not_keep_dead_worker_live(project, monkeypatch):
    job = workflows.start("demo", "release_check", spawn=lambda a: None)
    job.update(state="running", pid=os.getpid())
    workflows._save(job)
    monkeypatch.setattr(workflows, "_alive", lambda pid: True)
    assert workflows.get(job["id"])["state"] == "interrupted"
    assert workflows.stop(job["id"])["state"] == "interrupted"
    assert not (workflows.home() / f"{job['id']}.stop").exists()


def test_worker_lease_and_duplicate_claims(project, monkeypatch):
    job = workflows.start("demo", "release_check", spawn=lambda a: None)
    def execute(job, log, cancel):
        assert workflows.get(job["id"])["state"] == "running"
        with pytest.raises(workflows.WorkflowError, match="claimed"):
            workflows.run_job(job["id"])
        return "done", "checked"
    monkeypatch.setattr(workflows, "execute", execute)
    workflows.run_job(job["id"])
    assert workflows.get(job["id"])["state"] == "done"
    assert not lease.held(workflows.home() / f"{job['id']}.lease")


def test_disabled_defaults_never_enable_providers_and_are_frozen(project, monkeypatch):
    from whyline import account
    monkeypatch.setattr(account, "enabled_agents", lambda: {"codex"})
    job = workflows.start("demo", "plan", {"name": "feature", "topic": "Build it"}, spawn=lambda a: None)
    assert job["options"]["agents"] == ["codex"]
    assert job["options"]["reviewer"] == "codex"
    job["state"] = "paused"
    workflows._save(job)
    monkeypatch.setattr(account, "enabled_agents", lambda: {"claude"})
    with pytest.raises(workflows.WorkflowError, match="turned off"):
        workflows.resume(job["id"], spawn=lambda a: pytest.fail("must not replace team"))


@pytest.mark.parametrize("value", ["true", 1, None, []])
def test_resume_rejects_non_boolean_dirty(project, value):
    with pytest.raises(workflows.WorkflowError, match="allow_dirty"):
        workflows.resume("a" * 12, allow_dirty=value)


def test_existing_delivery_policy_selects_worktree_and_is_saved(project, tmp_path, monkeypatch):
    from whyline.console import relay_process
    tree = tmp_path / "tree"
    tree.mkdir()
    calls = []
    monkeypatch.setattr(relay_process, "prepare_worktree_launch", lambda root, args:
                        relay_process.WorktreeLaunch(tree, ["start", "--branch", "relay/demo"]))
    monkeypatch.setattr(relay_ops, "configured_plan", lambda root: tree / "plan.md")
    monkeypatch.setattr(workflows, "_relay", lambda root, args, *a: calls.append((root, args)))
    job = workflows.start("demo", "relay_start", spawn=lambda a: None)
    assert workflows._launch_relay(job, project, ["start"], io.StringIO(), threading.Event()) == tree
    assert workflows._load(job["id"])["execution_root"] == str(tree)
    assert calls == [(tree, ["start", "--branch", "relay/demo"])]


def test_commands_do_not_force_in_place_policy(project, tmp_path):
    log = tmp_path / "env.log"
    with log.open("w") as stream:
        workflows._command(project, [sys.executable, "-c",
            "import os; print(os.environ.get('WHYLINE_RELAY_IN_PLACE', 'absent'))"],
            stream, threading.Event())
    assert log.read_text().strip() == "absent"


def test_publication_verification_survives_crash_before_finalization(project, monkeypatch):
    from whyline.release import record
    from datetime import datetime, timezone
    job = workflows.start("demo", "release", {"version": "1.2.3"}, spawn=lambda a: None)
    job.update(state="failed", phase="release", release_context={
        "attempted_at": "2020-01-01T00:00:00+00:00", "task": "", "plan": ""})
    workflows._save(job)
    saved = record.Record("1.2.3", started=datetime.now(timezone.utc).isoformat(),
                          finished=datetime.now(timezone.utc).isoformat(),
                          steps=(record.StepRecord("verify", "Verify", "done"),))
    monkeypatch.setattr(record, "load_working", lambda root: saved)
    monkeypatch.setattr(workflows, "_command", lambda *a: pytest.fail("must not republish"))
    resumed = workflows.resume(job["id"], spawn=lambda a: None)
    workflows.run_job(resumed["id"])
    assert workflows.get(resumed["id"])["state"] == "done"
    assert workflows.get(resumed["id"])["publication"] == "verified"


def test_verified_publication_with_changed_plan_pauses_bookkeeping_only(project, monkeypatch):
    job = workflows.start("demo", "release", {"version": "1.2.3"}, spawn=lambda a: None)
    job.update(state="failed", phase="finalize", publication="verified", release_context={
        "task": "REL-9", "plan": "plan.md", "plan_digest": "original"})
    workflows._save(job)
    monkeypatch.setattr(workflows, "_command", lambda *a: pytest.fail("must not republish"))
    resumed = workflows.resume(job["id"], spawn=lambda a: None)
    workflows.run_job(resumed["id"])
    result = workflows.get(resumed["id"])
    assert result["state"] == "paused"
    assert "Publication verified" in result["message"]
    assert result["publication"] == "verified"


def test_release_ready_blocks_pending_manual_checks(project, monkeypatch):
    from whyline_relay import state as relay_state
    selected = project / "plan.md"
    selected.write_text("- [x] BUILD: reviewed\n- [ ] REL-9: release\n")
    selected.with_name("plan.tests.md").write_text(
        "- [ ] MAN-1: verify\n  covers: BUILD, REL-9\n  kind: manual\n  steps:\n    - Inspect\n  expected:\n    - Works\n")
    monkeypatch.setattr(relay_state, "load", lambda root:
                        SimpleNamespace(plan="plan.md", paused_reason="release task for you: REL-9"))
    monkeypatch.setattr(relay_ops, "release_task", lambda root: ("REL-9", []))
    assert workflows._relay_outcome(project) == ("paused", "Required manual checks remain: MAN-1")
    selected.write_text(selected.read_text().replace("[ ]", "[x]"))
    monkeypatch.setattr(relay_state, "load", lambda root: None)
    monkeypatch.setattr(relay_ops, "release_task", lambda root: None)
    assert workflows._relay_outcome(project) == ("paused", "Required manual checks remain: MAN-1")


def test_no_plan_is_not_proof_of_completed_work(project):
    assert workflows._relay_outcome(project)[0] == "paused"


def test_racing_starts_claim_one_project(project):
    import concurrent.futures
    barrier = threading.Barrier(2)
    def start():
        barrier.wait(timeout=5)
        try:
            return workflows.start("demo", "release_check", spawn=lambda a: None)["id"]
        except workflows.WorkflowError:
            return "refused"
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: start(), range(2)))
    assert results.count("refused") == 1
    assert len(workflows._all()) == 1


def test_expired_startup_can_be_inspected_and_resumed(project):
    job = workflows.start("demo", "release_check", spawn=lambda a: None)
    job["created"] = 1
    workflows._save(job)
    assert workflows.get(job["id"])["state"] == "interrupted"
    assert workflows.resume(job["id"], spawn=lambda a: None)["state"] == "queued"


def test_late_worker_cannot_execute_after_expired_slot_is_reused(project, monkeypatch):
    old = workflows.start("demo", "release_check", spawn=lambda a: None)
    old["created"] = 1
    workflows._save(old)
    newer = workflows.start("demo", "release_check", spawn=lambda a: None)
    monkeypatch.setattr(workflows, "execute", lambda *a: pytest.fail("expired worker must not execute"))
    with pytest.raises(workflows.WorkflowError, match="startup window expired"):
        workflows.run_job(old["id"])
    assert workflows.get(old["id"])["state"] == "interrupted"
    assert workflows.get(newer["id"])["state"] == "queued"


def test_delegated_child_cannot_stop_or_claim_workflow(project, monkeypatch):
    job = workflows.start("demo", "release_check", spawn=lambda a: None)
    monkeypatch.setenv(workflows.CHILD_ENV, "1")
    with pytest.raises(workflows.WorkflowError, match="Delegated"):
        workflows.stop(job["id"])
    with pytest.raises(workflows.WorkflowError, match="Delegated"):
        workflows.run_job(job["id"])
    assert workflows._load(job["id"])["state"] == "queued"


def test_resume_saved_worktree_and_selected_plan_not_current_default(project, tmp_path, monkeypatch):
    from whyline import worktrees
    from whyline.console import relay_process
    tree = tmp_path / "tree"
    tree.mkdir()
    subprocess.run(["git", "init", "-q", str(tree)], check=True)
    (tree / "original.plan.md").write_text("- [ ] BUILD: build\n")
    monkeypatch.setattr(worktrees, "list_all", lambda root:
                        [SimpleNamespace(path=tree, exists=True)])
    job = workflows.start("demo", "relay_start", spawn=lambda a: None)
    job.update(state="paused", phase="relay", execution_root=str(tree), selected_plan="original.plan.md")
    workflows._save(job)
    monkeypatch.setattr(relay_ops, "configured_plan", lambda root: tree / "other.plan.md")
    resumed = workflows.resume(job["id"], spawn=lambda a: None)
    workflows.run_job(resumed["id"])
    assert "plan changed" in workflows.get(resumed["id"])["message"]


def test_fake_idea_to_verified_release_and_archived_plan(project, monkeypatch):
    """One full worker flow; model and publication boundaries are deliberately fake."""
    from whyline.ideas import run as ideas_run
    from whyline.release import record
    from whyline_relay import state as relay_state
    selected = project / "plan.md"
    checkpoint = SimpleNamespace(plan="plan.md", paused_reason="", task_id="REL-9")
    monkeypatch.setattr(ideas_run, "check_repo_clean_and_idle", lambda *a: (True, None))
    monkeypatch.setattr(auto_run, "fingerprint", lambda *a: "fingerprint")
    monkeypatch.setattr(relay_ops, "configured_plan", lambda root: selected)
    monkeypatch.setattr(relay_state, "load", lambda root: checkpoint)
    monkeypatch.setattr(relay_ops, "release_task", lambda root:
                        ("REL-9", []) if checkpoint.paused_reason else None)
    seen = []
    def auto(root, request, fingerprint, **kwargs):
        seen.append("documents")
        selected.write_text("- [ ] BUILD: build\n- [ ] REL-9: release\n")
        kwargs["launcher"](["start"])
        return {"phase": "relay"}
    def relay(root, args, log, cancel):
        if args == ["start"]:
            seen.extend(["implement", "test", "review"])
            selected.write_text(selected.read_text().replace("[ ] BUILD", "[x] BUILD"))
            checkpoint.paused_reason = "release task for you: REL-9"
        else:
            assert args == ["done", "REL-9"]
            archived = project / "plans" / "done" / "plan.md"
            archived.parent.mkdir(parents=True)
            archived.write_text(selected.read_text().replace("[ ] REL-9", "[x] REL-9"))
            selected.unlink()
    def command(root, argv, log, cancel):
        seen.append("fake-publish")
        record.start(root, "1.2.3", mode="auto")
        record.step(root, "verify", "Verify fake target", "done")
        record.finish(root)
    monkeypatch.setattr(auto_run, "run", auto)
    monkeypatch.setattr(workflows, "_relay", relay)
    monkeypatch.setattr(workflows, "_command", command)
    job = workflows.start("demo", "auto", {"name": "feature", "topic": "Build it",
                           "publish": True, "version": "1.2.3"}, spawn=lambda a: None)
    workflows.run_job(job["id"])
    result = workflows.get(job["id"])
    assert result["state"] == "done", result
    assert result["publication"] == "verified"
    assert seen == ["documents", "implement", "test", "review", "fake-publish"]


def test_direct_resume_verifies_the_original_older_release_identity(project, monkeypatch):
    from whyline.release import record, state as release_state
    (project / "plan.md").write_text("- [x] BUILD: reviewed\n")
    release_state.save(project, release_state.State("1.2.3", ["verify"], started="2020-01-01T00:00:00+00:00"))
    record.start(project, "1.2.3", mode="auto", started="2020-01-01T00:00:00+00:00")
    calls = []
    def complete(root, argv, *a):
        calls.append(argv)
        record.step(root, "verify", "Verify", "done")
        record.finish(root)
        release_state.clear(root)
    monkeypatch.setattr(workflows, "_relay_outcome", lambda root: ("done", "Reviewed"))
    monkeypatch.setattr(workflows, "_command", complete)
    job = workflows.start("demo", "release_resume", spawn=lambda a: None)
    workflows.run_job(job["id"])
    result = workflows.get(job["id"])
    assert result["state"] == "done", result
    assert calls[0][4] == "resume"
    assert result["release_context"]["release_started"] == "2020-01-01T00:00:00+00:00"


def test_verified_release_recovers_after_engine_removes_source_worktree(project, tmp_path, monkeypatch):
    job = workflows.start("demo", "release", {"version": "1.2.3"}, spawn=lambda a: None)
    job.update(state="failed", phase="finalize", publication="verified",
               execution_root=str(tmp_path / "removed-tree"),
               release_context={"task": "", "plan": ""})
    workflows._save(job)
    monkeypatch.setattr(workflows, "_command", lambda *a: pytest.fail("must not republish"))
    resumed = workflows.resume(job["id"], spawn=lambda a: None)
    workflows.run_job(resumed["id"])
    assert workflows.get(resumed["id"])["state"] == "done"


def test_cancel_before_launch_does_not_prepare_or_start_worktree(project, monkeypatch):
    from whyline.console import relay_process
    cancel = threading.Event()
    cancel.set()
    monkeypatch.setattr(relay_process, "prepare_worktree_launch", lambda *a: pytest.fail("stopped"))
    with pytest.raises(workflows.WorkflowError, match="stopped"):
        workflows._launch_relay({}, project, ["start"], io.StringIO(), cancel)


def test_saved_relay_cannot_run_disabled_providers(project, monkeypatch):
    from whyline import account
    monkeypatch.setattr(account, "enabled_agents", lambda: {"codex"})
    with pytest.raises(workflows.WorkflowError, match="Relay providers not enabled"):
        workflows.start("demo", "relay_start", spawn=lambda a: pytest.fail("must not spawn"))


def test_queued_relay_team_is_frozen_before_worker_launch(project, monkeypatch):
    roles = {"implementer": "codex", "tester": "claude", "reviewer": "claude", "backup": []}
    monkeypatch.setattr(relay_ops, "current_roles", lambda root: dict(roles))
    job = workflows.start("demo", "relay_start", spawn=lambda a: None)
    roles["tester"] = "grok"
    workflows.run_job(job["id"])
    assert "team changed" in workflows.get(job["id"])["message"]
