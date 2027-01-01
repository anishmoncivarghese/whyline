"""Durable connector jobs over the same Auto, relay and release flows as the console.

Requests name a registered project and a fixed operation, never a shell command.
The MCP call only queues a job; the detached worker retains progress and pauses
across chat disconnects. Questions remain on the separate read-only jobs path.
"""
from __future__ import annotations

import hashlib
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
from whyline.connector import agents, lease, settings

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
    if pid <= 0:
        return False
    if os.name == "nt":
        from whyline.processes import windows_pid_alive
        return windows_pid_alive(pid)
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
    if job.get("state") != "queued":
        if job.get("schema", 1) < 2:
            return _alive(int(job.get("pid") or 0))
        return lease.held(home() / f"{job['id']}.lease")
    # Allow the detached worker a short startup window, not a permanent slot.
    return time.time() - float(job.get("created", 0)) < 30


def _all() -> list[dict]:
    found = []
    for path in home().glob("*.json"):
        if _ID.fullmatch(path.stem):
            job = state.load_object(path)
            if job:
                found.append(job)
    return sorted(found, key=lambda j: j.get("created", 0), reverse=True)


def recent() -> list[dict]:
    return [get(j["id"]) for j in _all()[:100]]


def get(job_id: str) -> dict:
    with lease.locked(home() / "queue.lock"):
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

    from whyline import account
    team = options.get("agents", [a for a in ("claude", "grok", "antigravity", "codex")
                                  if a in account.enabled_agents()][:3])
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
    for key in ("name", "topic"):
        if key in options and (not isinstance(options[key], str) or not options[key].strip()):
            raise WorkflowError(f"{key} must be nonempty text")
    for key in ("final_agent", "drafter", "plan_reviewer", "implementer", "tester", "reviewer"):
        if key in options:
            if not isinstance(options[key], str):
                raise WorkflowError(f"{key} must name an agent")
            agents.normal(options[key])
    if "agents" in options:
        team = options["agents"]
        if not isinstance(team, list) or not 1 <= len(team) <= 4 or any(not isinstance(a, str) for a in team):
            raise WorkflowError("agents must be a list of 1 to 4 agent names")
        for agent in team:
            agents.normal(agent)
    for key, low, high in (("passes", 0, 5), ("timeout_minutes", 1, 120)):
        if key in options and (type(options[key]) is not int or not low <= options[key] <= high):
            raise WorkflowError(f"{key} must be from {low} to {high}")
    for key in ("publish", "allow_dirty"):
        if key in options and type(options[key]) is not bool:
            raise WorkflowError(f"{key} must be true or false")
    if "answer" in options and not isinstance(options["answer"], str):
        raise WorkflowError("answer must be text")
    if "plan" in options and (not isinstance(options["plan"], str) or not options["plan"].strip()):
        raise WorkflowError("plan must be a project-relative filename")
    if operation in ("auto", "plan"):
        _request(options)
    if options.get("publish") and operation not in ("auto", "relay_start", "relay_resume"):
        raise WorkflowError("publish is only available for auto and relay operations")
    if operation == "release" or options.get("publish"):
        if not isinstance(options.get("version"), str) or not _VERSION.fullmatch(options["version"]):
            raise WorkflowError("Publishing requires an exact version, for example 1.2.3")
    if "version" in options and (not isinstance(options["version"], str) or not _VERSION.fullmatch(options["version"])):
        raise WorkflowError("version must be an exact version such as 1.2.3")


def _enabled_request(options: dict) -> dict:
    """Freeze resolved defaults; resume must never substitute a different team."""
    from whyline import account
    request = _request(options)
    roles = {"agents": list(request.agents), "final_agent": request.final_agent,
             "drafter": request.drafter, "plan_reviewer": str(request.reviewer),
             "implementer": request.implementer, "tester": request.tester,
             "reviewer": request.reviewer_role}
    named = set(request.agents) | {v for k, v in roles.items() if k != "agents"}
    disabled = named - account.enabled_agents()
    if disabled:
        raise WorkflowError("Providers turned off in Whyline: " + ", ".join(sorted(disabled)))
    return {**options, **roles}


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


def _identity(root: Path) -> str:
    from whyline.gitdir import git_dir
    directory = git_dir(root).resolve()
    common = directory / "commondir"
    if common.is_file():
        directory = (directory / common.read_text(encoding="utf-8").strip()).resolve()
    return str(directory)


def _relay_team(root: Path) -> dict:
    from whyline import account
    from whyline.console import relay_ops
    from whyline_relay import config, failover
    roles = relay_ops.current_roles(root)
    if config.config_path(root).is_file():
        configured = config.load(root)
        if configured.pipeline:
            roles = {name: role.agent for name, role in configured.pipeline.roles.items()}
            roles["backup"] = list(configured.backup_chain)
    names = {v for key, v in roles.items() if key != "backup"} | set(roles.get("backup", []))
    names |= {override.agent for override in failover.read_overrides(root).values()}
    disabled = names - account.enabled_agents() - {"human", "whyline"}
    if disabled:
        raise WorkflowError("Relay providers not enabled in Whyline: " + ", ".join(sorted(disabled)))
    return roles


def _project_idle(root: Path) -> None:
    from whyline import worktrees
    _idle(root)
    for tree in worktrees.list_all(root):
        if tree.exists and tree.path.resolve() != root:
            _idle(tree.path.resolve())


def start(project: str, operation: str, options: dict | None = None, *, spawn=None, resume_from="") -> dict:
    if os.environ.get(CHILD_ENV) == "1":
        raise WorkflowError("Delegated agents cannot start nested connector workflows")
    if options is not None and not isinstance(options, dict):
        raise WorkflowError("options must be an object")
    options = {} if options is None else dict(options)
    _validate(operation, options)
    if operation in ("auto", "plan"):
        options = _enabled_request(options)
    root = _root(project)
    previous = _load(resume_from) if resume_from else None
    if previous and previous["folder"] != str(root):
        raise WorkflowError("The named project's folder changed; start a new workflow")
    if operation == "release_resume" and "version" not in options:
        from whyline.release import state as release_state
        saved_release = release_state.load(_execution_root(previous or {}, root))
        if not saved_release:
            raise WorkflowError("No saved release; provide the original exact version to inspect recovery")
        options["version"] = saved_release.version
    if options.get("plan"):
        _plan(root, options["plan"])
    requested_team = (_relay_team(_execution_root(previous or {}, root))
                      if operation in ("relay_start", "relay_resume") else None)
    job_id = uuid.uuid4().hex[:12]
    job = dict(schema=2, id=job_id, project=project, folder=str(root), operation=operation,
               options=options, resume_from=resume_from, created=time.time(), pid=0,
               state="queued", phase=operation, message="Queued", project_identity=_identity(root))
    if requested_team is not None:
        job["relay_team"] = requested_team
    if previous:
        for key in ("execution_root", "selected_plan", "relay_team", "release_context", "publication"):
            if key in previous:
                job[key] = previous[key]
    with lease.locked(home() / "queue.lock"):
        _project_idle(root)
        if previous:
            _idle(_execution_root(previous, root))
        live = [j for j in _all() if _is_live(j)]
        if any(j.get("project_identity", j["folder"]) in (job["project_identity"], str(root)) for j in live):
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
    if not isinstance(answer, str) or type(allow_dirty) is not bool:
        raise WorkflowError("answer must be text and allow_dirty must be true or false")
    old = get(job_id)
    if old["state"] in _ACTIVE or old["state"] == "done":
        raise WorkflowError("Only a paused, failed, stopped or interrupted workflow can be resumed")
    operation = old["operation"]
    if old.get("phase") in ("release", "finalize"):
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
    if os.environ.get(CHILD_ENV) == "1":
        raise WorkflowError("Delegated agents cannot control connector workflows")
    job = get(job_id)
    if job["state"] in _ACTIVE:
        (home() / f"{job_id}.stop").touch()
        return {"id": job_id, "state": "stopping", "message": "Stop requested; inspect progress before resuming."}
    return job


def _plan(root: Path, value: str) -> Path:
    if not isinstance(value, str) or Path(value).is_absolute():
        raise WorkflowError("plan must be a project-relative filename")
    path = (root / value).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise WorkflowError("The plan must be an existing file inside the named project")
    _check_plan_scope(root, path)
    return path


def _check_plan_scope(root: Path, path: Path) -> None:
    from whyline_relay import plan
    tasks = plan.parse(path.read_text(encoding="utf-8"))
    if not tasks:
        raise WorkflowError("The selected plan has no tasks")
    for task in tasks:
        if task.checked or not task.repo:
            continue
        target = Path(task.repo).expanduser()
        target = (root / target).resolve() if not target.is_absolute() else target.resolve()
        if target != root.resolve():
            raise WorkflowError("Cross-repository tasks need a separate workflow in that registered project; this connector runs one project per workflow")


def _command(root: Path, argv: list[str], log, cancel: threading.Event) -> None:
    if cancel.is_set():
        raise WorkflowError("Workflow stopped by request")
    env = {**os.environ, CHILD_ENV: "1", "PYTHONUNBUFFERED": "1"}
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(key, None)
    group = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
             else {"start_new_session": True})
    with subprocess.Popen(argv, cwd=root, env=env, stdin=subprocess.DEVNULL,
                          stdout=log, stderr=subprocess.STDOUT, **group) as proc:
        while proc.poll() is None:
            if cancel.wait(0.2):
                if os.name == "nt":
                    from whyline.connector.jobs import _kill
                    _kill(proc, subprocess.run)
                else:
                    try:
                        os.killpg(proc.pid, signal.SIGINT)
                    except ProcessLookupError:
                        pass
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    if os.name == "nt":
                        from whyline.connector.jobs import _kill
                        _kill(proc, subprocess.run)
                    else:
                        os.killpg(proc.pid, signal.SIGKILL)
                raise WorkflowError("Workflow stopped by request")
        if proc.returncode:
            raise WorkflowError(f"Command exited {proc.returncode}; see the workflow progress log")


def _relay(root, args, log, cancel):
    from whyline.console.relay_process import relay_argv
    _command(root, relay_argv(args, root), log, cancel)


def _execution_root(job: dict, root: Path) -> Path:
    target = Path(job.get("execution_root", str(root))).resolve()
    if target != root:
        from whyline.worktrees import list_all
        if not any(w.path.resolve() == target and w.exists for w in list_all(root)):
            if job.get("release_context") and (job.get("publication") == "verified" or _completed_release(root, job)):
                return root  # the release engine may have integrated/removed its source worktree
            raise WorkflowError("The workflow's saved worktree is no longer part of this project")
    return target


def _launch_relay(job: dict, root: Path, args: list[str], log, cancel) -> Path:
    if cancel.is_set():
        raise WorkflowError("Workflow stopped before relay launch")
    from whyline.console.relay_process import prepare_worktree_launch
    from whyline.console import relay_ops
    selected = relay_ops.configured_plan(root)
    if selected and selected.is_file():
        _plan(root, str(selected.resolve().relative_to(root)))
    prepared = prepare_worktree_launch(root, args)
    target = prepared.root.resolve()
    team = _relay_team(target)
    if job.get("relay_team") is not None and job["relay_team"] != team:
        raise WorkflowError("The saved relay team changed; inspect its original setup before resuming")
    job["relay_team"] = team
    job.update(phase="relay", execution_root=str(target))
    selected = relay_ops.configured_plan(target)
    if selected:
        if selected.is_file():
            _plan(target, str(selected.resolve().relative_to(target)))
        job["selected_plan"] = str(selected.resolve().relative_to(target))
    _save(job)
    _relay(target, prepared.args, log, cancel)
    return target


def _relay_outcome(root: Path) -> tuple[str, str]:
    from whyline.console import relay_ops
    from whyline_relay import plan, state as relay_state
    saved = relay_state.load(root)
    configured = (root / saved.plan) if saved else relay_ops.configured_plan(root)
    current = relay_ops.configured_plan(root)
    if saved and current and configured.resolve() != current.resolve():
        return "paused", "The selected plan differs from the saved relay plan; inspect the original workflow"
    release = relay_ops.release_task(root)
    pending = []
    if configured and not configured.resolve().is_relative_to(root.resolve()):
        return "paused", "The selected plan is outside this workflow's project"
    if configured and configured.is_file():
        tasks = plan.parse(configured.read_text(encoding="utf-8"))
        if not tasks:
            return "paused", "The plan has no tasks; completion cannot be verified"
        pending = [t.task_id for t in tasks if not t.checked]
    else:
        return "paused", "No readable plan; completion cannot be verified"
    release_ready = bool(release and pending and pending[0] == release[0])
    if release_ready or not pending:
        from whyline_relay import testplan
        companion = testplan.path_for(configured)
        if companion.is_file():
            text = configured.read_text(encoding="utf-8")
            tests = companion.read_text(encoding="utf-8")
            issues = testplan.validate(tests, text)
            if issues:
                return "paused", "Invalid test plan: " + "; ".join(issues)
            tasks = plan.parse(text)
            relevant = (plan.ids_since_previous_release(tasks, release[0]) if release_ready
                        else {t.task_id for t in tasks})
            manual = testplan.open_manual(tests, relevant)
            if manual:
                return "paused", "Required manual checks remain: " + ", ".join(s.id for s in manual)
        if release_ready:
            return "release_ready", "Reviewed work reached its release task"
    if saved and saved.paused_reason:
        return "paused", saved.paused_reason
    if pending:
        return "paused", "Unfinished tasks: " + ", ".join(pending)
    return "done", "Relay completed"


def _plan_digest(path: Path) -> str:
    text = re.sub(r"- \[[ xX]\]", "- []", path.read_text(encoding="utf-8"))
    return hashlib.sha256(text.encode()).hexdigest()


def _completed_release(root: Path, job: dict) -> bool:
    from whyline.release import config, record
    context = job.get("release_context", {})
    for candidate in dict.fromkeys((root, Path(job["folder"]))):
        records = [record.load_working(candidate)]
        try:
            records.append(record.load(candidate, config.load(candidate), job["options"]["version"]))
        except (ValueError, OSError):
            pass
        for saved in records:
            expected_start = context.get("release_started")
            matching_run = (saved and saved.started == expected_start if expected_start
                            else saved and saved.started >= context.get("attempted_at", "~"))
            if (saved and saved.version == job["options"]["version"] and saved.finished
                    and matching_run
                    and saved.steps and all(s.state in ("done", "skipped") for s in saved.steps)):
                return True
    return False


def _finalize_release(root: Path, job: dict, log, cancel) -> tuple[str, str]:
    """Retry bookkeeping only after verified publication, never publish again."""
    from whyline.console import relay_ops
    from whyline_relay import plan
    job.update(phase="finalize", publication="verified")
    _save(job)
    if cancel.is_set():
        return "stopped", "Publication verified; stopped before plan bookkeeping"
    context = job["release_context"]
    if not context.get("task"):
        return "done", "Release verified through the project's configured targets"
    selected = root / context["plan"]
    archived = root / "plans" / "done" / selected.name
    for candidate in (selected, archived):
        if candidate.is_file() and _plan_digest(candidate) == context["plan_digest"]:
            task = next((t for t in plan.parse(candidate.read_text(encoding="utf-8"))
                         if t.task_id == context["task"]), None)
            if task and task.checked:
                return "done", "Release verified; original release task is complete"
            current = relay_ops.configured_plan(root)
            release_task = relay_ops.release_task(root)
            if (current and current.resolve() == selected.resolve()
                    and release_task and release_task[0] == context["task"]):
                _relay(root, ["done", context["task"]], log, cancel)
                for path in (selected, archived):
                    if path.is_file() and _plan_digest(path) == context["plan_digest"]:
                        if any(t.task_id == context["task"] and t.checked
                               for t in plan.parse(path.read_text(encoding="utf-8"))):
                            return "done", "Release verified; original release task is complete"
    return "paused", "Publication verified. Original plan bookkeeping needs attention; resume will not republish."


def _publish(root, job, log, cancel, *, resume_release=False):
    from whyline.console import relay_ops
    from whyline.release import state as release_state
    if job.get("publication") == "verified" or _completed_release(root, job):
        return _finalize_release(root, job, log, cancel)
    if cancel.is_set():
        return "stopped", "Stopped before publishing"
    selected = relay_ops.configured_plan(root)
    if job.get("selected_plan") and (selected is None or selected.resolve() != (root / job["selected_plan"]).resolve()):
        return "paused", "The selected plan changed before publication; inspect the original workflow"
    outcome, message = _relay_outcome(root)
    if outcome == "paused":
        return outcome, message
    saved = release_state.load(root)
    if saved and saved.version != job["options"]["version"]:
        raise WorkflowError("The saved release version differs from this workflow's version")
    if resume_release and saved is None:
        raise WorkflowError("No stopped release or verified completion found; refusing to start a new publication")
    if not job.get("release_context"):
        task = relay_ops.release_task(root)
        job["release_context"] = {
            "attempted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "plan": str(selected.resolve().relative_to(root)) if selected else "",
            "plan_digest": _plan_digest(selected) if selected else "",
            "task": task[0] if task else "",
        }
    if saved and saved.started:
        expected = job["release_context"].get("release_started")
        if expected and expected != saved.started:
            raise WorkflowError("The saved release identity changed; inspect its original run before resuming")
        job["release_context"]["release_started"] = saved.started
    job["phase"] = "release"
    _save(job)
    action = "resume" if saved else "run"
    args = [sys.executable, "-m", "whyline", "release", action, "--yes"]
    if action == "run":
        args += ["--mode", "auto", "--version", job["options"]["version"]]
    _command(root, args, log, cancel)
    if not _completed_release(root, job):
        raise WorkflowError("Release completion could not be verified; inspect its saved evidence")
    return _finalize_release(root, job, log, cancel)


def execute(job: dict, log, cancel: threading.Event) -> tuple[str, str]:
    """Worker-only entry; injected by tests to exercise queueing without agents."""
    root = _root(job["project"])
    if str(root) != job["folder"]:
        raise WorkflowError("The named project's folder changed; start a new workflow")
    options, operation = job["options"], job["operation"]
    _validate(operation, options)
    from whyline.console import relay_ops
    _project_idle(root)
    execution_root = _execution_root(job, root)
    if execution_root != root:
        _idle(execution_root)
    if cancel.is_set():
        return "stopped", "Stopped before execution"
    if operation in ("auto", "plan"):
        from whyline.console import auto_run
        options = _enabled_request(options)
        request = _request(options)
        if not job.get("resume_from"):
            from whyline.ideas.run import check_repo_clean_and_idle
            ok, reason = check_repo_clean_and_idle(root, job["project"])
            if not ok:
                raise WorkflowError(f"Project must be clean and idle before Auto: {reason}")
        emit = lambda line: print(line, file=log, flush=True)
        def launch(args):
            nonlocal execution_root
            execution_root = _launch_relay(job, root, args, log, cancel)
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
            if job.get("phase") != "relay":
                job["phase"] = checkpoint.get("phase", operation)
                job["pause"] = checkpoint["pause"]
                _save(job)
            return "paused", json.dumps(checkpoint["pause"], ensure_ascii=False)
        if checkpoint.get("phase") == "stopped" or cancel.is_set():
            return "stopped", "Auto stopped"
        if operation == "plan":
            return "done", "Brainstorm, specification and plan prepared"
    elif operation in ("relay_start", "relay_resume"):
        job["phase"] = "relay"
        _save(job)
        args = ["start" if operation == "relay_start" else "resume"]
        if options.get("plan") or job.get("selected_plan"):
            selected = _plan(execution_root, job.get("selected_plan") or options["plan"])
            current_plan = relay_ops.configured_plan(execution_root)
            if (operation == "relay_resume" and job.get("selected_plan")
                    and (current_plan is None or current_plan.resolve() != selected)):
                raise WorkflowError("The selected relay plan changed; inspect the original workflow before resuming")
            if operation == "relay_start":
                relay_ops.select_plan(execution_root, selected)
            args.extend(["--plan", str(selected)])
        if options.get("allow_dirty"):
            args.append("--allow-dirty")
        execution_root = _launch_relay(job, execution_root, args, log, cancel)
    else:
        if operation in ("release", "release_resume"):
            return _publish(execution_root, job, log, cancel, resume_release=operation == "release_resume")
        action = {"release_check": "check", "release_rehearse": "run",
                  "release": "run", "release_resume": "resume"}[operation]
        args = [sys.executable, "-m", "whyline", "release", action]
        if operation == "release_rehearse":
            args.append("--rehearse")
        if options.get("version") and operation != "release_resume":
            args.extend(["--version", options["version"]])
        _command(execution_root, args, log, cancel)
        return "done", f"{operation} completed"
    outcome, message = _relay_outcome(execution_root)
    if options.get("publish") and outcome in ("done", "release_ready"):
        return _publish(execution_root, job, log, cancel)
    return ("paused" if outcome == "release_ready" else outcome), message


def run_job(job_id: str) -> None:
    if os.environ.get(CHILD_ENV) == "1":
        raise WorkflowError("Delegated agents cannot run nested connector workflows")
    _path(job_id)
    with lease.claim(home() / f"{job_id}.lease") as acquired:
        if not acquired:
            raise WorkflowError("This workflow has already been claimed")
        _run_owned_job(job_id)


def _run_owned_job(job_id: str) -> None:
    job = _load(job_id)
    # Atomically claim the queued job; two invocations must never publish twice.
    with lease.locked(home() / "queue.lock"):
        job = _load(job_id)
        if job["state"] != "queued":
            raise WorkflowError("This workflow has already been claimed")
        if not _is_live(job):
            job.update(state="interrupted", message="Worker arrived after its startup window expired; inspect and resume.")
            _save(job)
            raise WorkflowError(job["message"])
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
