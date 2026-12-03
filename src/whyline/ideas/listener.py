"""The always-on Telegram listener behind ``whyline idea listen``.

launchd keeps this process running (``com.whyline.listen``). It long-polls
Telegram through the same loop the scheduler tick uses, but the quiet window
never ends it. When the loop returns because Telegram failed, the process
waits before exiting so launchd's restarts are slow, not a tight loop.
"""

from __future__ import annotations

import time

from whyline.ideas import worker

ERROR_WAIT_SECONDS = 30


def run(*, sleeper=time.sleep, **kwargs) -> None:
    """Listen until the loop ends. ``kwargs`` pass through to ``run_once``."""
    from whyline.ideas import telegram_in

    worker.run_once(forever=True, **kwargs)
    if worker.read_kv(telegram_in.LAST_ERROR_KEY):
        sleeper(ERROR_WAIT_SECONDS)
