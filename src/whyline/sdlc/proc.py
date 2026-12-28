"""Run a command with a time limit, ending everything it started when time is up."""
from __future__ import annotations

import subprocess
from pathlib import Path


def run(argv: list[str], *, cwd: Path, timeout: float, **_ignored) -> subprocess.CompletedProcess:
    """Like `subprocess.run` with captured text, but a timeout ends the child's children too.

    `uv run pytest` and a demo that starts a server both leave a process behind when
    only the first one is ended.
    """
    from whyline.raaid import fix

    proc = subprocess.Popen(
        [str(arg) for arg in argv], cwd=str(cwd), stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", **fix._group(),
    )
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        fix._kill(proc, subprocess.run)
        try:
            out, err = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            out = err = ""
        raise subprocess.TimeoutExpired(argv, timeout, output=out, stderr=err) from None
    except BaseException:
        fix._kill(proc, subprocess.run)
        raise
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)
