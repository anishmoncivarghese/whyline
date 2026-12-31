"""Command dispatch. Keep imports light — cold start budget is 200 ms."""

from __future__ import annotations

import argparse
import datetime
import os
import re
import subprocess
import sys
from pathlib import Path

from whyline import __version__
from whyline import paths
from whyline import runner

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_UNINITIALISED = 3


def _relay_available() -> bool:
    """Whether whyline itself can import whyline-relay -- not whether a
    `whyline-relay` executable is on PATH. The two diverge: a separately
    installed whyline-relay tool lives in its own isolated environment, and
    a whyline install that depends on it doesn't put its executable on PATH
    at all. Checking PATH let the console open with a Chat mode that could
    only fail with "No module named 'whyline_relay'"."""
    import importlib.util

    return importlib.util.find_spec("whyline_relay") is not None


def _exec(binary: str, argv: list[str]) -> None:
    os.execvp(binary, argv)


# Relay subcommands are reached through `whyline relay ...`, never a bare
# `whyline-relay` executable: installed as a whyline dependency, the relay's
# own executable isn't on PATH.
RELAY_SETUP_ARGV = ["whyline", "relay", "setup"]


def _repo_for_here(input_fn, print_fn, offer: bool) -> Path | None:
    """The repository to work in, offering to create one in this folder.

    The nearest repo above is right for a subfolder of a real project, but
    not for a new project folder with none of its own: the search walked up
    to whatever was above -- on a Mac with a dotfiles repo, the whole home
    directory, where agents then committed. So when there is no repo at all,
    or the only one is the home directory's, ask. Only when someone can
    answer (`offer`): a script never gets a repository it didn't ask for.
    """
    start = Path.cwd().resolve()
    root = paths.find_repo_root()
    home = Path.home().resolve()
    lands_on_home = root is not None and root.resolve() == home and start != home
    if (root is not None and not lands_on_home) or not offer:
        return root
    detail = " (the nearest one is your home directory's)" if lands_on_home else ""
    print_fn(f"{start} has no git repository of its own{detail}.")
    try:
        answer = input_fn("Set one up here (git init + whyline init)? [Y/n] ").strip().lower()
    except EOFError:
        answer = "n"
    if answer not in ("", "y", "yes"):
        return root
    subprocess.run(["git", "init", "-q"], cwd=start, check=True)
    main(["init", "--yes", "--no-relay"])
    return start


def run_entry_menu(
    relay_available=None, exec_fn=None, input_fn=None, print_fn=None,
    subprocess_fn=None, offer_git=None,
) -> bool:
    """Ask "Chat or relay?" and act on it. Returns False only when
    whyline-relay isn't installed, so main()'s existing fallback-to-usage
    behavior is unchanged for anyone not using the relay side.

    `relay_available`/`exec_fn`/`subprocess_fn` are resolved here, not as default
    arguments -- binding them in the signature would capture the function
    objects at import time, so a test's monkeypatch would silently have no
    effect and this would exec/spawn something real during a test run.
    `runner.py` documents this exact defect happening twice already; the
    same shape is used here on purpose.
    """
    relay_available = relay_available if relay_available is not None else _relay_available
    exec_fn = exec_fn if exec_fn is not None else _exec
    input_fn = input_fn if input_fn is not None else input
    print_fn = print_fn if print_fn is not None else print
    subprocess_fn = subprocess_fn if subprocess_fn is not None else subprocess.run

    if not relay_available():
        return False

    from whyline import account

    freshly_detected = account.ensure_detected()
    if freshly_detected is not None:
        print_fn("First run: checking which agents you have access to...")
        for agent in ("codex", "claude", "antigravity", "grok"):
            info = freshly_detected.get(agent, {})
            state = "available" if info.get("available") else "not available"
            print_fn(f"  {agent}: {state}")

    from whyline.console import editor, repl, tui

    offer = sys.stdin.isatty() if offer_git is None else offer_git
    root = _repo_for_here(input_fn, print_fn, offer)
    if root is not None:
        if tui.TUI_AVAILABLE:
            tui.launch(root)
            return True
        if editor.AVAILABLE:
            repl.run(root)
            return True

    choice = input_fn("Chat or relay? [chat]: ").strip().lower()
    if choice == "relay":
        exec_fn("whyline", RELAY_SETUP_ARGV)
        return True  # unreachable when exec_fn is the real os.execvp

    model_choice = input_fn(
        "Start chatting, or set a model first? [chat]: "
    ).strip().lower()
    if model_choice == "model":
        result = subprocess_fn(["whyline", "model"])
        if getattr(result, "returncode", 0) != 0:
            print_fn(
                "Model setup did not complete -- not starting chat. Fix the "
                "issue above, then run `whyline` again."
            )
            return True

    exec_fn("whyline", ["whyline", "relay", "chat"])
    return True  # unreachable when exec_fn is the real os.execvp


def _positive_float(value: str) -> float:
    parsed = float(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be a positive number")
    return parsed


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def _token_budget(value: str) -> int:
    parsed = int(value)
    if parsed < 200:
        raise argparse.ArgumentTypeError("must be at least 200")
    return parsed


def _add_explain(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser(
        "explain", help="Why does this code exist?"
    )
    parser.add_argument("target", metavar="<file>[:line]", nargs="?", default=None)
    parser.add_argument(
        "--diff", action="store_true",
        help="Explain every line the working tree changes against HEAD",
    )
    parser.add_argument(
        "--staged", action="store_true", help="Explain every line the index changes against HEAD"
    )
    parser.add_argument("--json", action="store_true", help="Machine-readable output")


def _add_note(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser("note", help="Record a decision")
    parser.add_argument("decision")
    parser.add_argument("--because", default="", help="Why this was chosen")
    parser.add_argument(
        "--rejected",
        action="append",
        default=[],
        metavar='"option: why not"',
        help="An alternative you rejected. Repeatable.",
    )
    parser.add_argument(
        "--file",
        action="append",
        default=[],
        dest="files",
        help="Affected path. Repeatable.",
    )
    parser.add_argument("--actor", default="", help="Agent or person deciding")
    parser.add_argument("--role", default="", help="Role for this decision")
    parser.add_argument("--task", default="", help="Task identifier")
    parser.add_argument(
        "--commit",
        default=None,
        metavar="SHA",
        help="Bind this decision to the commit it explains (e.g. HEAD after "
        "committing). Never assumed: without it the decision is unbound.",
    )
    parser.add_argument(
        "--supersedes",
        action="append",
        default=[],
        metavar="ID",
        help="A decision this one replaces (id or unique prefix). Repeatable.",
    )
    parser.add_argument("--verdict", default="", help="Review verdict, e.g. approved")
    parser.add_argument(
        "--reviewed-commit", default=None, metavar="SHA", help="The commit that was reviewed"
    )
    parser.add_argument(
        "--test",
        action="append",
        default=[],
        dest="tests",
        metavar='"COMMAND: RESULT"',
        help="A check that was run and its result. Repeatable.",
    )


def _add_retract(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser(
        "retract", help="Withdraw a decision that turned out wrong (no replacement)"
    )
    parser.add_argument("decision_id", help="Decision id, or a unique prefix of it")
    parser.add_argument("--because", default=None, help="Why it was wrong (required)")
    parser.add_argument("--actor", default="")
    parser.add_argument("--role", default="")
    parser.add_argument("--task", default="")


def _add_ledger(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser(
        "ledger", help="Inspect, prune or change what the local ledger keeps"
    )
    sub = parser.add_subparsers(dest="ledger_command", required=True)
    policy = sub.add_parser(
        "policy",
        help="Show or set prompt capture: metadata (default), redacted or full",
    )
    policy.add_argument("value", nargs="?", choices=("metadata", "redacted", "full"))
    prune = sub.add_parser(
        "prune", help="Remove old prompt, file-touch and session events"
    )
    prune.add_argument("--older-than", type=_positive_float, required=True, metavar="DAYS")
    prune.add_argument("--dry-run", action="store_true")
    scrub = sub.add_parser(
        "scrub-prompts", help="Apply the current capture policy to recorded prompts"
    )
    scrub.add_argument("--dry-run", action="store_true")
    stats = sub.add_parser("stats", help="What the ledger holds")
    stats.add_argument("--json", action="store_true")


def _add_doctor(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser(
        "doctor", help="Check everything whyline depends on here, with fixes"
    )
    parser.add_argument("--json", action="store_true")


def _add_decisions(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser(
        "decisions", help="List, search or show recorded decisions"
    )
    sub = parser.add_subparsers(dest="decisions_command")
    listing = sub.add_parser("list", help="Current decisions, newest first (default)")
    listing.add_argument("--task", default=None)
    listing.add_argument("--file", default=None)
    for command in (listing, sub.add_parser("search", help="Find decisions by text")):
        if command is not listing:
            command.add_argument("text")
        command.add_argument(
            "--all", action="store_true", dest="all_decisions",
            help="Include superseded and retracted decisions",
        )
        command.add_argument("--limit", type=_positive_int, default=None)
        command.add_argument("--json", action="store_true")
    show = sub.add_parser("show", help="One decision in full")
    show.add_argument("decision_id")
    show.add_argument("--json", action="store_true")


def _add_attach(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser(
        "attach",
        help="Bind an earlier decision to the commit that implemented it",
    )
    parser.add_argument("decision_id", help="Decision id, or a unique prefix of it")
    parser.add_argument("--commit", required=True, metavar="SHA")


def _add_handoff(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser(
        "handoff",
        help="Record an active-task handoff (or `handoff close` to close it)",
        description="Record an active-task handoff. `whyline handoff close "
        "[--status completed|cancelled] [--summary ...]` closes the active one.",
    )
    parser.add_argument("task", help="Task identifier, or `close`")
    # Required for an ordinary handoff; checked in cmd_handoff, since
    # `handoff close` takes neither.
    parser.add_argument("--from", default=None, dest="from_actor", metavar="ACTOR")
    parser.add_argument("--to", default=None, dest="to_actor", metavar="ACTOR")
    parser.add_argument("--status", default=None)
    parser.add_argument("--summary", default="")
    parser.add_argument("--file", action="append", default=[], dest="files")
    parser.add_argument("--test", action="append", default=[], dest="tests")
    parser.add_argument("--risk", action="append", default=[], dest="risks")
    parser.add_argument("--issue", action="append", default=[], dest="issues", metavar="TEXT")
    parser.add_argument("--question", action="append", default=[], dest="questions")
    parser.add_argument("--base", default=None, dest="base_commit")
    parser.add_argument("--current", default=None, dest="current_commit")
    parser.add_argument("--json", action="store_true")


def _add_claim(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser("claim", help="Claim advisory task/file ownership")
    parser.add_argument("task")
    parser.add_argument("--actor", required=True)
    parser.add_argument("--role", default="")
    parser.add_argument("--file", action="append", default=[], dest="files")
    parser.add_argument(
        "--ttl",
        type=_positive_float,
        default=None,
        metavar="HOURS",
        help="Lease length; the claim stops counting after this (default 72). "
        "Claiming again renews it.",
    )
    parser.add_argument("--json", action="store_true")


def _add_release(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser(
        "release",
        help="Release advisory ownership",
        description="Release claims: TASK --actor A (one claim), TASK (every "
        "actor's claim on TASK), --stale (expired claims) or --all. "
        "To release the project instead: whyline release check|run|status|resume.",
    )
    parser.add_argument("task", nargs="?", default=None)
    parser.add_argument("--actor", default=None)
    parser.add_argument("--stale", action="store_true", help="Release expired claims")
    parser.add_argument("--all", action="store_true", dest="all_claims", help="Release every claim")
    parser.add_argument("--json", action="store_true")


def _add_brief(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser("brief", help="Summary for the next agent")
    parser.add_argument("--limit", type=_positive_int, default=10)
    parser.add_argument("--task", default=None)
    parser.add_argument("--file", action="append", default=[], dest="files")
    parser.add_argument("--token-budget", type=_token_budget, default=1200)


def _add_sync(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser("sync", help="Compact active-task handoff")
    parser.add_argument("--task", default=None)
    parser.add_argument("--file", action="append", default=[], dest="files")
    parser.add_argument("--token-budget", type=_token_budget, default=1200)
    parser.add_argument("--json", action="store_true")


def _add_run(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser(
        "run", help="Launch an agent with active context attached"
    )
    parser.add_argument("agent", choices=tuple(runner.AGENTS))
    parser.add_argument("task")
    parser.add_argument("--task-id", default=None)
    parser.add_argument("--file", action="append", default=[], dest="files")
    parser.add_argument("--token-budget", type=_token_budget, default=1200)


def _add_relay(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser(
        "relay",
        help=(
            "Run a plan with a team of agents: implement, test, review "
            "and verify, with backups when one runs out."
        ),
        add_help=False,
        # Treat every possible command-line token as positional. Without this,
        # argparse rejects an option such as --help before REMAINDER sees it.
        prefix_chars="\0",
    )
    parser.add_argument("args", nargs=argparse.REMAINDER)


def _add_timeline(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser("timeline", help="Project event history")
    parser.add_argument("--file", dest="file", default=None)
    parser.add_argument("--since", default=None, metavar="YYYY-MM-DD")
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--include-prompts",
        action="store_true",
        help="Include raw prompt text from Instruction events in --json output",
    )


def _add_status(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser("status", help="Is whyline healthy here?")
    parser.add_argument("--json", action="store_true")


def _add_init(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser("init", help="Set whyline up in this repository")
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Accept instruction-file and hook changes without prompting",
    )
    parser.add_argument(
        "--no-instructions",
        action="store_true",
        help="Skip the AGENTS.md and CLAUDE.md instruction block",
    )
    parser.add_argument(
        "--no-hooks",
        action="store_true",
        help="Skip the Claude Code and Codex hook configuration",
    )
    relay = parser.add_mutually_exclusive_group()
    relay.add_argument(
        "--relay",
        action="store_true",
        help="Also set up the automated relay.",
    )
    relay.add_argument(
        "--no-relay",
        action="store_true",
        help="Do not offer the automated relay.",
    )


def _add_account(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser(
        "account", help="Detect which plan/tier codex and claude are authenticated under"
    )
    account_sub = parser.add_subparsers(dest="account_command", required=True)
    account_sub.add_parser("status", help="Show the detected/confirmed account")
    account_sub.add_parser("detect", help="Re-run detection and refresh the global cache")
    enable_parser = account_sub.add_parser(
        "enable", help="Enable an agent in Whyline"
    )
    enable_parser.add_argument("agent", choices=tuple(runner.AGENTS))
    disable_parser = account_sub.add_parser(
        "disable", help="Disable an agent in Whyline"
    )
    disable_parser.add_argument("agent", choices=tuple(runner.AGENTS))



def _add_model(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser(
        "model", help="Choose which model each agent uses in this repo"
    )
    model_sub = parser.add_subparsers(dest="model_command")
    set_parser = model_sub.add_parser("set", help="Set one agent's model non-interactively")
    set_parser.add_argument("agent", choices=tuple(runner.AGENTS))
    set_parser.add_argument("model")
    model_sub.add_parser("status", help="Show current selections")


def _add_console(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser(
        "console", help="An editable multiline console for whyline and whyline-relay"
    )
    parser.add_argument(
        "--ui",
        action="store_true",
        help="Launch the full-screen, mouse-enabled console instead of the keyboard-only one",
    )


def _add_agents(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser("agents", help="Saved agents: list, run, history, schedule")
    sub = parser.add_subparsers(dest="agents_command", required=True)
    sub.add_parser("list", help="Every repo and personal agent")
    sub.add_parser("templates", help="Built-in agent templates")
    new = sub.add_parser("new", help="Create a personal agent from a template")
    new.add_argument("--from", dest="template", required=True, metavar="TEMPLATE")
    new.add_argument("--name", default=None, metavar="N")
    new.add_argument("--description", default=None, metavar="TEXT",
                     help="one-line description of what this agent is for")
    new.add_argument("--workdir", default=None, metavar="DIR")
    new.add_argument("--model", default=None, metavar="ID", help="the main CLI's model")
    new.add_argument(
        "--model-for", dest="model_for", action="append", default=[], metavar="CLI=ID",
        help="a model for one CLI (the main or a backup); repeatable")
    draft_cmd = sub.add_parser("draft", help="Draft an agent from a plain description")
    draft_cmd.add_argument("description", metavar="DESCRIPTION")
    draft_cmd.add_argument("--repo", action="store_true",
                           help="draft a repository agent instead of a personal one")
    draft_cmd.add_argument("--save", action="store_true",
                           help="save the drafted agent (not accepted)")
    draft_cmd.add_argument("--json", dest="as_json", action="store_true",
                           help="print the draft as JSON")
    limit = sub.add_parser("limit", help="What an agent may spend through one pays tool")
    limit.add_argument("name")
    limit.add_argument("tool", metavar="SERVER.TOOL")
    limit.add_argument("--per-call", dest="per_call", type=float, required=True, metavar="N")
    limit.add_argument("--per-day", dest="per_day", type=float, required=True, metavar="N")
    limit.add_argument("--currency", required=True, metavar="C")
    models_cmd = sub.add_parser("models", help="Models a CLI can use, and your own additions")
    models_cmd.add_argument("cli")
    models_cmd.add_argument("--refresh", action="store_true", help="ask the CLI for its list again")
    models_edit = models_cmd.add_mutually_exclusive_group()
    models_edit.add_argument("--add", metavar="ID", help="add a model id to the list")
    models_edit.add_argument("--remove", metavar="ID", help="remove a model id you added")
    settings_cmd = sub.add_parser("settings", help="Defaults for new agents on this Mac")
    settings_sub = settings_cmd.add_subparsers(dest="agents_setting", required=True)
    folder_cmd = settings_sub.add_parser(
        "default-folder", help="Show or set the folder new agents start in")
    folder_cmd.add_argument("path", nargs="?", default=None, metavar="PATH")
    sub.add_parser("tick", help="Run due agents (called by the scheduler)")
    sub.add_parser("approvals", help="Tool calls waiting for your yes or no")
    for word in ("approve", "deny"):
        answer = sub.add_parser(word, help=f"{word.capitalize()} a waiting tool call")
        answer.add_argument("run")
        answer.add_argument("n", type=int)
    run = sub.add_parser("run", help="Run an agent now")
    run.add_argument("name", nargs="?")
    run.add_argument("--occurrence", type=int)
    run.add_argument("--request", default="", help="One-off request for this run")
    test_cmd = sub.add_parser("test", help="Test an agent without saving records or delivering")
    test_cmd.add_argument("name")
    test_cmd.add_argument("--request", default="", help="One-off request for this test")
    for name, text in (
        ("show", "One agent's definition and status"),
        ("pause", "Stop its schedule and triggers"),
        ("resume", "Start them again"),
        ("accept", "Accept its current definition on this Mac"),
    ):
        sub.add_parser(name, help=text).add_argument("name")
    describe_cmd = sub.add_parser("describe", help="Set an agent's one-line description")
    describe_cmd.add_argument("name")
    describe_cmd.add_argument("text", metavar="TEXT")
    starters_cmd = sub.add_parser("starters", help="Show or edit an agent's starter prompts")
    starters_cmd.add_argument("name")
    starters_edit = starters_cmd.add_mutually_exclusive_group()
    starters_edit.add_argument("--add", metavar="TEXT", help="add a starter prompt (up to 4)")
    starters_edit.add_argument("--remove", type=int, metavar="N", help="remove starter number N (1-based)")
    calls_cmd = sub.add_parser("calls", help="Show or edit agents this agent can call")
    calls_cmd.add_argument("name")
    calls_edit = calls_cmd.add_mutually_exclusive_group()
    calls_edit.add_argument("--add", metavar="AGENT", help="add an agent this agent can call")
    calls_edit.add_argument("--remove", metavar="AGENT", help="remove an agent from the call list")
    calls_cmd.add_argument("--allowed", action="store_true", help="allow without asking (with --add)")
    hist = sub.add_parser("history", aliases=["runs"], help="Its recent runs")
    hist.add_argument("name")
    hist.add_argument("-n", type=int, default=20)
    delete = sub.add_parser("delete", help="Delete the agent and its schedule")
    delete.add_argument("name")
    delete.add_argument("--yes", action="store_true")
    trigger = sub.add_parser(
        "trigger",
        help="Run an agent now as an event (for Mail rules, Shortcuts, hooks)",
    )
    trigger.add_argument("name")
    trigger.add_argument("--file", action="append", default=[])
    mail_script = sub.add_parser(
        "mail-script",
        help="Install the Mail.app rule script for an agent",
    )
    mail_script.add_argument("name")
    deliver = sub.add_parser("deliver", help="Where an agent's results are sent on this Mac")
    deliver.add_argument("name")
    deliver.add_argument("--email", help="addresses separated by commas or semicolons; an empty string clears")
    deliver.add_argument("--subject")
    deliver.add_argument("--telegram", help="a known chat's label or id; 'none' clears")
    deliver.add_argument("--attach", choices=("docx", "md"))
    deliver.add_argument("--on-failure", dest="on_failure", choices=("alert", "silent"))
    deliver.add_argument("--command", dest="delivery_command")
    deliver.add_argument("--clear", action="store_true", help="remove all deliveries")
    deliver.add_argument("--test", action="store_true", help="send a test now")
    resend = sub.add_parser("resend", help="Send a run's result again")
    resend.add_argument("name")
    resend.add_argument("--run", dest="run_id")
    telegram_parser = sub.add_parser("telegram", help="Set up Telegram delivery on this Mac")
    telegram_sub = telegram_parser.add_subparsers(dest="telegram_command", required=True)
    telegram_sub.add_parser("setup", help="Connect a bot (one-time) and find your chats")
    telegram_sub.add_parser("chats", help="Chats whyline can send to")
    checkin = sub.add_parser("checkin", help="Run an agent only when a check finds something")
    checkin_sub = checkin.add_subparsers(dest="checkin_command", required=True)
    add = checkin_sub.add_parser("add", help="Give an agent a check-in (replaces its schedule)")
    add.add_argument("agent")
    add.add_argument("--gate", required=True, metavar="NAME")
    add.add_argument("--arg", action="append", default=[], metavar="KEY=VALUE")
    add.add_argument("--every", type=int, default=None, metavar="MINUTES")
    add.add_argument("--hours", default="", metavar="RANGE", help="e.g. 09:00-17:00 mon-fri")
    add.add_argument("--silent", action="store_true", help="stay quiet when there is nothing")
    checkin_sub.add_parser("list", help="Agents with a check-in")
    test = checkin_sub.add_parser("test", help="Run the gate now, without the agent")
    test.add_argument("agent")
    off = checkin_sub.add_parser("off", help="Remove an agent's check-in")
    off.add_argument("agent")
    schedule = sub.add_parser("schedule", help="Set when an agent runs")
    schedule.add_argument("name")
    when = schedule.add_mutually_exclusive_group(required=True)
    when.add_argument("--once", metavar="DATE", help="one run on a date like 2026-11-20 (with --at)")
    when.add_argument("--daily", action="store_true")
    when.add_argument("--weekdays", action="store_true")
    when.add_argument("--weekly", metavar="DAYS", help="days like mon,thu (with --at)")
    when.add_argument("--every", metavar="N[m|h|d]", help="for example 30m, 2h or 3d")
    when.add_argument("--manual", action="store_true", help="only when you run it")
    schedule.add_argument("--at", default="", metavar="TIME", help="24-hour times like 07:00 or 07:00,18:00")
    schedule.add_argument("--from", dest="starts", default="", metavar="DATE")
    schedule.add_argument("--until", default="", metavar="DATE")
    schedule.add_argument("--max-runs", dest="max_runs", type=int, default=0, metavar="N")
    watch = sub.add_parser(
        "watch", help="Watch a web page: watch <name> --url ..., watch test <name>, watch off <name>")
    watch.add_argument("words", nargs="+", metavar="NAME", help="an agent name, or test/off then a name")
    watch.add_argument("--url", action="append", default=[], metavar="ADDRESS")
    watch.add_argument("--rule", choices=("changed", "appears", "gone", "always"))
    watch.add_argument("--text", default="")
    watch.add_argument("--between", nargs=2, metavar=("START", "END"),
                       help="only the part of the page between these two texts")
    limit = watch.add_mutually_exclusive_group()
    limit.add_argument("--below", type=float, metavar="N")
    limit.add_argument("--above", type=float, metavar="N")
    watch.add_argument("--stop-first", dest="stop_first", action="store_true",
                       help="stop watching after the first message")
    watch.add_argument("--urgent", action="store_true")
    watch.add_argument("--cap", type=int, default=24, metavar="N", help="most messages a day")
    sub.add_parser("start-again", help="Start a finished agent again").add_argument("name")
    scheduler = sub.add_parser("scheduler", help="Turn the agents scheduler on or off")
    scheduler_sub = scheduler.add_subparsers(dest="scheduler_command", required=True)
    scheduler_sub.add_parser("on", help="Check for due agents every 2 minutes, and at login")
    scheduler_sub.add_parser("off", help="Stop scheduled and folder agents")
    scheduler_sub.add_parser("status", help="Whether the scheduler is loaded, and when it last ran")


def _add_idea(subparsers: "argparse._SubParsersAction") -> None:
    from whyline.ideas.cli import add_parser

    add_parser(subparsers)


def _add_jobs(subparsers: "argparse._SubParsersAction") -> None:
    from whyline.jobs.cli import add_parser

    add_parser(subparsers)


def _add_workflow(subparsers: "argparse._SubParsersAction") -> None:
    from whyline.workflows.cli import add_parser

    add_parser(subparsers)


def _add_security(subparsers: "argparse._SubParsersAction") -> None:
    from whyline.security.cli import add_parser

    add_parser(subparsers)


def _add_ask(subparsers: "argparse._SubParsersAction") -> None:
    from whyline.relaychat.cli import add_parser

    add_parser(subparsers)


def _add_queue(subparsers: "argparse._SubParsersAction") -> None:
    from whyline.queue.cli import add_parser

    add_parser(subparsers)


def _add_research(subparsers: "argparse._SubParsersAction") -> None:
    from whyline.research.cli import add_parser

    add_parser(subparsers)


def _add_docs(subparsers: "argparse._SubParsersAction") -> None:
    from whyline.sdlc.cli import add_parser

    add_parser(subparsers)


def _add_cred(subparsers: "argparse._SubParsersAction") -> None:
    from whyline.credentials_cli import add_parser

    add_parser(subparsers)


def _add_tools(subparsers: "argparse._SubParsersAction") -> None:
    from whyline.tools.cli import add_parser

    add_parser(subparsers)


def _add_connector(subparsers: "argparse._SubParsersAction") -> None:
    from whyline.connector.cli import add_parser

    add_parser(subparsers)


def _add_raaid(subparsers: "argparse._SubParsersAction") -> None:
    from whyline.raaid.cli import add_parser

    add_parser(subparsers)


def _add_relay_safety(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser(
        "relay-safety", help="Show or change the relay's safeguards on this Mac"
    )
    parser.add_argument("--battery", metavar="N|off", help="pause at this battery percent, or off")
    parser.add_argument("--on-wake", dest="on_wake", metavar="ask|pause|off")
    parser.add_argument("--on-quit", dest="on_quit", metavar="ask|pause|leave")


def _add_project(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser(
        "project", help="List and manage recorded Whyline projects"
    )
    proj_sub = parser.add_subparsers(dest="project_command", required=True)
    proj_sub.add_parser("list", help="List recorded projects")
    park_p = proj_sub.add_parser("park", help="Archive local .whyline files and park a project")
    park_p.add_argument(
        "path",
        nargs="?",
        default=None,
        help="Project path (defaults to current directory)",
    )
    reopen_p = proj_sub.add_parser(
        "reopen", help="Clone a parked project and restore its local .whyline files"
    )
    reopen_p.add_argument("key", help="Project key (for example owner/repo)")
    reopen_p.add_argument(
        "--to",
        dest="to",
        default=None,
        help="Destination folder (defaults to the old folder)",
    )


def cmd_project(args: argparse.Namespace) -> int:
    from whyline import projects

    if args.project_command == "list":
        items = projects.list_projects()
        if not items:
            print("No projects recorded yet.")
            return EXIT_OK
        for item in items:
            github = projects.github_owner_name(item.remote) or item.remote or "-"
            release = item.last_release or "-"
            status = "parked" if item.parked else "active"
            print(f"{item.path}\t{github}\t{release}\t{status}")
        return EXIT_OK
    if args.project_command == "park":
        target = Path(args.path).resolve() if args.path else Path.cwd().resolve()

        def _cli_confirm(prompt: str) -> str:
            print(prompt)
            if sys.platform == "darwin":
                return input("Park this project? [y/N]: ")
            return input(f"Type '{target.name}' to delete and park: ")

        result = projects.park(target, confirm=_cli_confirm)
        if result.blockers:
            print("Cannot park project:", file=sys.stderr)
            for blocker in result.blockers:
                print(f"  - {blocker.detail}", file=sys.stderr)
            return EXIT_ERROR
        if result.error:
            print(result.error, file=sys.stderr)
            return EXIT_ERROR
        if result.cancelled:
            print("Cancelled.")
            return EXIT_OK
        print(f"Parked {target} (archive: {result.archive})")
        if result.destination is not None and sys.platform != "darwin":
            print(f"Part of the folder could not be deleted: {result.destination}", file=sys.stderr)
        return EXIT_OK
    if args.project_command == "reopen":
        try:
            dest = projects.reopen(
                args.key,
                dest=args.to,
                on_progress=lambda msg: print(msg),
            )
        except (ValueError, RuntimeError, OSError) as exc:
            print(str(exc), file=sys.stderr)
            return EXIT_ERROR
        print(f"Reopened {args.key} at {dest}")
        return EXIT_OK
    return EXIT_USAGE


def _add_pr(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser(
        "pr", help="Open or check the pull request for the current plan worktree"
    )
    pr_sub = parser.add_subparsers(dest="pr_command", required=True)
    open_p = pr_sub.add_parser("open", help="Push the plan branch and open or update its pull request")
    open_p.add_argument("--repo", default=None, help="Repository or worktree path")
    status_p = pr_sub.add_parser("status", help="Show the pull request number, state, and checks")
    status_p.add_argument("--repo", default=None, help="Repository or worktree path")
    merge_p = pr_sub.add_parser(
        "merge", help="Merge the pull request, fast-forward the default branch, and clean up"
    )
    merge_p.add_argument("--repo", default=None, help="Repository or worktree path")
    merge_p.add_argument("--without-checks", action="store_true",
                         help="Also merge when the project has no checks at all")


def cmd_pr(args: argparse.Namespace) -> int:
    from whyline import delivery
    from whyline.console import pr_panel
    from whyline.release import pullrequest

    root = Path(args.repo).resolve() if getattr(args, "repo", None) else Path.cwd()
    if args.pr_command == "open":
        try:
            pr = pr_panel.open_plan_pr(root)
        except pullrequest.PullRequestError as error:
            print(str(error), file=sys.stderr)
            return EXIT_ERROR
        if pr is None:
            return EXIT_ERROR
        print(f"Pull request #{pr.number}: {pr.url}")
        return EXIT_OK
    if args.pr_command == "status":
        saved = pr_panel.load_pr(root)
        if saved is None:
            print("No pull request recorded for this worktree.", file=sys.stderr)
            return EXIT_ERROR
        try:
            pr_state = pullrequest.state(root, saved.number)
            chk = pullrequest.checks(root, saved.number)
        except pullrequest.PullRequestError as error:
            print(str(error), file=sys.stderr)
            return EXIT_ERROR
        print(f"Pull request #{saved.number}: {saved.url}")
        print(f"State: {pr_state}")
        if chk.state == "failing" and chk.failed:
            print(f"Checks: failing ({', '.join(chk.failed)})")
        else:
            print(f"Checks: {chk.state}")
        if chk.state == "passing" and delivery.run_who_merges(root) == "you":
            print(pr_panel.ready_message(saved.number))
        return EXIT_OK
    if args.pr_command == "merge":
        from whyline import merge as merge_mod

        saved = pr_panel.load_pr(root)
        if saved is None:
            print("No pull request recorded for this worktree.", file=sys.stderr)
            return EXIT_ERROR
        project = merge_mod.project_root(root)
        worktree = root if root.resolve() != project.resolve() else None
        try:
            result = merge_mod.merge_plan(
                project, worktree, saved.number, allow_no_checks=args.without_checks)
        except pullrequest.PullRequestError as error:
            print(str(error), file=sys.stderr)
            return EXIT_ERROR
        print(result.format_summary())
        return EXIT_OK
    return EXIT_USAGE


def _add_settings(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser(
        "settings", help="Show or change global Whyline settings on this Mac"
    )
    settings_sub = parser.add_subparsers(dest="settings_command", required=True)
    who = settings_sub.add_parser(
        "who-merges", help="Show or set who merges pull requests (you or auto)"
    )
    who.add_argument("value", nargs="?", default=None, metavar="you|auto")


def cmd_settings(args: argparse.Namespace) -> int:
    from whyline import delivery

    if args.settings_command == "who-merges":
        if args.value is None:
            print(f"who_merges: {delivery.who_merges()}")
            return EXIT_OK
        try:
            saved = delivery.save_who_merges(args.value)
        except ValueError as error:
            print(str(error), file=sys.stderr)
            return EXIT_ERROR
        print(f"who_merges: {saved}")
        return EXIT_OK
    return EXIT_USAGE


def cmd_relay_safety(args: argparse.Namespace) -> int:
    from whyline import relaysafety

    changes = {
        name: value
        for name, value in (
            ("battery_percent", args.battery),
            ("on_wake", args.on_wake),
            ("on_quit", args.on_quit),
        )
        if value is not None
    }
    try:
        settings = relaysafety.save(**changes) if changes else relaysafety.load()
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return EXIT_USAGE
    print(relaysafety.describe(settings))
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="whyline",
        description=(
            "Your Claude, Codex, Grok and Antigravity subscriptions, working "
            "together. Records why your code exists, and tells the next agent."
        ),
    )
    parser.add_argument("--version", action="version", version=__version__)
    subparsers = parser.add_subparsers(dest="command", metavar="<command>")
    _add_explain(subparsers)
    _add_note(subparsers)
    _add_attach(subparsers)
    _add_retract(subparsers)
    _add_decisions(subparsers)
    _add_ledger(subparsers)
    _add_doctor(subparsers)
    _add_handoff(subparsers)
    _add_claim(subparsers)
    _add_release(subparsers)
    _add_brief(subparsers)
    _add_sync(subparsers)
    _add_run(subparsers)
    _add_relay(subparsers)
    _add_timeline(subparsers)
    _add_status(subparsers)
    _add_init(subparsers)
    _add_account(subparsers)
    _add_model(subparsers)
    _add_console(subparsers)
    _add_agents(subparsers)
    _add_idea(subparsers)
    _add_jobs(subparsers)
    _add_workflow(subparsers)
    _add_security(subparsers)
    _add_ask(subparsers)
    _add_queue(subparsers)
    _add_research(subparsers)
    _add_docs(subparsers)
    _add_cred(subparsers)
    _add_tools(subparsers)
    _add_connector(subparsers)
    _add_raaid(subparsers)
    _add_relay_safety(subparsers)
    _add_settings(subparsers)
    _add_pr(subparsers)
    _add_project(subparsers)
    return parser


def _split_target(target: str) -> tuple[str, int | None]:
    path, separator, line = target.rpartition(":")
    if separator and line.isdigit():
        return path, int(line)
    return target, None


def _require_repo() -> Path:
    from whyline import paths

    root = paths.find_repo_root()
    if root is None:
        print("Not inside a git repository.", file=sys.stderr)
        raise SystemExit(EXIT_ERROR)
    return root


def _repo_root_or_none() -> Path | None:
    """Git top-level of the current directory, or None outside a repository."""
    return paths.find_repo_root()


def cmd_explain(args: argparse.Namespace) -> int:
    from whyline import gitq, paths, render, resolve

    root = _require_repo()
    if not paths.is_initialised(root):
        print("whyline is not initialised here. Run: whyline init", file=sys.stderr)
        return EXIT_UNINITIALISED
    if args.diff or args.staged:
        if args.target is not None or (args.diff and args.staged):
            print("explain takes a <file>[:line], --diff or --staged -- one of them.", file=sys.stderr)
            return EXIT_USAGE
        from whyline import diffexplain

        try:
            report = diffexplain.explain_diff(root, staged=args.staged)
        except gitq.GitUnavailable as error:
            print(f"git is unavailable: {error}", file=sys.stderr)
            return EXIT_ERROR
        if args.json:
            render.emit_json(report)
        else:
            render.emit(diffexplain.text(report))
        return EXIT_OK
    if args.target is None:
        print("explain needs a <file>[:line], or --diff / --staged.", file=sys.stderr)
        return EXIT_USAGE
    rel_path, line = _split_target(args.target)
    try:
        result = resolve.explain(root, rel_path, line)
    except gitq.GitUnavailable as error:
        print(f"git is unavailable: {error}", file=sys.stderr)
        return EXIT_ERROR
    if result.skipped_ledger_lines:
        count = result.skipped_ledger_lines
        noun = "line" if count == 1 else "lines"
        print(
            f"warning: skipped {count} unreadable ledger {noun}",
            file=sys.stderr,
        )
    if args.json:
        render.emit_json(render.explanation_json(result))
    else:
        render.emit(render.explanation_text(result))
    return EXIT_OK


def cmd_note(args: argparse.Namespace) -> int:
    from whyline import decisions, events, paths

    root = _require_repo()
    if not paths.is_initialised(root):
        print("whyline is not initialised here. Run: whyline init", file=sys.stderr)
        return EXIT_UNINITIALISED
    # C5, 2026-08-17: normalise at the boundary so the ledger and decisions.md
    # hold the same value. Sanitising only at render time would leave the two
    # stores silently disagreeing about what was recorded.
    bound = {}
    if args.commit is not None:
        from whyline import gitq

        sha = gitq.resolve_commit(root, args.commit)
        if sha is None:
            print(f"{args.commit} is not a commit in this repository. Nothing was recorded.", file=sys.stderr)
            return EXIT_ERROR
        bound = {"commit": sha}
    if args.supersedes:
        from whyline import history

        loaded = history.load(root, mechanical=False)
        replaced = []
        for prefix in args.supersedes:
            found, problem = _one_decision(loaded, prefix)
            if problem:
                print(problem + " Nothing was recorded.", file=sys.stderr)
                return EXIT_ERROR
            replaced.append(found)
        bound["supersedes"] = sorted(set(replaced), key=replaced.index)
    if args.reviewed_commit is not None:
        from whyline import gitq

        reviewed = gitq.resolve_commit(root, args.reviewed_commit)
        if reviewed is None:
            print(
                f"{args.reviewed_commit} is not a commit in this repository. Nothing was recorded.",
                file=sys.stderr,
            )
            return EXIT_ERROR
        bound["reviewed_commit"] = reviewed
    if args.verdict:
        bound["verdict"] = decisions.one_line(args.verdict)
    if args.tests:
        from whyline import handoff

        bound["tests"] = [handoff.parse_test(value) for value in args.tests]
    try:
        event = decisions.record_note(
            root,
            decision=args.decision,
            because=args.because,
            alternatives=events.parse_rejected(args.rejected),
            files=args.files,
            actor=args.actor,
            role=args.role,
            task=args.task,
            **bound,
        )
    except OSError as error:
        print(
            f"could not write {paths.decisions_path(root)}: {error.strerror}.\n"
            "Nothing was recorded.",
            file=sys.stderr,
        )
        return EXIT_ERROR
    # Echo what was stored, not what was typed — they differ when a multi-line
    # value is normalised, and printing the raw form would misreport the record.
    print(f"Recorded: {event['decision']}")
    return EXIT_OK


def _one_decision(loaded, prefix: str) -> tuple[str, str]:
    """(full id, "") for a unique match, else ("", the problem)."""
    from whyline import history

    matches = history.find(loaded, prefix)
    if not matches:
        return "", f"No decision with id {prefix.strip() or '(empty)'}."
    if len(matches) > 1:
        return "", f"{prefix.strip()} matches {len(matches)} decisions; use more of the id."
    return matches[0], ""


def cmd_retract(args: argparse.Namespace) -> int:
    from whyline import decisions, events, history, ledger, paths

    root = _require_repo()
    if not paths.is_initialised(root):
        print("whyline is not initialised here. Run: whyline init", file=sys.stderr)
        return EXIT_UNINITIALISED
    if not (args.because or "").strip():
        print("whyline retract: --because is required: say why it was wrong.", file=sys.stderr)
        return EXIT_USAGE
    loaded = history.load(root, mechanical=False)
    target, problem = _one_decision(loaded, args.decision_id)
    if problem:
        print(problem, file=sys.stderr)
        return EXIT_ERROR
    original = next(e.event for e in loaded.notes if e.event.get("id") == target)
    event = events.new_event(
        events.RETRACTION,
        retracts=target,
        # Written as a visible decisions.md entry so a person reading the
        # file sees the withdrawal, not just a changed status elsewhere.
        decision=f"Retracted: {decisions.one_line(original.get('decision', ''))}",
        because=decisions.one_line(args.because),
        alternatives=[],
        files=list(original.get("files") or []),
        actor=decisions.one_line(args.actor),
        role=decisions.one_line(args.role),
        task=decisions.one_line(args.task),
    )
    try:
        decisions.append_entry(paths.decisions_path(root), event)
    except OSError as error:
        print(f"could not write {paths.decisions_path(root)}: {error.strerror}", file=sys.stderr)
        return EXIT_ERROR
    try:
        ledger.append(paths.ledger_path(root), event)
    except OSError:
        pass  # decisions.md already carries it
    print(f"Retracted {target[:8]}: {original.get('decision', '')}")
    return EXIT_OK


def _decision_line(event: dict) -> str:
    status = event.get("lifecycle", "active")
    task = f"  (task {event['task']})" if event.get("task") else ""
    return (
        f"{str(event.get('id', ''))[:8]}  {str(event.get('ts', ''))[:10]}  "
        + (f"[{status}] " if status != "active" else "")
        + f"{event.get('decision', '')}{task}"
    )


def _decision_detail(event: dict) -> str:
    rows = [("Decision", event.get("decision", "")), ("Id", event.get("id", "")),
            ("Recorded", event.get("ts", ""))]
    status = event.get("lifecycle", "active")
    if status == "superseded":
        rows.append(("Status", f"superseded by {str(event.get('superseded_by', ''))[:8]}"))
    elif status == "retracted":
        rows.append(("Status", f"retracted: {event.get('retracted_because', '')}"))
    else:
        rows.append(("Status", "active"))
    if event.get("because"):
        rows.append(("Because", event["because"]))
    for alternative in event.get("alternatives") or []:
        why_not = alternative.get("why_not", "")
        rows.append(("Rejected", alternative.get("option", "") + (f" -- {why_not}" if why_not else "")))
    for label, key in (("Task", "task"), ("Actor", "actor"), ("Role", "role")):
        if event.get(key):
            rows.append((label, event[key]))
    if event.get("files"):
        rows.append(("Files", ", ".join(event["files"])))
    if event.get("commit"):
        rows.append(("Commit", event["commit"]))
    if event.get("supersedes"):
        rows.append(("Supersedes", ", ".join(str(v)[:8] for v in event["supersedes"])))
    if event.get("verdict"):
        rows.append(("Verdict", event["verdict"]))
    if event.get("reviewed_commit"):
        rows.append(("Reviewed", event["reviewed_commit"]))
    for test in event.get("tests") or []:
        rows.append(("Test", f"{test.get('command', '')}: {test.get('result', '')}"))
    return "\n".join(f"{label:<11}{value}" for label, value in rows)


def _searchable(event: dict) -> str:
    parts = [event.get("decision", ""), event.get("because", ""), event.get("task", "")]
    parts += [a.get("option", "") + " " + a.get("why_not", "") for a in event.get("alternatives") or []]
    parts += list(event.get("files") or [])
    return " ".join(str(p) for p in parts).lower()


def cmd_decisions(args: argparse.Namespace) -> int:
    from whyline import history, paths, render

    root = _require_repo()
    if not paths.is_initialised(root):
        print("whyline is not initialised here. Run: whyline init", file=sys.stderr)
        return EXIT_UNINITIALISED
    loaded = history.load(root, mechanical=False)
    command = args.decisions_command or "list"
    if command == "show":
        found, problem = _one_decision(loaded, args.decision_id)
        if problem:
            print(problem, file=sys.stderr)
            return EXIT_ERROR
        event = next(e.event for e in loaded.notes if e.event.get("id") == found)
        if args.json:
            render.emit_json(event)
        else:
            print(_decision_detail(event))
        return EXIT_OK
    include_all = getattr(args, "all_decisions", False)
    selected = [e.event for e in (loaded.notes if include_all else loaded.active)]
    if command == "search":
        needle = args.text.lower()
        selected = [event for event in selected if needle in _searchable(event)]
    else:
        if getattr(args, "task", None):
            selected = [event for event in selected if event.get("task") == args.task]
        if getattr(args, "file", None):
            from whyline import gitq

            names = set(gitq.historical_paths(root, args.file))
            selected = [
                event for event in selected if names.intersection(event.get("files") or [])
            ]
    limit = getattr(args, "limit", None)
    if limit:
        selected = selected[:limit]
    if getattr(args, "json", False):
        render.emit_json(selected)
        return EXIT_OK
    if not selected:
        print("No matching decisions." + ("" if include_all else " (--all includes superseded and retracted ones)"))
        return EXIT_OK
    for event in selected:
        print(_decision_line(event))
    return EXIT_OK


def cmd_doctor(args: argparse.Namespace) -> int:
    from whyline import doctor, render

    root = _require_repo()
    checks = doctor.run(root)
    if args.json:
        render.emit_json({"checks": checks})
    else:
        print(doctor.text(checks))
    return EXIT_ERROR if any(c["status"] == doctor.FAIL for c in checks) else EXIT_OK


def cmd_ledger(args: argparse.Namespace) -> int:
    from whyline import ledgerops, paths, render

    root = _require_repo()
    if not paths.is_initialised(root):
        print("whyline is not initialised here. Run: whyline init", file=sys.stderr)
        return EXIT_UNINITIALISED
    command = args.ledger_command
    try:
        if command == "policy":
            if args.value:
                ledgerops.set_policy(root, args.value)
                print(f"Prompt capture is now {args.value}.")
                if args.value != "full":
                    print("Prompts already recorded keep their text until: whyline ledger scrub-prompts")
            else:
                print(f"Prompt capture: {ledgerops.policy(root)}")
            return EXIT_OK
        if command == "prune":
            count = ledgerops.prune(root, older_than_days=args.older_than, dry_run=args.dry_run)
            verb = "Would remove" if args.dry_run else "Removed"
            print(f"{verb} {count} event{'s' if count != 1 else ''} older than {args.older_than:g} days "
                  "(decisions, handoffs, attachments and retractions are always kept).")
            return EXIT_OK
        if command == "scrub-prompts":
            count = ledgerops.scrub(root, dry_run=args.dry_run)
            verb = "Would scrub" if args.dry_run else "Scrubbed"
            print(f"{verb} {count} prompt{'s' if count != 1 else ''} to {ledgerops.policy(root)}.")
            return EXIT_OK
        report = ledgerops.stats(root)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return EXIT_ERROR
    except OSError as error:
        print(f"could not update the ledger: {error}", file=sys.stderr)
        return EXIT_ERROR
    if args.json:
        render.emit_json(report)
        return EXIT_OK
    print(f"{'Ledger':<14}{report['path']} ({report['bytes'] / 1e6:.1f} MB)")
    print(f"{'Events':<14}{report['events']}")
    for kind, count in report["types"].items():
        print(f"  {kind:<18}{count} event{'s' if count != 1 else ''}")
    print(f"{'Prompt text':<14}{report['prompt_text_bytes'] / 1e6:.2f} MB")
    print(f"{'Policy':<14}{report['policy']}")
    return EXIT_OK


def cmd_attach(args: argparse.Namespace) -> int:
    from whyline import decisions, events, gitq, history, ledger, paths

    root = _require_repo()
    if not paths.is_initialised(root):
        print("whyline is not initialised here. Run: whyline init", file=sys.stderr)
        return EXIT_UNINITIALISED
    prefix = args.decision_id.strip()
    found, problem = _one_decision(history.load(root, mechanical=False), prefix)
    if problem:
        print(problem, file=sys.stderr)
        return EXIT_ERROR
    matches = [found]
    sha = gitq.resolve_commit(root, args.commit)
    if sha is None:
        print(f"{args.commit} is not a commit in this repository.", file=sys.stderr)
        return EXIT_ERROR
    event = events.new_event(events.NOTE_ATTACHED, note=matches[0], commit=sha)
    # Same order as `note`: the committed record first, so a failure never
    # leaves the binding only in the gitignored ledger.
    try:
        decisions.append_attachment(
            paths.decisions_path(root), note=matches[0], commit=sha, ts=event["ts"]
        )
    except OSError as error:
        print(f"could not write {paths.decisions_path(root)}: {error.strerror}", file=sys.stderr)
        return EXIT_ERROR
    try:
        ledger.append(paths.ledger_path(root), event)
    except OSError:
        pass  # decisions.md already carries it
    print(f"Attached {prefix} to {sha[:7]}.")
    return EXIT_OK


def cmd_handoff(args: argparse.Namespace) -> int:
    from whyline import gitq, handoff, paths, render

    root = _require_repo()
    if not paths.is_initialised(root):
        print("whyline is not initialised here. Run: whyline init", file=sys.stderr)
        return EXIT_UNINITIALISED
    if args.task == "close" and args.from_actor is None and args.to_actor is None:
        return _close_handoff(root, args)
    missing = [
        flag
        for flag, value in (
            ("--from", args.from_actor),
            ("--to", args.to_actor),
            ("--status", args.status),
        )
        if value is None
    ]
    if missing:
        print(
            "whyline handoff: the following arguments are required: "
            + ", ".join(missing),
            file=sys.stderr,
        )
        return EXIT_USAGE
    try:
        record = handoff.create(
            root,
            task=args.task,
            from_actor=args.from_actor,
            to_actor=args.to_actor,
            status=args.status,
            summary=args.summary,
            files=args.files or None,
            tests=[handoff.parse_test(value) for value in args.tests],
            risks=args.risks,
            issues=args.issues,
            questions=args.questions,
            base_commit=args.base_commit,
            current_commit=args.current_commit,
        )
    except (gitq.GitUnavailable, OSError) as error:
        print(f"could not record handoff: {error}", file=sys.stderr)
        return EXIT_ERROR
    if args.json:
        render.emit_json(record)
    else:
        render.emit(handoff.format_text(record))
    return EXIT_OK


def _close_handoff(root: Path, args: argparse.Namespace) -> int:
    from whyline import handoff, render

    status = args.status or "completed"
    try:
        closed = handoff.close(root, status=status, summary=args.summary)
    except OSError as error:
        print(f"could not close handoff: {error}", file=sys.stderr)
        return EXIT_ERROR
    if closed is None:
        print("No open handoff to close.", file=sys.stderr)
        return EXIT_ERROR
    if args.json:
        render.emit_json(closed)
    else:
        print(f"Closed handoff {closed.get('task', '')} ({closed['closed_status']}).")
    return EXIT_OK


def cmd_claim(args: argparse.Namespace) -> int:
    from whyline import ownership, paths, render

    root = _require_repo()
    if not paths.is_initialised(root):
        print("whyline is not initialised here. Run: whyline init", file=sys.stderr)
        return EXIT_UNINITIALISED
    try:
        state, found_conflicts = ownership.claim(
            root,
            task=args.task,
            actor=args.actor,
            role=args.role,
            files=args.files,
            **({"ttl_hours": args.ttl} if args.ttl is not None else {}),
        )
    except OSError as error:
        print(f"could not record ownership: {error}", file=sys.stderr)
        return EXIT_ERROR
    payload = {**state, "conflicts": found_conflicts}
    if args.json:
        render.emit_json(payload)
    else:
        print(f"Claimed {args.task} for {args.actor}.")
        if found_conflicts:
            print(
                f"WARNING: {len(found_conflicts)} overlapping claim"
                + ("s" if len(found_conflicts) != 1 else "")
                + "; coordinate before writing."
            )
    return EXIT_OK


def cmd_release(args: argparse.Namespace) -> int:
    from whyline import ownership, paths, render

    root = _require_repo()
    if not paths.is_initialised(root):
        print("whyline is not initialised here. Run: whyline init", file=sys.stderr)
        return EXIT_UNINITIALISED
    if args.task is None and not (args.stale or args.all_claims):
        print(
            "whyline release: say what to release: TASK, --stale or --all",
            file=sys.stderr,
        )
        return EXIT_USAGE
    try:
        state, released = ownership.release_matching(
            root,
            task=args.task,
            actor=args.actor,
            stale=args.stale,
            everything=args.all_claims,
        )
    except OSError as error:
        print(f"could not release ownership: {error}", file=sys.stderr)
        return EXIT_ERROR
    if args.json:
        render.emit_json({**state, "released": released})
    else:
        print(f"Released {released} claim{'s' if released != 1 else ''}.")
    return EXIT_OK


def cmd_brief(args: argparse.Namespace) -> int:
    from whyline import brief, paths

    root = _require_repo()
    if not paths.is_initialised(root):
        print("whyline is not initialised here. Run: whyline init", file=sys.stderr)
        return EXIT_UNINITIALISED
    print(
        brief.compose(
            root,
            limit=args.limit,
            task=args.task,
            files=args.files,
            token_budget=args.token_budget,
        )
    )
    return EXIT_OK


def cmd_sync(args: argparse.Namespace) -> int:
    from whyline import gitq, paths, render, sync

    root = _require_repo()
    if not paths.is_initialised(root):
        print("whyline is not initialised here. Run: whyline init", file=sys.stderr)
        return EXIT_UNINITIALISED
    try:
        if args.json:
            render.emit_json(sync.payload(root, task=args.task, files=args.files))
        else:
            render.emit(
                sync.compose(
                    root,
                    task=args.task,
                    files=args.files,
                    token_budget=args.token_budget,
                )
            )
    except gitq.GitUnavailable as error:
        print(f"git is unavailable: {error}", file=sys.stderr)
        return EXIT_ERROR
    return EXIT_OK


# `*.bak` covers the copy `agentsmd.install` leaves when it replaces an outdated
# instruction block. It lives here rather than in the repository's own .gitignore
# because whyline only ever manages this file — the human owns the other one.
GITIGNORE_LINES = (
    "ledger.jsonl",
    "index.db",
    "active-handoff.json",
    "ownership.json",
    "readside.log",
    "*.lock",
    "*.bak",
    "account.json",
    "model.json",
    "config.json",
    "!decisions.md",
)


def _confirm(question: str, assume_yes: bool) -> bool:
    """Ask, defaulting to yes. Running the command is the consent.

    This defaulted to no until 0.2.1, which made the likeliest first run produce
    a dead install: `whyline init` then Enter twice left `.whyline/` and nothing
    else — no instruction block, so no agent ever recorded or read anything, and
    no hooks, so nothing mechanical was captured either. It printed "Initialised"
    and exited 0, and `status` then advised running the command just run. The
    tool did nothing and looked like it had worked.

    A closed stdin means the same thing rather than the opposite. `EOFError` here
    is a Makefile, devcontainer or CI step, where declining silently and exiting
    0 hands back a broken setup in the one context with nobody watching a prompt.

    Declining is still possible, by answering `n` or passing the explicit skip
    flags — it is just no longer what happens by accident. The safety net for the
    files this touches is the backup `agentsmd.install` writes, not a default
    that quietly produces an inert install.
    """
    if assume_yes:
        return True
    try:
        answer = input(f"{question} [Y/n] ").strip().lower()
    except EOFError:
        return True
    return answer not in ("n", "no")


def _merge_gitignore(path: Path) -> None:
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    found = set(existing.splitlines())
    missing = [line for line in GITIGNORE_LINES if line not in found]
    if not missing:
        return
    separator = "" if not existing or existing.endswith("\n") else "\n"
    path.write_text(
        existing + separator + "\n".join(missing) + "\n",
        encoding="utf-8",
    )


def _confirm_relay() -> bool:
    """Offer the optional relay, defaulting to no even without a terminal."""
    try:
        answer = input(
            "Also set up the automated relay (Codex implements, Claude reviews "
            "and commits, unattended)? [y/N] "
        ).strip().lower()
    except EOFError:
        return False
    return answer in ("y", "yes")


def _setup_relay(root: Path, args: argparse.Namespace) -> int:
    config = root / ".whyline" / "relay" / "config.toml"
    if config.exists():
        print("The automated relay is already set up.")
        return EXIT_OK

    explicitly_requested = args.relay
    if args.no_relay or (args.yes and not explicitly_requested):
        return EXIT_OK
    if not explicitly_requested and not _confirm_relay():
        return EXIT_OK

    try:
        from whyline_relay import cli as relay_cli
    except ModuleNotFoundError as error:
        if error.name != "whyline_relay":
            raise
        print(relay_install_hint(), file=sys.stderr)
        return EXIT_ERROR if explicitly_requested else EXIT_OK

    relay_args = ["init", "--repo", str(root)]
    if args.yes:
        relay_args.append("--yes")
    result = relay_cli.main(relay_args, prog="whyline relay")
    if result != EXIT_OK:
        return result
    print(
        "Next: write a plan (whyline relay plan-format shows the format), "
        "commit, then run: whyline relay start"
    )
    return EXIT_OK


def cmd_init(args: argparse.Namespace) -> int:
    from whyline import agentsmd, claudemd, hooks, paths

    root = _require_repo()
    directory = paths.whyline_dir(root)
    directory.mkdir(parents=True, exist_ok=True)
    paths.ledger_path(root).touch()
    _merge_gitignore(directory / ".gitignore")
    print(f"Initialised {directory}")

    if not args.no_instructions and _confirm(
        "Install shared instructions in AGENTS.md and CLAUDE.md?", args.yes
    ):
        print(f"AGENTS.md: {agentsmd.install(root / 'AGENTS.md')}")
        print(f"CLAUDE.md: {claudemd.install(root / 'CLAUDE.md')}")

    if not args.no_hooks and _confirm(
        "Install the Claude Code and Codex hooks for this project?", args.yes
    ):
        try:
            claude_outcome = hooks.install_claude(
                root / ".claude" / "settings.json"
            )
            codex_outcome = hooks.install_codex(root / ".codex" / "hooks.json")
            print(f"Claude hook: {claude_outcome}")
            print(f"Codex hook: {codex_outcome}")
            print("Codex trust: open /hooks in Codex and approve this project hook.")
            if hooks.antigravity_in_use(root):
                print(f"Antigravity hook: {hooks.install_antigravity(root)}")
                print(
                    "Antigravity trust: trust this folder in Antigravity (agy) so it "
                    "loads workspace hooks; whyline does not change that setting."
                )
        except hooks.SettingsUnreadable as error:
            print(str(error), file=sys.stderr)
            return EXIT_ERROR
    return _setup_relay(root, args)


def _print_account(data: dict) -> None:
    for agent in ("codex", "claude", "antigravity", "grok"):
        info = data.get(agent) if isinstance(data.get(agent), dict) else {}
        plan = info.get("plan")
        available = info.get("available", False)
        if plan is None and agent in ("codex", "claude"):
            base = "no subscription tier (using an API key)"
        elif plan == "unknown":
            base = f"unknown ({info.get('reason', 'no reason given')})"
        elif plan:
            base = plan
        else:
            base = "installed" if available else "not installed"
        status = "available" if available else "not available"
        note = " (manually set)" if info.get("manual") else ""
        print(f"{agent}: {base} -- {status}{note}")


def cmd_account(args: argparse.Namespace) -> int:
    from whyline import account

    if args.account_command == "detect":
        detected = account.refresh()
        _print_account(detected)
        return EXIT_OK
    if args.account_command == "enable":
        account.set_enabled(args.agent, True)
        print(f"{args.agent}: enabled in Whyline")
        return EXIT_OK
    if args.account_command == "disable":
        account.set_enabled(args.agent, False)
        print(f"{args.agent}: disabled in Whyline")
        return EXIT_OK

    root = _require_repo()
    repo_data = account.load_repo(root)
    if repo_data is not None:
        _print_account(repo_data)
        return EXIT_OK
    global_data = account.load_global()
    if global_data is None:
        print("No detection yet. Run: whyline account detect", file=sys.stderr)
        return EXIT_ERROR
    _print_account(global_data)
    try:
        answer = input("Use this for this repo? [Y/n] ").strip().lower()
    except EOFError:
        answer = "y"
    confirmed = answer not in ("n", "no")
    to_save = dict(global_data)
    to_save["confirmed"] = confirmed
    account.save_repo(root, to_save)
    return EXIT_OK


def cmd_model(args: argparse.Namespace) -> int:
    from whyline import account, model

    root = _require_repo()
    if args.model_command == "set":
        model.set_one(root, args.agent, args.model)
        return EXIT_OK
    if args.model_command == "status":
        current = model.load(root)
        if not current:
            print("Nothing set.")
        else:
            for agent, chosen in current.items():
                print(f"{agent}: {chosen}")
        return EXIT_OK

    account.ensure_detected()
    available = account.available_agents(root)
    if not available:
        print(
            "No agents detected as available. Run: whyline account detect "
            "(or whyline account enable <agent> to add one manually).",
            file=sys.stderr,
        )
        return EXIT_ERROR

    repo_account = account.load_repo(root)
    for agent in ("codex", "claude", "antigravity", "grok"):
        if agent not in available:
            continue
        if repo_account is not None and agent in repo_account:
            plan = repo_account[agent].get("plan")
            if plan:
                print(f"{agent} -- {plan}")
        if agent == "antigravity":
            print(
                "Note: Antigravity is safe here for `whyline run`, but not "
                "currently safe for any unattended whyline-relay role -- see README."
            )
        current_value = model.load(root).get(agent, "(default)")
        print(f"Current: {current_value}")
        try:
            answer = input(f"Model for {agent} (blank to keep default): ").strip()
        except EOFError:
            answer = ""
        if answer:
            model.set_one(root, agent, answer)
    return EXIT_OK


def cmd_console(args: argparse.Namespace) -> int:
    root = _repo_for_here(input, print, sys.stdin.isatty())
    if root is None:
        root = _require_repo()
    if getattr(args, "ui", False):
        from whyline.console import tui

        try:
            tui.launch(root)
        except tui.TuiUnavailable as error:
            print(str(error))
            return EXIT_ERROR
        return EXIT_OK
    from whyline.console import repl

    repl.run(root)
    return EXIT_OK


def cmd_run(args: argparse.Namespace) -> int:
    from whyline import gitq, model as model_module, paths, sync

    root = _require_repo()
    if not paths.is_initialised(root):
        print("whyline is not initialised here. Run: whyline init", file=sys.stderr)
        return EXIT_UNINITIALISED
    try:
        brief_text = sync.compose(
            root,
            task=args.task_id,
            files=args.files,
            token_budget=args.token_budget,
        )
    except gitq.GitUnavailable as error:
        print(f"git is unavailable: {error}", file=sys.stderr)
        return EXIT_ERROR
    chosen_model = model_module.load(root).get(args.agent)
    try:
        runner.launch(args.agent, args.task, brief_text, model=chosen_model)
    except (runner.UnknownAgent, runner.AgentMissing) as error:
        # The sync packet is still printed, so the handoff is not lost.
        print(str(error), file=sys.stderr)
        print(brief_text)
        return EXIT_ERROR
    return EXIT_OK


def _without_prompt_text(event: dict) -> dict:
    """Redact the prompt body of an Instruction event, keeping its shape."""
    from whyline import events as events_module

    if event.get("type") != events_module.INSTRUCTION or "text" not in event:
        return event
    redacted = dict(event)
    redacted["text"] = "[redacted: pass --include-prompts to show]"
    return redacted


def _prompt_or_why_not(event: dict) -> dict:
    """Asked for prompts: say plainly when one was never stored."""
    from whyline import events as events_module

    if event.get("type") != events_module.INSTRUCTION or "text" in event:
        return event
    return {**event, "text": f"[not captured: prompt_capture={event.get('capture', 'metadata')}]"}


def cmd_timeline(args: argparse.Namespace) -> int:
    from whyline import ledger, paths, render

    root = _require_repo()
    if not paths.is_initialised(root):
        print("whyline is not initialised here. Run: whyline init", file=sys.stderr)
        return EXIT_UNINITIALISED
    found, skipped = ledger.read_all(paths.ledger_path(root))
    if skipped:
        noun = "line" if skipped == 1 else "lines"
        print(f"warning: skipped {skipped} unreadable ledger {noun}", file=sys.stderr)
    total = len(found)
    filtered = False
    # `is not None`, not truthiness: `--file ""` (an unset shell variable, say)
    # must not be silently ignored — that is the same silent no-op as C4.
    if args.file is not None:
        filtered = True
        found = [
            event
            for event in found
            if event.get("path") == args.file or args.file in (event.get("files") or [])
        ]
    if args.since is not None:
        # C4, 2026-08-17: --since was an unvalidated lexicographic compare, so
        # `--since 2026-8-1` and `--since yesterday` silently matched nothing.
        try:
            since = datetime.date.fromisoformat(args.since).isoformat()
        except ValueError:
            print(
                f"--since expects a date as YYYY-MM-DD, not {args.since!r}",
                file=sys.stderr,
            )
            return EXIT_USAGE
        filtered = True
        found = [event for event in found if str(event.get("ts", "")) >= since]
    found.sort(key=lambda event: str(event.get("ts", "")), reverse=True)
    if args.json:
        # Minor finding 2026-08-17: Instruction events carry raw prompt text —
        # the reason ledger.jsonl is gitignored. Do not spill it into stdout,
        # which is routinely redirected, unless explicitly asked.
        if not args.include_prompts:
            found = [_without_prompt_text(event) for event in found]
        else:
            found = [_prompt_or_why_not(event) for event in found]
        render.emit_json({"events": found})
    elif not found and filtered and total:
        # Never claim the ledger is empty when a filter simply matched nothing.
        noun = "event" if total == 1 else "events"
        render.emit(
            f"No events matched. The ledger holds {total} {noun}; "
            "try widening --file or --since."
        )
    else:
        render.emit(render.timeline_text(found))
    return EXIT_OK


def cmd_status(args: argparse.Namespace) -> int:
    from whyline import render

    # status deliberately does NOT require initialisation — reporting
    # "not initialised" is its job.
    root = _require_repo()
    payload = render.status_payload(root)
    if args.json:
        render.emit_json(payload)
    else:
        render.emit(render.status_text(payload))
    return EXIT_OK


def relay_install_hint() -> str:
    # whyline-relay is a required dependency, so this only happens in a
    # broken or hand-assembled environment; reinstalling repairs it.
    return (
        "whyline-relay is missing from this whyline install.\n"
        "  uv tool install --reinstall whyline"
    )


def _cmd_agents_tick() -> int:
    from whyline.agents import paths as agent_paths
    from whyline.agents import tick

    report = tick.run_tick()
    parts = []
    if report.started:
        parts.append(f"started {len(report.started)}")
    if report.missed:
        parts.append(f"missed {report.missed}")
    if report.reviewed:
        parts.append("needs review: " + ", ".join(report.reviewed))
    if parts:
        print(datetime.datetime.now().isoformat(timespec="seconds"), "tick", ", ".join(parts))
    else:
        # A quiet tick writes no stdout. launchd's last-tick time is this file's mtime.
        (agent_paths.home() / "scheduler.log").touch()
    return EXIT_OK


def _cmd_agents_run_occurrence(occurrence_id: int) -> int:
    from whyline.agents import records
    from whyline.agents import tick

    record = tick.run_occurrence(occurrence_id)
    if record is None:
        print(f"occurrence {occurrence_id} did not run", file=sys.stderr)
        return EXIT_ERROR
    print(f"{record.outcome}: {record.reason}" if record.reason else record.outcome)
    print(records.read_final(record.run_id), end="")
    return EXIT_OK if record.outcome.startswith("succeeded") else EXIT_ERROR


def _cmd_agents_scheduler(args: argparse.Namespace) -> int:
    from whyline.agents import launchd

    if not launchd.supported():
        # status answers the question; on and off are the actions that cannot run.
        stream = sys.stdout if args.scheduler_command == "status" else sys.stderr
        print(launchd.NEEDS_MACOS, file=stream)
        return EXIT_OK if args.scheduler_command == "status" else EXIT_ERROR
    try:
        if args.scheduler_command in ("on", "off"):
            from whyline.agents import service

            on = args.scheduler_command == "on"
            launchd.turn_on() if on else launchd.turn_off()
            try:
                found = service.rows(_repo_root_or_none())
            except Exception:
                found = []
            print(service.scheduler_summary(found, on=on))
            return EXIT_OK
        info = launchd.status()
    except (RuntimeError, OSError) as error:
        print(str(error), file=sys.stderr)
        return EXIT_ERROR
    where = info.plist.as_posix() if info.plist else "none"
    last = info.last_tick or "never"
    state = "loaded" if info.loaded else "not loaded"
    print(f"Scheduler {state}. Plist: {where}. Last tick: {last}.")
    return EXIT_OK


def _cmd_agents_mail_script(args: argparse.Namespace) -> int:
    from whyline.agents import mail

    if not mail.supported():
        print(mail.NEEDS_MACOS, file=sys.stderr)
        return EXIT_ERROR
    try:
        path = mail.install(args.name)
    except (RuntimeError, OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return EXIT_ERROR
    print(path.as_posix())
    return EXIT_OK


def _delivery_lines(results: list[dict]) -> str:
    return "  ".join(
        f"{r['to']} {'✓' if r['ok'] else '✗'}" + ("" if r["ok"] or not r["detail"] else f" {r['detail']}")
        for r in results
    )


def _cmd_agents_deliver(args, root) -> int:
    from dataclasses import replace

    from whyline.agents import deliver, deliveries as dl, service, telegram

    defn = service.find(args.name, root)
    current = dl.get(defn.agent_id) or dl.Delivery()
    if args.clear:
        dl.remove(defn.agent_id)
        print(f"{defn.label}: no deliveries.")
        return EXIT_OK
    changes = {}
    if args.email is not None:
        changes["email"] = dl.parse_emails(args.email)
    if args.subject is not None:
        changes["subject"] = args.subject
    if args.attach:
        changes["attach"] = args.attach
    if args.on_failure:
        changes["on_failure"] = args.on_failure
    if args.delivery_command is not None:
        changes["command"] = args.delivery_command
    known = telegram.known_chats()
    if args.telegram is not None:
        wanted = args.telegram.strip()
        if wanted.lower() in ("", "none"):
            changes.update(telegram_chat=0, telegram_label="")
        else:
            match = [(cid, label) for cid, label in known.items()
                     if wanted in (label, str(cid))]
            if not match:
                print(f"error: no known Telegram chat '{wanted}'; run `whyline agents telegram setup` "
                      "(Telegram setup) first", file=sys.stderr)
                return EXIT_ERROR
            changes.update(telegram_chat=match[0][0], telegram_label=match[0][1])
    if changes:
        updated = replace(current, **changes)
        try:
            dl.save(defn.agent_id, updated, known_chats=set(known))
        except dl.DeliveryError as error:
            print(f"error: {error}", file=sys.stderr)
            return EXIT_ERROR
        current = updated
    if args.test:
        results = deliver.send_test(defn.label, current, cwd=defn.root)
        print(_delivery_lines(results) or "Nothing to test: no deliveries set.")
        return EXIT_OK if all(r["ok"] for r in results) else EXIT_ERROR
    if current.empty:
        print(f"{defn.label}: no deliveries.")
        return EXIT_OK
    print(f"{defn.label}")
    print(f"  Email to       {', '.join(current.email) or '—'}")
    print(f"  Subject        {current.subject or defn.label}")
    print(f"  Telegram       {current.telegram_label or '—'}")
    print(f"  Attach as      {current.attach}")
    print(f"  If a run fails {current.on_failure}")
    print(f"  Command        {current.command or '—'}")
    return EXIT_OK


def _cmd_agents_resend(args, root) -> int:
    from whyline.agents import service

    results = service.resend(args.name, root, args.run_id)
    print(_delivery_lines(results) or "Nothing was sent: no deliveries set.")
    return EXIT_OK if all(r["ok"] for r in results) else EXIT_ERROR


def _cmd_agents_telegram(args, *, input_fn=input, getpass_fn=None) -> int:
    import getpass

    from whyline.agents import telegram

    if getpass_fn is None:
        getpass_fn = getpass.getpass
    if args.telegram_command == "chats":
        chats = telegram.known_chats()
        if not chats:
            print("No Telegram chats yet. Run: whyline agents telegram setup")
        for cid, label in chats.items():
            print(f"{label}  ({cid})")
        return EXIT_OK
    print("1. In Telegram, open @BotFather (https://t.me/BotFather), send /newbot,")
    print("   choose a name, and copy the token it gives you.")
    token = getpass_fn("2. Paste the bot token (hidden): ").strip()
    try:
        bot = telegram.check_token(token)
        telegram.token_set(token)
    except telegram.TelegramError as error:
        print(f"error: {telegram.redact(str(error), token)}", file=sys.stderr)
        return EXIT_ERROR
    print(f"   Connected to {bot}. The token is saved on this Mac.")
    while True:
        input_fn(f"3. Send any message to {bot}, or add it to a group, then press Enter. ")
        try:
            chats = telegram.remember_chats(telegram.find_chats(token))
        except telegram.TelegramError as error:
            print(f"error: {telegram.redact(str(error), token)}", file=sys.stderr)
            return EXIT_ERROR
        if chats:
            print("   Chats found:")
            for cid, label in chats.items():
                print(f"   - {label}")
            print("4. Done. Choose a chat for an agent with:")
            print('   whyline agents deliver <name> --telegram "<chat>"')
            return EXIT_OK
        print("   No messages yet. Send one to the bot and try again.")


def cmd_idea(args: argparse.Namespace) -> int:
    from whyline.ideas.cli import run

    return run(args)


def cmd_ask(args: argparse.Namespace) -> int:
    from whyline.relaychat.cli import run

    return run(args)


def cmd_queue(args: argparse.Namespace) -> int:
    from whyline.queue.cli import run

    return run(args)


def cmd_connector(args: argparse.Namespace) -> int:
    from whyline.connector.cli import run

    return run(args)


def cmd_research(args: argparse.Namespace) -> int:
    from whyline.research.cli import run_command

    return run_command(args)


def cmd_docs(args: argparse.Namespace) -> int:
    from whyline.sdlc.cli import run

    return run(args)


def cmd_cred(args: argparse.Namespace) -> int:
    from whyline.credentials_cli import run

    return run(args)


def cmd_tools(args: argparse.Namespace) -> int:
    from whyline.tools.cli import run

    return run(args)


def cmd_jobs(args: argparse.Namespace) -> int:
    from whyline.jobs.cli import run

    return run(args)


def cmd_workflow(args: argparse.Namespace) -> int:
    from whyline.workflows.cli import run

    return run(args)


def cmd_security(args: argparse.Namespace) -> int:
    from whyline.security.cli import run

    return run(args)


def _cmd_agents_approvals(args: argparse.Namespace) -> int:
    from whyline.tools import approvals

    if args.agents_command == "approvals":
        found = approvals.pending()
        if not found:
            print("No calls are waiting for you.")
            return EXIT_OK
        for p in found:
            print(f"{p.run_id} {p.n}  {p.tool}  {p.arguments[:120]}")
            print(f"  whyline agents approve {p.run_id} {p.n}   |   whyline agents deny {p.run_id} {p.n}")
        return EXIT_OK
    approve = args.agents_command == "approve"
    try:
        approvals.answer(args.run, args.n, approve)
    except approvals.ApprovalError as error:
        print(str(error), file=sys.stderr)
        return EXIT_ERROR
    print(f"{'Approved' if approve else 'Denied'} call {args.n} of run {args.run}.")
    return EXIT_OK


def _cmd_agents_checkin(args, root) -> int:
    from whyline.agents import definitions as d, service

    command = args.checkin_command
    if command == "list":
        found = [r for r in service.rows(root) if isinstance(r.defn, d.AgentDef) and r.defn.gate]
        if not found:
            print("No agents have a check-in. Add one with `whyline agents checkin add`.")
            return EXIT_OK
        for row in found:
            t = row.defn.trigger
            every = f"{t.every_minutes} min" if t.every_minutes else row.when
            hours = row.defn.active_hours or "any time"
            print(f"{row.defn.label:<32} {row.defn.gate:<18} {every:<10} {hours:<22} "
                  f"{service.checkin_last(row.defn) or 'not yet'}")
        return EXIT_OK
    if command == "add":
        gate_args: dict[str, str] = {}
        for item in args.arg:
            key, sep, value = item.partition("=")
            if not sep or not key:
                print(f"--arg needs key=value, not {item!r}", file=sys.stderr)
                return EXIT_USAGE
            gate_args[key.strip()] = value
        defn = service.save_checkin(
            args.agent, gate=args.gate, gate_args=gate_args, every_minutes=args.every,
            active_hours=args.hours, silent=args.silent, repo_root=root)
        print(f"{defn.label} checks {defn.gate} every {defn.trigger.every_minutes} minutes.")
        return EXIT_OK
    if command == "test":
        found = service.test_checkin(args.agent, root)
        if not found.items:
            print("Nothing new.")
        for item in found.items:
            print(item.line)
        return EXIT_OK
    defn = service.remove_checkin(args.agent, root)
    print(f"{defn.label} has no check-in now.")
    return EXIT_OK


_EVERY_UNITS = {"m": 1, "h": 60, "d": 1440}


def _every_minutes(text: str) -> int:
    found = re.fullmatch(r"(\d+)\s*([a-z])", text.strip().lower())
    if found is None:
        raise ValueError("--every needs a number and m, h or d, like 30m, 2h or 3d")
    unit = found[2]
    if unit not in _EVERY_UNITS:
        if unit == "s":
            raise ValueError("the shortest interval is 5 minutes")
        raise ValueError("--every needs a number and m, h or d, like 30m, 2h or 3d")
    minutes = int(found[1]) * _EVERY_UNITS[unit]
    if minutes < 5:
        raise ValueError("the shortest interval is 5 minutes")
    return minutes


def _cmd_agents_schedule(args, root) -> int:
    from whyline.agents import service

    fields: dict = {"at": args.at, "starts": args.starts, "ends": args.until,
                    "max_runs": args.max_runs}
    if args.once:
        fields.update(kind="once", on=args.once)
    elif args.daily:
        fields.update(kind="daily")
    elif args.weekdays:
        fields.update(kind="weekdays")
    elif args.weekly:
        fields.update(kind="weekly",
                      days=tuple(p.strip().lower() for p in args.weekly.split(",") if p.strip()))
    elif args.every:
        fields.update(kind="every", every_minutes=_every_minutes(args.every), at="")
    else:
        fields.update(kind="manual", at="")
    defn = service.save_schedule(args.name, repo_root=root, **fields)
    print(f"{defn.label} runs {service.when_text(defn.trigger)}.")
    return EXIT_OK


def _cmd_agents_watch(args, root) -> int:
    from whyline.agents import service

    words = args.words
    if words[0] in ("test", "off") and len(words) == 2:
        command, name = words
    elif len(words) == 1:
        command, name = "save", words[0]
    else:
        raise ValueError("watch takes one agent name, or test or off and then a name")
    if command == "off":
        defn = service.watch_off(name, root)
        print(f"{defn.label} is not a watch now.")
        return EXIT_OK
    if command == "test":
        result = service.test_watch(name, root)
        for page in result.pages:
            print(f"{page.address}: {page.state}" + (f" ({page.reason})" if page.reason else ""))
            if page.text:
                print(page.text)
        print(f"Would send: {'yes' if result.would_fire else 'no'}. {result.why}")
        if result.message:
            print(result.message)
        return EXIT_OK
    if not args.url or not args.rule:
        raise ValueError("watch needs --url and --rule")
    value = ""
    if args.below is not None:
        value = f"below {args.below:g}"
    elif args.above is not None:
        value = f"above {args.above:g}"
    between = args.between or ("", "")
    defn = service.save_watch(
        name, url=" ".join(args.url), rule=args.rule, text=args.text, start=between[0],
        end=between[1], stop="first" if args.stop_first else "never", value=value,
        urgent=args.urgent, daily_cap=args.cap, repo_root=root)
    print(f"{defn.label} watches {defn.gate_args['url']}.")
    return EXIT_OK


def _cmd_agents_test(args: argparse.Namespace, root: Path | None, *,
                     input_fn=input, run_fn=None) -> int:
    import shutil
    import tempfile
    import threading
    import time

    from whyline.agents import service
    from whyline.tools import approvals

    defn = service.find(args.name, root)
    if defn.gate or defn.watch is not None:
        print("The check-in isn't run in a test. Use its own Test for that.")
    folder = Path(tempfile.mkdtemp(prefix="whyline-test-"))
    done = threading.Event()
    asked: set[tuple[str, int]] = set()

    def watch_approvals() -> None:
        while not done.is_set():
            for item in approvals.pending(run_folder=folder):
                if (item.run_id, item.n) in asked:
                    continue
                asked.add((item.run_id, item.n))
                try:
                    reply = input_fn(f"Approve {item.tool} ({item.arguments})? [y/N]: ")
                except EOFError:
                    reply = ""
                approve = str(reply).strip().lower() in ("y", "yes")
                try:
                    approvals.answer(item.run_id, item.n, approve, run_folder=folder)
                except approvals.ApprovalError:
                    pass
            time.sleep(0.1)

    watcher = threading.Thread(target=watch_approvals, daemon=True)
    watcher.start()
    try:
        result = service.test(
            defn,
            request=getattr(args, "request", "") or "",
            progress=lambda line: print(f"· {line}"),
            run_fn=run_fn,
            run_folder=folder,
        )
    finally:
        done.set()
        watcher.join(timeout=1.0)
        shutil.rmtree(folder, ignore_errors=True)

    meta = f"{result.cli} · {result.seconds:.1f}s" if result.cli else f"{result.seconds:.1f}s"
    print(meta)
    for call in result.tool_calls:
        print(f"  {call.get('tool', '')} ({call.get('decision', '')})")
    if result.error:
        print(result.error, file=sys.stderr)
        return EXIT_ERROR
    if result.answer:
        print(result.answer, end="" if result.answer.endswith("\n") else "\n")
    return EXIT_OK


def cmd_agents(args: argparse.Namespace) -> int:
    from whyline.agents import definitions as d, records, service

    if args.agents_command == "scheduler":
        return _cmd_agents_scheduler(args)
    if args.agents_command == "settings":
        from whyline.agents import defaults

        if args.path is None:
            print(defaults.folder())
            return EXIT_OK
        try:
            print(defaults.set_folder(args.path))
        except defaults.DefaultsError as error:
            print(str(error), file=sys.stderr)
            return EXIT_USAGE
        return EXIT_OK
    if args.agents_command == "mail-script":
        return _cmd_agents_mail_script(args)
    if args.agents_command == "telegram":
        return _cmd_agents_telegram(args)
    if args.agents_command in ("approvals", "approve", "deny"):
        return _cmd_agents_approvals(args)
    root = _repo_root_or_none()
    try:
        if args.agents_command == "checkin":
            return _cmd_agents_checkin(args, root)
        if args.agents_command in ("schedule", "watch", "start-again"):
            try:
                if args.agents_command == "schedule":
                    return _cmd_agents_schedule(args, root)
                if args.agents_command == "watch":
                    return _cmd_agents_watch(args, root)
                service.start_again(args.name, root)
                return EXIT_OK
            except (service.AgentNotFound, service.Ambiguous, ValueError) as error:
                print(str(error).strip("'\""), file=sys.stderr)
                return EXIT_USAGE
        if args.agents_command == "list":
            found = service.rows(root)
            if not found:
                print(service.NO_AGENTS)
                return EXIT_OK
            for row in found:
                label = row.defn.label if isinstance(row.defn, d.AgentDef) else f"{row.defn.path.name} (broken)"
                print(f"{label:<32} {row.when:<28} {row.status:<14} {row.last_outcome}".rstrip())
                if isinstance(row.defn, d.AgentDef) and row.description:
                    print(f"  {row.description}")
            return EXIT_OK
        if args.agents_command == "models":
            from whyline import models as model_catalog

            if args.add or args.remove:
                (model_catalog.add if args.add else model_catalog.remove)(args.cli, args.add or args.remove)
                return EXIT_OK
            mine = set(model_catalog._added(model_catalog._entry(model_catalog._load(), args.cli)))
            for _label, model_id in model_catalog.options(args.cli, refresh=args.refresh):
                print(f"{model_id} (added by you)" if (model_id, model_id) in mine else model_id)
            return EXIT_OK
        if args.agents_command == "templates":
            from whyline.agents import templates

            found_templates = templates.list_templates()
            if not found_templates:
                print("No templates found.")
                return EXIT_OK
            for item in found_templates:
                print(f"{item.name:<20} {item.title:<24} {item.about}".rstrip())
            return EXIT_OK
        if args.agents_command == "new":
            import dataclasses

            from whyline.agents import templates

            wanted = {}
            for item in args.model_for:
                cli_name, sep, model_id = item.partition("=")
                if not sep or not cli_name.strip() or not model_id.strip():
                    print(f"--model-for needs CLI=ID, not '{item}'.", file=sys.stderr)
                    return EXIT_USAGE
                wanted[cli_name.strip()] = model_id.strip()
            built = templates.build(args.template, args.name, args.workdir)
            if args.description is not None:
                built = dataclasses.replace(built, description=args.description.strip())
            if not built.description.strip():
                print("Add a description: one line on what this agent is for.", file=sys.stderr)
                return EXIT_USAGE
            if args.model or wanted:
                if args.model:
                    wanted.setdefault(built.runner, args.model.strip())
                built = dataclasses.replace(built, model="", models={**built.models, **wanted})
            defn = templates.create(args.template, args.name, args.workdir, defn=built)
            home_s = Path.home().as_posix().rstrip("/")
            shown = defn.path.as_posix()
            if home_s and shown.startswith(home_s + "/"):
                shown = "~" + shown[len(home_s):]
            print(f"Created {defn.label} in {defn.workdir} ({shown}).")
            print(
                f"Not accepted yet: review with `whyline agents show {defn.name}`, "
                f"then run `whyline agents accept {defn.name}`."
            )
            return EXIT_OK
        if args.agents_command == "draft":
            import json
            from whyline.agents import deliveries, draft

            kind = "repo" if args.repo else "personal"
            if kind == "repo" and root is None:
                print("Not inside a git repository; drop --repo for a personal agent.", file=sys.stderr)
                return EXIT_USAGE
            try:
                result = draft.create(args.description, kind=kind, repo_root=root)
            except draft.DraftError as error:
                print(str(error), file=sys.stderr)
                return EXIT_USAGE
            saved_path = d.save(result.defn) if args.save else None
            if saved_path is not None and result.delivery:
                deliveries.save(result.defn.agent_id, draft.delivery_of(result.delivery))
            if args.as_json:
                payload = {
                    "toml": d.render(result.defn),
                    "draft": draft.to_dict(result),
                    "missing": list(result.missing),
                    "notes": list(result.notes),
                    "drafted": list(result.drafted),
                    "delivery": result.delivery,
                }
                if saved_path is not None:
                    payload["saved"] = str(saved_path)
                print(json.dumps(payload, indent=2))
                return EXIT_OK
            print(d.render(result.defn), end="")
            if result.delivery:
                print(f"\nDelivers to: {result.delivery}")
            if result.missing:
                print("\nWhat's missing:")
                for item in result.missing:
                    print(f"- {item}")
            if result.notes:
                print("\nChanged for safety:")
                for item in result.notes:
                    print(f"- {item}")
            if saved_path is not None:
                print(f"\nSaved {result.defn.label} to {saved_path} (not accepted yet).")
            return EXIT_OK
        if args.agents_command == "limit":
            from whyline.tools.cli import agents_limit

            return agents_limit(args, root)
        if args.agents_command == "tick":
            return _cmd_agents_tick()
        if args.agents_command == "show":
            defn = service.find(args.name, root)
            print(d.render(defn), end="")
            print(service.describe(defn))
            return EXIT_OK
        if args.agents_command == "describe":
            import dataclasses

            defn = service.find(args.name, root)
            if not args.text.strip():
                print("Add a description: one line on what this agent is for.", file=sys.stderr)
                return EXIT_USAGE
            updated = dataclasses.replace(defn, description=args.text.strip())
            d.parse(
                d.render(updated),
                kind=updated.kind,
                path=updated.path,
                repo_root=updated.root if updated.kind == "repo" else None,
            )
            d.save(updated)
            return EXIT_OK
        if args.agents_command == "starters":
            import dataclasses

            defn = service.find(args.name, root)
            if args.add is None and args.remove is None:
                if not defn.starters:
                    print("No starter prompts.")
                else:
                    for idx, starter in enumerate(defn.starters, 1):
                        print(f"{idx}. {starter}")
                return EXIT_OK
            starters = list(defn.starters)
            if args.add is not None:
                text = args.add.strip()
                if not text:
                    print("Starter prompt cannot be empty.", file=sys.stderr)
                    return EXIT_USAGE
                starters.append(text)
            else:
                n = args.remove
                if n < 1 or n > len(starters):
                    print(f"Starter {n} does not exist (agent has {len(starters)}).", file=sys.stderr)
                    return EXIT_USAGE
                starters.pop(n - 1)
            updated = dataclasses.replace(defn, starters=tuple(starters))
            d.parse(
                d.render(updated),
                kind=updated.kind,
                path=updated.path,
                repo_root=updated.root if updated.kind == "repo" else None,
            )
            d.save(updated)
            return EXIT_OK
        if args.agents_command == "calls":
            import dataclasses

            defn = service.find(args.name, root)
            if args.add is None and args.remove is None:
                if not defn.calls:
                    print("No called agents.")
                else:
                    for target, perm in sorted(defn.calls.items()):
                        print(f"{target}  {perm}")
                return EXIT_OK
            calls = dict(defn.calls)
            if args.add is not None:
                target = args.add.strip()
                if not target:
                    print("Agent name cannot be empty.", file=sys.stderr)
                    return EXIT_USAGE
                calls[target] = "allowed" if args.allowed else "ask"
            else:
                target = args.remove.strip()
                if target not in calls:
                    print(f"{defn.name} does not call {target}.", file=sys.stderr)
                    return EXIT_USAGE
                del calls[target]
            updated = dataclasses.replace(defn, calls=calls)
            d.parse(
                d.render(updated),
                kind=updated.kind,
                path=updated.path,
                repo_root=updated.root if updated.kind == "repo" else None,
            )
            d.save(updated)
            return EXIT_OK
        if args.agents_command == "test":
            return _cmd_agents_test(args, root)
        if args.agents_command == "run":
            if getattr(args, "occurrence", None) is not None:
                return _cmd_agents_run_occurrence(args.occurrence)
            if not args.name:
                print("Run needs an agent name, or --occurrence ID.", file=sys.stderr)
                return EXIT_USAGE
            req = getattr(args, "request", "") or ""
            run_kwargs = {"progress": lambda line: print(f"· {line}")}
            if req:
                run_kwargs["request"] = req
            record = service.run_now(args.name, root, **run_kwargs)
            print(f"{record.outcome}: {record.reason}" if record.reason else record.outcome)
            print(records.read_final(record.run_id), end="")
            return EXIT_OK if record.outcome.startswith("succeeded") else EXIT_ERROR
        if args.agents_command == "deliver":
            return _cmd_agents_deliver(args, root)
        if args.agents_command == "resend":
            return _cmd_agents_resend(args, root)
        if args.agents_command in ("history", "runs"):
            from datetime import datetime
            from whyline.agents import deliver

            for r in service.history(args.name, root, args.n):
                status = deliver.status_text(r)
                line = f"{r.started[:16].replace('T', ' ')}  {r.source:<9} {r.cli:<12} {r.outcome}"
                print(f"{line}  {status}" if status else line)
                for called in records.calls_of(r.run_id):
                    secs = 0
                    if called.started and called.ended:
                        try:
                            secs = max(
                                0,
                                round(
                                    (
                                        datetime.fromisoformat(called.ended)
                                        - datetime.fromisoformat(called.started)
                                    ).total_seconds()
                                ),
                            )
                        except ValueError:
                            secs = 0
                    outcome_label = "ok" if called.outcome.startswith("succeeded") else "failed"
                    print(f"  called {called.agent_name} · {secs}s · {outcome_label}")
            return EXIT_OK
        if args.agents_command == "delete":
            if not args.yes:
                print("This deletes the agent and its schedule. Re-run with --yes.", file=sys.stderr)
                return EXIT_USAGE
            service.delete(args.name, root)
            return EXIT_OK
        if args.agents_command == "trigger":
            if args.name in ("idea", "ideas", "inbox", "idea-inbox", "email"):
                from whyline.ideas import email_in, store

                conn = store.connect()
                try:
                    for f in args.file or []:
                        email_in.handle(conn, Path(f))
                finally:
                    conn.close()
                return EXIT_OK
            try:
                service.trigger(args.name, root, args.file or [])
            except service.TooSoon as error:
                print(str(error), file=sys.stderr)
                # Spec exit 3: the gap has not passed. Same number as
                # EXIT_UNINITIALISED; the stderr line is how a caller tells them apart.
                return 3
            return EXIT_OK
        getattr(service, args.agents_command)(args.name, root)
        return EXIT_OK
    except (service.AgentNotFound, service.Ambiguous, ValueError) as error:
        print(str(error).strip("'\""), file=sys.stderr)
        return EXIT_ERROR


def cmd_relay(args: argparse.Namespace) -> int:
    if args.args and args.args[0] == "settings":
        return _relay_settings(args.args[1:])
    try:
        from whyline_relay import cli as relay_cli
    except ModuleNotFoundError as error:
        if error.name != "whyline_relay":
            raise
        print(relay_install_hint(), file=sys.stderr)
        return EXIT_ERROR
    if args.args and args.args[0] == "rounds":
        return _relay_rounds(args.args[1:])
    relay_args = list(args.args or [])
    if relay_args and relay_args[0] == "start" and not ({"--help", "-h"} & set(relay_args)):
        stale_ok = "--stale-ok" in relay_args
        if stale_ok:
            relay_args = [arg for arg in relay_args if arg != "--stale-ok"]
        from whyline import gitflow

        root = _relay_repo_root(relay_args)
        fresh = gitflow.before_start(root)
        if fresh.detail:
            print(fresh.detail)
        if fresh.state in ("behind_dirty", "diverged") and not stale_ok:
            print("Use --stale-ok to start anyway.", file=sys.stderr)
            return 2
    if relay_args and relay_args[0] in ("start", "resume") and not ({"--help", "-h"} & set(relay_args)):
        from whyline.console import relay_process

        root = _relay_repo_root(relay_args)
        try:
            launch = relay_process.prepare_worktree_launch(root, relay_args)
        except (RuntimeError, OSError) as error:
            print(f"Could not prepare the plan's worktree: {error}", file=sys.stderr)
            return 2
        if launch.switched:
            if relay_args[0] == "start":
                print(f"Plan worktree: {launch.root}")
            relay_args = _replace_repo_arg(launch.args, launch.root)
        else:
            relay_args = launch.args
        _commit_raaid_log(relay_args)
    return relay_cli.main(relay_args, prog="whyline relay")


def _replace_repo_arg(argv: list[str], root: Path) -> list[str]:
    out: list[str] = []
    replaced = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--repo" and i + 1 < len(argv):
            out.extend(["--repo", str(root)])
            replaced = True
            i += 2
            continue
        if arg.startswith("--repo="):
            out.append(f"--repo={root}")
            replaced = True
            i += 1
            continue
        out.append(arg)
        i += 1
    if not replaced:
        out.extend(["--repo", str(root)])
    return out


def _relay_repo_root(argv: list[str]) -> Path:
    root = Path.cwd()
    for i, arg in enumerate(argv):
        if arg == "--repo" and i + 1 < len(argv):
            root = Path(argv[i + 1])
        elif arg.startswith("--repo="):
            root = Path(arg.removeprefix("--repo="))
    return root


def _relay_settings(rest: list[str]) -> int:
    """`whyline relay settings [start_from_latest on|off | deliver pr|direct]`."""
    from whyline import delivery, gitflow

    if not rest:
        state = "on" if gitflow.start_from_latest() else "off"
        print(f"start_from_latest: {state}")
        print(f"deliver: {delivery.deliver_as(Path.cwd())}")
        return EXIT_OK
    key = rest[0].replace("-", "_")
    if key == "start_from_latest" and len(rest) == 2:
        raw = rest[1].strip().lower()
        if raw in ("on", "true", "1", "yes"):
            value = True
        elif raw in ("off", "false", "0", "no"):
            value = False
        else:
            print(f"start_from_latest must be on or off, not {rest[1]!r}", file=sys.stderr)
            return EXIT_ERROR
        gitflow.save_start_from_latest(value)
        print(f"start_from_latest: {'on' if value else 'off'}")
        return EXIT_OK
    if key == "deliver":
        if len(rest) == 1:
            print(f"deliver: {delivery.deliver_as(Path.cwd())}")
            return EXIT_OK
        if len(rest) == 2:
            try:
                saved = delivery.save_deliver_as(Path.cwd(), rest[1])
            except ValueError as error:
                print(str(error), file=sys.stderr)
                return EXIT_ERROR
            print(f"deliver: {saved}")
            return EXIT_OK
    print(
        "usage: whyline relay settings [start_from_latest on|off | deliver pr|direct]",
        file=sys.stderr,
    )
    return EXIT_ERROR


def _commit_raaid_log(argv: list[str]) -> None:
    """The log whyline writes by itself must not fail the relay's clean-tree check."""
    if {"--allow-dirty", "--dry-run", "--help", "-h"} & set(argv):
        return
    from whyline.raaid import store as raaid_store

    raaid_store.commit_log(_relay_repo_root(argv))
    if argv[:1] == ["start"]:  # a resumed task's base commit must not move
        from whyline.sdlc import pending

        pending.commit(_relay_repo_root(argv))


def _relay_rounds(rest: list[str]) -> int:
    """`whyline relay rounds [N]`: print the round cap, or save N."""
    from whyline.console import relay_ops

    root = Path.cwd()
    if len(rest) > 1:
        print("usage: whyline relay rounds [N]", file=sys.stderr)
        return EXIT_ERROR
    if not rest:
        print(f"Round cap: {relay_ops.setup_max_rounds(root)}")
        return EXIT_OK
    try:
        rounds = relay_ops.save_max_rounds(root, rest[0])
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return EXIT_ERROR
    print(f"Round cap: {rounds}")
    return EXIT_OK


def cmd_raaid(args: argparse.Namespace) -> int:
    from whyline.raaid.cli import run

    return run(args)


COMMANDS = {
    "explain": cmd_explain,
    "note": cmd_note,
    "attach": cmd_attach,
    "retract": cmd_retract,
    "decisions": cmd_decisions,
    "ledger": cmd_ledger,
    "doctor": cmd_doctor,
    "handoff": cmd_handoff,
    "claim": cmd_claim,
    "release": cmd_release,
    "brief": cmd_brief,
    "sync": cmd_sync,
    "run": cmd_run,
    "relay": cmd_relay,
    "timeline": cmd_timeline,
    "status": cmd_status,
    "init": cmd_init,
    "account": cmd_account,
    "model": cmd_model,
    "console": cmd_console,
    "agents": cmd_agents,
    "idea": cmd_idea,
    "jobs": cmd_jobs,
    "workflow": cmd_workflow,
    "security": cmd_security,
    "ask": cmd_ask,
    "queue": cmd_queue,
    "research": cmd_research,
    "docs": cmd_docs,
    "cred": cmd_cred,
    "tools": cmd_tools,
    "connector": cmd_connector,
    "raaid": cmd_raaid,
    "relay-safety": cmd_relay_safety,
    "settings": cmd_settings,
    "pr": cmd_pr,
    "project": cmd_project,
}


def main(argv: list[str] | None = None) -> int:
    from whyline.release import cli as release_cli

    tokens = sys.argv[1:] if argv is None else argv
    # `whyline release` also releases ownership claims (positional TASK), so the
    # project-release verbs are routed here before that parser sees them.
    if len(tokens) > 1 and tokens[0] == "release" and tokens[1] in release_cli.VERBS:
        return release_cli.main(tokens[1:])
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        if run_entry_menu():
            return EXIT_OK
        parser.print_usage(sys.stderr)
        return EXIT_USAGE
    return COMMANDS[args.command](args)


def entry() -> None:
    # Read-only git calls (the console's `git status` poll runs several times a
    # second) must not take .git/index.lock, or a relay's `git add` collides
    # with them. This turns off only optional locks; add and commit still lock.
    os.environ.setdefault("GIT_OPTIONAL_LOCKS", "0")
    raise SystemExit(main())
