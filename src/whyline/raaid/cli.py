"""`whyline raaid`: GitHub as a source, the weekly fix run, and what to do with a fix that is ready."""
from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

from whyline.agents.definitions import DAYS
from whyline.raaid import changes, collect as raaid_collect, export as raaid_export, fixrun, github
from whyline.raaid import settings as raaid_settings
from whyline.raaid import store as raaid_store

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

    lst = sub.add_parser("list", help="List RAAID items")
    lst.add_argument("--kind", default=None, metavar="K", help="Filter by kind")
    lst_status = lst.add_mutually_exclusive_group()
    lst_status.add_argument("--closed", action="store_true", help="Only closed items")
    lst_status.add_argument("--all", action="store_true", dest="all_items", help="Open and closed items")
    lst_status.add_argument("--to-fix", action="store_true", dest="to_fix", help="Only items ticked to fix")
    lst_scope = lst.add_mutually_exclusive_group()
    lst_scope.add_argument("--plan", default=None, metavar="PLAN", help="Filter by plan")
    lst_scope.add_argument("--set", default=None, dest="doc_set", metavar="SLUG", help="Filter by document set")

    show = sub.add_parser("show", help="Show one RAAID item and its history")
    show.add_argument("id", help="Item id (e.g. ISS-7)")

    add = sub.add_parser("add", help="Add a RAAID item")
    add.add_argument("kind", help="Item kind (risk, assumption, action, issue, dependency)")
    add.add_argument("title", help="Short title")
    add.add_argument("--detail", default="", help="Longer detail")
    add.add_argument("--severity", default=None, help="Severity (for risks and issues)")
    add.add_argument("--task", default=None, help="Related task id")
    add.add_argument("--set", default=None, dest="doc_set", help="Related document set slug")
    add.add_argument("--plan", default=None, dest="source_plan", help="Source plan path")
    add.add_argument("--by", default=None, help="Who raised the item")

    edit = sub.add_parser("edit", help="Edit a RAAID item")
    edit.add_argument("id", help="Item id")
    edit.add_argument("--title", default=None, help="New title")
    edit.add_argument("--detail", default=None, help="New detail")
    edit.add_argument("--severity", default=None, help="New severity")

    close = sub.add_parser("close", help="Close a RAAID item")
    close.add_argument("id", help="Item id")
    close.add_argument("--as", dest="outcome", required=True, metavar="OUTCOME", help="Closing outcome")
    close.add_argument("--because", dest="reason", required=True, metavar="REASON", help="Why it is closed")
    close.add_argument("--yes", action="store_true", help="Do not ask")

    reopen = sub.add_parser("reopen", help="Reopen a closed RAAID item")
    reopen.add_argument("id", help="Item id")
    reopen.add_argument("--because", dest="reason", required=True, metavar="REASON", help="Why it is reopened")

    tick = sub.add_parser("tick", help="Mark an issue or action to fix")
    tick.add_argument("id", help="Item id")
    tick.add_argument("--yes", action="store_true", help="Do not ask")

    untick = sub.add_parser("untick", help="Unmark an item from fixing")
    untick.add_argument("id", help="Item id")

    sub.add_parser("collect", help="Collect RAAID items from configured sources")

    exp = sub.add_parser("export", help="Export the RAAID log as Markdown and Word")
    exp.add_argument("--out", default=None, metavar="DIR", help="Output directory (default: ~/Downloads)")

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
    if command in _LOG_COMMANDS:
        return _LOG_COMMANDS[command](args)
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
    print(
        "usage: whyline raaid list|show|add|edit|close|reopen|tick|untick|collect|export|github|fixing|fix",
        file=sys.stderr,
    )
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


def _default_by() -> str:
    return "you" if sys.stdin.isatty() else "agent"


# ---- log commands ----------------------------------------------------------------------


def _format_list_line(item: raaid_store.Item) -> str:
    severity = item.severity or "-"
    status = raaid_store.display_status(item)
    source = raaid_store.source_label(item.source)
    raised_by = item.raised_by or "-"
    opened = item.raised_at[:10] if item.raised_at else "-"
    fix_plan = item.fix_plan or "-"
    return (
        f"{item.id} \u00b7 {severity} \u00b7 {status} \u00b7 {item.title}"
        f" \u00b7 {source} \u00b7 {raised_by} \u00b7 {opened} \u00b7 {fix_plan}"
    )


def cmd_list(args: argparse.Namespace) -> int:
    root = _root(args)
    if root is None:
        return EXIT_ERROR
    kind_filter = None
    if args.kind is not None:
        try:
            kind_filter = raaid_store.Kind(args.kind.strip().lower())
        except ValueError:
            valid = ", ".join(k.value for k in raaid_store.Kind)
            print(f"Unknown kind {args.kind!r}; expected one of: {valid}", file=sys.stderr)
            return EXIT_ERROR
    items = raaid_store.load(root)
    for item in items:
        if kind_filter is not None and item.kind != kind_filter:
            continue
        if args.closed:
            if item.status != "closed":
                continue
        elif args.to_fix:
            if item.status != "open" or item.fix_status != "to_fix":
                continue
        elif not args.all_items:
            if item.status != "open":
                continue
        if args.plan is not None and item.source_plan != args.plan and item.fix_plan != args.plan:
            continue
        if args.doc_set is not None and item.set != args.doc_set:
            continue
        print(_format_list_line(item))
    return EXIT_OK


def cmd_show(args: argparse.Namespace) -> int:
    root = _root(args)
    if root is None:
        return EXIT_ERROR
    item = next((it for it in raaid_store.load(root) if it.id == args.id), None)
    if item is None:
        print(f"Unknown item: {args.id}", file=sys.stderr)
        return EXIT_ERROR
    source_parts = [raaid_store.source_label(item.source)]
    for key in ("path", "line", "ref", "url"):
        val = item.source.get(key)
        if val is not None:
            source_parts.append(f"{key}={val}")
    print(f"ID: {item.id}")
    print(f"Kind: {item.kind.label}")
    print(f"Title: {item.title}")
    print(f"Status: {raaid_store.display_status(item)}")
    print(f"Severity: {item.severity or '-'}")
    print(f"Detail: {item.detail or '-'}")
    print(f"Outcome: {item.outcome or '-'}")
    print(f"Reason: {item.reason or '-'}")
    print(f"Raised by: {item.raised_by or '-'}")
    print(f"Raised at: {item.raised_at or '-'}")
    print(f"Closed by: {item.closed_by or '-'}")
    print(f"Closed at: {item.closed_at or '-'}")
    print(f"Source: {' '.join(source_parts)}")
    print(f"Source plan: {item.source_plan or '-'}")
    print(f"Task: {item.task or '-'}")
    print(f"Set: {item.set or '-'}")
    print(f"Key: {item.key or '-'}")
    print(f"Fix status: {item.fix_status}")
    print(f"Fix plan: {item.fix_plan or '-'}")
    print(f"Fix reason: {item.fix_reason or '-'}")
    print(f"Ticked by: {item.ticked_by or '-'}")
    print(f"Ticked at: {item.ticked_at or '-'}")
    print("History:")
    for ev in item.history:
        parts = [str(ev.get("at") or ""), str(ev.get("event") or ""), f"by {ev.get('by') or '-'}"]
        for field in ("outcome", "reason", "status", "plan", "title", "severity"):
            if ev.get(field):
                parts.append(f"{field}={ev[field]}")
        print(f"  {' '.join(p for p in parts if p)}")
    return EXIT_OK


def cmd_add(args: argparse.Namespace) -> int:
    root = _root(args)
    if root is None:
        return EXIT_ERROR
    by = args.by if args.by is not None else _default_by()
    try:
        item = raaid_store.add(
            root,
            args.kind,
            args.title,
            detail=args.detail,
            severity=args.severity,
            source_plan=args.source_plan,
            task=args.task,
            set=args.doc_set,
            by=by,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_ERROR
    print(item.id)
    return EXIT_OK


def cmd_edit(args: argparse.Namespace) -> int:
    root = _root(args)
    if root is None:
        return EXIT_ERROR
    try:
        item = raaid_store.edit(
            root,
            args.id,
            title=args.title,
            detail=args.detail,
            severity=args.severity,
            by=_default_by(),
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_ERROR
    print(f"Updated {item.id}")
    return EXIT_OK


def cmd_close(args: argparse.Namespace) -> int:
    root = _root(args)
    if root is None:
        return EXIT_ERROR
    if not _sure(f"Close {args.id} as {args.outcome}?", args.yes):
        return EXIT_ERROR
    try:
        result = raaid_store.close(
            root,
            args.id,
            outcome=args.outcome,
            reason=args.reason,
            by=_default_by(),
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_ERROR
    print(f"Closed {result.item.id} as {result.item.outcome}")
    if result.follow_up_kind is not None:
        print(f'Raise a follow-up issue: whyline raaid add issue "{result.item.title}"')
    return EXIT_OK


def cmd_reopen(args: argparse.Namespace) -> int:
    root = _root(args)
    if root is None:
        return EXIT_ERROR
    try:
        item = raaid_store.reopen(
            root,
            args.id,
            reason=args.reason,
            by=_default_by(),
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_ERROR
    print(f"Reopened {item.id}")
    return EXIT_OK


def cmd_tick(args: argparse.Namespace) -> int:
    root = _root(args)
    if root is None:
        return EXIT_ERROR
    if not _sure(f"Tick {args.id} to fix?", args.yes):
        return EXIT_ERROR
    try:
        item = raaid_store.tick(root, args.id, by="you")
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_ERROR
    print(f"Ticked {item.id}")
    return EXIT_OK


def cmd_untick(args: argparse.Namespace) -> int:
    root = _root(args)
    if root is None:
        return EXIT_ERROR
    try:
        item = raaid_store.untick(root, args.id, by="you")
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_ERROR
    print(f"Unticked {item.id}")
    return EXIT_OK


def cmd_collect(args: argparse.Namespace) -> int:
    root = _root(args)
    if root is None:
        return EXIT_ERROR
    result = raaid_collect.collect(root)
    added = sum(result.added.values())
    closed = sum(result.closed.values())
    print(f"Added {added}, closed {closed}")
    for problem in result.problems:
        print(f"Problem: {problem}", file=sys.stderr)
    return EXIT_ERROR if result.problems else EXIT_OK


def cmd_export(args: argparse.Namespace) -> int:
    root = _root(args)
    if root is None:
        return EXIT_ERROR
    out_dir = Path(args.out).expanduser() if args.out is not None else None
    result = raaid_export.export(root, out_dir)
    for path in result.files:
        print(path)
    for note in result.notes:
        print(f"Note: {note}", file=sys.stderr)
    return EXIT_OK


_LOG_COMMANDS = {
    "list": cmd_list,
    "show": cmd_show,
    "add": cmd_add,
    "edit": cmd_edit,
    "close": cmd_close,
    "reopen": cmd_reopen,
    "tick": cmd_tick,
    "untick": cmd_untick,
    "collect": cmd_collect,
    "export": cmd_export,
}


_FIX = {
    "now": cmd_fix_now,
    "status": cmd_fix_status,
    "approve": cmd_fix_approve,
    "changes": cmd_fix_changes,
    "discard": cmd_fix_discard,
    "_run": cmd_fix_run,
}
