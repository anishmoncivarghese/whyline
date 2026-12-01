"""Queue order, edits and warnings; every edit returns a changed copy."""

from __future__ import annotations

import copy
import re
from pathlib import Path

from whyline.queue.state import Item, Queue, QueueError

AFTERS = ("release", "carry-on")
BUMPS = ("patch", "minor", "major")
PUBLISHES = ("ask", "auto")
TOOL_NAME = "whyline"

_ORDER_NAME = re.compile(r"`(?:plans/)?([^`/|]+?)\.plan\.md`")
_RUNS_AFTER = re.compile(r"Runs after\s+`plans/([^`/]+?)\.plan\.md`")


def candidates(root: Path | str) -> list:
    """Plans in ``plans/`` itself (not ``plans/done/``) that still have unticked tasks."""
    from whyline.console.relay_ops import list_plans

    folder = (Path(root) / "plans").resolve()
    found = []
    for info in list_plans(Path(root)):
        if info.path.resolve().parent == folder and info.done < info.total:
            found.append(info)
    return found


def _runs_after(info) -> str:
    try:
        text = info.path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""
    match = _RUNS_AFTER.search(text)
    return match.group(1) if match else ""


def _run_order_names(root: Path | str) -> list[str]:
    try:
        text = (Path(root) / "plans" / "RUN-ORDER.md").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    names: list[str] = []
    for line in text.splitlines():
        if not line.lstrip().startswith("|"):
            continue
        match = _ORDER_NAME.search(line)
        if match:
            names.append(match.group(1).rsplit("/", 1)[-1])
    return names


def suggest_order(root: Path | str, plans: list) -> list[str]:
    by_name = {info.name: info for info in plans}
    ordered: list[str] = []
    for name in _run_order_names(root):
        if name in by_name and name not in ordered:
            ordered.append(name)
    rest = sorted(name for name in by_name if name not in ordered)
    after = {name: _runs_after(by_name[name]) for name in rest}
    placed = set(ordered)
    pending = list(rest)
    tail: list[str] = []
    while pending:
        for name in pending:
            other = after[name]
            if other not in by_name or other == name or other in placed:
                break
        else:
            return ordered + rest  # a cycle: by name
        pending.remove(name)
        placed.add(name)
        tail.append(name)
    return ordered + tail


def _copy(queue: Queue) -> Queue:
    new = copy.deepcopy(queue)
    new.notice = ""
    return new


def _find(queue: Queue, plan: str) -> int:
    for index, item in enumerate(queue.items):
        if item.plan == plan:
            return index
    raise QueueError(f"{plan} is not in the queue.")


def _editable(queue: Queue, plan: str) -> int:
    index = _find(queue, plan)
    state = queue.items[index].state
    if state != "waiting":
        raise QueueError(f"{plan} is {state}, so it can't be changed now.")
    return index


def _check(after: str | None, bump: str | None) -> None:
    if after is not None and after not in AFTERS:
        raise QueueError("After a plan can only be release or carry-on.")
    if bump is not None and bump not in BUMPS:
        raise QueueError("The version bump can only be patch, minor or major.")


def _last_release(queue: Queue) -> None:
    last = None
    for item in queue.items:
        if item.state not in ("done", "skipped"):
            last = item
    if last is not None and last.after != "release":
        last.after = "release"
        queue.notice = (
            f"{last.plan} is the last plan in the queue, so it releases when it finishes."
        )


def add(queue: Queue, plan: str, *, after: str, bump: str, ask: bool) -> Queue:
    _check(after, bump)
    if any(item.plan == plan for item in queue.items):
        raise QueueError(f"{plan} is already in the queue.")
    new = _copy(queue)
    new.items.append(Item(plan=plan, after=after, bump=bump, ask=ask))
    _last_release(new)
    return new


def remove(queue: Queue, plan: str) -> Queue:
    index = _editable(queue, plan)
    new = _copy(queue)
    del new.items[index]
    _last_release(new)
    return new


def move(queue: Queue, plan: str, position: int) -> Queue:
    index = _editable(queue, plan)
    floor = 0
    for i, item in enumerate(queue.items):
        if item.state != "waiting":
            floor = i + 1
    if position < floor:
        raise QueueError(f"{plan} can't go ahead of a plan that has already started.")
    position = min(position, len(queue.items) - 1)
    new = _copy(queue)
    new.items.insert(position, new.items.pop(index))
    _last_release(new)
    return new


def set_item(
    queue: Queue,
    plan: str,
    *,
    after: str | None = None,
    bump: str | None = None,
    ask: bool | None = None,
) -> Queue:
    index = _editable(queue, plan)
    _check(after, bump)
    new = _copy(queue)
    item = new.items[index]
    if after is not None:
        item.after = after
    if bump is not None:
        item.bump = bump
    if ask is not None:
        item.ask = ask
    _last_release(new)
    return new


def set_publish(queue: Queue, publish: str) -> Queue:
    if publish not in PUBLISHES:
        raise QueueError("Publish can only be ask or auto.")
    new = _copy(queue)
    new.publish = publish
    return new


def asks(queue: Queue, item: Item) -> bool:
    return queue.publish == "ask" or item.ask


def _project_name(root: Path | str) -> str:
    from whyline.release.targets.pypi import project_name

    return project_name(Path(root))


def warnings(root: Path | str, queue: Queue, *, release_cfg, security_settings) -> list[str]:
    out: list[str] = []
    unfinished = {info.name: info for info in candidates(root)}
    earlier: set[str] = set()
    for item in queue.items:
        name = Path(item.plan).name.removesuffix(".md").removesuffix(".plan")
        if item.state not in ("done", "skipped"):
            info = unfinished.get(name)
            other = _runs_after(info) if info is not None else ""
            if other and other in unfinished and other not in earlier:
                out.append(
                    f"{name} runs after {other}, which isn't finished "
                    "and isn't earlier in this queue."
                )
        if item.state != "skipped":
            earlier.add(name)
    targets = release_cfg.targets
    if not (targets.pypi or targets.npm or targets.docker or targets.homebrew or targets.custom):
        out.append("No publish target is set, so Release will only push and tag.")
    if all(
        getattr(security_settings, key) == "off" for key in ("secrets", "dependencies", "contents")
    ):
        out.append("The security check is off.")
    if not security_settings.pre_commit:
        out.append("Secrets are only checked at release.")
    if _project_name(root) == TOOL_NAME and not release_cfg.after:
        out.append("Nothing upgrades the installed tool after a release.")
    return out


def releases(queue: Queue) -> int:
    return sum(1 for item in queue.items if item.state != "done" and item.after == "release")
