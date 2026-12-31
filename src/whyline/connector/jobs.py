"""Background questions the Claude connector asks other agents."""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import tempfile
import threading
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from whyline import paths
from whyline.agents.capabilities import whyline_executable
from whyline.connector import agents as connector_agents
from whyline.connector.settings import load as load_settings, resolve_project
from whyline.relaychat import ask
from whyline.state import atomic_write_json

PROMPT_TAIL = (
    "\n\nYou are answering a question through the Whyline connector. "
    "Read only; change nothing."
)
_ID = re.compile(r"^[0-9a-f]{12}$")
_TIMEOUT_NAMES = frozenset({"AgentTimeout", "TimeoutExpired", "TimeoutError"})


class TooManyRunning(ValueError):
    """The connector already has as many questions running as it allows."""


class UnknownJob(ValueError):
    """There is no job file for this id, or the id is not a job id."""


@dataclass
class Job:
    id: str
    agent: str
    project: str
    folder: str
    question: str
    started_at: str
    pid: int
    state: str
    answer: str = ""
    seconds: int = 0


class _Clock:
    def now(self) -> float:
        import time
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        import time
        time.sleep(seconds)


def _jobs_dir() -> Path:
    return paths.global_whyline_dir() / "connector" / "jobs"


def _job_path(job_id: str) -> Path:
    return _jobs_dir() / f"{job_id}.json"


def _log_path() -> Path:
    return paths.global_whyline_dir() / "connector" / "log.jsonl"


def _valid_id(job_id: str) -> bool:
    return isinstance(job_id, str) and bool(_ID.fullmatch(job_id))


def _pid_alive(pid) -> bool:
    try:
        number = int(pid)
    except (TypeError, ValueError):
        return False
    if number <= 0:
        return False
    if os.name == "nt":
        from whyline.processes import windows_pid_alive
        return windows_pid_alive(number)
    try:
        os.kill(number, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _on_windows() -> bool:
    return os.name == "nt"


def _group() -> dict:
    if _on_windows():
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    return {"start_new_session": True}


def _kill(proc, run) -> None:
    """End the agent and every child it started. Windows has no killpg: taskkill /T ends the tree."""
    if _on_windows():
        try:
            run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError:
            pass
        if proc.poll() is None:
            proc.kill()
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (OSError, AttributeError):
        proc.kill()


def _wait_piped(proc, clock, timeout_seconds) -> tuple[bool, str, str, int | None]:
    """Drain stdout and stderr while waiting so a large write cannot fill the pipe.

    Returns (timed_out, stdout, stderr, returncode). On timeout the process
    group is killed as raaid/fix.py `_kill` does.
    """
    collected = ["", ""]
    error: list[BaseException] = []

    def drain() -> None:
        try:
            collected[0], collected[1] = proc.communicate()
        except Exception as exc:
            error.append(exc)

    worker = threading.Thread(target=drain, daemon=True)
    worker.start()
    deadline = clock.now() + timeout_seconds
    while worker.is_alive() and clock.now() < deadline:
        clock.sleep(1)
    if worker.is_alive():
        _kill(proc, subprocess.run)
        worker.join(1)
        return True, collected[0], collected[1], proc.returncode
    if error:
        raise error[0]
    return False, collected[0], collected[1], proc.returncode


def _save(job: Job) -> None:
    atomic_write_json(_job_path(job.id), asdict(job))


def _from_dict(job_id: str, data: dict) -> Job:
    return Job(
        id=str(data.get("id") or job_id),
        agent=str(data.get("agent") or ""),
        project=str(data.get("project") or ""),
        folder=str(data.get("folder") or ""),
        question=str(data.get("question") or ""),
        started_at=str(data.get("started_at") or ""),
        pid=int(data["pid"]) if data.get("pid") not in (None, "") else 0,
        state=str(data.get("state") or ""),
        answer=str(data.get("answer") or ""),
        seconds=int(data["seconds"]) if data.get("seconds") not in (None, "") else 0,
    )


def _load(job_id: str) -> Job:
    if not _valid_id(job_id):
        raise UnknownJob(f"No question with id {job_id}")
    path = _job_path(job_id)
    if not path.is_file():
        raise UnknownJob(f"No question with id {job_id}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UnknownJob(f"No question with id {job_id}") from exc
    if not isinstance(data, dict):
        raise UnknownJob(f"No question with id {job_id}")
    return _from_dict(job_id, data)


def _append_log(job: Job) -> None:
    path = _log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "time": datetime.now().astimezone().isoformat(timespec="seconds"),
        "agent": job.agent,
        "project": job.project,
        "question": job.question[:200],
        "seconds": job.seconds,
        "state": job.state,
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row) + "\n")


def _is_timeout(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
        return True
    return type(exc).__name__ in _TIMEOUT_NAMES


def _first_line(*parts: object) -> str:
    for part in parts:
        for line in str(part or "").splitlines():
            if line.strip():
                return line.strip()
    return ""


def _result_fields(result) -> tuple[int | None, str, str]:
    code = getattr(result, "exit_code", None)
    if code is None:
        code = getattr(result, "returncode", 0)
    output = getattr(result, "output", None)
    if output is None:
        output = getattr(result, "stdout", "") or ""
    stderr = getattr(result, "stderr", "") or ""
    return code, output, stderr


def _spawned_pid(returned) -> int:
    """The child pid spawn gave us, or 0 when it did not (tick.detached returns None)."""
    if isinstance(returned, int):
        return returned if returned > 0 else 0
    pid = getattr(returned, "pid", None)
    try:
        number = int(pid)
    except (TypeError, ValueError):
        return 0
    return number if number > 0 else 0


def _has_live_runner(job: Job, pid_alive) -> bool:
    """pid 0 is the startup window: spawn has returned, _ask has not saved os.getpid() yet."""
    if job.state != "running":
        return False
    if job.pid <= 0:
        return True
    return bool(pid_alive(job.pid))


def running_count(*, pid_alive=None) -> int:
    pid_alive = pid_alive or _pid_alive
    folder = _jobs_dir()
    if not folder.is_dir():
        return 0
    count = 0
    for path in folder.glob("*.json"):
        job_id = path.stem
        if not _valid_id(job_id):
            continue
        try:
            job = _load(job_id)
        except UnknownJob:
            continue
        if _has_live_runner(job, pid_alive):
            count += 1
    return count


def start(agent, question, project, *, spawn=None, settings=None) -> Job:
    if spawn is None:
        from whyline.agents.tick import detached
        spawn = detached
    if settings is None:
        settings = load_settings()
    name = connector_agents.normal(agent)
    folder = resolve_project(project or "")
    n = running_count()
    if n >= settings.max_running:
        raise TooManyRunning(
            f"{n} questions are already running; collect them with get_answer first"
        )
    job_id = secrets.token_hex(6)
    while _job_path(job_id).exists():
        job_id = secrets.token_hex(6)
    job = Job(
        id=job_id,
        agent=name,
        project=project or "",
        folder="" if folder is None else str(folder),
        question=question,
        started_at=datetime.now().astimezone().isoformat(timespec="seconds"),
        pid=0,
        state="running",
    )
    _save(job)
    returned = spawn([whyline_executable(), "connector", "_ask", job.id])
    job.pid = _spawned_pid(returned)
    if job.pid:
        _save(job)
    return job


def get(job_id, *, pid_alive=None) -> Job:
    pid_alive = pid_alive or _pid_alive
    job = _load(job_id)
    if job.state == "running" and job.pid > 0 and not pid_alive(job.pid):
        job.state = "stopped"
        job.answer = "stopped: whyline was not running"
        _save(job)
    return job


def wait(ids, seconds, *, clock=None, pid_alive=None) -> list[Job]:
    clock = clock or _Clock()
    pid_alive = pid_alive or _pid_alive
    deadline = clock.now() + seconds
    while True:
        jobs = [get(job_id, pid_alive=pid_alive) for job_id in ids]
        if all(job.state != "running" for job in jobs) or clock.now() >= deadline:
            return jobs
        clock.sleep(1)


def run_job(job_id, *, run=None, clock=None, tmpdir=None) -> None:
    clock = clock or _Clock()
    tmpdir = tmpdir or tempfile.mkdtemp
    job = _load(job_id)
    job.pid = os.getpid()
    _save(job)
    settings = load_settings()
    created = None
    t0 = clock.now()
    state = "failed"
    answer = ""
    try:
        if job.folder:
            folder = Path(job.folder)
        else:
            folder = Path(tmpdir())
            folder.mkdir(parents=True, exist_ok=True)
            created = folder
        prompt = job.question + PROMPT_TAIL
        argv = connector_agents.command(job.agent, folder)
        answer_file = None
        try:
            from types import SimpleNamespace
            from whyline.agents import runner as agent_runner

            adapter = agent_runner._adapter(SimpleNamespace(root=folder), job.agent)
            if adapter is not None and adapter.uses_output_file:
                answer_file = _jobs_dir() / f"{job.id}.answer.txt"
                argv = [*argv, "-o", str(answer_file)]
        except Exception:
            answer_file = None
        timeout_seconds = settings.ask_minutes * 60
        log_path = _jobs_dir() / f"{job.id}.log"
        timed_out = False
        error: BaseException | None = None
        code: int | None = 0
        output = ""
        stderr = ""
        try:
            if run is not None:
                result = run(
                    argv,
                    prompt,
                    cwd=folder,
                    log_path=log_path,
                    timeout_seconds=timeout_seconds,
                    capture=True,
                    echo=False,
                    agent_name=job.agent,
                    env={"GIT_OPTIONAL_LOCKS": "0", "WHYLINE_CONNECTOR_CHILD": "1"},
                )
                code, output, stderr = _result_fields(result)
            else:
                proc = subprocess.Popen(
                    [*argv, prompt],
                    cwd=str(folder),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env={**os.environ, "GIT_OPTIONAL_LOCKS": "0", "WHYLINE_CONNECTOR_CHILD": "1"},
                    **_group(),
                )
                timed_out, output, stderr, code = _wait_piped(
                    proc, clock, timeout_seconds
                )
        except Exception as exc:
            if _is_timeout(exc):
                timed_out = True
            else:
                error = exc
        if timed_out:
            state = "stopped"
            answer = f"stopped: no answer in {settings.ask_minutes} minutes"
        elif error is not None or code not in (0, None) or not (output or "").strip():
            state = "failed"
            answer = f"{job.agent} could not answer: {_first_line(stderr, output, error)}"
        else:
            text = ask.extract(folder, job.agent, output, answer_file).strip()
            if not text:
                state = "failed"
                answer = f"{job.agent} could not answer: {_first_line(stderr, output, error)}"
            else:
                state = "done"
                answer = text
    except Exception as exc:
        if _is_timeout(exc):
            state = "stopped"
            answer = f"stopped: no answer in {settings.ask_minutes} minutes"
        else:
            state = "failed"
            answer = f"{job.agent} could not answer: {_first_line(exc)}"
    finally:
        job.seconds = max(0, int(round(clock.now() - t0)))
        job.state = state
        job.answer = answer
        _save(job)
        _append_log(job)
        if created is not None:
            shutil.rmtree(created, ignore_errors=True)
