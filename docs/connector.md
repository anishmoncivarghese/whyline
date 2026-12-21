# Claude Connector

The Claude connector exposes your local whyline agents (`claude`, `codex`, `grok`, and `antigravity` / `gemini`) to the **Claude desktop app** over MCP (Model Context Protocol). You can ask any enabled agent — or several at once — read-only questions about your named projects directly from a Claude chat, using the CLI subscriptions you are already signed in to.

## Setup

### From the console (recommended)

1. Run `whyline` to open the console.
2. Open **Settings → Claude connector**.
3. Press **Add to Claude**.
   - Whyline writes its MCP server entry to `~/Library/Application Support/Claude/claude_desktop_config.json` (backing up any existing file to `claude_desktop_config.json.whyline-backup`) and saves your current shell `PATH`.
4. **Restart the Claude app** so it loads the connector.

If you later move `whyline` or install new agent CLIs onto your `PATH`, open **Settings → Claude connector** and press **Update** to refresh the saved `PATH`.

### From the CLI

```bash
whyline connector setup
```

Then restart the Claude app. You can check the connection, ready agents, configured projects, and limits at any time with:

```bash
whyline connector status
```

## The five tools

Once loaded, the Claude app sees five read-only tools from the `whyline` server:

| Tool | What it does |
|---|---|
| `list_agents` | Lists each agent (`claude`, `codex`, `grok`, `antigravity`) and whether it is `ready`, `not installed`, or `turned off in whyline`. |
| `list_projects` | Lists the named projects registered in whyline (`whyline idea repos add <name> <path>`). |
| `ask_agent` | Asks one agent a question about a named project (or omits `project` for a general question). |
| `ask_agents` | Asks 1 to 4 agents the same question in parallel. |
| `get_answer` | Collects an answer by `job_id` if an agent was still working after the initial 50-second wait. |

### Example chat

> **You:** Which agents can you ask?
>
> **Claude** *(calls `list_agents`)*: Ready on this Mac: `claude`, `codex`, `grok`, `antigravity`.
>
> **You:** Ask codex and grok what the main entry points are in project agentdock.
>
> **Claude** *(calls `ask_agents` with `agents: ["codex", "grok"]`, `project: "agentdock"`)*:
> - `codex` answered in 18s with a summary of `src/whyline/cli.py` and the console entry point.
> - `grok` is still working (`job_id a1b2c3d4e5f6`).
>
> **You:** Check if grok finished.
>
> **Claude** *(calls `get_answer` with `job_id: "a1b2c3d4e5f6"`)*: Here is `grok`'s answer…

## What agents can't do

The connector is **strictly read-only**:

- Every agent runs in its verified read-only command mode (`capabilities.read_only_command`). No write or auto-approve flags (`--dangerously-skip-permissions`, `--yolo`, `--always-approve`, `--mode accept-edits`, `--mode auto`, `-s workspace-write`) are ever passed.
- Agents cannot edit files, run `git push`, open pull requests, start a relay, touch the queue, or trigger a release.
- Agents cannot browse arbitrary directories: they only run inside a named project you registered, or an empty temporary folder when no project is given.

## Limits

Connector limits are stored in `~/.whyline/connector/settings.json`:

- **`max_running`** (default `3`, allowed `1–6`): maximum number of questions running at the same time. If the limit is reached, new questions are refused until you collect or wait for running ones.
- **`ask_minutes`** (default `10`, allowed `1–30`): maximum minutes an agent may run before whyline stops it and kills its process group.
- **Inline wait**: `ask_agent` and `ask_agents` wait up to `50` seconds for answers; anything still running returns a `job_id` you can pass to `get_answer`.

Change limits from **Settings → Claude connector** or the CLI:

```bash
whyline connector settings --max-running 4 --ask-minutes 15
```

## Log

Every completed, stopped, or failed question is appended to `~/.whyline/connector/log.jsonl` with timestamp, agent, project, the first 200 characters of the question, elapsed seconds, and final state. The last 20 entries are shown in **Settings → Claude connector**.

## Projects

The connector uses the same named project list as the whyline Idea Inbox. Add a project with:

```bash
whyline idea repos add <name> <path>
```

You always refer to projects by name (for example, `agentdock`), never by filesystem path. Configured projects appear in **Settings → Claude connector**, `whyline connector status`, and `list_projects`.

## Removing it

- **Console:** Open **Settings → Claude connector**, press **Remove**, and confirm.
- **CLI:** Run `whyline connector remove`.

Then **restart the Claude app** to unload the server. Other entries in `claude_desktop_config.json` are left untouched.

## Manual check

1. Add the connector (via **Settings → Claude connector → Add to Claude** or `whyline connector setup`).
2. Restart the Claude desktop app.
3. Ask Claude: `"Which agents can you ask?"` and verify it lists your local agents.
4. Ask Claude: `"Ask codex what this project does, project agentdock"` and verify `codex` returns a summary.
5. Run `git status` in the `agentdock` project and confirm the working tree is completely unchanged.
