"""`whyline queue`: set up, start and steer a run of plans, one after another.

Exit codes: 0 on success, 1 for a refusal (the sentence goes to stderr). ``run`` and
``stage`` are used by the runner and are hidden from help; ``stage`` answers the
runner with 0 (done), 3 (still waiting) or 1 (hold; the last stdout line is the reason).
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

from whyline.queue import edit, goahead, runner, stages, state
from whyline.queue.state import Item, Queue, QueueError

EXIT_OK = 0
EXIT_ERROR = 1

_COMMANDS = ("list", "add", "remove", "move", "set", "publish", "start", "status",
             "hold", "resume", "skip", "stop", "go-ahead", "run", "stage")
_HIDDEN = ("run", "stage")


def add_parser(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser(
        "queue", help="Run several plans one after another",
        description="Choose plans, put them in order and let them run one after another.")
    sub = parser.add_subparsers(dest="queue_command", metavar="command")

    def make(name: str, help_text: str) -> argparse.ArgumentParser:
        if name in _HIDDEN:  # no help= keeps it out of the listing
            return sub.add_parser(name, description=help_text)
        return sub.add_parser(name, help=help_text, description=help_text)

    make("list", "Show the plans that can be queued, in suggested order")
    one = make("add", "Add a plan to the queue")
    one.add_argument("plan")
    one.add_argument("--after", default="release", help="release (default) or carry-on")
    one.add_argument("--bump", default="patch", help="patch (default) or minor")
    one.add_argument("--ask", action="store_true", help="Ask before this plan's release")
    make("remove", "Take a plan out of the queue").add_argument("plan")
    two = make("move", "Move a plan to a position (1 is first)")
    two.add_argument("plan")
    two.add_argument("position", type=int)
    three = make("set", "Change how a queued plan finishes")
    three.add_argument("plan")
    three.add_argument("--after", default=None, help="release or carry-on")
    three.add_argument("--bump", default=None, help="patch or minor")
    three.add_argument("--ask", action=argparse.BooleanOptionalAction, default=None,
                       help="Ask (or --no-ask) before this plan's release")
    make("publish", "Ask before every release, or publish by itself").add_argument(
        "mode", help="ask or auto")
    four = make("start", "Start running the queue")
    four.add_argument("--publish", default=None, help="ask or auto")
    four.add_argument("--yes", action="store_true", help="Do not ask before publishing by itself")
    make("status", "Show where the queue is")
    five = make("hold", "Hold the queue")
    five.add_argument("--after-current", action="store_true",
                      help="Let the current plan finish first")
    make("resume", "Carry on after a hold")
    make("skip", "Skip the current plan")
    make("stop", "Stop the queue")
    six = make("go-ahead", "Give the go-ahead for the release that is waiting")
    six.add_argument("--yes", action="store_true", help="Do not ask")
    make("run", "Run the queue in this process (used by the runner)")
    make("stage", "Run one stage (used by the runner)").add_argument("name")


def run(args: argparse.Namespace) -> int:
    command = getattr(args, "queue_command", None)
    if command not in _COMMANDS:
        print("usage: whyline queue {" + ",".join(c for c in _COMMANDS if c not in _HIDDEN)
              + "}", file=sys.stderr)
        return EXIT_ERROR
    handler = _HANDLERS[command]
    try:
        return handler(args)
    except QueueError as exc:
        return _refuse(str(exc))
    except Exception as exc:  # noqa: BLE001 - config errors print one line
        from whyline.release.config import ConfigError

        if isinstance(exc, ConfigError):
            return _refuse(str(exc))
        raise


def _refuse(text: str) -> int:
    print(text, file=sys.stderr)
    return EXIT_ERROR


def _root() -> Path:
    from whyline import paths

    root = paths.find_repo_root()
    if root is None:
        raise QueueError("This is not inside a repository.")
    return Path(root)


def _ask_yes(question: str) -> bool:
    try:
        return input(question + " ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def _stem(plan: str) -> str:
    name = Path(plan).name
    return name[: -len(".plan.md")] if name.endswith(".plan.md") else Path(name).stem


def _plan_path(root: Path, info) -> str:
    try:
        return info.path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return f"plans/{info.path.name}"


def _resolve(root: Path, name: str, queue: Queue | None) -> str:
    """The plan a name means: a candidate or a queued item, never anything else."""
    wanted = name
    if "/" in name or "\\" in name:
        path = Path(name)
        full = (path if path.is_absolute() else root / path).resolve()
        if full.parent != (root / "plans").resolve():
            raise QueueError(f"{name} is not in plans/, so it can't be queued.")
        wanted = full.name
    stem = wanted.removesuffix(".md").removesuffix(".plan")
    for item in (queue.items if queue is not None else []):
        if _stem(item.plan) == stem:
            return item.plan
    for info in edit.candidates(root):
        if info.name == stem:
            return _plan_path(root, info)
    raise QueueError(f"{name} is not a plan with tasks left in plans/, or in the queue.")


def _load_for_edit(root: Path) -> Queue | None:
    queue = state.load(root)
    if queue is not None and queue.finished:
        return None  # a finished queue is over; the next edit starts a new one
    return queue


def _saved(root: Path, new: Queue, message: str) -> int:
    state.save(root, new)
    print(message)
    notice = getattr(new, "notice", "")
    if notice:
        print(notice)
    return EXIT_OK


# --- setting up ---------------------------------------------------------------------


def _list(args) -> int:
    root = _root()
    found = edit.candidates(root)
    if not found:
        print("No plans with tasks left.")
        return EXIT_OK
    by_name = {info.name: info for info in found}
    for number, name in enumerate(edit.suggest_order(root, found), 1):
        info = by_name[name]
        print(f"{number}. {name}  {info.done} of {info.total} tasks")
    return EXIT_OK


def _add(args) -> int:
    root = _root()
    queue = _load_for_edit(root) or Queue()
    plan = _resolve(root, args.plan, None)
    new = edit.add(queue, plan, after=args.after, bump=args.bump, ask=args.ask)
    return _saved(root, new, f"Added {_stem(plan)}.")


def _remove(args) -> int:
    root = _root()
    queue = _load_for_edit(root)
    plan = _resolve(root, args.plan, queue)
    new = edit.remove(queue or Queue(), plan)
    return _saved(root, new, f"Removed {_stem(plan)}.")


def _move(args) -> int:
    root = _root()
    queue = _load_for_edit(root)
    plan = _resolve(root, args.plan, queue)
    if args.position < 1:
        raise QueueError("A position starts at 1.")
    new = edit.move(queue or Queue(), plan, args.position - 1)
    return _saved(root, new, f"Moved {_stem(plan)} to position {args.position}.")


def _set(args) -> int:
    root = _root()
    queue = _load_for_edit(root)
    plan = _resolve(root, args.plan, queue)
    new = edit.set_item(queue or Queue(), plan, after=args.after, bump=args.bump, ask=args.ask)
    return _saved(root, new, f"Changed {_stem(plan)}.")


def _publish(args) -> int:
    root = _root()
    new = edit.set_publish(_load_for_edit(root) or Queue(), args.mode)
    return _saved(root, new, f"Publishing: {new.publish}.")


# --- starting -----------------------------------------------------------------------


def _start_refusal(root: Path, cfg, queue: Queue, run) -> str | None:
    from whyline.release import ready as release_ready
    from whyline.release import state as release_state
    from whyline_relay import running

    if state.running(root):
        return "A queue is already running. Hold or stop it first."
    if release_state.load(root) is not None:
        return "A release is running or stopped. Finish it first."
    if running.live(root) is not None:
        return "A relay is running. Wait for it to finish or pause it first."
    clean = release_ready._clean(root, cfg, "", run)
    if not clean.ok:
        return f"{clean.text}. {clean.fix}."
    for check in (release_ready._gh_auth, release_ready._origin):
        item = check(root, cfg, "", run)
        if not item.ok:
            return f"{item.text}. {item.fix}."
    return None


def _spawn_runner(root: Path) -> None:
    log = state.queue_dir(root) / "queue.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    argv = [sys.executable, "-m", "whyline", "queue", "run"]
    options: dict = {"cwd": root, "stdin": subprocess.DEVNULL}
    if os.name == "nt":
        options["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    else:
        options["start_new_session"] = True
    with log.open("ab") as handle:
        subprocess.Popen(argv, stdout=handle, stderr=handle, **options)


def start_queue(root: Path | str, *, publish: str | None = None, yes: bool = False,
                confirm=None, run=None, spawn=None, say=print) -> None:
    """Check, warn, ask when publishing by itself, and start the runner detached.

    Raises ``QueueError`` with the reason on a refusal. The console calls this too.
    """
    from whyline.release import config as release_config
    from whyline.release import ready as release_ready

    root = Path(root)
    queue = state.load(root)
    if queue is None or queue.finished or not queue.items:
        raise QueueError("The queue is empty. Add a plan first.")
    cfg = release_config.load(root)
    refusal = _start_refusal(root, cfg, queue, run or release_ready.default_run)
    if refusal is not None:
        raise QueueError(refusal)
    if publish is not None:
        queue = edit.set_publish(queue, publish)
    for line in edit.warnings(root, queue, release_cfg=cfg, security_settings=cfg.security):
        say(f"Warning: {line}")
    if queue.publish == "auto":
        count = edit.releases(queue)
        question = (f"This queue will publish {count} releases without asking. "
                    "Each one can't be undone. Start? [y/N]")
        if not yes and not (confirm or _ask_yes)(question):
            raise QueueError("The queue was not started.")
    state.save(root, queue)
    (spawn or _spawn_runner)(root)
    say(f"The queue is running: {len(queue.items)} plans, {edit.releases(queue)} releases.")


def _start(args) -> int:
    start_queue(_root(), publish=args.publish, yes=args.yes)
    return EXIT_OK


# --- while it runs ------------------------------------------------------------------


def _detail(item: Item) -> str:
    if item.state == "held":
        return item.hold_reason
    if item.state in ("running", "releasing", "waiting-for-you"):
        return item.stage
    if item.state == "done":
        return f"v{item.version}" if item.version else ""
    if item.state == "waiting":
        return f"release ({item.bump})" if item.after == "release" else "carry on"
    return ""


def status_lines(queue: Queue) -> list[str]:
    lines = [f"{number}. {_stem(item.plan)}  {item.state}  {_detail(item)}".rstrip()
             for number, item in enumerate(queue.items, 1)]
    current = state.current(queue)
    ask = goahead.saved_ask(queue)
    if current is not None and current.state == "held":
        lines.append(f"Held: {current.hold_reason}")
    elif current is not None and current.state == "waiting-for-you" and ask is not None:
        lines.append(ask.text)
    return lines


def _status(args) -> int:
    queue = state.load(_root())
    if queue is None or not queue.items:
        print("There is no queue.")
        return EXIT_OK
    for line in status_lines(queue):
        print(line)
    return EXIT_OK


def _hold(args) -> int:
    print(runner.hold(_root(), after_current=args.after_current))
    return EXIT_OK


def _resume(args) -> int:
    print(runner.resume(_root()))
    return EXIT_OK


def _skip(args) -> int:
    print(runner.skip(_root()))
    return EXIT_OK


def _stop(args) -> int:
    print(runner.stop(_root()))
    return EXIT_OK


def _ready_fn(root: Path):
    from whyline.release import ready as release_ready

    return lambda r, cfg, version: release_ready.check(r, cfg, version)


def _go_ahead(args) -> int:
    from whyline.release import config as release_config
    from whyline.release import ready as release_ready

    root = _root()
    queue = state.load(root)
    ask = goahead.saved_ask(queue) if queue is not None else None
    if ask is None:
        raise QueueError("The queue is not waiting for a go-ahead.")
    print(ask.text)
    if not args.yes and not _ask_yes(f"Release v{ask.version}? This can't be undone. [y/N]"):
        raise QueueError("No go-ahead was given.")
    print(goahead.give(root, ask.version, ask.commit, by="terminal",
                       cfg=release_config.load(root), item=state.current(queue),
                       ready=_ready_fn(root), run=release_ready.default_run))
    return EXIT_OK


# --- used by the runner -------------------------------------------------------------


def _run(args) -> int:
    runner.run(_root(), sleep=time.sleep)
    return EXIT_OK


def _answer(outcome) -> int:
    if outcome.ok:
        print(outcome.detail)
        return EXIT_OK
    print(outcome.hold)
    return EXIT_ERROR


def run_stage(root: Path | str, name: str, *, run=None, fetch=None) -> int:
    from whyline.release import config as release_config
    from whyline.release import ready as release_ready

    root = Path(root)
    queue = state.load(root)
    item = state.current(queue) if queue is not None else None
    if item is None:
        raise QueueError("The queue has no plan left to run.")
    cfg = release_config.load(root)
    run = run or release_ready.default_run
    fetch = fetch or release_ready.default_fetch
    if name == runner.BRING_IN:
        return _answer(stages.bring_in(root, cfg, item, run=run, fetch=fetch))
    if name == runner.RELAY:
        if item.base_commit:
            outcome = stages.relay_outcome(root, item)
        else:
            outcome = stages.start_relay(root, item)
            state.save(root, queue)
            if outcome.ok:
                outcome = None  # launched: the runner waits for it to finish
        return runner.EXIT_WAIT if outcome is None else _answer(outcome)
    if name == runner.GO_AHEAD:
        outcome = goahead.stage(root, cfg, item, ready=_ready_fn(root), run=run)
        return runner.EXIT_WAIT if outcome is None else _answer(outcome)
    if name == runner.RELEASE:
        outcome = stages.release(root, cfg, item)
        state.save(root, queue)  # the version is kept even on a hold
        return _answer(outcome)
    if name == runner.INSTALL_CHECK:
        from whyline.queue import installcheck

        return _answer(installcheck.run(root, cfg, item.version))
    raise QueueError(f"There is no stage called {name}.")


def _stage(args) -> int:
    return run_stage(_root(), args.name)


_HANDLERS = {
    "list": _list, "add": _add, "remove": _remove, "move": _move, "set": _set,
    "publish": _publish, "start": _start, "status": _status, "hold": _hold,
    "resume": _resume, "skip": _skip, "stop": _stop, "go-ahead": _go_ahead,
    "run": _run, "stage": _stage,
}
