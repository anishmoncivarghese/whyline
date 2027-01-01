# Claude and Codex connectors

The Claude connector exposes your local whyline agents (`claude`, `codex`, `grok`, and `antigravity` / `gemini`) to the **Claude desktop app** over MCP (Model Context Protocol). You can ask any enabled agent — or several at once — read-only questions about your named projects directly from a Claude chat, using the CLI subscriptions you are already signed in to.

The **Codex connector** uses the same server and adds the full software lifecycle:
brainstorm → specification → plan → implementation → tests → review → release.
Codex directs Whyline, while Claude, Grok and Antigravity perform the selected
roles through their installed CLIs. Each agent uses its own existing sign-in and
subscription allowance. Whyline does not require an API key for these calls.

## Add to Codex

Open **Settings → Connectors → Add to Codex**, then restart Codex or open a new
chat. The same screen has **Update**, **Remove**, and **Workflows** to run and
inspect lifecycle work directly in the console.

The CLI counterpart is:

```bash
whyline connector setup --client codex
whyline connector status --client codex
whyline connector remove --client codex
```

Setup calls Codex's supported `mcp add` command, registering `whyline_connector`
with `whyline connector serve --workflows`. It saves the shell PATH so CLIs
installed with nvm or under `~/.local/bin` remain reachable. Codex owns its TOML
serialization; existing settings and other servers are preserved, and a
`config.toml.whyline-backup` is made before the first change. `CODEX_HOME` is
honoured. The separate server name avoids colliding with Whyline's per-agent
`whyline tools serve` configuration.

For example, tell Codex:

> In project agentdock, use Whyline to brainstorm and plan this feature. Have
> Claude implement it, Grok test it and Antigravity review it. Continue through
> the configured GitHub and PyPI release for version 1.2.3.

Codex should first inspect `list_agents`, `list_projects` and `project_status`.
Only select providers enabled in Whyline and installed on the computer.

### Lifecycle tools

The Codex connection exposes the five question tools below plus:

| Tool | Purpose |
|---|---|
| `run_workflow` | Queue Auto planning/execution, an existing relay, or a release operation. |
| `get_workflow` | Inspect a job's state, pause reason and recent progress. |
| `project_status` | Inspect the project's relay, plans, release state and recent workflow jobs. |
| `resume_workflow` | Answer a planning question or resume paused work, preserving its goal and version. |
| `stop_workflow` | Request cancellation without resetting or stashing the project. |

`run_workflow` accepts a named `project`, an `operation`, and `options`:

- `auto`: requires `name` and `topic`; researches, drafts documents, runs full
  preflight, then launches the existing implementation/test/review pipeline.
- `plan`: the same document flow, stopping before implementation.
- `relay_start` / `relay_resume`: run an existing plan with its saved roles.
  Optional `plan` must resolve to a file inside the named project.
  An unchecked `relay-repo:` task targeting another checkout is refused. Start
  a separate workflow in that registered project; cross-project locking and
  authorization are not part of this connector version.
- `release_check` / `release_rehearse`: check readiness or rehearse without publishing.
- `release` / `release_resume`: run or continue Whyline's existing release engine.

For Auto/Plan, `agents`, `final_agent`, `drafter`, `plan_reviewer`, `implementer`,
`tester`, `reviewer`, `passes` and `timeout_minutes` select the team and limits.
Defaults use only providers enabled in Whyline; resolved roles are saved with
the job so resume cannot silently change its team. Auto and relay jobs can set
`publish: true` and an exact `version` to continue through release after reviewed
work finishes. Direct publishing also requires an exact version. Release targets,
checks, authentication, merge policy and GitHub/registry publishing all come from
the project's existing Release settings; the connector does not invent targets
or bypass failed reviews, required manual checks or release readiness.

Jobs return immediately with an id and continue outside the MCP request timeout.
Codex polls `get_workflow` until `done`, `paused`, `failed`, `stopped` or
`interrupted`; queued/running is never a success report. For a planning question,
pass `answer` to `resume_workflow`. A relay already launched is resumed without
researching and planning again. A failed publishing stage resumes the saved
release, retaining its exact version.

If a project name is remapped to a different folder, resume is refused before
queueing. Relay launches respect the project's existing delivery/worktree policy
and remember the execution worktree. They do not force work into the main folder.
If publication succeeds but marking the original plan fails, status reports
`publication: verified`; resume retries that bookkeeping, not publication. A
changed or missing original plan needs attention rather than ticking another plan.

Jobs and bounded progress logs live in `~/.whyline/connector/workflows/`. One
connector workflow may run per project, with `max_running` limiting total
concurrent workflow jobs, counting every active record (not just recent history).
OS-held worker leases avoid mistaking a reused process id for a live worker.
Active console/Telegram relays, Auto planning and
releases are refused rather than overlapped. Delegated agents inherit a guard
that hides lifecycle tools and refuses nested workflow starts.

The console **Workflows** screen and these commands call the same functions:

```bash
whyline connector workflow start my-project auto --options '{"name":"my-feature","topic":"Build the requested feature","agents":["claude","grok","antigravity"]}'
whyline connector workflow status
whyline connector workflow status <id>
whyline connector workflow project my-project
whyline connector workflow resume <id> --answer 'Use SQLite'
whyline connector workflow stop <id>
```

The existing Claude registration still launches the question-only server.
`whyline connector serve` exposes those five tools; the explicit `--workflows`
flag enables lifecycle tools for a client. Asking a question stays read-only even
when a client also has workflow access.

## Setup

### From the console (recommended)

1. Run `whyline` to open the console.
2. Open **Settings → Connectors**.
3. Press **Add to Claude**.
   - Whyline writes its MCP server entry to `~/Library/Application Support/Claude/claude_desktop_config.json` (backing up any existing file to `claude_desktop_config.json.whyline-backup`) and saves your current shell `PATH`.
4. **Restart the Claude app** so it loads the connector.

If you later move `whyline` or install new agent CLIs onto your `PATH`, open **Settings → Connectors** and press **Update** for the intended client to refresh its saved `PATH`.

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

## What the question tools can do

`ask_agent` and `ask_agents` are **strictly read-only**:

- Every agent runs in its verified read-only command mode (`capabilities.read_only_command`). No write or auto-approve flags (`--dangerously-skip-permissions`, `--yolo`, `--always-approve`, `--mode accept-edits`, `--mode auto`, `-s workspace-write`) are ever passed.
- These question jobs cannot edit files, run `git push`, open pull requests, start a relay, touch the queue, or trigger a release. Lifecycle tools use the separate workflow path described above.
- Question processes start in a named project you registered, or an empty
  temporary folder when no project is given. This selects a working directory,
  not a filesystem jail: actual access still depends on the agent CLI's sandbox
  and permission policy.

## Limits

Connector limits are stored in `~/.whyline/connector/settings.json`:

- **`max_running`** (default `3`, allowed `1–6`): maximum number of questions running at the same time. If the limit is reached, new questions are refused until you collect or wait for running ones.
- **`ask_minutes`** (default `10`, allowed `1–30`): maximum minutes an agent may run before whyline stops it and kills its process group.
- **Inline wait**: `ask_agent` and `ask_agents` wait up to `50` seconds for answers; anything still running returns a `job_id` you can pass to `get_answer`.

Change limits from **Settings → Connectors** or the CLI:

```bash
whyline connector settings --max-running 4 --ask-minutes 15
```

## Log

Every completed, stopped, or failed question is appended to `~/.whyline/connector/log.jsonl` with timestamp, agent, project, the first 200 characters of the question, elapsed seconds, and final state. The last 20 entries are shown in **Settings → Connectors**.

## Projects

The connector uses the same named project list as the whyline Idea Inbox. Add a project with:

```bash
whyline idea repos add <name> <path>
```

You always refer to projects by name (for example, `agentdock`), never by filesystem path. Configured projects appear in **Settings → Connectors**, `whyline connector status`, and `list_projects`.

## Removing it

- **Console:** Open **Settings → Connectors**, press the Claude **Remove** button, and confirm.
- **CLI:** Run `whyline connector remove`.

Then **restart the Claude app** to unload the server. Other entries in `claude_desktop_config.json` are left untouched.

## Manual check

1. Add the connector (via **Settings → Connectors → Add to Claude** or `whyline connector setup`).
2. Restart the Claude desktop app.
3. Ask Claude: `"Which agents can you ask?"` and verify it lists your local agents.
4. Ask Claude: `"Ask codex what this project does, project agentdock"` and verify `codex` returns a summary.
5. Run `git status` in the `agentdock` project and confirm the working tree is completely unchanged.
