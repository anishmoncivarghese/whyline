"""Which agents answer a research job, and one read-only turn with each.

``<home>/agents.json`` holds ``main``, ``backup`` and ``search`` (CLI name to
whether it could reach the web when probed)."""
from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

from whyline.agents import capabilities
from whyline.research import jobs

PROBE_PROMPT = (
    "Search the web for the home page of the Python programming language and reply "
    "with its https:// address on one line. Do not change anything."
)
PROBE_SECONDS = 180
_ENV = {"GIT_OPTIONAL_LOCKS": "0"}


class TurnFailed(Exception):
    """One agent turn did not produce an answer; the message says why."""


def _path() -> Path:
    return jobs.home() / "agents.json"


def _read() -> dict:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(data: dict) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _assistant_pair() -> tuple[str | None, str | None]:
    from whyline.ideas import assistant, store

    try:
        conn = store.connect()
    except Exception:
        return None, None
    try:
        return assistant.selected(conn)
    except Exception:
        return None, None
    finally:
        conn.close()


def order() -> list[str]:
    data = _read()
    names = [data.get(key) for key in ("main", "backup")]
    names = [n for n in names if isinstance(n, str) and n.strip()]
    if not names:
        names = [n for n in _assistant_pair() if n]
    out: list[str] = []
    for name in names:
        name = name.strip()
        if name not in out and capabilities.can_run_unattended(name):
            out.append(name)
    return out


def _limited(name: str, job_dir: Path, text: str, command: list[str]) -> bool:
    from whyline.agents import runner
    from whyline_relay import agents as relay_agents, failover

    try:
        adapter = runner._adapter(SimpleNamespace(root=job_dir), name)
    except Exception:
        adapter = None
    if adapter is None:
        return relay_agents.rate_limited(text)
    return failover.rate_limited(adapter, text, command)


def turn(prompt: str, job_dir: Path, *, name: str, timeout_seconds: int,
         run_fn: Callable | None = None) -> str:
    from whyline.agents import runner
    from whyline.relaychat import ask

    job_dir = Path(job_dir)
    command = ask.command(job_dir, name)
    if command is None:
        raise TurnFailed(f"{name} has no verified read-only mode.")
    if run_fn is None:
        from whyline_relay import agents as relay_agents

        run_fn = relay_agents.run
    logs = job_dir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    stamp = len(list(logs.glob(f"{name}-*.log"))) + 1
    log_path = logs / f"{name}-{stamp:03d}.log"
    answer_file = None
    try:
        adapter = runner._adapter(SimpleNamespace(root=job_dir), name)
        if adapter is not None and adapter.uses_output_file:
            answer_file = logs / f"{name}-{stamp:03d}.answer.txt"
            command = [*command, "-o", str(answer_file)]
    except Exception:
        answer_file = None
    try:
        result = run_fn(command, prompt, cwd=job_dir, log_path=log_path,
                        timeout_seconds=timeout_seconds, capture=True, echo=False,
                        agent_name=name, env=_ENV)
    except Exception as error:  # AgentTimeout, AgentMissing, AgentCancelled, OSError
        raise TurnFailed(f"{name}: {str(error) or type(error).__name__}") from error
    raw = result.output or ""
    if _limited(name, job_dir, raw, command):
        raise TurnFailed(f"{name} reached its usage limit.")
    if result.exit_code != 0:
        raise TurnFailed(f"{name} exited with code {result.exit_code}.")
    if not raw.strip() or ask.cancelled_turn(name, raw):
        raise TurnFailed(f"{name} gave no answer.")
    text = ask.extract(job_dir, name, raw, answer_file).strip()
    if not text:
        raise TurnFailed(f"{name} gave no answer.")
    return text


def first(prompt: str, job_dir: Path, *, timeout_seconds: int,
          run_fn: Callable | None = None, names: list[str] | None = None) -> tuple[str, str]:
    """Try each agent in order. Returns (agent, answer) and records the agent in job.json."""
    job_dir = Path(job_dir)
    tried = order() if names is None else list(names)
    if not tried:
        raise TurnFailed("No agent is set for research that can run unattended.")
    reasons: list[str] = []
    for name in tried:
        try:
            answer = turn(prompt, job_dir, name=name, timeout_seconds=timeout_seconds,
                          run_fn=run_fn)
        except TurnFailed as error:
            reasons.append(str(error))
            continue
        _record(job_dir, name)
        return name, answer
    raise TurnFailed(" ".join(reasons))


def _record(job_dir: Path, name: str) -> None:
    try:
        job = jobs.load_dir(job_dir)
    except (OSError, ValueError, TypeError):
        return
    if name not in job.agents:
        job.agents.append(name)
        jobs.save(job)


def choose(main: str | None = None, backup: str | None = None) -> None:
    """Save the main and/or backup agent for research (a name of ``""`` clears it)."""
    data = _read()
    for key, name in (("main", main), ("backup", backup)):
        if name is not None:
            data[key] = name.strip()
    _write(data)


def can_search(cli: str) -> bool | None:
    value = _read().get("search")
    value = value.get(cli) if isinstance(value, dict) else None
    return value if isinstance(value, bool) else None


def probe(cli: str, *, run_fn: Callable | None = None) -> bool:
    with tempfile.TemporaryDirectory(prefix="whyline-probe-") as tmp:
        try:
            answer = turn(PROBE_PROMPT, Path(tmp), name=cli,
                          timeout_seconds=PROBE_SECONDS, run_fn=run_fn)
        except TurnFailed:
            return False  # no answer says nothing about search; leave it unsaved
    found = "https://" in answer
    data = _read()
    search = data.get("search") if isinstance(data.get("search"), dict) else {}
    search[cli] = found
    data["search"] = search
    _write(data)
    return found
