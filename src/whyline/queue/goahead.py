"""The go-ahead: one yes, for one version at one commit, before a queued release."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from whyline.queue import state, stages
from whyline.queue.state import Item, Queue, QueueError

ASK_KEY = "ask"
REMIND_AFTER = timedelta(hours=6)
SOURCES = ("console", "terminal", "telegram")


@dataclass
class Ask:
    version: str
    commit: str
    tasks: int
    commits: int
    ready_ok: bool
    text: str
    plan: str = ""
    hold: str = ""
    at: str = ""
    reminded: bool = False


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _head(root: Path) -> str:
    return stages._head(Path(root))


def _next_version(root: Path, cfg, item: Item, run) -> str:
    from whyline.release import version as release_version

    current = release_version.starting(root, cfg, run=run)
    return release_version.bump(current, item.bump or "patch")


def _count_tasks(root: Path, item: Item) -> int:
    from whyline_relay import plan as relay_plan

    try:
        return len(relay_plan.parse((Path(root) / item.plan).read_text(encoding="utf-8")))
    except (OSError, relay_plan.PlanError):
        return 0


def _stem(plan: str) -> str:
    name = Path(plan).name
    return name[: -len(".plan.md")] if name.endswith(".plan.md") else Path(name).stem


def prepare(root: Path | str, cfg, item: Item, *, ready: Callable, run: Callable) -> Ask:
    """Run the release's Ready check for the next version and describe what would ship."""
    from whyline.release import notes as release_notes

    root = Path(root)
    version = _next_version(root, cfg, item, run)
    items = ready(root, cfg, version)
    failing = next((entry for entry in items if not entry.ok), None)
    tasks = _count_tasks(root, item)
    commits = len(release_notes.commits_since_last_tag(root, run=run))
    repo = root.name
    if failing is None:
        text = (f"{repo}: {_stem(item.plan)} is ready to release as v{version}. "
                f"{tasks} tasks, {commits} commits. Checks passed.")
    else:
        text = f"{repo}: v{version} is not ready: {failing.text}"
    return Ask(version=version, commit=_head(root), tasks=tasks, commits=commits,
               ready_ok=failing is None, text=text, plan=item.plan,
               hold=failing.text if failing is not None else "")


def save_ask(root: Path | str, queue: Queue, ask: Ask, *, clock: Callable = _now) -> None:
    ask.at = clock().isoformat(timespec="seconds")
    queue.extra[ASK_KEY] = asdict(ask)
    state.save(root, queue)


def saved_ask(queue: Queue) -> Ask | None:
    data = queue.extra.get(ASK_KEY)
    if not isinstance(data, dict):
        return None
    try:
        return Ask(**{k: v for k, v in data.items() if k in Ask.__dataclass_fields__})
    except TypeError:
        return None


def give(root: Path | str, version: str, commit: str, *, by: str,
         cfg=None, item: Item | None = None, ready: Callable | None = None,
         run: Callable | None = None, clock: Callable = _now) -> str:
    """Accept a go-ahead only for the saved version and commit while HEAD is still there."""
    root = Path(root)
    if by not in SOURCES:
        raise QueueError(f"A go-ahead comes from {', '.join(SOURCES)}, not {by!r}.")
    queue = state.load(root)
    if queue is None:
        raise QueueError("There is no queue to give a go-ahead to.")
    ask = saved_ask(queue)
    head = _head(root)
    if ask is None:
        raise QueueError("The queue is not waiting for a go-ahead.")
    if version != ask.version or commit != ask.commit or head != ask.commit:
        if cfg is not None and ready is not None and run is not None:
            current = item or state.current(queue)
            if current is not None:
                save_ask(root, queue, prepare(root, cfg, current, ready=ready, run=run),
                         clock=clock)
        new = f"v{ask.version}" if head == ask.commit else f"commit {head[:7]}"
        old = f"v{version}" if version != ask.version else f"commit {commit[:7]}"
        raise QueueError(
            f"That go-ahead was for {old}; the queue is now at {new}. Check it again.")
    queue.go_ahead = {"version": version, "commit": commit, "plan": ask.plan,
                      "at": clock().isoformat(timespec="seconds"), "by": by}
    state.save(root, queue)
    state.log(root, f"Go-ahead for v{version} given by {by}")
    return f"Go-ahead recorded for v{version}."


def given(root: Path | str, item: Item) -> bool:
    queue = state.load(Path(root))
    if queue is None:
        return False
    saved = queue.go_ahead
    if not saved or saved.get("plan", item.plan) != item.plan:
        return False
    return bool(saved.get("commit")) and saved["commit"] == _head(Path(root))


def decline(root: Path | str) -> str:
    from whyline.queue import runner

    root = Path(root)
    queue = state.load(root)
    if queue is None:
        raise QueueError("There is no queue to hold.")
    ask = saved_ask(queue)
    item = state.current(queue)
    if item is None:
        raise QueueError("The queue has no plan left to run.")
    reason = f"You held the release of v{ask.version if ask else item.version}"
    runner._set_held(root, queue, item, reason, item.stage)
    return reason


def reminder_due(queue: Queue, *, clock: Callable = _now) -> bool:
    """True once, six hours after the Ask was saved; the flag is set on the queue in memory."""
    ask = saved_ask(queue)
    if ask is None or ask.reminded or not ask.at:
        return False
    try:
        saved_at = datetime.fromisoformat(ask.at)
    except ValueError:
        return False
    if clock() - saved_at < REMIND_AFTER:
        return False
    queue.extra[ASK_KEY]["reminded"] = True
    return True


def stage(root: Path | str, cfg, item: Item, *, ready: Callable, run: Callable,
          clock: Callable = _now):
    """The go-ahead stage: ``None`` while waiting, an Outcome once given or on a failed check."""
    root = Path(root)
    if given(root, item):
        return stages.Outcome(True)
    queue = state.load(root)
    ask = saved_ask(queue) if queue is not None else None
    if ask is None or ask.commit != _head(root) or ask.plan != item.plan:
        ask = prepare(root, cfg, item, ready=ready, run=run)
        if not ask.ready_ok:
            return stages.Outcome(False, hold=ask.hold)
        queue = state.load(root)
        current = state.current(queue)
        current.state = "waiting-for-you"
        save_ask(root, queue, ask, clock=clock)
        return None
    return None


def release_refused(root: Path | str, queue: Queue, item: Item):
    """An Outcome holding the release when a go-ahead is asked for and not given, else None."""
    from whyline.queue import edit

    if edit.asks(queue, item) and not given(root, item):
        return stages.Outcome(False, hold="The release needs your go-ahead for this commit")
    return None
