from __future__ import annotations

import subprocess
import sys
import time

import pytest

from whyline.sdlc import proc


def test_output_and_exit_code(tmp_path):
    done = proc.run([sys.executable, "-c", "import sys; print('hi'); print('no', file=sys.stderr); sys.exit(3)"],
                    cwd=tmp_path, timeout=30)
    assert (done.returncode, done.stdout.strip(), done.stderr.strip()) == (3, "hi", "no")


def test_timeout_ends_the_grandchild_too(tmp_path):
    beat = tmp_path / "beat"
    child = f"import time, pathlib\nwhile True:\n    pathlib.Path({str(beat)!r}).write_text(str(time.time()))\n    time.sleep(0.05)"
    parent = f"import subprocess, sys; print('started', flush=True); subprocess.run([sys.executable, '-c', {child!r}])"
    with pytest.raises(subprocess.TimeoutExpired):
        proc.run([sys.executable, "-c", parent], cwd=tmp_path, timeout=3)
    assert beat.is_file()
    time.sleep(0.3)
    last = beat.read_text()
    time.sleep(0.5)
    assert beat.read_text() == last
