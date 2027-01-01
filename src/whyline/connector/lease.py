"""OS-owned worker leases: released on exit, unlike PID or heartbeat guesses."""
from __future__ import annotations

from contextlib import contextmanager
import time
from pathlib import Path

from whyline import filelock


@contextmanager
def claim(path: Path):
    """Hold a nonblocking advisory lock, yielding False when already owned.

    Never unlink lease files: replacing a locked inode would permit two owners.
    The OS releases the lock on crashes and PID reuse cannot keep it alive.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        acquired = filelock.lock(handle, blocking=False)
        try:
            yield acquired
        finally:
            if acquired:
                filelock.unlock(handle)


def held(path: Path) -> bool:
    with claim(path) as acquired:
        return not acquired


@contextmanager
def locked(path: Path, timeout: float = 10):
    """Wait for an OS-owned lock without deleting a slow live owner's file."""
    deadline = time.monotonic() + timeout
    while True:
        with claim(path) as acquired:
            if acquired:
                yield
                return
        if time.monotonic() >= deadline:
            raise TimeoutError("Another connector operation is still updating its state; try again")
        time.sleep(0.05)
