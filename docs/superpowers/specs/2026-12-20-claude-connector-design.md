# Claude connector: ask your other agents from the Claude app on your Mac

Status: draft for review, 2026-12-20.

## Why

In the Claude app's chat on the Mac, Claude can't reach the other agents the user pays for (Codex, Grok, Antigravity/Gemini) or look at their projects. In the Code side of the app this works today only because Claude has a terminal and runs `whyline` itself (it is how Codex and Gemini were asked about the RAAID fix design on 2026-12-15). The user wants the same in chat: **ask other agents about a project they name, and get the answers back in the conversation.**

## The decisions the user made (2026-12-20)

- **Where:** the Claude app on the Mac, chat. Not claude.ai in a browser or on the phone (those need a connector reachable from the internet; the Telegram assistant already covers the phone).
- **What for:** asking other agents. Not starting relays, releases or any work.
- **What they look at:** the project the user names in the question, from a list of named projects.
- **How it is built:** option 1, a local MCP server run by whyline (`whyline connector serve`) that whyline adds to the Claude app's settings. Turned down: packaging it as a one-click Claude desktop extension (a packaging step every release for little gain; can be added on top later), and a generic "run any whyline command" tool (it would let chat start relays and releases).

## What the user gets

### Setting it up

- **Settings → Claude connector** in the console: a status line (`Not added`, `Added to the Claude app`, or `Added, but the Claude app's settings point at another whyline`), and **Add to Claude** / **Remove**. After adding: `Restart the Claude app to load it.`
- `whyline connector setup`, `whyline connector remove` and `whyline connector status` do the same from a terminal (console first: both call the same functions).
- Adding writes one entry, `whyline`, under `mcpServers` in `~/Library/Application Support/Claude/claude_desktop_config.json`: `{"command": "<absolute path of the installed whyline>", "args": ["connector", "serve"]}`. Every other key and server in that file is kept as it was; the file is backed up once to `claude_desktop_config.json.whyline-backup` before the first change, and written atomically. A file that isn't valid JSON is not touched; setup says so.
- **Projects** are whyline's existing named repositories (`whyline idea repos add <name> <path>`, and the console's list for them). The connector settings screen shows that list with a link to manage it, and says `No projects yet` when it is empty.

### In a Claude chat

Claude sees these tools:

| Tool | Does | Answer |
|---|---|---|
| `list_agents` | which agents whyline can ask on this Mac | each agent, `ready` or why not (`not installed`, `not signed in`, `turned off in whyline`) |
| `list_projects` | the named projects | name and folder |
| `ask_agent(agent, question, project?)` | asks one agent | the answer, or `still working` with a job id |
| `ask_agents(agents, question, project?)` | asks several at once, side by side | one result per agent, each an answer or `still working` with a job id |
| `get_answer(job_id)` | collects an answer still being worked on | the answer, `still working (Ns)`, or why it failed |

- `agent` is one of `claude`, `codex`, `grok`, `antigravity` (also accepted: `gemini` for antigravity).
- `project` is a name from `list_projects`. Without it, the agent works in an empty temporary folder (a general question). An unknown name is refused with the list of names.
- A call waits up to 50 seconds for answers. Anything not ready by then comes back as `still working`, and the tool description tells Claude to call `get_answer` later. A question keeps running after the call returns.
- Every answer starts with a header line `<agent> · <project or "no project"> · <seconds>s`, so the user sees who said what.

### What an asked agent may do

- It runs in whyline's **read-only** mode for that agent: it can read the project's files and search, never edit, commit, push, or run the relay. The modes are the existing `whyline.agents.capabilities.read_only_command` ones (Codex `exec -s read-only`, Claude plan mode, Grok with Edit/Write denied). **Antigravity** gets one added: `agy --mode plan --sandbox -p <prompt>`, with `--print-timeout` set to the ask time limit.
- The prompt the agent gets is the question, plus one line: `You are answering a question from Claude in the Claude app. Read only; change nothing.`
- An agent that is out of quota, not signed in, or fails returns that as the answer text (`codex could not answer: <first line of its error>`), never a silent empty answer.

## Limits and safety

- **Read-only only.** Nothing the connector runs can change files, run a relay or release, push, or send anything. A test checks that every command it starts is a read-only command from `capabilities`.
- **At most 3 asks running at once** (setting, 1 to 6). Beyond that a question is refused with `3 questions are already running; collect them with get_answer first`. This stops a chat loop from burning through the user's quotas.
- **A time limit of 10 minutes per ask** (setting, 1 to 30). Past it the agent is stopped and the answer says `stopped: no answer in 10 minutes`.
- **Only named projects.** The connector never opens a folder the user didn't add to the project list. A path given as `project` is refused.
- **A log** of every ask in `~/.whyline/connector/log.jsonl`: time, agent, project, question's first 200 characters, seconds, outcome. The console screen shows the last 20.
- **Off until added.** Nothing runs until the user presses Add to Claude.

## Goals

- From Claude chat on the Mac: ask Codex, Grok, Antigravity or another Claude about a named project, one or several at once, and get attributed answers.
- Set up in one click from the console.
- No way for chat to change anything through this connector.

## Non-goals

- claude.ai in a browser or on the phone, and any connector reachable from outside the Mac.
- Starting relays, releases, queues or agents that edit files.
- Conversations with an agent across several questions (each ask stands alone; Claude carries the context).
- A desktop extension package (possible later on top of this).

## Anti-goals

- Chat starting work that changes a project.
- Quotas drained by a runaway loop of asks.
- Breaking the user's other Claude app connectors when adding or removing this one.

## Constraints

- Console first: every setting and action in the console, saving through the same function as its CLI command.
- No new dependency. The MCP server speaks JSON-RPC over stdio as `whyline tools serve` does (`whyline/tools/serve.py`, protocol `2025-06-18` from `whyline/tools/mcp.py`).
- Agents are global: the connector's settings live in `~/.whyline/connector/`, not in a repository.
- Tests never run a real agent or touch the real Claude app settings file.

## How it fits the code

- **Server:** new `src/whyline/connector/serve.py`, modelled on `tools/serve.py`'s `handle` loop: `initialize`, `tools/list`, `tools/call`.
- **Asking:** each ask is a detached child `whyline connector _ask <job-id>` (so an answer survives the call returning), writing `~/.whyline/connector/jobs/<job-id>.json` (`agent`, `project`, `started_at`, `pid`, `state` running/done/failed/stopped, `answer`). It builds its command with `relaychat.ask.command(repo, cli)` for the project folder (or a temporary folder) and reads the answer with `relaychat.ask.extract`, the same path `release.plan.default_ask_agent` uses.
- **Antigravity:** an `antigravity` entry in `capabilities.READ_ONLY` (and its base command in `relaychat.ask.base_command`).
- **Agents:** readiness from `whyline.account` (enabled agents) and the CLIs found on PATH, as `brainstorm._detected_agents` does.
- **Projects:** `whyline.ideas.setup.list_repos(conn)`.
- **Setup:** new `src/whyline/connector/claude_app.py` (`config_path()`, `status()`, `add(whyline_path)`, `remove()`).
- **CLI:** `whyline connector serve|setup|remove|status` and the hidden `_ask`.
- **Console:** a **Claude connector** tab in Settings, in `console/settings_screens.py` or a new `console/connector_screen.py`.

## Left to the builder

- The exact tool descriptions Claude reads, as long as they say read-only, name the projects source, and tell Claude to use `get_answer` for `still working`.
- Layout of the console tab.

## Calls I made (please check)

- 50 seconds before a call returns `still working`; 10 minutes per ask; 3 asks at once.
- Without a project, the agent gets an empty temporary folder rather than your home folder.
- `gemini` is accepted as another name for antigravity.
- Projects come from the existing `whyline idea repos` list rather than a new list just for the connector.
- Claude itself is offered as an agent too (a second opinion from another Claude), in plan mode.
- The Claude app starts servers with a bare PATH, which would hide agents installed under nvm or `~/.local/bin` (Codex is in `~/.nvm/...` on this Mac). So setup saves the PATH of the shell it runs in as the entry's `env.PATH`, and the console's status says `Agents' PATH saved from your shell on <date>` with **Update**. `whyline` itself is written as an absolute path (`shutil.which("whyline")` at setup time); status warns when it no longer exists.
