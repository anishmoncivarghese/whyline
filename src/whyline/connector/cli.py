"""`whyline connector`: connect whyline agents to the Claude desktop app.

Exit codes: 0 ok, 1 refused or failed, 2 bad usage.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys

from whyline.connector import agents, claude_app, codex_app, jobs, serve as serve_mod, settings

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2

_PUBLIC_COMMANDS = ("serve", "setup", "remove", "status", "settings", "workflow")


def add_parser(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser(
        "connector",
        help="Connect Claude and Codex to Whyline agents and workflows",
        description="Manage the local Whyline MCP connectors.",
    )
    sub = parser.add_subparsers(dest="connector_command", metavar="command")
    server = sub.add_parser("serve", help="Run the MCP server (stdio)")
    server.add_argument("--workflows", action="store_true", help="Expose lifecycle tools, including publishing")
    for name, help_text in (("setup", "Add Whyline to a client"),
                            ("remove", "Remove Whyline from a client"),
                            ("status", "Show connector status, agents, projects and limits")):
        client = sub.add_parser(name, help=help_text)
        client.add_argument("--client", choices=("claude", "codex"), default="claude")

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
    worker = sub.add_parser("_workflow", description="Run one lifecycle job (internal)")
    worker.add_argument("job_id")
    from whyline.connector import workflows
    workflow = sub.add_parser("workflow", help="Run or inspect lifecycle jobs (also in Settings → Connectors)")
    actions = workflow.add_subparsers(dest="workflow_action", required=True)
    start = actions.add_parser("start")
    start.add_argument("project")
    start.add_argument("operation", choices=workflows.OPERATIONS)
    start.add_argument("--options", default="{}", help="JSON workflow options")
    inspect = actions.add_parser("status")
    inspect.add_argument("job_id", nargs="?")
    project = actions.add_parser("project")
    project.add_argument("project")
    resume = actions.add_parser("resume")
    resume.add_argument("job_id")
    resume.add_argument("--answer", default="")
    resume.add_argument("--allow-dirty", action="store_true")
    stop = actions.add_parser("stop")
    stop.add_argument("job_id")


def _serve(args: argparse.Namespace) -> int:
    return serve_mod.serve(workflows=True) if args.workflows else serve_mod.serve()


def _setup(args: argparse.Namespace) -> int:
    whyline_path = shutil.which("whyline")
    if whyline_path is None:
        print("whyline isn't on your PATH", file=sys.stderr)
        return EXIT_ERROR
    try:
        client = codex_app if args.client == "codex" else claude_app
        message = client.add(whyline_path, os.environ.get("PATH", ""))
    except (claude_app.ClaudeAppError, codex_app.CodexAppError) as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_ERROR
    print(message)
    return EXIT_OK


def _remove(args: argparse.Namespace) -> int:
    try:
        client = codex_app if args.client == "codex" else claude_app
        message = client.remove()
    except (claude_app.ClaudeAppError, codex_app.CodexAppError) as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_ERROR
    print(message)
    return EXIT_OK


def _status(args: argparse.Namespace) -> int:
    try:
        cfg = settings.load()
    except settings.SettingsError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_ERROR

    app = (codex_app if args.client == "codex" else claude_app).status()
    agent_rows = agents.readiness()
    project_map = settings.projects()

    print(f"{'Codex' if args.client == 'codex' else 'Claude app'}: {app.state}")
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


def _workflow(args: argparse.Namespace) -> int:
    import json
    from whyline.connector import workflows
    try:
        if args.connector_command == "_workflow":
            workflows.run_job(args.job_id)
            return EXIT_OK
        action = args.workflow_action
        if action == "start":
            result = workflows.start(args.project, args.operation, json.loads(args.options))
        elif action == "project":
            result = workflows.project_status(args.project)
        elif action == "resume":
            result = workflows.resume(args.job_id, answer=args.answer, allow_dirty=args.allow_dirty)
        elif action == "stop":
            result = workflows.stop(args.job_id)
        else:
            result = workflows.get(args.job_id) if args.job_id else workflows.recent()
        print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
        return EXIT_OK
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_ERROR


_HANDLERS = {
    "serve": _serve,
    "setup": _setup,
    "remove": _remove,
    "status": _status,
    "settings": _settings,
    "_ask": _ask,
    "workflow": _workflow,
    "_workflow": _workflow,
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
