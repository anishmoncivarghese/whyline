"""`whyline research`: start, follow and ask about research jobs."""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import threading
import time

from whyline.research import agents, followup, jobs, plan as research_plan, run

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2

VERBS = ("list", "show", "plan", "cancel", "ask", "agents", "check-search", "_run")
CANCEL_WAIT_SECONDS = 15
_FINISHED = ("done", "failed", "cancelled")

USAGE = (
    'usage: whyline research "<question>" [--depth quick|standard|deep] [--pack NAME] '
    "[--plan-first] [--wait]\n"
    '       whyline research list | show ID | plan ID --question "<line>" ... | cancel ID '
    '| ask ID "<question>"\n'
    "       whyline research agents [--main NAME] [--backup NAME] | check-search [NAME]"
)


def add_parser(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser(
        "research",
        help="Research a question from the web and your knowledge packs",
        description="Research a question and write a report with checked quotes. "
        "Quote the question; a question that is only a verb word (list, show, "
        "plan, cancel, ask, agents, check-search) is read as that command.",
        usage=USAGE,
    )
    parser.add_argument("words", nargs="*", help="The question, or a command and its arguments")
    parser.add_argument("--depth", choices=jobs.DEPTHS, default="standard")
    parser.add_argument("--pack", action="append", default=[], metavar="NAME",
                        help="Knowledge pack to read (repeatable)")
    parser.add_argument("--plan-first", action="store_true",
                        help="Stop at the plan so you can edit it")
    parser.add_argument("--wait", action="store_true", help="Stay and print the report")
    parser.add_argument("--question", action="append", dest="lines", default=[], metavar="LINE",
                        help="With `plan`: one sub-question (repeatable)")
    parser.add_argument("--main", default=None, help="With `agents`: the main agent")
    parser.add_argument("--backup", default=None, help="With `agents`: the backup agent")


def _err(text: str) -> int:
    print(text, file=sys.stderr)
    return EXIT_ERROR


def _load(job_id: str):
    try:
        return jobs.load(job_id)
    except KeyError:
        print(f"No research job {job_id}.", file=sys.stderr)
        return None


# -- the detached child -------------------------------------------------------


def child_command(job_id: str) -> list[str]:
    return [sys.executable, "-m", "whyline", "research", "_run", job_id]


def start(job_id: str) -> None:
    """Run the job in a detached child, so the terminal and the console can close."""
    options: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                     "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        options["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
    subprocess.Popen(child_command(job_id), **options)


def _set_pid(job_id: str, pid: int) -> None:
    try:
        job = jobs.load(job_id)
    except KeyError:
        return
    job.pid = pid
    jobs.save(job)


def _run_child(job_id: str) -> int:
    event = threading.Event()
    if os.name != "nt":
        signal.signal(signal.SIGTERM, lambda _sig, _frame: event.set())
    if _load(job_id) is None:
        return EXIT_ERROR
    _set_pid(job_id, os.getpid())
    try:
        run.run(job_id, cancel_event=event)
    finally:
        _set_pid(job_id, 0)
    return EXIT_OK


def cancel(job_id: str) -> str:
    """Stop a job. Returns a line saying what happened."""
    job = jobs.load(job_id)
    if job.state in _FINISHED:
        return f"That job is already {job.state}."
    signalled = False
    if job.pid and job.pid != os.getpid():
        try:
            os.kill(job.pid, signal.SIGTERM)
            signalled = True
        except OSError:
            signalled = False
    if signalled:
        deadline = time.monotonic() + CANCEL_WAIT_SECONDS
        while time.monotonic() < deadline:
            job = jobs.load(job_id)
            if job.state in _FINISHED:
                return f"Cancelled. The report so far is in {job.path / 'report.md'}."
            time.sleep(0.5)
    job = jobs.load(job_id)
    if job.state not in _FINISHED:
        job.state = "cancelled"
        job.pid = 0
        job.finished = job.finished or time.strftime("%Y-%m-%dT%H:%M:%S%z")
        jobs.save(job)
    return "Cancelled."


# -- commands -----------------------------------------------------------------


def _print_report(job: jobs.Job) -> None:
    path = job.path / "report.md"
    if path.is_file():
        print(path.read_text(encoding="utf-8"), end="")


def _start_new(args: argparse.Namespace, question: str) -> int:
    try:
        job = jobs.create(question, depth=args.depth, packs=args.pack,
                          review_plan=args.plan_first)
    except ValueError as error:
        return _err(str(error))
    print(f"Research {job.id} started.")
    if not args.wait:
        start(job.id)
        print(f"It runs on its own. Follow it with: whyline research show {job.id}")
        return EXIT_OK
    done = run.run(job.id, progress=lambda line: print(f"· {line}", file=sys.stderr))
    return _after_wait(done)


def _after_wait(job: jobs.Job) -> int:
    if job.state == "plan_review":
        _print_plan(job)
        print(f'Edit and start it with: whyline research plan {job.id} --question "<line>" ...')
        return EXIT_OK
    if job.state == "failed":
        return _err(f"Research failed: {job.error}")
    _print_report(job)
    return EXIT_OK


def _print_plan(job: jobs.Job) -> None:
    plan = research_plan.load(job)
    if plan is None:
        return
    print("Plan:")
    for line in plan.questions:
        print(f"  - {line}")


def _list() -> int:
    found = jobs.list()
    if not found:
        print("No research yet.")
    for job in found:
        print(f"{job.id}  {job.state:<11} {job.depth:<8} {job.question[:60]}")
    return EXIT_OK


def _show(job_id: str) -> int:
    job = _load(job_id)
    if job is None:
        return EXIT_ERROR
    print(f"{job.id}  {job.state}  {job.depth}  round {job.rounds}")
    print(job.question)
    if job.error:
        print(f"Error: {job.error}")
    if job.state == "plan_review":
        _print_plan(job)
    _print_report(job)
    return EXIT_OK


def _plan(args: argparse.Namespace, job_id: str) -> int:
    job = _load(job_id)
    if job is None:
        return EXIT_ERROR
    if job.state != "plan_review":
        return _err(f"That job is {job.state}, not waiting for a plan.")
    try:
        research_plan.edit(job, args.lines)
    except ValueError as error:
        return _err(str(error))
    start(job.id)
    print("Plan saved. The research runs on its own.")
    return EXIT_OK


def _ask(job_id: str, question: str) -> int:
    try:
        print(followup.ask(job_id, question))
    except KeyError:
        return _err(f"No research job {job_id}.")
    except (ValueError, agents.TurnFailed) as error:
        return _err(str(error))
    return EXIT_OK


def _agents(args: argparse.Namespace) -> int:
    from whyline.agents import capabilities

    if args.main is not None or args.backup is not None:
        for name in (args.main, args.backup):
            if name and not capabilities.can_run_unattended(name):
                return _err(f"{name} cannot run unattended here.")
        agents.choose(args.main, args.backup)
    order = agents.order()
    print("Research agents: " + (", ".join(order) if order else "none set"))
    return EXIT_OK


def _check_search(name: str | None) -> int:
    names = [name] if name else agents.order()
    if not names:
        return _err("No agent is set for research.")
    for cli in names:
        print(f"{cli}: {'yes' if agents.probe(cli) else 'no'}")
    return EXIT_OK


def run_command(args: argparse.Namespace) -> int:
    words = list(args.words)
    if not words:
        print(USAGE, file=sys.stderr)
        return EXIT_USAGE
    verb, rest = words[0], words[1:]
    if verb not in VERBS:
        return _start_new(args, " ".join(words))
    if verb == "list" and not rest:
        return _list()
    if verb in ("show", "cancel", "_run") and len(rest) == 1:
        if verb == "show":
            return _show(rest[0])
        if verb == "_run":
            return _run_child(rest[0])
        if _load(rest[0]) is None:
            return EXIT_ERROR
        print(cancel(rest[0]))
        return EXIT_OK
    if verb == "plan" and len(rest) == 1 and args.lines:
        return _plan(args, rest[0])
    if verb == "ask" and len(rest) >= 2:
        return _ask(rest[0], " ".join(rest[1:]))
    if verb == "agents" and not rest:
        return _agents(args)
    if verb == "check-search" and len(rest) <= 1:
        return _check_search(rest[0] if rest else None)
    print(USAGE, file=sys.stderr)
    return EXIT_USAGE
