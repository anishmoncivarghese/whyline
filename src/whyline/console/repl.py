"""whyline console's REPL: ties the session, adapters, and editor together.
The render loop below is the only place in this package that prints --
every adapter returns a SessionEvent instead (see session.py).
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from whyline.console import adapters, editor
from whyline.console.session import ConsoleSession, SessionEvent


def _exec(binary: str, argv: list[str]) -> None:
    os.execvp(binary, argv)


# `whyline relay setup`, not `whyline-relay setup`: installed as whyline's
# dependency, the relay's own executable isn't on PATH.
RELAY_SETUP = ("whyline", ["whyline", "relay", "setup"])
_RELAY_MISSING = (
    "Chat and Relay need whyline-relay, which is missing from this install. "
    "Run: uv tool install --reinstall whyline"
)
NO_SUBSCRIPTIONS = (
    "No AI subscriptions are enabled. Open Settings and choose the providers Whyline may use."
)


def provider_enabled(info: object) -> bool:
    """True when this status row is an enabled subscription.

    `agent_status` always includes `enabled`. A stub without that key stays
    listed so unavailable providers can still show as `!`.
    """
    if not isinstance(info, dict):
        return False
    if "enabled" in info:
        return bool(info["enabled"])
    return True


SLASH_COMMANDS = (
    "/model",
    "/login",
    "/timeout",
    "/brainstorm",
    "/repo",
    "/backups",
    "/reset-backup",
    "/route",
    "/status",
    "/handoff",
    "/stop",
    "/history",
    "/help",
    "/exit",
)
_PREFIX = {"error": "⚠ ", "pause": "⏸ ", "input": "› "}

# One line per command in /help -- a bare list of names told the user
# what exists but not what any of it was for.
_COMMAND_HELP = {
    "/model": "/model claude opus      pick the chat agent (and model); /model alone lists them,\n"
    "                          /model refresh re-checks what's installed and logged in",
    "/login": "/login claude           sign in with the agent's own login, then re-check",
    "/timeout": "/timeout 30             the limit is per attempt (5, 15, 30, 45, 60, or none);\n"
    "                          provider limits still apply. Scheduled Agents accept only 1–240 minutes.\n"
    "                          /timeout alone shows it",
    "/brainstorm": "/brainstorm             several models research a topic, one writes it up",
    "/repo": "/repo ~/other-project   show or switch the repository (clears this transcript)",
    "/backups": "/backups               shared fallback chain, and any sticky failover",
    "/reset-backup": "/reset-backup          back to the saved chat agent; the chain stays",
    "/route": "/route <mode>           switch to chat, relay or agents",
    "/status": "/status                 repo and relay status",
    "/handoff": "/handoff                the most recent handoff",
    "/stop": "/stop                   cancel the reply in flight",
    "/history": "/history                everything shown this session",
    "/help": "/help                   this help",
    "/exit": "/exit                   quit the console",
}


def whyline_subcommands() -> dict[str, str]:
    """Name → one-line help, from the whyline CLI parser.

    New subcommands show up here on their own. `help=` lives on the
    subparsers action, not on the parser, whose description is usually empty.
    """
    import argparse

    from whyline import cli

    parser = cli.build_parser()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            helps = {item.dest: item.help or "" for item in action._choices_actions}
            return {
                name: (choice.description or helps.get(name) or getattr(choice, "help", "") or "")
                for name, choice in action.choices.items()
            }
    return {}


def _help_text() -> str:
    lines = [
        "Modes:",
        "  Chat     talk to the active agent (see /model)",
        "  Relay    Plan makes plan.md, Set up picks roles and starts; or type\n"
        "           doctor, status, start, resume\n"
        "           manual  confirm a release's manual checks",
        "  Agents   list, run <name> [text], edit/delete/history/pause/resume/accept <name>\n"
        "           Each new agent has a one-line description (shown in the list) and up to\n"
        "           4 starter prompts (one-tap choices in Run and Telegram). In New agent,\n"
        "           use Describe it (e.g. \"Every weekday at 9am, check my open PRs and\n"
        "           summarise on Telegram\" or \"Review dependencies every Monday for\n"
        "           security updates\") to draft from your library; check What's missing\n"
        "           and Changed for safety, refine with Change it, or draft via Telegram\n"
        "           (new agent <description>) or `whyline agents draft`. A draft is\n"
        "           not saved until you check it and press Save. Use Test in the agent form (or whyline\n"
        "           agents test <name>) to try an agent in a temp folder: no record, state,\n"
        "           gate, report or delivery, and writes ask first. Can call lets an agent\n"
        "           call other described agents (Ask first by default, or Allowed; terminal:\n"
        "           whyline agents calls). A called agent uses only its own tools; limits\n"
        "           are depth 2, 5 calls per run and no loops. If a called agent changes,\n"
        "           its caller needs review before running again. Agents → Runs (and\n"
        "           whyline agents runs) shows called runs under their caller",
        "  Tools    in Agents: Connectors (local MCP servers, imported from Claude and codex),\n"
        "           Skills, Knowledge packs and Credentials (kept in the Keychain). An agent\n"
        "           uses each tool as Allowed or Ask first; Ask first waits up to 10 minutes\n"
        "           for Approve or Deny (Agents → Approvals, or whyline agents approve|deny).\n"
        "           grok and Antigravity need a one-time Set up. See docs/agent-tools.md",
        "  Resolve  explain a Set up or Resume problem and fix it with one click",
        "  Continue with <agent>  on a usage-limit or login pause, switch that role to a\n"
        "           ready agent and resume; tick \"Also use as backup next time\" to add it\n"
        "           to the role's backup chain. Set up marks agents that can't run, e.g.\n"
        "           \"antigravity — out of quota until …\". The same readiness from a\n"
        "           terminal: whyline relay roles status",
        "  Chat tab  in Relay, next to All files: ask a read-only agent what the running\n"
        "           relay is doing. It never stops, steers or slows the relay, and it may share\n"
        "           quota with a working agent. History is kept under ~/.whyline/relay-chat/.\n"
        "           From a terminal: whyline ask \"why did it stop?\". Agent, time limit and\n"
        "           snapshot size are in Settings → Relay chat",
        "  Pause    in Relay, stops after the current turn finishes (Pausing… can take a\n"
        "           while: the agent is mid-turn). Pause now stops the agent immediately and\n"
        "           and records the files it left changed; Stop does the same. Resume starts\n"
        "           the next turn after Pause; after Pause now or Stop it starts the cut-off\n"
        "           turn again and tells the agent which files were left changed. Safeguards pause on low battery, Mac wake and quit. Set them\n"
        "           in Settings → Relay safety or run: whyline relay-safety. From a terminal:\n"
        "           whyline-relay pause. See docs/safe-pause.md",
        "  Files    split the console and follow the file the agent is writing",
        "Commands:",
        *(f"  {_COMMAND_HELP[name]}" for name in SLASH_COMMANDS),
        "whyline commands (type them with /):",
    ]
    for name, help_text in whyline_subcommands().items():
        lines.append(f"  /{name}  {help_text}")
    from whyline.console import crashlog

    crash = crashlog.report()
    if crash:
        lines.append(crash)
    return "\n".join(lines)


def _print_event(event: SessionEvent, print_fn) -> None:
    print_fn(f"{_PREFIX.get(event.kind, '')}{event.text}")


_CHAT_TIMEOUT_MINUTES: dict[str, int] = {
    "5": 300,
    "5m": 300,
    "15": 900,
    "15m": 900,
    "30": 1800,
    "30m": 1800,
    "45": 2700,
    "45m": 2700,
    "60": 3600,
    "60m": 3600,
}
_CHAT_TIMEOUT_LABELS: dict[int, str] = {
    300: "5m",
    900: "15m",
    1800: "30m",
    2700: "45m",
    3600: "60m",
}
_TIMEOUT_NO_LIMIT_TOKENS = ("none", "unlimited", "0", "no limit")
_TIMEOUT_USAGE = "Usage: /timeout [5|15|30|45|60|none]"


def _timeout_sentence(seconds: object) -> str:
    if seconds == "none":
        return "Chat timeout: none. Each attempt has no whyline kill timer."
    label = _CHAT_TIMEOUT_LABELS.get(
        seconds if isinstance(seconds, int) and not isinstance(seconds, bool) else 300,
        "5m",
    )
    return f"Chat timeout: {label}. Each attempt gets this limit."


def _timeout_event(session: ConsoleSession, text: str) -> SessionEvent:
    parts = text.strip().split(maxsplit=1)
    if len(parts) == 1:
        return SessionEvent(
            kind="output", text=_timeout_sentence(session.chat_timeout_seconds)
        )
    arg = " ".join(parts[1].split()).lower()
    if arg in _CHAT_TIMEOUT_MINUTES:
        session.chat_timeout_seconds = _CHAT_TIMEOUT_MINUTES[arg]
        sync = getattr(session, "_sync_timeout", None)
        if callable(sync):
            sync()
        return SessionEvent(
            kind="output", text=_timeout_sentence(session.chat_timeout_seconds)
        )
    if arg in _TIMEOUT_NO_LIMIT_TOKENS:
        session.chat_timeout_seconds = "none"
        sync = getattr(session, "_sync_timeout", None)
        if callable(sync):
            sync()
        return SessionEvent(
            kind="output", text=_timeout_sentence(session.chat_timeout_seconds)
        )
    return SessionEvent(kind="error", text=_TIMEOUT_USAGE)


def handle_slash_command(session: ConsoleSession, text: str) -> SessionEvent | None:
    """Handles /help, /status, /handoff, /history, /route, /model,
    /timeout, /backups, and /reset-backup uniformly for both console
    flavors.
    Returns the event to render, or None if `text` isn't one of these at
    all -- the caller should fall through to ordinary dispatch() in that
    case. /exit and /stop stay outside this function on purpose: each
    means something different per console (see the final-cutover design's
    FC4)."""
    if text == "/help":
        return SessionEvent(kind="output", text=_help_text())
    if text == "/status":
        return adapters.run_status(session.root)
    if text == "/handoff":
        return adapters.run_last_handoff(session.root)
    if text == "/history":
        if not session.transcript:
            return SessionEvent(kind="output", text="(nothing yet)")
        lines = [f"{_PREFIX.get(e.kind, '')}{e.text}" for e in session.transcript]
        return SessionEvent(kind="output", text="\n".join(lines))
    if text.startswith("/route"):
        parts = text.split(maxsplit=1)
        chosen = parts[1].strip() if len(parts) == 2 else ""
        if chosen == "command":
            return SessionEvent(
                kind="output",
                text=(
                    "Command mode is gone: type /<whyline command> from any mode, "
                    "e.g. /timeline."
                ),
            )
        if chosen not in ("chat", "relay", "agents"):
            return SessionEvent(kind="error", text="Usage: /route <chat|relay|agents>")
        if chosen == session.mode:
            return SessionEvent(kind="output", text=f"Already in {chosen} mode.")
        if chosen == "relay" and not adapters.relay_is_configured(session.root):
            return SessionEvent(
                kind="needs_setup",
                text="No relay setup found here. Running whyline relay setup...",
            )
        session.mode = chosen
        return SessionEvent(kind="output", text=f"Mode is now {session.mode}.")
    if text.startswith("/model"):
        return _model_event(session, text)
    if text.startswith("/login"):
        return _login_event(text)
    if text.split(maxsplit=1)[:1] == ["/timeout"]:
        return _timeout_event(session, text)
    if text == "/brainstorm" and _is_home(session.root):
        return SessionEvent(kind="error", text=_HOME_REFUSAL)
    if text == "/brainstorm":
        # Each console collects topic/models/passes its own way (a form in
        # the TUI, prompts in the REPL), then calls adapters.run_brainstorm.
        return SessionEvent(kind="needs_brainstorm", text="")
    if text == "/repo" or text.startswith("/repo "):
        return _repo_event(session, text)
    if text.strip() == "/backups":
        return backups_event(session)
    if text.strip() == "/reset-backup":
        return reset_backup_event(session)
    # Console commands above win, including /status over `whyline status`.
    # /console is excluded: it would start another console inside this one.
    if text.startswith("/"):
        parts = text[1:].split()
        if parts:
            head, *rest = parts
            # Bare /agents is still the relay-chat command (it lists chat
            # agents). The saved-agents CLI always takes a subcommand, so
            # only `/agents list` and the rest go through.
            if head == "agents" and not rest:
                return None
            if head in whyline_subcommands() and head != "console":
                return adapters.run_whyline_command([head, *rest])
    return None


def _is_home(root: Path) -> bool:
    try:
        return root.resolve() == Path.home().resolve()
    except OSError:
        return False


_HOME_REFUSAL = (
    "Not running agents here: this console is in your home directory's git "
    "repo, where every agent turn commits, and which is too large for git to "
    "handle quickly. Switch to your project with /repo <path> (a new project "
    "folder needs `git init` and `whyline init` first)."
)


def home_repo_warning(root: Path, started_in: Path) -> str | None:
    """Said once at startup when the console landed on the home-directory
    repo -- typically because the folder it was started in (a new project)
    has no git repo of its own, so the search walked up to ~."""
    if not _is_home(root):
        return None
    where = ""
    try:
        if started_in.resolve() != root.resolve():
            where = (
                f" You started in {started_in}, which has no git repo of its own, "
                "so whyline walked up to the one in your home directory."
            )
    except OSError:
        pass
    return (
        "Warning: this console is working in your home directory's git repo (~)."
        + where
        + f" To work on that folder as its own project: cd {started_in} && git init "
        "&& whyline init, then start whyline there (or /repo it). Chat, Relay and "
        "Brainstorm are disabled in the home repo."
    )


# Commands people bring over from `whyline relay chat`, pointed at their
# console equivalents instead of being sent to the agent as a message.
_RELAY_CHAT_HINTS = {
    "/agents": "here, /model lists every agent and whether it's ready",
    "/default": "here, /model {arg} makes it the chat agent",
    "/history": "here, /history shows this session",
    "/clear": "start a new console session to clear it",
    "/claude": "here, /model claude switches to it",
    "/codex": "here, /model codex switches to it",
    "/agy": "here, /model antigravity switches to it",
    "/grok": "here, /model grok switches to it",
}


# Reset is blocked by the same jobs as a chain edit. The transcript reuses
# that refusal word for word, including from the Backup select's Save path.
RESET_BUSY_TEXT = "Finish or stop the current job before changing the backup chain."


def backup_chain_sentence(chain: list[str] | tuple[str, ...]) -> str:
    """The line Save writes after a chain commit. /backups prints the same words."""
    shown = " → ".join(chain) if chain else "none"
    return f"Backup for this repo: {shown} (chat, brainstorm, and the relay)."


def reset_failover_text(primary: str, chain: list[str] | tuple[str, ...]) -> str:
    shown = " → ".join(chain) if chain else "none"
    return f"Back to {primary}. The chain is still {shown}."


def clear_chat_override(root: Path, primary: str) -> None:
    """Drop one chat override. The chain and active-roles.json stay."""
    from whyline_relay import failover

    failover.clear_overrides(
        root, role=primary, storage_path=failover.chat_path(root),
    )


def _saved_primary(root: Path) -> str:
    from whyline import model

    return model.resolve(root)[0]


def _failover_effective(root: Path, primary: str) -> str:
    from whyline_relay import failover

    try:
        return failover.resolve_chat_agent(root, primary)
    except (OSError, ValueError):
        return primary


def backups_event(session: ConsoleSession) -> SessionEvent:
    from whyline.console import relay_ops
    from whyline_relay import config as relay_config

    root = session.root
    try:
        chain = relay_ops.read_backup(root)
    except (relay_config.ConfigError, OSError) as error:
        return SessionEvent(kind="error", text=str(error))
    primary = _saved_primary(root)
    lines = [backup_chain_sentence(chain)]
    effective = _failover_effective(root, primary)
    if effective != primary:
        lines.append(f"Using {effective} for {primary} until reset.")
    return SessionEvent(kind="output", text="\n".join(lines))


def reset_backup_event(session: ConsoleSession) -> SessionEvent:
    """Same clear as the Backup row: the saved primary's chat override only."""
    from whyline.console import relay_ops
    from whyline_relay import config as relay_config

    root = session.root
    try:
        live = relay_ops.live_run(root) is not None
    except (OSError, ValueError):
        live = True
    if live:
        return SessionEvent(kind="error", text=RESET_BUSY_TEXT)
    primary = _saved_primary(root)
    try:
        chain = relay_ops.read_backup(root)
    except (relay_config.ConfigError, OSError) as error:
        return SessionEvent(kind="error", text=str(error))
    try:
        clear_chat_override(root, primary)
    except OSError as error:
        return SessionEvent(kind="error", text=str(error))
    return SessionEvent(kind="output", text=reset_failover_text(primary, chain))


def unknown_command_text(text: str) -> str:
    head, _, rest = text.strip().partition(" ")
    hint = _RELAY_CHAT_HINTS.get(head)
    if hint:
        arg = rest.strip() or "<agent>"
        return f"Unknown command {head} -- that's a `whyline relay chat` command; {hint.format(arg=arg)}."
    names = " ".join(f"/{name}" for name in whyline_subcommands())
    return (
        f"Unknown command {head}. /help lists what this console understands. "
        f"whyline commands: {names}"
    )


def repo_label(root: Path) -> str:
    home = Path.home()
    try:
        shown = "~/" + str(root.relative_to(home))
    except ValueError:
        shown = str(root)
    return f"{root.name}  {shown}"


def context_label(session: ConsoleSession) -> str:
    """"claude · opus" -- who Chat talks to, and with which model."""
    from whyline import model

    agent = session.agent or "claude"
    chosen = model.load(session.root).get(agent) or "default model"
    return f"{agent} · {chosen}"


def _repo_event(session: ConsoleSession, text: str) -> SessionEvent:
    from whyline import paths

    parts = text.split(maxsplit=1)
    if len(parts) == 1:
        return SessionEvent(
            kind="output",
            text=f"Repository: {repo_label(session.root)}. Switch with /repo <path>.",
        )
    target = Path(parts[1].strip()).expanduser()
    if not target.is_absolute():
        target = session.root / target
    if not target.is_dir():
        return SessionEvent(kind="error", text=f"No such directory: {target}")
    root = paths.find_repo_root(target)
    if root is None:
        return SessionEvent(kind="error", text=f"{target} isn't inside a git repository.")
    if root == session.root.resolve():
        return SessionEvent(kind="output", text=f"Already in {root.name}.")
    # Each console asks for confirmation before calling switch_repo().
    return SessionEvent(kind="confirm_repo", text=str(root))


def repo_switch_warning(root: Path) -> str:
    return (
        f"Switch to {root.name}? This clears the transcript on screen and starts a "
        "fresh chat context -- each repository keeps its own chat history and "
        "model settings."
    )


def switch_repo(session: ConsoleSession, root: Path) -> SessionEvent:
    """Moves the whole console to `root` and clears the transcript."""
    from whyline import model, projects

    os.chdir(root)
    session.root = root
    session.transcript.clear()
    session.agent = model.resolve(root)[0]
    try:
        projects.record(root)
    except OSError:
        pass
    note = ""
    if session.mode == "relay" and not adapters.relay_is_configured(root):
        session.mode = "chat"
        note = " The relay isn't set up here, so you're in chat."
    return SessionEvent(kind="output", text=f"Now working in {repo_label(root)}.{note}")


BRAINSTORM_AGENTS = ("claude", "codex", "antigravity", "grok")


def parse_brainstorm_agents(raw: str) -> list[str] | None:
    """"1,2,4", "claude, grok" or "all" -> agent names in the canonical
    order; None if nothing valid was named."""
    raw = raw.strip().lower()
    if raw in ("all", "5"):
        return list(BRAINSTORM_AGENTS)
    chosen = set()
    for token in (t.strip() for t in raw.split(",")):
        if token.isdigit() and 1 <= int(token) <= len(BRAINSTORM_AGENTS):
            chosen.add(BRAINSTORM_AGENTS[int(token) - 1])
        elif token in BRAINSTORM_AGENTS:
            chosen.add(token)
        elif token:
            return None
    return [a for a in BRAINSTORM_AGENTS if a in chosen] or None


_AGENTS_LINE = "Agents: claude, codex, antigravity, grok."

# What to suggest after picking an agent. Never a validated list (see
# model.py): claude's aliases are the ones its own `--help` names, agy can
# list its models itself, and codex/grok have no listing command at all.
_MODEL_HINTS = {
    "claude": "Models: /model claude fable | opus | sonnet, or a full model ID.",
    "codex": "Models: /model codex <model ID>, any model your account accepts.",
    "antigravity": "Models: run `agy models` to list them, then /model antigravity <id>.",
    "grok": "Models: /model grok <model ID>, any model your account accepts.",
}


def _agent_table(session: ConsoleSession) -> str:
    from whyline import account, model

    status = account.agent_status(session.root)
    chosen = model.load(session.root)
    active = session.agent or model.resolve(session.root)[0]
    lines = []
    for agent in account.AGENT_ORDER:
        info = status.get(agent) or {}
        if not provider_enabled(info):
            continue
        mark = "✓" if info.get("available") else "✗"
        line = f"  {agent:<12} {mark} {info.get('label', ''):<30}"
        if info.get("available"):
            line += f"model: {chosen.get(agent) or 'default'}"
            if agent == active:
                line += "  (active)"
        else:
            line += f"-> {info.get('hint')}"
        lines.append(line)
    if not lines:
        return NO_SUBSCRIPTIONS
    return "\n".join(
        ["Agents:", *lines, "Switch with /model <agent> [model]; /model refresh re-checks."]
    )


def _usable_enabled(status: dict) -> list[str]:
    from whyline import account

    return [
        agent
        for agent in account.AGENT_ORDER
        if (status.get(agent) or {}).get("available")
    ]


def _chat_agent(session: ConsoleSession, status: dict) -> str | None:
    """The agent this turn may run, or None when nothing usable is enabled.

    A set session agent that is still available wins. An unset session
    agent uses the saved default when that default is usable, otherwise
    the first usable enabled provider. Claude is never substituted.
    """
    from whyline import model

    usable = _usable_enabled(status)
    agent = session.agent
    if agent and (status.get(agent) or {}).get("available"):
        return agent
    if agent:
        return None
    if not usable:
        return None
    saved = model.resolve(session.root)[0]
    return saved if saved in usable else usable[0]


def _chat_blocked_event(session: ConsoleSession) -> SessionEvent | None:
    """P8 when nothing usable is enabled; otherwise None if this turn can run.

    Never substitutes Claude for a missing or disabled session agent.
    """
    from whyline import account

    status = account.agent_status(session.root)
    if _chat_agent(session, status):
        return None
    if not _usable_enabled(status):
        return SessionEvent(kind="error", text=NO_SUBSCRIPTIONS, accepted=False)
    info = status.get(session.agent) or {}
    label = info.get("label") or "unavailable"
    hint = info.get("hint") or ""
    text = f"{session.agent} isn't available: {label}."
    if hint:
        text = f"{text} {hint}."
    return SessionEvent(kind="error", text=text, accepted=False)


def _unknown_agent(agent: str) -> SessionEvent:
    return SessionEvent(kind="error", text=f"Unknown agent {agent!r}. {_AGENTS_LINE}")


def _login_event(text: str) -> SessionEvent:
    from whyline import account

    parts = text.split()
    if len(parts) != 2:
        return SessionEvent(kind="error", text=f"Usage: /login <agent>. {_AGENTS_LINE}")
    agent = parts[1].lower()
    if agent not in account.AGENT_ORDER:
        return _unknown_agent(agent)
    if agent not in account.LOGIN_COMMANDS:
        return SessionEvent(kind="output", text=f"{agent} has no separate login command. "
                            + account.login_hint(agent) + ".")
    if shutil.which(account.BINARIES[agent]) is None:
        return SessionEvent(
            kind="error", text=f"{agent} isn't installed. Install it, then /model refresh."
        )
    # The console runs the command itself (each console suspends its own
    # screen differently); `text` carries the agent name.
    return SessionEvent(kind="needs_login", text=agent)


def login_argv(agent: str) -> list[str]:
    from whyline import account

    return account.LOGIN_COMMANDS[agent]


def after_login(session: ConsoleSession, agent: str, returncode: int) -> SessionEvent:
    """Re-checks every agent after a login attempt and reports this one."""
    from whyline import account

    account.refresh()
    info = account.agent_status(session.root)[agent]
    if info["available"]:
        return SessionEvent(kind="output", text=f"{agent} is ready ({info['label']}). /model {agent} to use it.")
    note = "" if returncode == 0 else f" (login exited with {returncode})"
    return SessionEvent(
        kind="error", text=f"{agent} still isn't available: {info['label']}{note}. {info['hint']}"
    )


def _model_event(session: ConsoleSession, text: str) -> SessionEvent:
    from whyline import account, model

    parts = text.split(maxsplit=2)
    if len(parts) > 1:
        parts[1] = parts[1].lower()  # "/model Claude" means claude
    if len(parts) == 1:
        return SessionEvent(kind="output", text=_agent_table(session))
    if parts[1] == "refresh":
        account.refresh()
        return SessionEvent(kind="output", text="Re-checked every agent.\n" + _agent_table(session))
    agent = parts[1]
    if agent not in account.AGENT_ORDER:
        return _unknown_agent(agent)
    status = account.agent_status(session.root)
    info = status.get(agent) or {}
    if not provider_enabled(info):
        return SessionEvent(
            kind="error",
            text=f"{agent} isn't available: {info.get('label')}. {info.get('hint')}.",
        )
    if not info.get("available"):
        # Re-check enabled providers before refusing: detection otherwise
        # runs only once, so an agent installed or logged into since then
        # would stay refused. Disabled providers are never probed.
        account.refresh()
        status = account.agent_status(session.root)
        info = status.get(agent) or {}
    if not info.get("available"):
        return SessionEvent(
            kind="error",
            text=f"{agent} isn't available: {info.get('label')}. {info.get('hint')}.",
        )
    if len(parts) == 3:
        model.set_one(session.root, agent, parts[2])
    session.agent = agent
    model.set_default_agent(session.root, agent)
    if agent == "antigravity":
        from whyline.console import relay_ops

        relay_ops.forget_antigravity_decline(session.root)
    current = model.load(session.root).get(agent) or "its default"
    return SessionEvent(
        kind="output",
        text=f"{agent} is now the active chat agent (model: {current}).\n{_MODEL_HINTS[agent]}",
    )


def _run_login(argv: list[str]) -> int:
    """Hands the terminal to the agent's own login; whyline never sees the
    credentials. A missing binary between the check and here is reported
    as a failed login rather than crashing the console."""
    import subprocess

    try:
        return subprocess.run(argv).returncode
    except OSError:
        return 127


def offer_reinstall(prompt_session, print_fn, exec_fn, *, install=None, problem=None) -> bool:
    """The same Reinstall the mouse console offers, as a question. True when
    it ran and the console was re-executed."""
    from whyline import __version__
    from whyline.console import update

    try:
        if (problem or update.install_problem)() is not None:
            return False
    except Exception:
        return False
    answer = _ask(prompt_session, f"Reinstall whyline {__version__} now? [y/N] ")
    if answer is None or answer.lower() not in ("y", "yes"):
        return False
    print_fn("Running: " + " ".join(update.install_argv(__version__, reinstall=True)))
    code = (install or update.install)(__version__, on_line=print_fn, reinstall=True)
    if code != 0:
        print_fn(update.failed_text(code, __version__))
        return False
    print_fn(update.done_text(__version__))
    exec_fn("whyline", ["whyline", "console"])
    return True


def run(
    root: Path, *, print_fn=print, prompt_session=None, exec_fn=None, login_fn=None,
    install_fn=None, problem_fn=None,
) -> None:
    if exec_fn is None:
        exec_fn = _exec
    if login_fn is None:
        login_fn = _run_login
    if prompt_session is None:
        try:
            prompt_session = editor.build_session(root)
        except editor.EditorUnavailable as error:
            print_fn(str(error))
            return
    from whyline import model, projects

    try:
        projects.record(root)
    except OSError:
        pass
    session = ConsoleSession(root=root)
    session.agent = model.resolve(root)[0]
    print_fn("whyline console -- /help for commands, /exit to quit.")
    warning = home_repo_warning(root, Path.cwd())
    if warning:
        print_fn(warning)
    while True:
        try:
            label = session.mode
            if session.mode == "chat":
                label = f"chat · {context_label(session)}"
            text = prompt_session.prompt(f"({label}) > ")
        except (EOFError, KeyboardInterrupt):
            break
        text = text.strip()
        if not text:
            continue
        if text == "/exit":
            break
        if text == "/stop":
            print_fn("Nothing in flight to stop.")
            continue
        try:
            slash_event = handle_slash_command(session, text)
        except KeyboardInterrupt:
            # /<command> used to run inside dispatch, whose Ctrl-C said
            # "Cancelled." and left the console up. Keep that.
            print_fn("Cancelled.")
            continue
        if slash_event is not None:
            if slash_event.kind == "needs_setup":
                print_fn(slash_event.text)
                exec_fn(*RELAY_SETUP)
                return
            if slash_event.kind == "needs_login":
                agent = slash_event.text
                print_fn(f"Opening {agent}'s own login...")
                code = login_fn(login_argv(agent))
                _print_event(session.record(after_login(session, agent, code)), print_fn)
                continue
            if slash_event.kind == "confirm_repo":
                target = Path(slash_event.text)
                answer = _ask(prompt_session, repo_switch_warning(target) + " [y/N] ")
                if answer is None or answer.lower() not in ("y", "yes"):
                    print_fn("Staying put.")
                    continue
                _print_event(session.record(switch_repo(session, target)), print_fn)
                continue
            if slash_event.kind == "needs_brainstorm":
                _brainstorm_prompts(session, prompt_session, print_fn)
                continue
            _print_event(session.record(slash_event), print_fn)
            continue
        if text.startswith("/"):
            print_fn(unknown_command_text(text))
            continue
        print_fn(busy_label(session) + "...")
        try:
            event = dispatch(session, text)
        except KeyboardInterrupt:
            print_fn("Cancelled.")
            continue
        _print_event(session.record(event), print_fn)
        if event.kind == "error" and event.text == _RELAY_MISSING:
            if offer_reinstall(
                prompt_session, print_fn, exec_fn, install=install_fn, problem=problem_fn
            ):
                return


def busy_label(session: ConsoleSession) -> str:
    """What the console says while a reply is pending."""
    if session.mode == "chat":
        return f"{session.agent or 'claude'} is thinking"
    if session.mode == "relay":
        return "relay is working"
    if session.mode == "agents":
        return "agent is working"
    return "running"


_AGENTS_USAGE = (
    "Usage: list | run <name> | edit <name> | delete <name> | history <name> | "
    "pause|resume|accept <name>"
)


def named_row(name: str, root: Path):
    """The list row for `name`, which may be `digest` or `repo:digest`."""
    from whyline.agents import definitions as d
    from whyline.agents import service

    kind = None
    bare = name
    if ":" in name:
        kind, bare = name.split(":", 1)
    matches = []
    for row in service.rows(root):
        defn = row.defn
        if isinstance(defn, d.AgentDef) and defn.name == bare and (kind is None or defn.kind == kind):
            matches.append(row)
    if not matches:
        raise service.AgentNotFound(f"No agent named {bare}")
    if len(matches) > 1:
        raise service.Ambiguous(
            f"Both a repo and a personal agent are named {bare}: "
            f"use repo:{bare} or personal:{bare}"
        )
    return matches[0]


def run_result_text(name: str, rec) -> str:
    """`<name>: <outcome> via <cli>`, plus a backup clause and any reason."""
    text = f"{name}: {rec.outcome} via {rec.cli}"
    backup = getattr(rec, "used_backup", None)
    if backup:
        because = backup.get("because", "") if isinstance(backup, dict) else str(backup)
        text += f" (backup — {because})"
    reason = getattr(rec, "reason", "") or ""
    if reason:
        text += f"\n{reason}"
    return text


def _list_line(row) -> str:
    from whyline.agents import definitions as d

    if isinstance(row.defn, d.Broken):
        label = f"{row.defn.path.name} (broken)"
    else:
        label = row.defn.label
    return f"{label}  {row.when}  {row.status}  {row.last_outcome}"


def _agents_command(session: ConsoleSession, text: str) -> SessionEvent:
    """Typed Agents commands. The TUI streams `run` and opens History itself."""
    from whyline.agents import records, service

    parts = text.split()
    if parts == ["list"]:
        try:
            rows = service.rows(session.root)
        except (service.AgentNotFound, service.Ambiguous, ValueError) as error:
            return SessionEvent(kind="error", text=str(error))
        if not rows:
            return SessionEvent(kind="output", text=service.NO_AGENTS)
        return SessionEvent(kind="output", text="\n".join(_list_line(row) for row in rows))
    if len(parts) >= 2 and parts[0] == "run":
        import re

        match = re.match(r"^\S+\s+(\S+)(?:\s+([\s\S]*))?$", text.strip())
        name = parts[1]
        req = match.group(2) if match and match.group(2) else ""
        try:
            rec = (
                service.run_now(name, session.root, request=req)
                if req
                else service.run_now(name, session.root)
            )
            shown = run_result_text(name, rec)
            try:
                final = records.read_final(rec.run_id).strip()
            except OSError:
                final = ""
            if final:
                shown = f"{shown}\n{final}"
            return SessionEvent(kind="output", text=shown)
        except (service.AgentNotFound, service.Ambiguous, ValueError) as error:
            return SessionEvent(kind="error", text=str(error))
    if len(parts) == 2 and parts[0] in ("history", "pause", "resume", "accept"):
        cmd, name = parts
        try:
            if cmd == "history":
                runs = service.history(name, session.root)
                if not runs:
                    label = named_row(name, session.root).defn.label
                    return SessionEvent(kind="output", text=f"{label} has not run yet.")
                lines = []
                for run in runs:
                    cli = run.cli + (" (backup)" if run.used_backup else "")
                    when = run.started[:16].replace("T", " ")
                    lines.append(f"{when}  {run.source}  {cli}  {run.outcome}")
                return SessionEvent(kind="output", text="\n".join(lines))
            label = named_row(name, session.root).defn.label
            if cmd == "pause":
                service.pause(name, session.root)
                verb = "paused"
            elif cmd == "resume":
                service.resume(name, session.root)
                verb = "resumed"
            else:
                service.accept(name, session.root)
                verb = "accepted on this Mac"
            return SessionEvent(kind="output", text=f"{label}: {verb}")
        except (service.AgentNotFound, service.Ambiguous, ValueError) as error:
            return SessionEvent(kind="error", text=str(error))
    return SessionEvent(kind="error", text=_AGENTS_USAGE)


def _ask(prompt_session, question: str) -> str | None:
    try:
        return prompt_session.prompt(question).strip()
    except (EOFError, KeyboardInterrupt):
        return None


def _brainstorm_prompts(session: ConsoleSession, prompt_session, print_fn) -> None:
    """The keyboard console's version of the TUI's brainstorm form."""
    from whyline import account

    status = account.agent_status(session.root)
    enabled = [
        agent for agent in BRAINSTORM_AGENTS if provider_enabled(status.get(agent))
    ]
    if not enabled:
        print_fn(NO_SUBSCRIPTIONS)
        return
    topic = _ask(prompt_session, "What should we brainstorm? ")
    if not topic:
        print_fn("Brainstorm cancelled.")
        return
    menu = ", ".join(
        f"{n} {a}" + ("" if status[a]["available"] else " (unavailable)")
        for n, a in enumerate(BRAINSTORM_AGENTS, start=1)
        if a in enabled
    )
    agents = None
    while agents is None:
        raw = _ask(prompt_session, f"Which models? ({menu}, or all): ")
        if raw is None:
            print_fn("Brainstorm cancelled.")
            return
        parsed = parse_brainstorm_agents(raw)
        if parsed is None:
            print_fn("Use numbers or names separated by commas, e.g. 1,2 or claude,grok.")
            continue
        agents = [agent for agent in parsed if agent in enabled]
        if not agents:
            print_fn("Use numbers or names separated by commas, e.g. 1,2 or claude,grok.")
            agents = None
    raw = _ask(prompt_session, "How many review passes? [1] ") or "1"
    passes = int(raw) if raw.isdigit() else 1
    raw = (_ask(prompt_session, f"Who writes the final synthesis? [{agents[0]}] ") or agents[0]).lower()
    final_agent = raw if raw in agents else agents[0]
    from whyline_relay import brainstorm, chat

    loaded = brainstorm.load_timeout(session.root, topic)
    if loaded is chat.NO_LIMIT:
        timeout_default = chat.NO_LIMIT
        shown_default = "none"
    elif (
        isinstance(loaded, int)
        and not isinstance(loaded, bool)
        and loaded // 60 in brainstorm.TIMEOUT_OPTIONS
    ):
        timeout_default = loaded // 60
        shown_default = str(timeout_default)
    else:
        timeout_default = 15
        shown_default = "15"
    timeout_unlimited = False
    timeout_minutes = 15
    while True:
        raw_timeout = _ask(
            prompt_session,
            "Per-agent timeout: 15 (default), 30, 45, 60 minutes, or none "
            f"[{shown_default}]: ",
        )
        if raw_timeout is None:
            print_fn("Brainstorm cancelled.")
            return
        parsed = brainstorm.parse_timeout_selection(raw_timeout, default=timeout_default)
        if parsed is chat.NO_LIMIT:
            timeout_unlimited = True
            break
        if parsed is not None:
            timeout_unlimited = False
            timeout_minutes = parsed
            break
        print_fn(
            "Enter a valid timeout: 15 (default), 30, 45, 60 minutes, or none."
        )
    print_fn("Brainstorming -- this runs several full agent turns, so it takes a while.")
    try:
        kwargs = {
            "topic": topic,
            "agents": agents,
            "passes": passes,
            "final_agent": final_agent,
            "progress": print_fn,
            "timeout_unlimited": timeout_unlimited,
        }
        if not timeout_unlimited:
            kwargs["timeout_minutes"] = timeout_minutes
        event = adapters.run_brainstorm(session.root, **kwargs)
    except KeyboardInterrupt:
        event = SessionEvent(kind="error", text="Brainstorm cancelled.")
    except Exception as error:  # an agent failure mid-run must not end the console
        event = SessionEvent(kind="error", text=f"Brainstorm stopped: {error}")
    _print_event(session.record(event), print_fn)


NO_RELEASE_PAUSE = "Nothing to mark done or skip: the relay is not paused on a release task."


def release_command(root: Path, command: str) -> SessionEvent:
    """`done` / `skip` for the release task the relay is paused on, read from
    its saved state, so it works after a console restart too."""
    from whyline.console import relay_ops

    info = relay_ops.release_task(root)
    if info is None:
        return SessionEvent(kind="error", text=NO_RELEASE_PAUSE)
    return adapters.run_relay_oneshot(root, [command, info[0]])


def strip_relay_prefix(text: str) -> str:
    """Drops a leading "whyline relay" / "whyline-relay", so a command
    copied from the relay's own "Resume with: ..." line runs in Relay mode
    instead of being rejected as unknown."""
    parts = text.split()
    if parts[:2] == ["whyline", "relay"]:
        return " ".join(parts[2:])
    if parts[:1] == ["whyline-relay"]:
        return " ".join(parts[1:])
    return text


_UNSET = object()


def _accepts_kwarg(fn, name: str) -> bool:
    import inspect

    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return True
    return any(
        p.name == name or p.kind is inspect.Parameter.VAR_KEYWORD
        for p in params
    )


def dispatch(
    session: ConsoleSession,
    text: str,
    attachments=(),
    *,
    timeout_seconds: object = _UNSET,
    cancel_event=None,
) -> SessionEvent:
    try:
        return _dispatch(
            session,
            text,
            attachments=attachments,
            timeout_seconds=timeout_seconds,
            cancel_event=cancel_event,
        )
    except ModuleNotFoundError as error:
        # A raw "No module named 'whyline_relay'" told the user nothing
        # about how to fix it.
        if error.name != "whyline_relay":
            raise
        return SessionEvent(kind="error", text=_RELAY_MISSING, accepted=False)


def _dispatch(
    session: ConsoleSession,
    text: str,
    attachments=(),
    *,
    timeout_seconds: object = _UNSET,
    cancel_event=None,
) -> SessionEvent:
    # "command" never arrives here: ConsoleSession stores it as "chat".
    if session.mode == "agents":
        return _agents_command(session, text)
    if session.mode in ("chat", "relay") and _is_home(session.root):
        return SessionEvent(kind="error", text=_HOME_REFUSAL, accepted=False)
    if session.mode == "chat":
        blocked = _chat_blocked_event(session)
        if blocked is not None:
            return blocked
        from whyline import account

        agent = _chat_agent(session, account.agent_status(session.root))
        if not agent:
            return SessionEvent(kind="error", text=NO_SUBSCRIPTIONS, accepted=False)
        timeout = (
            session.chat_timeout_seconds
            if timeout_seconds is _UNSET
            else timeout_seconds
        )
        kwargs = {}
        if attachments:
            kwargs["attachments"] = attachments
        if _accepts_kwarg(adapters.run_chat_turn, "timeout_seconds"):
            kwargs["timeout_seconds"] = timeout
        if _accepts_kwarg(adapters.run_chat_turn, "cancel_event"):
            kwargs["cancel_event"] = cancel_event
        return adapters.run_chat_turn(
            session.root, agent=agent, prompt=text, **kwargs
        )
    # relay mode
    text = strip_relay_prefix(text) or text
    first = text.split(maxsplit=1)[0]
    if first == "doctor":
        return adapters.run_doctor(session.root)
    if first == "status":
        return adapters.run_status(session.root)
    if first in ("start", "resume"):
        return adapters.run_relay_oneshot(session.root, text.split())
    if first in ("done", "skip"):
        return release_command(session.root, first)
    return SessionEvent(
        kind="error",
        text=f"Unknown relay command: {first!r}. Try doctor, status, start, resume, done, skip.",
    )
