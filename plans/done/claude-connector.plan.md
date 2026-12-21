<!-- whyline-plan v1 | source: hand | drafted-by: claude | spec: docs/superpowers/specs/2026-12-20-claude-connector-design.md | created: 2026-12-20T12:00:00+05:30 -->
# Claude connector: ask your other agents from the Claude app on your Mac

Runs any time; it depends on no plan in this folder. Design: `docs/superpowers/specs/2026-12-20-claude-connector-design.md`. Read it before every task. Where this plan and the design differ, this plan wins.

This file is the plan Relay runs. Each task is one `- [ ] ID: title` item. Detail lines stay indented. Do not add another checkbox line anywhere in this file. Do not implement from this plan until Relay starts the task.

There is no publish task. When the relay finishes, press **Release**.

What the user gets (decided by the user on 2026-12-20):
- **Settings → Claude connector** in the console: status, **Add to Claude** / **Remove**, the agents' PATH with **Update**, the limits, the named projects, and the last 20 questions. `whyline connector setup|remove|status` does the same.
- In a Claude chat on the Mac, Claude can call `list_agents`, `list_projects`, `ask_agent`, `ask_agents` and `get_answer`, and gets each answer headed `<agent> · <project or "no project"> · <seconds>s`.
- Asked agents only read: Codex, Grok and Claude through whyline's existing read-only modes, Antigravity through a new one. Nothing the connector starts can edit, commit, push, run the relay or release.
- At most 3 questions at once, 10 minutes each, only named projects, every question logged.

Rules every task keeps:
- **Console first.** Every setting and action is in the console, saving through the same function as its CLI command.
- **Read-only only.** Every command the connector starts comes from `whyline.agents.capabilities.read_only_command`. CNX-9 checks it.
- **Agents are global.** Settings, jobs and the log live in `~/.whyline/connector/` (through `whyline.paths` or the home helper the agents code uses), never in a repository.
- New non-widget code goes in `src/whyline/connector/`, with tests in `tests/connector/`. Console code goes in `src/whyline/console/connector_screen.py` with tests in `tests/console/`.
- No new dependency. Edit only the files a task names, plus their tests. Each task ends with `uv run pytest -q` passing.
- Tests never run a real agent, touch the real `~/Library/Application Support/Claude/claude_desktop_config.json`, or contain "/Users/". Point HOME at `tmp_path`.

Inputs that must not break (each has a test in the task named):
1. A Claude app settings file with other servers, a missing folder, or invalid JSON: other servers kept byte-for-byte in meaning; the folder created; invalid JSON left untouched with a plain message (CNX-6).
2. An agent not installed, not signed in, out of quota, or exiting non-zero: the answer text says so (`codex could not answer: <first line>`), never empty (CNX-4).
3. `get_answer` with an unknown id, a malformed id (`../x`), or an id whose job file was removed: `No question with id <id>` (CNX-4, CNX-5).
4. A fourth question while 3 are running: refused with the exact text in CNX-4 (CNX-4).
5. A `project` given as a path (`/tmp`, `..`, `~/x`) or an unknown name: refused, listing the names (CNX-3).
6. The Claude app quitting mid-question: the job keeps running detached; if its process died, the next `get_answer` says `stopped: whyline was not running` (CNX-4).

## Part 1: Asking

- [x] CNX-1: A read-only mode for Antigravity
  Edit `src/whyline/agents/capabilities.py` and its tests only.
  1. `_antigravity(command) -> list[str]`: drops `--dangerously-skip-permissions`, `--mode <x>` and `--mode=<x>`, then inserts `--mode plan --sandbox` after the program name. A trailing `-p` / `--print` / `--prompt` stays last.
  2. Add `"antigravity": _antigravity` to `READ_ONLY`, replacing the comment that waits for the spike. The spike: on 2026-12-15 `agy --mode plan --sandbox -p <prompt>` answered a repository review and left `git status` clean (checked right after that run, during the RAAID fix brainstorm).
  Tests: a plain command, each dropped flag, an existing `--mode accept-edits` replaced, the prompt flag kept last, and `read_only_command("antigravity", ...)` no longer None.

- [x] CNX-2: Agent commands and readiness
  Create `src/whyline/connector/__init__.py`, `src/whyline/connector/agents.py` and `tests/connector/test_agents.py`.
  1. `AGENTS = ("claude", "codex", "grok", "antigravity")` and `ALIASES = {"gemini": "antigravity"}`. `normal(name) -> str` lowercases, applies the alias, and raises `UnknownAgent` (message `Unknown agent <name>; ask one of: claude, codex, grok, antigravity`) otherwise.
  2. `DEFAULT_BASE = {"claude": ["claude", "-p", "--output-format", "json"], "codex": ["codex", "exec", "--color", "never"], "grok": ["grok", "--output-format", "json", "-p"], "antigravity": ["agy", "-p"]}`.
  3. `command(agent, folder) -> list[str]`: `relaychat.ask.base_command(folder, agent)` or, when that is None, `DEFAULT_BASE[agent]`, then `capabilities.read_only_command`. Raises `NoReadOnlyMode` when that returns None.
  4. `readiness(*, which=shutil.which, enabled=account.enabled_agents) -> list[AgentStatus(name, ready, why)]`: `why` is `not installed` (the program isn't on PATH), `turned off in whyline` (not in enabled agents), else ready.
  Tests: each name and the alias, an unknown name, the fallback base used when base_command is None, each read-only command, and each readiness reason.

- [x] CNX-3: Settings and projects
  Create `src/whyline/connector/settings.py` and its tests.
  1. `~/.whyline/connector/settings.json`: `max_running` (default 3, 1 to 6), `ask_minutes` (default 10, 1 to 30). `load() -> ConnectorSettings` (defaults when missing; a bad value raises `SettingsError` naming the key) and `save(settings)` (atomic). `WAIT_SECONDS = 50` is a constant.
  2. `projects() -> dict[str, Path]` from `whyline.ideas.setup.list_repos(conn)` (the `whyline idea repos` list), skipping folders that no longer exist.
  3. `resolve_project(name) -> Path | None`: None for an empty name (no project). A name containing `/`, `\`, or starting with `.` or `~` raises `UnknownProject` (`Name a project, not a path. Projects: <names or "none yet; add one with whyline idea repos add <name> <path>">`). An unknown name raises the same with `Unknown project <name>.` first.
  Tests: defaults, round trip, each bad value, projects with a missing folder skipped, each refusal and its text, and the empty list's hint.

- [x] CNX-4: Questions as background jobs
  Create `src/whyline/connector/jobs.py` and its tests.
  1. A job is `~/.whyline/connector/jobs/<id>.json` (`id` is 12 hex characters): `agent`, `project`, `folder`, `question`, `started_at`, `pid`, `state` (`running`, `done`, `failed`, `stopped`), `answer`, `seconds`.
  2. `start(agent, question, project, *, spawn, settings) -> Job`: normalises the agent (CNX-2) and resolves the project (CNX-3) before anything runs; refuses with `<n> questions are already running; collect them with get_answer first` when `running_count() >= max_running`; writes the job, then `spawn(["<whyline>", "connector", "_ask", id])` detached (reuse `whyline.agents.tick.detached`).
  3. `run_job(id, *, run, clock, tmpdir) -> None` (the `_ask` entry point): the folder is the project's, or a new temporary folder removed afterwards; the prompt is the question plus `\n\nYou are answering a question from Claude in the Claude app. Read only; change nothing.`; it runs `agents.command(...)` with the prompt in the agent's usual position (as `release.plan.default_ask_agent` does), `cwd` the folder, timeout `ask_minutes`. The answer is `relaychat.ask.extract(...)`. Non-zero exit, a missing program or empty output → state `failed`, answer `<agent> could not answer: <first non-empty line of stderr or the error>`. Timeout → state `stopped`, answer `stopped: no answer in <n> minutes` (the process group killed as `raaid/fix.py` `_kill` does, Windows included). It appends one line to `~/.whyline/connector/log.jsonl`: time, agent, project, the question's first 200 characters, seconds, state.
  4. `get(id, *, pid_alive) -> Job`: `No question with id <id>` for an id that isn't 12 hex characters or has no file. A `running` job whose pid is dead becomes `stopped` with `stopped: whyline was not running`.
  5. `wait(ids, seconds, *, clock, pid_alive) -> list[Job]`: polls every second until all are done or the time is up.
  6. `running_count(*, pid_alive) -> int` counts running jobs with a live pid.
  Tests with fakes for spawn, run, clock and pid_alive: start writing the job and spawning once, the limit refusal text, an unknown agent and project refused before spawning, run_job's answer, each failure text, the timeout, the temporary folder removed, the log line, get's refusals and the dead-pid stop, and wait returning early when done.

- [x] CNX-5: The MCP server Claude talks to
  Create `src/whyline/connector/serve.py` and its tests.
  1. `Server.handle(message) -> dict | None` speaks JSON-RPC 2.0 like `whyline/tools/serve.py`: `initialize` (protocol `whyline.tools.mcp.PROTOCOL_VERSION`, server name `whyline`), `notifications/initialized` (no reply), `tools/list`, `tools/call`; anything else is error -32601.
  2. Tools and their input schemas: `list_agents {}`, `list_projects {}`, `ask_agent {agent: string, question: string, project?: string}`, `ask_agents {agents: string[] (1 to 4), question: string, project?: string}`, `get_answer {job_id: string}`. Each description says the agents only read and change nothing; `ask_*` and `get_answer` say: `If the result says still working, call get_answer with its job id later.` `list_projects` says where projects come from.
  3. `ask_agent` / `ask_agents` start the jobs (CNX-4), `wait` up to `WAIT_SECONDS`, and return one text block per job: done → `<agent> · <project or "no project"> · <seconds>s\n\n<answer>`; running → `<agent> · still working (<seconds>s) · job_id <id>`; failed or stopped → the header and the answer text. A refusal (limit, unknown agent or project) is a tool result with `isError: true` and the refusal text, not a protocol error.
  4. `serve(stdin, stdout) -> int` reads one JSON message per line until EOF.
  Tests: initialize, tools/list names and schemas, each tool with fake jobs (done, still working, failed), the refusal as `isError`, an unknown method, and a malformed line answered with -32700 without stopping the loop.

## Part 2: Setup, console and checks

- [x] CNX-6: Adding to the Claude app
  Create `src/whyline/connector/claude_app.py` and its tests.
  1. `config_path() -> Path` is `~/Library/Application Support/Claude/claude_desktop_config.json`.
  2. `status() -> AppStatus(state, whyline_path, path_saved_at)`: `not added`, `added`, or `points elsewhere` (the entry's command isn't today's `shutil.which("whyline")`, or that file no longer exists); `unreadable` when the file isn't valid JSON.
  3. `add(whyline_path, path_env) -> str`: reads the file (or `{}` when missing, creating the folder), refuses invalid JSON with `The Claude app's settings file isn't valid JSON; fix or remove it, then try again: <path>` and writes nothing; copies it once to `claude_desktop_config.json.whyline-backup` before the first change; sets `mcpServers.whyline = {"command": whyline_path, "args": ["connector", "serve"], "env": {"PATH": path_env}}`; records the time in `~/.whyline/connector/settings.json` as `path_saved_at`; writes atomically. Returns `Added. Restart the Claude app to load it.`
  4. `remove() -> str` deletes only `mcpServers.whyline` and writes atomically; with no entry it returns `Not added.` and writes nothing.
  Tests with HOME in tmp_path: add to a missing file, add keeping two other servers and a top-level key, the backup made once, invalid JSON untouched, re-adding updates the entry, each status, remove keeping the others, and remove with no entry.

- [x] CNX-7: `whyline connector`
  Create `src/whyline/connector/cli.py` and its tests. Edit `src/whyline/cli.py` to register it.
  - `serve` (CNX-5), `setup` (CNX-6 `add` with `shutil.which("whyline")` and this shell's `PATH`; fails with `whyline isn't on your PATH` when not found), `remove`, `status` (the state, the whyline path, when PATH was saved, the agents' readiness, the projects, the limits), `settings [--max-running N] [--ask-minutes N]`, and the hidden `_ask <id>` (CNX-4 `run_job`).
  Tests: each subcommand calling the same function the console calls, setup without whyline on PATH, and the exit codes.

- [x] CNX-8: Settings → Claude connector in the console
  Create `src/whyline/console/connector_screen.py` and its tests. Edit the console's Settings screen file only to add the **Claude connector** tab the way its other tabs are added.
  1. The status line from `claude_app.status()`, and **Add to Claude** / **Remove** (Remove confirms first). After Add: `Added. Restart the Claude app to load it.`
  2. `Agents' PATH saved from your shell on <date>` with **Update** (calls `add` again with the console's own `PATH`).
  3. The agents with ready or why not; the projects with `Manage projects` (opens the existing repos list, or shows `whyline idea repos add <name> <path>` when there is no screen for it); the two limits, saved through `settings.save`.
  4. The last 20 lines of the log: time, agent, project, state, seconds.
  Tests: each status, Add and Remove calling `claude_app`, Remove's confirm, Update, the limits saved, and the log list.

- [x] CNX-9: The connector only reads, and docs
  Create `tests/connector/test_read_only.py` and `docs/connector.md`. Edit `README.md` only if it lists integrations.
  1. For every agent in `AGENTS`, `agents.command(agent, tmp_path)` equals `capabilities.read_only_command(agent, <its base>)`, and no argv contains `--dangerously-skip-permissions`, `--yolo`, `--always-approve`, `--mode accept-edits`, `--mode auto`, or `-s workspace-write`.
  2. An AST scan of `src/whyline/connector/` finds no call to the relay, the queue, `release`, `git push`, `pullrequest` or `subprocess` outside `jobs.run_job` and `claude_app`.
  3. `docs/connector.md`: what it is, setup from the console and the CLI, the five tools with an example chat, what agents can't do, the limits, the log, projects, removing it, and a manual check: add it, restart the Claude app, ask "Which agents can you ask?" and "Ask codex what this project does, project agentdock", and confirm `git status` in that project is unchanged.
  Review focus (the complete list): the argv checks in 1 and the call scan in 2 for calls written directly. Calls hidden by `getattr`, aliasing or `exec` are out of scope.
