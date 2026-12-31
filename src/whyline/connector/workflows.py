"""Durable connector jobs over the same Auto, relay and release flows as the console.

Requests name a registered project and a fixed operation, never a shell command.
The MCP call only queues a job; the detached worker retains progress and pauses
across chat disconnects. Questions remain on the separate read-only jobs path.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from whyline import state
from whyline.connector import agents, settings

OPERATIONS = ("auto", "plan", "relay_start", "relay_resume", "release_check",
              "release_rehearse", "release", "release_resume")
CHILD_ENV = "WHYLINE_CONNECTOR_CHILD"
_ID = re.compile(r"^[0-9a-f]{12}$")
_VERSION = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")
_ACTIVE = {"queued", "running", "stopping"}


class WorkflowError(ValueError):
    pass


def home() -> Path:
    return settings.path().parent / "workflows"


def _path(job_id: str) -> Path:
    if not isinstance(job_id, str) or not _ID.fullmatch(job_id):
        raise WorkflowError("Invalid workflow id")
    return home() / f"{job_id}.json"


def _load(job_id: str) -> dict:
    job = state.load_object(_path(job_id))
    if job is None:
        raise WorkflowError(f"No workflow with id {job_id}")
    return job


def _save(job: dict) -> None:
    job["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    state.atomic_write_json(_path(job["id"]), job)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (ProcessLookupError, ValueError):
        return False


def _is_live(job: dict) -> bool:
    if job.get("state") not in _ACTIVE:
        return False
    if job.get("pid"):
        return _alive(int(job["pid"]))
    # Allow the detached worker a short startup window, not a permanent slot.
    return time.time() - float(job.get("created", 0)) < 30


def recent() -> list[dict]:
    found = []
    for path in home().glob("*.json"):
        if _ID.fullmatch(path.stem):
            job = state.load_object(path)
            if job:
                found.append(job)
    return sorted(found, key=lambda j: j.get("created", 0), reverse=True)[:100]


def get(job_id: str) -> dict:
    job = _load(job_id)
    if job.get("state") in _ACTIVE and not _is_live(job):
        job.update(state="interrupted", message="Worker exited before completion. Inspect progress before resuming.")
        _save(job)
    log = home() / f"{job_id}.log"
    if log.is_file():
        with log.open("rb") as handle:
            handle.seek(max(0, log.stat().st_size - 32768))
            job["progress"] = handle.read().decode("utf-8", errors="replace")[-16000:]
    job["log_path"] = str(log)
    return job


def project_status(project: str) -> dict:
    from whyline.console import relay_ops
    from whyline_relay import state as relay_state

    root = _root(project)
    saved = relay_state.load(root)
    plans = [dict(name=p.name, path=str(p.path), done=p.done, total=p.total)
             for p in relay_ops.list_plans(root)]
    from whyline.release import state as release_state
    release = release_state.load(root)
    return {"project": project, "running": relay_ops.live_run(root),
            "relay": asdict(saved) if saved else None, "plans": plans,
            "release": asdict(release) if release else None,
            "auto": state.load_object(root / ".whyline/relay/auto-run.json"),
            "workflows": [get(j["id"]) for j in recent() if j["folder"] == str(root)][:10]}


def _root(project: str) -> Path:
    if not isinstance(project, str) or not project:
        raise WorkflowError("A named project is required for a workflow")
    root = settings.resolve_project(project)
    if root is None or not (root / ".git").exists():
        raise WorkflowError("The named project must be a Git repository")
    return root.resolve()


def _request(options: dict):
    from whyline.console.plan_job import AutoRunRequest

    team = options.get("agents", ["claude", "grok", "antigravity"])
    if not isinstance(team, list) or not 1 <= len(team) <= 4 or any(not isinstance(a, str) for a in team):
        raise WorkflowError("agents must be a list of 1 to 4 agent names")
    team = tuple(dict.fromkeys(agents.normal(a) for a in team))
    def role(key, default):
        value = options.get(key, default)
        if not isinstance(value, str):
            raise WorkflowError(f"{key} must name an agent")
        return agents.normal(value)
    minutes = options.get("timeout_minutes", 30)
    passes = options.get("passes", 1)
    if type(minutes) is not int or not 1 <= minutes <= 120:
        raise WorkflowError("timeout_minutes must be from 1 to 120")
    if type(passes) is not int or not 0 <= passes <= 5:
        raise WorkflowError("passes must be from 0 to 5")
    for key in ("name", "topic"):
        if not isinstance(options.get(key), str) or not options[key].strip():
            raise WorkflowError(f"{key} is required")
    final = role("final_agent", team[0])
    return AutoRunRequest(
        name=options["name"].strip(), topic=options["topic"].strip(),
        replace=False, continue_paths=False, agents=team, passes=passes,
        final_agent=final, timeout_minutes=minutes, attachments=(),
        drafter=role("drafter", final), reviewer=role("plan_reviewer", team[-1]),
        implementer=role("implementer", team[0]), tester=role("tester", team[min(1, len(team) - 1)]),
        reviewer_role=role("reviewer", team[-1]), release="human", chain=team,
    )


_OPTION_KEYS = {"name", "topic", "agents", "passes", "final_agent", "timeout_minutes",
                "drafter", "plan_reviewer", "implementer", "tester", "reviewer",
                "publish", "version", "plan", "allow_dirty", "answer"}


def _validate(operation: str, options: dict) -> None:
    if operation not in OPERATIONS:
        raise WorkflowError(f"Unknown workflow operation. Choose: {', '.join(OPERATIONS)}")
    if not isinstance(options, dict) or set(options) - _OPTION_KEYS:
        raise WorkflowError("Unknown workflow option")
    for key in ("publish", "allow_dirty"):
        if key in options and type(options[key]) is not bool:
            raise WorkflowError(f"{key} must be true or false")
    if "answer" in options and not isinstance(options["answer"], str):
        raise WorkflowError("answer must be text")
    if operation in ("auto", "plan"):
        _request(options)
    if options.get("publish") and operation not in ("auto", "relay_start", "relay_resume"):
        raise WorkflowError("publish is only available for auto and relay operations")
    if operation == "release" or options.get("publish"):
        if not isinstance(options.get("version"), str) or not _VERSION.fullmatch(options["version"]):
            raise WorkflowError("Publishing requires an exact version, for example 1.2.3")
    if "version" in options and (not isinstance(options["version"], str) or not _VERSION.fullmatch(options["version"])):
        raise WorkflowError("version must be an exact version such as 1.2.3")


def _idle(root: Path) -> None:
    from whyline.console import auto_run, relay_ops
    from whyline.release import state as release_state
    if relay_ops.live_run(root):
        raise WorkflowError("A relay is already running in this project; inspect its status first")
    pid = auto_run._read_pid(auto_run.lock_path(root))
    if pid and _alive(pid):
        raise WorkflowError("An Auto planning run is already active in this project")
    release = release_state.load(root)
    if release and release.running and release.pid and _alive(release.pid):
        raise WorkflowError("A release is already running in this project")


def start(project: str, operation: str, options: dict | None = None, *, spawn=None, resume_from="") -> dict:
    if os.environ.get(CHILD_ENV) == "1":
        raise WorkflowError("Delegated agents cannot start nested connector workflows")
    if options is not None and not isinstance(options, dict):
        raise WorkflowError("options must be an object")
    options = {} if options is None else dict(options)
    _validate(operation, options)
    root = _root(project)
    if options.get("plan"):
        _plan(root, options["plan"])
    _idle(root)
    job_id = uuid.uuid4().hex[:12]
    job = dict(id=job_id, project=project, folder=str(root), operation=operation,
               options=options, resume_from=resume_from, created=time.time(), pid=0,
               state="queued", phase=operation, message="Queued")
    with state.file_lock(home() / "queue"):
        live = [j for j in recent() if _is_live(j)]
        if any(j["folder"] == str(root) for j in live):
            raise WorkflowError("A connector workflow is already running in this project")
        if len(live) >= settings.load().max_running:
            raise WorkflowError("Connector workflow concurrency limit reached")
        _save(job)
        try:
            if spawn is None:
                from whyline.agents.tick import detached
                spawn = detached
            spawn([sys.executable, "-m", "whyline", "connector", "_workflow", job_id])
        except Exception as exc:
            job.update(state="failed", message=f"Could not start worker: {exc}")
            _save(job)
            raise WorkflowError(job["message"]) from exc
    return job


def resume(job_id: str, *, answer: str = "", allow_dirty: bool = False, spawn=None) -> dict:
    old = get(job_id)
    if old["state"] in _ACTIVE or old["state"] == "done":
        raise WorkflowError("Only a paused, failed, stopped or interrupted workflow can be resumed")
    operation = old["operation"]
    if old.get("phase") == "release":
        operation = "release_resume"
    elif old.get("phase") == "relay":
        operation = "relay_resume"
    elif operation == "relay_start":
        operation = "relay_resume"
    elif operation == "release":
        operation = "release_resume"
    options = {**old["options"], "answer": answer, "allow_dirty": allow_dirty}
    # A release resume already uses its persisted version and mode.
    if operation == "release_resume":
        options.pop("publish", None)
    return start(old["project"], operation, options, spawn=spawn, resume_from=old["id"])


def stop(job_id: str) -> dict:
    job = get(job_id)
    if job["state"] in _ACTIVE:
        (home() / f"{job_id}.stop").touch()
        return {"id": job_id, "state": "stopping", "message": "Stop requested; inspect progress before resuming."}
    return job


def _plan(root: Path, value: str) -> Path:
    if not isinstance(value, str):
        raise WorkflowError("plan must be a project-relative filename")
    path = (root / value).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise WorkflowError("The plan must be an existing file inside the named project")
    return path


def _command(root: Path, argv: list[str], log, cancel: threading.Event) -> None:
    env = {**os.environ, CHILD_ENV: "1", "WHYLINE_RELAY_IN_PLACE": "1", "PYTHONUNBUFFERED": "1"}
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(key, None)
    group = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
             else {"start_new_session": True})
    with subprocess.Popen(argv, cwd=root, env=env, stdin=subprocess.DEVNULL,
                          stdout=log, stderr=subprocess.STDOUT, **group) as proc:
        while proc.poll() is None:
            if cancel.wait(0.2):
                if os.name == "nt":
                    proc.terminate()
                else:
                    os.killpg(proc.pid, signal.SIGINT)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    if os.name == "nt":
                        proc.kill()
                    else:
                        os.killpg(proc.pid, signal.SIGKILL)
                raise WorkflowError("Workflow stopped by request")
        if proc.returncode:
            raise WorkflowError(f"Command exited {proc.returncode}; see the workflow progress log")


def _relay(root, args, log, cancel):
    from whyline.console.relay_process import relay_argv
    _command(root, relay_argv(args, root), log, cancel)


def _relay_outcome(root: Path) -> tuple[str, str]:
    from whyline.console import relay_ops
    from whyline_relay import plan, state as relay_state
    saved = relay_state.load(root)
    configured = (root / saved.plan) if saved else relay_ops.configured_plan(root)
    release = relay_ops.release_task(root)
    pending = []
    if configured and configured.is_file():
        pending = [t.task_id for t in plan.parse(configured.read_text(encoding="utf-8")) if not t.checked]
    if release and pending and pending[0] == release[0]:
        return "release_ready", "Reviewed work reached its release task"
    if saved and saved.paused_reason:
        return "paused", saved.paused_reason
    if pending:
        return "paused", "Unfinished tasks: " + ", ".join(pending)
    return "done", "Relay completed"


def _publish(root, job, log, cancel):
    from whyline.console import relay_ops
    outcome, message = _relay_outcome(root)
    if outcome == "paused":
        return outcome, message
    job["phase"] = "release"
    _save(job)
    _command(root, [sys.executable, "-m", "whyline", "release", "run", "--mode", "auto",
                    "--yes", "--version", job["options"]["version"]], log, cancel)
    release_task = relay_ops.release_task(root)
    if release_task:
        _relay(root, ["done", release_task[0]], log, cancel)
        return _relay_outcome(root)
    return "done", "Release completed through the project's configured targets"


def execute(job: dict, log, cancel: threading.Event) -> tuple[str, str]:
    """Worker-only entry; injected by tests to exercise queueing without agents."""
    root = _root(job["project"])
    if str(root) != job["folder"]:
        raise WorkflowError("The named project's folder changed; start a new workflow")
    options, operation = job["options"], job["operation"]
    _validate(operation, options)
    from whyline.console import relay_ops
    _idle(root)
    if operation in ("auto", "plan"):
        from whyline.console import auto_run
        request = _request(options)
        if not job.get("resume_from"):
            from whyline.ideas.run import check_repo_clean_and_idle
            ok, reason = check_repo_clean_and_idle(root, job["project"])
            if not ok:
                raise WorkflowError(f"Project must be clean and idle before Auto: {reason}")
        emit = lambda line: print(line, file=log, flush=True)
        def launch(args):
            job["phase"] = "relay"
            _save(job)
            _relay(root, args, log, cancel)
        kwargs = dict(progress=emit, cancel_event=cancel, launcher=launch,
                      through="plan" if operation == "plan" else "relay", answer=options.get("answer"))
        previous_env = os.environ.get(CHILD_ENV)
        os.environ[CHILD_ENV] = "1"
        try:
            checkpoint = (auto_run.resume(root, request, **kwargs) if job.get("resume_from")
                          else auto_run.run(root, request, auto_run.fingerprint(root, request), **kwargs))
        finally:
            if previous_env is None:
                os.environ.pop(CHILD_ENV, None)
            else:
                os.environ[CHILD_ENV] = previous_env
        if checkpoint.get("pause"):
            return "paused", json.dumps(checkpoint["pause"], ensure_ascii=False)
        if checkpoint.get("phase") == "stopped" or cancel.is_set():
            return "stopped", "Auto stopped"
        if operation == "plan":
            return "done", "Brainstorm, specification and plan prepared"
    elif operation in ("relay_start", "relay_resume"):
        job["phase"] = "relay"
        _save(job)
        args = ["start" if operation == "relay_start" else "resume"]
        if options.get("plan"):
            selected = _plan(root, options["plan"])
            if operation == "relay_start":
                relay_ops.select_plan(root, selected)
            args.extend(["--plan", str(selected)])
        if options.get("allow_dirty"):
            args.append("--allow-dirty")
        _relay(root, args, log, cancel)
    else:
        action = {"release_check": "check", "release_rehearse": "run",
                  "release": "run", "release_resume": "resume"}[operation]
        args = [sys.executable, "-m", "whyline", "release", action]
        if operation in ("release", "release_resume"):
            outcome, message = _relay_outcome(root)
            if outcome == "paused":
                return outcome, message
            args.extend(["--yes"])
            job["phase"] = "release"
            _save(job)
            if operation == "release":
                args.extend(["--mode", "auto"])
            elif options.get("version"):
                from whyline.release import state as release_state
                saved_release = release_state.load(root)
                if saved_release and saved_release.version != options["version"]:
                    raise WorkflowError("The saved release version differs from this workflow's version")
        if operation == "release_rehearse":
            args.append("--rehearse")
        if options.get("version") and operation != "release_resume":
            args.extend(["--version", options["version"]])
        _command(root, args, log, cancel)
        if operation in ("release", "release_resume"):
            release_task = relay_ops.release_task(root)
            if release_task:
                _relay(root, ["done", release_task[0]], log, cancel)
                return _relay_outcome(root)
        return "done", f"{operation} completed"
    outcome, message = _relay_outcome(root)
    if options.get("publish") and outcome in ("done", "release_ready"):
        return _publish(root, job, log, cancel)
    return ("paused" if outcome == "release_ready" else outcome), message


def run_job(job_id: str) -> None:
    job = _load(job_id)
    # Atomically claim the queued job; two invocations must never publish twice.
    with state.file_lock(home() / "queue"):
        job = _load(job_id)
        if job["state"] != "queued":
            raise WorkflowError("This workflow has already been claimed")
        job.update(state="running", pid=os.getpid(), message="Running")
        _save(job)
    cancel = threading.Event()
    finished = threading.Event()
    def watch():
        while not finished.wait(0.2):
            if (home() / f"{job_id}.stop").exists():
                cancel.set()
                return
    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    with (home() / f"{job_id}.log").open("a", encoding="utf-8", buffering=1) as log:
        try:
            if (home() / f"{job_id}.stop").exists():
                cancel.set()
            if cancel.is_set():
                job.update(state="stopped", message="Stopped before execution")
            else:
                job["state"], job["message"] = execute(job, log, cancel)
        except Exception as exc:
            job.update(state="stopped" if cancel.is_set() else "failed", message=str(exc))
            print(str(exc), file=log)
        finally:
            finished.set()
            job["pid"] = 0
            _save(job)
