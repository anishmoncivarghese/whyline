"""`whyline connector`: connect whyline agents to the Claude desktop app.

Exit codes: 0 ok, 1 refused or failed, 2 bad usage.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys

from whyline.connector import agents, claude_app, jobs, serve as serve_mod, settings

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2

_PUBLIC_COMMANDS = ("serve", "setup", "remove", "status", "settings")


def add_parser(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser(
        "connector",
        help="Ask whyline agents from the Claude desktop app",
        description="Manage and run the MCP connector for the Claude desktop app.",
    )
    sub = parser.add_subparsers(dest="connector_command", metavar="command")
    sub.add_parser("serve", help="Run the MCP server for the Claude app (stdio)")
    sub.add_parser("setup", help="Add whyline to the Claude desktop app")
    sub.add_parser("remove", help="Remove whyline from the Claude desktop app")
    sub.add_parser("status", help="Show connector status, agents, projects and limits")

    settings_parser = sub.add_parser("settings", help="Show or change connector limits")
    settings_parser.add_argument(
        "--max-running",
        type=int,
        default=None,
        metavar="N",
        help="Maximum concurrent questions (1-6)",
    )
    settings_parser.add_argument(
        "--ask-minutes",
        type=int,
        default=None,
        metavar="N",
        help="Minutes before a question times out (1-30)",
    )

    # Hidden from `whyline connector --help` by omitting help=.
    ask_parser = sub.add_parser("_ask", description="Run one connector question (internal)")
    ask_parser.add_argument("job_id", metavar="ID")


def _serve(_args: argparse.Namespace) -> int:
    return serve_mod.serve()


def _setup(_args: argparse.Namespace) -> int:
    whyline_path = shutil.which("whyline")
    if whyline_path is None:
        print("whyline isn't on your PATH", file=sys.stderr)
        return EXIT_ERROR
    try:
        message = claude_app.add(whyline_path, os.environ.get("PATH", ""))
    except claude_app.ClaudeAppError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_ERROR
    print(message)
    return EXIT_OK


def _remove(_args: argparse.Namespace) -> int:
    try:
        message = claude_app.remove()
    except claude_app.ClaudeAppError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_ERROR
    print(message)
    return EXIT_OK


def _status(_args: argparse.Namespace) -> int:
    try:
        cfg = settings.load()
    except settings.SettingsError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_ERROR

    app = claude_app.status()
    agent_rows = agents.readiness()
    project_map = settings.projects()

    print(f"Claude app: {app.state}")
    print(f"whyline path: {app.whyline_path or 'not set'}")
    print(f"PATH saved: {app.path_saved_at or 'never'}")

    print("Agents:")
    for row in agent_rows:
        detail = "ready" if row.ready else row.why
        print(f"  {row.name}: {detail}")

    print("Projects:")
    if project_map:
        for name in sorted(project_map):
            print(f"  {name}: {project_map[name]}")
    else:
        print("  none")

    print("Limits:")
    print(f"  max_running: {cfg.max_running}")
    print(f"  ask_minutes: {cfg.ask_minutes}")
    return EXIT_OK


def _settings(args: argparse.Namespace) -> int:
    try:
        current = settings.load()
        if args.max_running is not None or args.ask_minutes is not None:
            updated = settings.ConnectorSettings(
                max_running=(
                    current.max_running
                    if args.max_running is None
                    else args.max_running
                ),
                ask_minutes=(
                    current.ask_minutes
                    if args.ask_minutes is None
                    else args.ask_minutes
                ),
            )
            settings.save(updated)
            current = updated
    except settings.SettingsError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_ERROR

    print(f"max_running: {current.max_running}")
    print(f"ask_minutes: {current.ask_minutes}")
    return EXIT_OK


def _ask(args: argparse.Namespace) -> int:
    try:
        jobs.run_job(args.job_id)
    except jobs.UnknownJob as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_ERROR
    return EXIT_OK


_HANDLERS = {
    "serve": _serve,
    "setup": _setup,
    "remove": _remove,
    "status": _status,
    "settings": _settings,
    "_ask": _ask,
}


def run(args: argparse.Namespace) -> int:
    command = getattr(args, "connector_command", None)
    handler = _HANDLERS.get(command)
    if handler is None:
        print(
            "usage: whyline connector {" + ",".join(_PUBLIC_COMMANDS) + "}",
            file=sys.stderr,
        )
        return EXIT_USAGE
    return handler(args)
