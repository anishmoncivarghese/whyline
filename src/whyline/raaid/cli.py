"""`whyline raaid`: GitHub as a source, the weekly fix run, and what to do with a fix that is ready."""
from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

from whyline.agents.definitions import DAYS
from whyline.raaid import changes, fixrun, github
from whyline.raaid import settings as raaid_settings

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2

_BY = "cli"


_HELP = (
    "Tick items with Fix it, then a weekly run (or `fix now`) writes a plan, "
    "fixes them in a worktree, and waits for your Approve. `github import` "
    "brings open GitHub issues into the log. Nothing is pushed until you "
    "Approve; merging stays with Who merges. Whyline never writes to GitHub "
    "issues."
)


def add_parser(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser(
        "raaid", help="RAAID sources and the weekly fix run", description=_HELP)
    sub = parser.add_subparsers(dest="raaid_command", required=True)

    gh = sub.add_parser("github", help="Import open GitHub issues into the RAAID log")
    gh_sub = gh.add_subparsers(dest="raaid_github_command", required=True)
    for name, text in (("on", "Import on a schedule"), ("off", "Stop importing on a schedule")):
        one = gh_sub.add_parser(name, help=text)
        _when_flags(one)
        one.add_argument("--label", action="append", default=None, metavar="L",
                         help="Only import issues with this label. Repeat to add more.")
    gh_sub.add_parser("import", help="Import the open issues now")

    fixing = sub.add_parser("fixing", help="Turn the scheduled fix run on or off")
    fixing_sub = fixing.add_subparsers(dest="raaid_fixing_command", required=True)
    for name, text in (("on", "Run on a schedule"), ("off", "Stop the scheduled run")):
        one = fixing_sub.add_parser(name, help=text)
        _when_flags(one)
        one.add_argument("--max-items", type=int, default=None, metavar="N",
                         help="Most items one run takes (1 to 10)")

    fix = sub.add_parser("fix", help="Start, look at and settle a fix run")
    fix_sub = fix.add_subparsers(dest="raaid_fix_command", required=True,
                                 metavar="now|status|approve|changes|discard")
    fix_sub.add_parser("now", help="Start a fix run now, in the background")
    fix_sub.add_parser("status", help="Where the fix run is")
    approve = fix_sub.add_parser("approve", help="Push the fix and open its pull request")
    approve.add_argument("sha", help="The commit you reviewed (see `fix status`)")
    approve.add_argument("--yes", action="store_true", help="Do not ask")
    changes_p = fix_sub.add_parser("changes", help="Ask for changes to the fix")
    changes_p.add_argument("feedback", help="What to change, as one argument")
    discard = fix_sub.add_parser("discard", help="Throw the fix away")
    discard.add_argument("--yes", action="store_true", help="Do not ask")
    hidden = fix_sub.add_parser("_run")  # no help=, so --help does not list it
    hidden.add_argument("--repo", required=True, metavar="PATH")


def _when_flags(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--daily", action="store_true", help="Every day")
    group.add_argument("--weekly", metavar="DAYS",
                       help=f"On these days, comma separated ({', '.join(DAYS)})")
    parser.add_argument("--at", metavar="HH:MM", default=None, help="24-hour time, like 09:00")


def run(args: argparse.Namespace) -> int:
    command = getattr(args, "raaid_command", None)
    if command == "github":
        sub = getattr(args, "raaid_github_command", None)
        if sub == "import":
            return cmd_github_import(args)
        return cmd_github_toggle(args)
    if command == "fixing":
        return cmd_fixing(args)
    if command == "fix":
        handler = _FIX.get(getattr(args, "raaid_fix_command", None) or "")
        if handler is not None:
            return handler(args)
    print("usage: whyline raaid github|fixing|fix", file=sys.stderr)
    return EXIT_USAGE


# ---- helpers ---------------------------------------------------------------------------


def _root(args: argparse.Namespace | None = None) -> Path | None:
    from whyline import paths

    root = paths.find_repo_root()
    if root is None:
        print("Run this inside a git repository.", file=sys.stderr)
    return root


def _schedule_changes(args: argparse.Namespace) -> dict:
    """The schedule fields the flags ask for; a flag left out changes nothing."""
    found: dict = {}
    if getattr(args, "daily", False):
        found["schedule"] = "daily"
    elif getattr(args, "weekly", None) is not None:
        days = tuple(d.strip().lower() for d in args.weekly.split(",") if d.strip())
        found["schedule"], found["days"] = "weekly", days
    if getattr(args, "at", None) is not None:
        found["at"] = args.at
    return found


def _save(root: Path, settings) -> bool:
    try:
        raaid_settings.save(root, settings)
    except raaid_settings.SettingsError as exc:
        print(str(exc), file=sys.stderr)
        return False
    return True


def _load(root: Path):
    try:
        return raaid_settings.load(root)
    except raaid_settings.SettingsError as exc:
        print(str(exc), file=sys.stderr)
        return None


def _sure(question: str, assume_yes: bool) -> bool:
    """Ask in a terminal; with no terminal only --yes goes ahead."""
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        print(f"{question} Not asked: there is no terminal. Pass --yes to go ahead.", file=sys.stderr)
        return False
    try:
        answer = input(f"{question} [y/N] ").strip().lower()
    except EOFError:
        return False
    return answer in ("y", "yes")


def _describe(section) -> str:
    when = "daily" if section.schedule == "daily" else f"weekly on {','.join(section.days)}"
    return f"{when} at {section.at}"


# ---- sources ---------------------------------------------------------------------------


def cmd_github_toggle(args: argparse.Namespace) -> int:
    root = _root(args)
    if root is None:
        return EXIT_ERROR
    settings = _load(root)
    if settings is None:
        return EXIT_ERROR
    section = replace(settings.github, on=args.raaid_github_command == "on", **_schedule_changes(args))
    if args.label is not None:
        section = replace(section, labels=tuple(args.label))
    if not _save(root, replace(settings, github=section)):
        return EXIT_ERROR
    if section.on:
        labels = f", labels {', '.join(section.labels)}" if section.labels else ""
        print(f"GitHub issues: on, {_describe(section)}{labels}")
    else:
        print("GitHub issues: off")
    return EXIT_OK


def cmd_github_import(args: argparse.Namespace) -> int:
    root = _root(args)
    if root is None:
        return EXIT_ERROR
    result = github.import_issues(root)
    print(f"Seen {result.seen}, added {result.added}")
    for problem in result.problems:
        print(f"Problem: {problem}", file=sys.stderr)
    return EXIT_ERROR if result.problems else EXIT_OK


# ---- fixing ----------------------------------------------------------------------------


def cmd_fixing(args: argparse.Namespace) -> int:
    root = _root(args)
    if root is None:
        return EXIT_ERROR
    settings = _load(root)
    if settings is None:
        return EXIT_ERROR
    turning_on = args.raaid_fixing_command == "on"
    if turning_on:
        ok, why = raaid_settings.fix_available(root)
        if not ok:
            print(why, file=sys.stderr)
            return EXIT_ERROR
    section = replace(settings.fix, on=turning_on, **_schedule_changes(args))
    if args.max_items is not None:
        section = replace(section, max_items=args.max_items)
    if not _save(root, replace(settings, fix=section)):
        return EXIT_ERROR
    if section.on:
        print(f"Fixing: on, {_describe(section)}, up to {section.max_items} items")
    else:
        print("Fixing: off")
    return EXIT_OK


# ---- the fix run -----------------------------------------------------------------------


def start_fix(root: Path | str, *, spawn=None) -> Path:
    """Start a fix run in the background and return the log it writes to. The console calls this too."""
    if spawn is None:
        from whyline.agents import tick

        spawn = tick.detached
    spawn([sys.executable, "-m", "whyline", "raaid", "fix", "_run", "--repo", str(root)])
    return fixrun.fix_dir(root) / "runs.log"


def cmd_fix_now(args: argparse.Namespace) -> int:
    root = _root(args)
    if root is None:
        return EXIT_ERROR
    log = start_fix(root)
    print(f"Fix run started. Its log is {log}")
    return EXIT_OK


def cmd_fix_status(args: argparse.Namespace) -> int:
    root = _root(args)
    if root is None:
        return EXIT_ERROR
    state = fixrun.load(root)
    if state is None:
        print("No fix run yet.")
        return EXIT_OK
    print(f"Stage: {state.stage}")
    print(f"Items: {', '.join(state.items) if state.items else '(none)'}")
    if state.plan:
        print(f"Plan: {state.plan}")
    if state.head_sha:
        print(f"Commit: {state.head_sha}")
    if state.reason:
        print(f"Reason: {state.reason}")
    if state.pr:
        print(f"Pull request: #{state.pr.get('number')} {state.pr.get('url', '')}".rstrip())
    return EXIT_OK


def cmd_fix_approve(args: argparse.Namespace) -> int:
    root = _root(args)
    if root is None:
        return EXIT_ERROR
    if not _sure(f"Push the fix at {args.sha} and open a pull request?", args.yes):
        return EXIT_ERROR
    result = changes.approve(root, args.sha, by=_BY)
    if result.state == "pushed":
        number, url = (result.pr or {}).get("number"), (result.pr or {}).get("url", "")
        print(f"Pushed. Pull request #{number} {url}".rstrip())
        return EXIT_OK
    print(f"{result.state}: {result.reason}", file=sys.stderr)
    if result.state == "needs approval again":
        state = fixrun.load(root)
        if state is not None and state.head_sha:
            print(f"Review it again, then approve {state.head_sha}", file=sys.stderr)
    return EXIT_ERROR


def cmd_fix_changes(args: argparse.Namespace) -> int:
    root = _root(args)
    if root is None:
        return EXIT_ERROR
    if not args.feedback.strip():
        print("Say what to change.", file=sys.stderr)
        return EXIT_USAGE
    state = changes.revise(root, args.feedback, by=_BY)
    if state.stage == "fix_ready" and not state.reason:
        print(f"Changed. Review it again, then approve {state.head_sha}")
        return EXIT_OK
    print(state.reason or f"The fix run is {state.stage}, not waiting for changes.", file=sys.stderr)
    return EXIT_ERROR


def cmd_fix_discard(args: argparse.Namespace) -> int:
    root = _root(args)
    if root is None:
        return EXIT_ERROR
    state = fixrun.load(root)
    if state is None or state.stage in fixrun._ENDED:
        print("Nothing to discard.", file=sys.stderr)
        return EXIT_ERROR
    if state.stage in fixrun._RUNNING:
        print("A fix run is still running; it cannot be discarded now.", file=sys.stderr)
        return EXIT_ERROR
    if not _sure(f"Throw away {state.plan or 'the fix'} and its branch?", args.yes):
        return EXIT_ERROR
    changes.discard(root, by=_BY)
    print("Discarded.")
    return EXIT_OK


def cmd_fix_run(args: argparse.Namespace) -> int:
    state = fixrun.run_once(Path(args.repo))
    detail = f": {state.reason}" if state.reason else ""
    print(f"Fix run {state.stage}{detail}")
    return EXIT_ERROR if state.stage == "failed" else EXIT_OK


_FIX = {
    "now": cmd_fix_now,
    "status": cmd_fix_status,
    "approve": cmd_fix_approve,
    "changes": cmd_fix_changes,
    "discard": cmd_fix_discard,
    "_run": cmd_fix_run,
}
