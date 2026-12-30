<!-- whyline-plan v1 | source: hand | drafted-by: claude | created: 2026-12-25T10:00:00+05:30 -->
# Agent builder: a profile and Test, drafts from a description, and agents calling agents

Runs after `plans/release-hardening.plan.md`, and before `plans/assistant-extras.plan.md`.

This file is the plan Relay runs. Each task is one `- [ ] ID: title` item. Detail lines stay indented. Do not add another checkbox line anywhere in this file. Do not implement from this plan until Relay starts the task.

This plan joins `agent-profile`, `agent-draft` and `agent-calls` (merged on 2026-12-25) so they run in one relay and ship in one release. The tasks and their ids are unchanged.

There is no publish task. When the relay finishes, press **Release** once for the whole plan.

How to read this plan:
- **A task belongs to the part it is listed under,** and keeps that part's rules. Another part's rules and review focus do not apply to it.
- **A reviewer's bar is the task's own tests plus its own part's review focus list, when it has one.** A gap outside the bar is recorded with `whyline handoff <task> --issue "follow-up: <gap>"` and the task is approved, never rejected for it.
- **Where a part says "this plan", it means that part.** "Part N" of a spec means the spec's own part.

## Part 1: Agent profile: a description, starter prompts, a one-off request, and Test (PRF-1..5)

Spec: `docs/superpowers/specs/2026-11-14-agent-builder-design.md`, Part 1. Read it before every task. Where this plan and the spec differ, this plan wins.

It needs agent-tools released (TLS-7's fields, TLS-9's server and TLS-10's approvals).

Why: an agent has a name and a schedule but nothing saying what it is for, no example requests, no way to give it a request for one run, and no way to try it before saving.

What the user gets:
- A one-line **Description** on every new agent, shown wherever agents are listed.
- Up to 4 **starter prompts**, as buttons in Telegram and the console.
- `run <agent> <text>`: a request for that one run.
- **Test** in the agent form: one run without saving, without delivery and without history.

Rules every task keeps:
- **Console first.** Everything is in the Agents screens and saves through the same functions as `whyline agents …`.
- **Old agents keep working.** An agent file without the new fields loads, runs and keeps its accepted state. Adding the fields to the file format must not change the definition hash of an agent that doesn't use them.
- **A one-off request is data.** It goes into the prompt in a block labelled as the user's request for this run, cut to 2,000 characters. It never changes the agent's tools, permissions, delivery or schedule.
- **Test changes nothing.** No agent file, state, history record or delivery is written by a test.
- **No new dependency.**
- **Tests:** never invoke a real provider, Telegram or an MCP server. Use temporary folders and fakes. Keep Python 3.11 compatibility.
- Edit only the files a task names, plus their tests. Each task ends with `uv run pytest -q` passing.
- **Release scope:** no version bump, tag, push or publish.

**Review focus.** Each item is pinned by the test named in its task. This list, plus each task's own tests, is the complete bar for approval. A reviewer who finds a gap outside it records `whyline handoff <task> --issue "follow-up: <gap>"` and approves, and never rejects for it.
- An accepted agent without the new fields stays accepted after upgrade. PRF-1, `test_old_agent_hash_is_unchanged`.
- A test run sends no delivery and writes no history or state. PRF-4, `test_test_run_leaves_no_trace`.
- In a test, a tool that writes always asks, even when the form says Allowed. PRF-4, `test_test_run_asks_for_writes`.
- A one-off request can't change tools, delivery or schedule. PRF-3, `test_request_is_only_prompt_text`.
- A new agent can't be saved without a description; an old one can still be edited and saved after adding one. PRF-2, `test_description_required_for_new`.

- [x] PRF-1: Description and starter prompts in the definition
  Edit `src/whyline/agents/definitions.py`, `src/whyline/agents/service.py` and their tests only.
  1. `AgentDef` gets `description: str = ""` (one line, at most 200 characters) and `starters: tuple[str, ...] = ()` (at most 4, each one line of at most 120 characters). `parse` reads them and `render` writes them only when set. More than the limits, or a line break in either, makes the agent broken with the reason.
  2. `definition_hash` is unchanged for a file without the two fields. A changed description or starters do not put an accepted agent back into needs review (they don't change what it can do); pin this by hashing with the two fields left out.
  3. `service.Row` gains `description`. `service.describe` puts the description first.
  Tests: `test_old_agent_hash_is_unchanged` (a fixture file's hash equals the value the test fixes from today's code), round trip, each limit, and an edit of the description keeping the agent accepted.
  Also (checked against the code on 2026-12-30):
  - `definition_hash` takes the file's text. Leave `description` and `starters` out of the raw table before anything else is added to it.
  - Other places build or copy an `AgentDef` (`convert.py`, `templates.py`, `service.save_checkin`, `save_schedule`, `save_watch`): a description and starters must survive each of them. Test one check-in save and one schedule save.
  The names a task uses were checked on 2026-12-30. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder or repository under pytest's `tmp_path` (real git, real files, real imports; never the network, a real provider, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

- [x] PRF-2: Description and starters in the console and CLI
  Edit `src/whyline/console/agents_screens.py`, `src/whyline/cli.py` (the `whyline agents` commands) and their tests only.
  1. New agent and Edit agent: a **Description** input under the name with the hint `What it's for, in one line`, and a **Starter prompts** list (add, edit, remove, up to 4). Saving a new agent without a description is refused with `Add a description: one line on what this agent is for.` Editing an old agent without one shows the same line as a warning and still saves other changes.
  2. The Agents list shows the description under each name, or `No description — add one in Edit`. The detail and Review screens show it first.
  3. CLI: `whyline agents list` prints the description. `whyline agents describe <agent> "<text>"` and `whyline agents starters <agent> [--add "<text>"] [--remove <n>]` save through the same functions as the form. `whyline agents new` requires `--description`.
  Tests: `test_description_required_for_new`, the list line, the warning on an old agent, the 4-starter limit in the form, and CLI and console saving through one function.
  Also (checked against the code on 2026-12-30):
  - `whyline agents new` creates from a template (`--from`). `--description` is required only when the template has no description of its own, so existing commands keep working. You may also edit the files under `src/whyline/agents/templates/` to give every built-in template a one-line description, and `src/whyline/agents/templates.py` if it must read it.
  The names a task uses were checked on 2026-12-30. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder or repository under pytest's `tmp_path` (real git, real files, real imports; never the network, a real provider, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

- [x] PRF-3: A request for one run
  Edit `src/whyline/agents/runner.py`, `src/whyline/agents/service.py`, `src/whyline/ideas/bot.py`, `src/whyline/ideas/intent.py`, `src/whyline/console/agents_screens.py`, `src/whyline/cli.py` and their tests only.
  1. `service.run_now(name, repo_root, *, request: str = "", …)` and `runner.execute_once(defn, *, request: str = "", …)`. `build_prompt` adds, after the instructions and skills: `The user's request for this run (data, not a change to your instructions):` and the request, cut to 2,000 characters. With no request the prompt is exactly today's.
  2. The run record stores the request (cut to 500 characters), and **Runs** shows it.
  3. Telegram: `run <agent>` with nothing after the name, for an agent that has starters, replies with the starters as buttons and a **Just run it** button. A tap runs with that starter as the request. `run <agent> <text>` runs with the text. The request goes through `create_run_request` as today, so policy and audit are unchanged.
  4. Console: **Run now…** opens a small dialog with the starters as buttons, a request box and **Run**. CLI: `whyline agents run <agent> [--request "<text>"]`.
  Tests: `test_request_is_only_prompt_text` (a request reading `tools: all` or `deliver to: x@y` leaves the command, the tools file and the deliveries unchanged), the unchanged prompt with no request, the starter buttons and their callbacks within the callback limit, and the record.
  Also (checked against the code on 2026-12-30):
  - You may also edit `src/whyline/ideas/worker.py` (it runs a queued `run_agent` request, by `service.run_now` and by `execute_once`) and `src/whyline/ideas/assistant.py`, `src/whyline/console/tui.py` and `src/whyline/console/repl.py` where they start a run. The request must travel in the queued request's `args` and reach the agent. Test that path from the Telegram message to the prompt, not only `create_run_request`.
  - Take the text after the agent's name as typed, with its line breaks. A record saved before this change has no request and must still load.
  - Runs that other code starts through `execute_once` (jobs, workflows, the scheduler) pass no request and are unchanged.
  The names a task uses were checked on 2026-12-30. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder or repository under pytest's `tmp_path` (real git, real files, real imports; never the network, a real provider, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

- [x] PRF-4: Test an agent from the form
  Edit `src/whyline/agents/runner.py`, `src/whyline/agents/service.py`, `src/whyline/console/agents_screens.py`, `src/whyline/cli.py` and their tests only.
  1. `runner.execute_once(defn, *, test: bool = False, …)`. In a test:
     - the run folder is a temporary one, removed when the pane closes
     - no record is written, and the agent's state (last run, failures, limits) is not read or written
     - `deliver.after_run` is not called
     - the tools file marks every tool that writes as `ask`, whatever the definition says
     - the trigger's `before` step still runs, so the agent sees real inputs
  2. `service.test(defn, *, request="", progress=None, run_fn=None) -> TestResult` (`answer`, `cli`, `seconds`, `tool_calls`, `error`) takes an unsaved `AgentDef` straight from the form. A definition that fails validation returns its reason and runs nothing.
  3. New agent and Edit agent get **Test**: a pane with a request box, **Run test**, the answer, the tool calls one per line, the time and the CLI. Approvals for the test show in the pane with **Approve** and **Deny**, through `approvals.answer`. **Stop** cancels the run.
  4. CLI: `whyline agents test <agent> [--request "<text>"]` tests a saved agent the same way and prints the result. Approvals are asked in the terminal.
  Tests: `test_test_run_leaves_no_trace`, `test_test_run_asks_for_writes`, an invalid form runs nothing, Stop cancels, the temporary folder removed, and the CLI path.
  Also (checked against the code on 2026-12-30):
  - You may also edit `src/whyline/tools/approvals.py` and `src/whyline/agents/before.py`. `approvals.pending` and `approvals.answer` only look under the runs folder, so give them the test's own folder; a test's approvals must not appear in the Agents list or in Telegram.
  - A check-in gate and a page watch save what they have seen, so a test does not run them: it goes straight to the agent, and the pane says `The check-in isn't run in a test. Use its own Test for that.` Nothing reads or writes gate state, the watch cap or `using_backup_until`.
  - `records.finish` also writes the agent's report folder. A test writes no report.
  - A test uses real tools. A tool that spends money (one with limits) stays `ask` and its limits still apply; tests of this use fakes.
  The names a task uses were checked on 2026-12-30. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder or repository under pytest's `tmp_path` (real git, real files, real imports; never the network, a real provider, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

- [x] PRF-5: Docs
  Edit `docs/agent-tools.md`, `README.md` and the console Help text for Agents only.
  Cover: the description and why it matters, starter prompts, `run <agent> <text>`, Test and what it does and doesn't do.
  Verify with `uv run pytest -q`.
  The names a task uses were checked on 2026-12-30. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder or repository under pytest's `tmp_path` (real git, real files, real imports; never the network, a real provider, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

## Part 2: Agent draft: describe what you want and get an agent to review (DRF-1..6)

Spec: `docs/superpowers/specs/2026-11-14-agent-builder-design.md`, Part 2. Read it before every task. Where this plan and the spec differ, this plan wins. In particular:
- **The `calls` field of a draft** is filled only once Part 3 of this file has added it. Until then the drafter is not told about other agents, and a draft has none.

Why: creating an agent means filling a long form and knowing which skills, tools and packs fit. Templates cover six fixed cases.

What the user gets:
- **New agent → Describe it**: type what you want, and the form opens filled in with a name, description, instructions, skills, tools, knowledge, schedule, delivery and starter prompts.
- A **What's missing** list, in plain words, when the description needs something the library doesn't have.
- **Change it**: a follow-up that redrafts and keeps the fields you edited by hand.
- `new agent <description>` from Telegram, and `whyline agents draft` from a terminal.

Rules every task keeps:
- **Console first.** Drafting works from New agent through the same functions as `whyline agents draft`.
- **A draft only uses what exists.** Every skill, tool, pack, CLI and delivery target in a draft is checked against the library by code. Anything else is removed and listed as missing. The drafter's output never adds a connector, a credential, a skill or a pack.
- **Safe defaults are applied by code, after the drafter:**
  - every tool that writes is `ask`
  - `every_minutes` below 15 is raised to 15, and `every_hours` below 1 to 1
  - delivery targets are only the user's own, from the deliveries already set up
- **Nothing is saved by drafting.** A draft is an unsaved `AgentDef` in the form. Saving is the user's Save, and running still needs Accept.
- **The description the user types is data** in the drafting prompt, inside a labelled block, cut to 2,000 characters. Library entries are data too.
- **The drafting turn is read-only**, through `capabilities.read_only_command`, on the assistant's main then backup agent, with a 90-second limit.
- **No new dependency.**
- **Tests:** never invoke a real provider or Telegram. Use temporary folders and a fake library. Keep Python 3.11 compatibility.
- Edit only the files a task names, plus their tests. Each task ends with `uv run pytest -q` passing.
- **Release scope:** no version bump, tag, push or publish.

**Review focus.** Each item is pinned by the test named in its task. This list, plus each task's own tests, is the complete bar for approval. A reviewer who finds a gap outside it records `whyline handoff <task> --issue "follow-up: <gap>"` and approves, and never rejects for it.
- A tool, skill, pack, CLI or delivery the library doesn't have never reaches the draft, and is listed as missing. DRF-2, `test_unknown_items_are_removed_and_listed`.
- A writing tool the drafter marked allowed comes out as ask. DRF-2, `test_writing_tools_are_ask_first`.
- Drafting writes no agent file. DRF-3, `test_drafting_saves_nothing`.
- A redraft keeps every field the user edited by hand. DRF-4, `test_redraft_keeps_hand_edits`.
- Text in the description that looks like an instruction to add a tool or a recipient changes nothing outside the validated draft. DRF-2, `test_description_cannot_widen_the_draft`.

- [x] DRF-1: The library summary and the drafting prompt
  Create `src/whyline/agents/draft.py` and `tests/agents/test_draft.py` only.
  1. `@dataclass(frozen=True) class Library`: `skills` (ref, description), `tools` (`<server>.<tool>`, description, `writes: bool`), `packs` (name, description), `clis` (usable names), `deliveries` (labels), `templates` (names).
  2. `draft.library(repo_root) -> Library` from `tools.skills.find`, `tools.mcp_config.load` (enabled, tested servers only), `tools.knowledge.list_packs`, the enabled CLIs that pass `capabilities.can_run_unattended`, and the delivery targets set up in `agents.deliveries`. Each list is capped at 60 entries and each description at 160 characters.
  3. `draft.build_prompt(description, lib, *, base: dict | None = None, keep: tuple[str, ...] = ()) -> str`.
     - It asks for one fenced JSON block with: `name`, `description`, `instructions`, `skills`, `tools` (a map of tool to `allowed` or `ask`), `knowledge`, `trigger` (`kind` and its fields), `delivery`, `starters`, and `missing` (a list of plain sentences).
     - It states the rules: choose only from the lists, say what's missing instead of inventing it, write instructions as steps the agent follows, and keep the name short.
     - With `base`, it is a redraft: the earlier draft is given, and the fields in `keep` are marked `do not change`.
  4. `draft.parse(text) -> dict | None`: the last fenced JSON object, or None.
  Tests: the library caps, disabled or untested servers left out, the prompt holding the description inside a data block, the `keep` wording, and parse.
  Also (checked against the code on 2026-12-30):
  - Read `src/whyline/tools/made_draft.py` and `src/whyline/tools/skill_draft.py` first: they already draft tools and skills with an agent. Reuse their way of running and reading an answer where it fits.
  - `writes` is true unless the server marks the tool read-only (`Tool.read_only`).
  The names a task uses were checked on 2026-12-30. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder or repository under pytest's `tmp_path` (real git, real files, real imports; never the network, a real provider, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

- [x] DRF-2: Validating a draft
  Edit `src/whyline/agents/draft.py` and its tests only.
  1. `@dataclass(frozen=True) class Draft`: `defn: AgentDef`, `missing: tuple[str, ...]`, `drafted: tuple[str, ...]` (the field names the drafter filled), `notes: tuple[str, ...]` (what code changed, in plain words).
  2. `draft.validate(raw: dict, lib: Library, *, kind: str, repo_root) -> Draft`:
     - **name:** made to fit the agent name rule; when taken, a number is appended. An empty one becomes `new-agent`.
     - **description, starters:** cut to PRF-1's limits.
     - **instructions:** kept as text, cut to 8,000 characters. Empty instructions give a `missing` line.
     - **skills, tools, knowledge:** each entry not in `lib` is removed, and one `missing` sentence is added: `Needs <what>: add it in Agents → Tools → <tab>, then press Draft again.`
     - **tools:** a tool with `writes` is set to `ask`, with a note when the drafter had said allowed. An unknown permission becomes `ask`.
     - **trigger:** only the kinds `definitions.Trigger` has. Intervals are raised to the floors in the rules, with a note. An unreadable time becomes `manual` with a note.
     - **delivery:** kept only when its label is in `lib.deliveries`, else none, with a note.
     - **runner and backup:** the first usable CLI for this draft's tools (`runner.usable_clis`) and the next as backup. The drafter does not choose them.
     - `missing` sentences from the drafter are kept, each cut to 200 characters, at most 8.
  3. The result's `defn` passes `definitions` validation. When it can't be made to, `validate` raises `DraftError` with the reason.
  Tests: `test_unknown_items_are_removed_and_listed`, `test_writing_tools_are_ask_first`, `test_description_cannot_widen_the_draft` (a raw block naming a tool, a recipient and a credential that aren't in the library), the name fixes, the interval floors, a missing delivery, and the CLI choice for an agent with tools.
  Also (checked against the code on 2026-12-30):
  - A tool that spends money needs a limit the user sets (`AgentDef.limits`). Such a tool is removed from a draft and listed as missing: `<tool> can spend money: add it yourself and set its limit.`
  - Delivery is not part of `AgentDef`; it is saved in `agents.deliveries`. Keep the chosen delivery on `Draft` beside `defn`.
  The names a task uses were checked on 2026-12-30. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder or repository under pytest's `tmp_path` (real git, real files, real imports; never the network, a real provider, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

- [x] DRF-3: Running a draft
  Edit `src/whyline/agents/draft.py`, `src/whyline/cli.py` (the `whyline agents` commands) and their tests only.
  1. `draft.create(description, *, kind, repo_root, run_fn=None, base: Draft | None = None, keep=()) -> Draft`: builds the library and prompt, runs one read-only turn on the assistant's main then backup agent (`ideas.assistant.selected`, 90 seconds), parses and validates. When no agent gives a readable block it raises `DraftError("Couldn't draft that: <reason>. Try again, or start from a template.")`. An empty description is refused.
  2. CLI: `whyline agents draft "<description>" [--repo]` prints the agent file `definitions.render` would write, then `What's missing:` and `Changed for safety:` when there are any. `--save` saves it through `service.save_new` (not accepted). `--json` prints the draft as JSON.
  Tests: `test_drafting_saves_nothing` (no file under the agents folders after `create` and after the CLI without `--save`), the backup agent used when the main gives nothing, the error text, `--save` writing an unaccepted agent, and an empty description.
  The names a task uses were checked on 2026-12-30. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder or repository under pytest's `tmp_path` (real git, real files, real imports; never the network, a real provider, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

- [x] DRF-4: Describe it in New agent
  Edit `src/whyline/console/agents_screens.py` and its tests only.
  1. `AgentTemplateScreen` (the first step of New agent) gets **Describe it** above the templates and **Blank**: a text area with the hint `What should it do, when, and where should the answer go?`, an example line, and **Draft**.
  2. **Draft** runs `draft.create` off the UI thread, showing `Drafting…` with **Cancel**. On success it opens `NewAgentScreen` filled from the draft, with:
     - a top line `Drafted from your description. Check each section before saving.`
     - `drafted` beside each field in `Draft.drafted`, removed when the user edits that field
     - a **What's missing** box listing the sentences, each with a button to the Tools tab it names
     - a **Changed for safety** box listing the notes
  3. A **Change it** box under the form: a follow-up line and **Redraft**. It calls `draft.create` with the current form as `base` and the hand-edited field names as `keep`, and refills only the fields not in `keep`.
  4. A failed draft shows the error and leaves the user on the Describe it step with their text.
  5. Save, Review and Accept are unchanged.
  Tests: `test_redraft_keeps_hand_edits`, the form filled from a draft, the `drafted` marks cleared on edit, the missing box and its buttons, Cancel, and a failed draft keeping the text.
  Also (checked against the code on 2026-12-30):
  - Drafting takes up to 90 seconds. The window must stay usable meanwhile, a result that arrives after Cancel or after the window closed is ignored, and an error in the worker shows on screen.
  The names a task uses were checked on 2026-12-30. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder or repository under pytest's `tmp_path` (real git, real files, real imports; never the network, a real provider, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

- [ ] DRF-5: `new agent` from Telegram
  Edit `src/whyline/ideas/actions.py`, `src/whyline/ideas/intent.py`, `src/whyline/ideas/bot.py`, `src/whyline/console/agents_screens.py` and their tests only.
  1. Register `draft_agent` (`writes=False`, duration `turn`, approval `none`) and the command `new agent <description>`.
  2. The reply is the draft as a summary: name, description, when it runs, where it delivers, its skills, tools (with `asks first` on those that do) and knowledge, then `What's missing` when there is any. Buttons: **Open in console** and **Discard**.
  3. A draft from Telegram is kept as a pending draft file under `~/.whyline/ideas/drafts/` (0600, at most 10, older ones removed), not as an agent. **Discard** removes it.
  4. The console's Agents list shows `1 draft from Telegram` with **Open**, which opens New agent filled from it. Saving or discarding there removes the pending draft.
  Tests: the summary text, the pending file written and capped at 10, Discard, the console opening it, and no agent file written from Telegram.
  Also (checked against the code on 2026-12-30):
  - The draft takes up to 90 seconds, so it runs in the worker (`src/whyline/ideas/worker.py`, which you may edit), not in the bot's reply loop. The bot answers at once with its usual working message.
  The names a task uses were checked on 2026-12-30. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder or repository under pytest's `tmp_path` (real git, real files, real imports; never the network, a real provider, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

- [ ] DRF-6: Docs
  Edit `docs/agent-tools.md`, `README.md` and the console Help text for Agents only.
  Cover: Describe it with two example descriptions, What's missing and Changed for safety, Change it, `new agent` from Telegram, `whyline agents draft`, and that a drafted agent still needs Save and Accept.
  Verify with `uv run pytest -q`.
  The names a task uses were checked on 2026-12-30. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder or repository under pytest's `tmp_path` (real git, real files, real imports; never the network, a real provider, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

## Part 3: Agent calls: an agent can hand part of its work to another agent (CAL-1..5)

Spec: `docs/superpowers/specs/2026-11-14-agent-builder-design.md`, Part 3. Read it before every task. Where this plan and the spec differ, this plan wins. In particular:
- **An agent with a Can call list but no other tools still gets whyline's MCP server** for its run, so the called agents can be reached. On a CLI whose tool support is `none`, Can call is not offered.

Why: each agent stands alone. A research agent can't hand a draft to a writing agent, and a morning brief can't ask the job-search agent for today's shortlist.

What the user gets:
- A **Can call** list on an agent, each entry **Allowed** or **Ask first**.
- The called agent runs as its own recorded run, with its own instructions and tools, and its answer goes back to the caller.
- Every call is shown under the caller's run, with limits: depth 2, no loops, 5 calls per run.

Rules every task keeps:
- **Console first.** The Can call list and the call history are in the Agents screens, through the same functions as `whyline agents …`.
- **A called agent uses only its own tools, skills, knowledge and permissions.** Nothing of the caller's is passed except the request text.
- **The request and the answer are data.** The request is cut to 4,000 characters and reaches the called agent as PRF-3's one-off request. The answer returns as tool result text, cut to 20,000 characters.
- **A called run never delivers.** Its deliveries are off for that run.
- **Limits are enforced by code in whyline's server and runner**, not by instructions to the agents.
- **Old agents keep working.** An agent without `calls` loads and keeps its hash and accepted state.
- **No new dependency.**
- **Tests:** never invoke a real provider, Telegram or an MCP server other than the fake one in the tools tests. Use temporary folders. Keep Python 3.11 compatibility.
- Edit only the files a task names, plus their tests. Each task ends with `uv run pytest -q` passing.
- **Release scope:** no version bump, tag, push or publish.

**Review focus.** Each item is pinned by the test named in its task. This list, plus each task's own tests, is the complete bar for approval. A reviewer who finds a gap outside it records `whyline handoff <task> --issue "follow-up: <gap>"` and approves, and never rejects for it.
- A called agent can't call another agent. CAL-3, `test_depth_is_two`.
- A loop (A calls A, or A → B → A) is refused when saved. CAL-1, `test_loops_are_refused`.
- A called run has only the called agent's tools, and sends no delivery. CAL-2, `test_called_run_is_isolated`.
- A sixth call in one run is refused. CAL-3, `test_five_calls_per_run`.
- A change to a called agent puts its callers into needs review. CAL-1, `test_callee_change_needs_review`.

- [ ] CAL-1: The Can call list in the definition
  Edit `src/whyline/agents/definitions.py`, `src/whyline/agents/service.py` and their tests only.
  1. `AgentDef` gets `calls: dict[str, str]` (agent name to `allowed` or `ask`), at most 8. `parse` reads it and `render` writes it only when set.
  2. Validation, making the agent broken with the reason:
     - an unknown agent, or one of another kind's scope that can't be found from this agent (`service.find`)
     - an unknown permission
     - itself
     - an agent with no description: `<name> needs a description before it can be called`
     - a loop through the saved lists: `<a> calls <b>, which calls <a>`
  3. `definition_hash` includes, for each called agent, that agent's own definition hash. An agent without `calls` hashes exactly as before.
  4. `service.callers_of(name, repo_root) -> list[str]`. `service.delete` refuses while an agent is called by another, naming the callers. Agents register their calls with `tools.users.register`.
  Tests: `test_loops_are_refused`, `test_callee_change_needs_review`, the unchanged hash without `calls`, the missing description, the cap of 8, and the refused delete.
  Also (checked against the code on 2026-12-30):
  - The hash of a called agent must be safe when files on disk already form a loop or a called file is missing or broken: never recurse for ever, and never crash the Agents list. Test both with files written by hand.
  - A called agent that is itself accepted again changes nothing for its callers; only a changed definition does.
  The names a task uses were checked on 2026-12-30. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder or repository under pytest's `tmp_path` (real git, real files, real imports; never the network, a real provider, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

- [ ] CAL-2: Running a called agent
  Edit `src/whyline/agents/runner.py`, `src/whyline/agents/records.py`, `src/whyline/agents/service.py` and their tests only.
  1. `runner.execute_once(defn, *, called_by: Caller | None = None, …)`. `Caller` has `agent`, `run_id` and `depth`. For a called run:
     - the source is `call`
     - `deliver.after_run` is not called, and failure alerts are not sent
     - the record stores `called_by` (agent and run id) and the request
     - the called agent's own tools file, skills, knowledge and CLI choice are built exactly as for a normal run
     - its time limit is its own `timeout_minutes`
  2. `service.call(caller: Caller, name, request, repo_root, *, run_fn=None) -> CallResult` (`ok`, `text`, `run_id`, `seconds`). It refuses, with a plain reason as `text`, when the called agent is not accepted, is paused, is broken, or needs review. The answer is cut to 20,000 characters with `… (cut; the full answer is in run <id>)`.
  3. `records` gains `calls_of(run_id) -> list[Record]`.
  Tests: `test_called_run_is_isolated` (the tools file holds only the called agent's tools, no delivery is sent, the caller's environment and folders are not passed), each refusal reason, the cut, and the linked records.
  Also (checked against the code on 2026-12-30):
  - The record class is `records.RunRecord`. A record saved before this change must still load.
  - A called run skips the called agent's check-in gate and page watch, like a run with a request: it always reaches the agent.
  The names a task uses were checked on 2026-12-30. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder or repository under pytest's `tmp_path` (real git, real files, real imports; never the network, a real provider, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

- [ ] CAL-3: Called agents as tools on whyline's server
  Edit `src/whyline/tools/serve.py`, `src/whyline/agents/runner.py`, `src/whyline/agents/capabilities.py` and their tests only.
  1. The run's `tools.json` gains `calls` (name, description, permission), `agent`, `run_id` and `depth`. `prepare_run` writes it, and starts whyline's server for an agent that has calls even when it has no other tools. `usable_clis` drops a CLI whose `tools_support` is `none` for such an agent.
  2. `tools/list` adds one tool per called agent: `agent__<name>`, the description `Ask the <name> agent: <its description>`, and the input schema `{request: string}`. With `depth` 1 or more, no `agent__` tools are listed.
  3. `tools/call` on `agent__<name>`:
     - refuses when the name is not in this run's `calls`: `This agent may not call <name>.`
     - refuses with `depth` 1 or more: `An agent that was called can't call another agent.`
     - refuses the sixth call in a run: `This run has used its 5 agent calls.`
     - for `ask`, goes through `approvals.request` with the tool shown as `call <name>` and the request as its argument
     - otherwise runs `service.call` with `depth + 1` and returns its text, with `isError` when it wasn't ok
  4. Each call is appended to `tool-calls.jsonl` like any tool call, with the called run's id.
  5. A called run's own approvals name both agents: `<called> (called by <caller>) wants <tool>`.
  Tests: `test_depth_is_two`, `test_five_calls_per_run`, the listed tools and none at depth 1, an unlisted agent refused, ask-first approved and denied, the call log line, and the approval wording.
  Also (checked against the code on 2026-12-30):
  - The call runs inside `whyline tools serve`, a child of the caller's CLI, whose environment holds the caller's `WHYLINE_TOOLS_RUN`. The called run must get only its own value, or none when it has no tools. Test this with the variable set.
  - A called agent can run for its whole `timeout_minutes`, but a CLI may give up on a slow tool sooner (Codex has a tool timeout). `_tools_args` sets the tool timeout for each CLI that has such an option, long enough for the longest called agent. Check the option's name in the installed CLI's own help or its documentation, never from memory, and never start a provider to find out.
  - The server answers one message at a time over stdin and stdout. A called run must never read the server's stdin or print to its stdout. Test that the only output is the protocol's.
  The names a task uses were checked on 2026-12-30. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder or repository under pytest's `tmp_path` (real git, real files, real imports; never the network, a real provider, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

- [ ] CAL-4: Can call in the console and CLI
  Edit `src/whyline/console/agents_screens.py`, `src/whyline/agents/draft.py`, `src/whyline/cli.py` and their tests only.
  1. New agent and Edit agent get a **Can call** section: **Add agents…** opens a checklist of the agents that have a description (not itself, and not ones that would make a loop, each shown greyed with the reason), with a permission select per entry defaulting to **Ask first**. The Review and detail screens show `Can call: <names>`.
  2. **Runs**: a run's detail lists its calls under it, `called <name> · <seconds>s · ok|failed`, each opening the called run. A called run shows `called by <agent>`.
  3. An agent whose called agent changed shows `needs review: <name> changed`, and Accept shows what changed in it.
  4. The drafter (`draft.library`, `build_prompt`, `validate`) now includes other agents (name and description) and may fill `calls`. Every drafted call is `ask`, and an unknown agent is removed and listed as missing.
  5. CLI: `whyline agents calls <agent> [--add <name> [--allowed]] [--remove <name>]`, and `whyline agents runs <agent>` shows calls indented under their run.
  Tests: the checklist with the greyed entries and reasons, saving through `definitions`, the run tree, the needs-review line, a drafted call set to ask, and the CLI.
  Also (checked against the code on 2026-12-30):
  - The command that lists an agent's runs is `whyline agents history <agent>`. Show the calls there, and add `runs` as another name for it.
  - `src/whyline/console/tui.py` may be edited where it opens these screens.
  The names a task uses were checked on 2026-12-30. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder or repository under pytest's `tmp_path` (real git, real files, real imports; never the network, a real provider, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

- [ ] CAL-5: Docs
  Edit `docs/agent-tools.md`, `README.md` and the console Help text for Agents only.
  Cover: Can call and its permissions, that a called agent uses only its own tools, the limits (depth 2, 5 calls, no loops), why a caller needs review after a called agent changes, and how calls show in Runs.
  Verify with `uv run pytest -q`.
  The names a task uses were checked on 2026-12-30. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder or repository under pytest's `tmp_path` (real git, real files, real imports; never the network, a real provider, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.
