# whyline

### Put every AI subscription you already pay for to work, together.

Whyline turns **Claude Code, Codex, Grok and Antigravity** into one team on
your own computer. Ask all of them the same hard question at once. Have one
write the code while another tests it and a third reviews it. Run agents on a
schedule while you're away. Send work from Telegram or email and approve it
with a tap.

It drives the official CLIs you're already signed in to, so it runs on the
**Claude, ChatGPT, Grok and Google accounts you already have**.
**No API keys. No per-token bill. No Whyline account.**

[![PyPI](https://img.shields.io/pypi/v/whyline)](https://pypi.org/project/whyline/)
[![Python](https://img.shields.io/pypi/pyversions/whyline)](https://pypi.org/project/whyline/)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

```bash
uv tool install whyline@latest
cd your-project && whyline init
whyline
```

---

## Why whyline

Many developers now pay for two or three AI plans. Each plan lives in its own
terminal, knows nothing about the others, and stops when it hits its usage
limit. Wiring models together usually means API keys and a second bill on top
of the subscriptions you already have.

Whyline puts them to work together:

| Without whyline | With whyline |
|---|---|
| One model's opinion | Several models research on their own, critique each other, and one writes the final answer |
| You copy output between Claude and Codex | One agent writes, another tests, another reviews, in one run |
| Work stops when a plan hits its limit | An ordered backup chain takes over |
| AI only works while you sit at the terminal | Saved agents run on a schedule and deliver results by email or Telegram |
| Ideas wait until you're back at your desk | Send an idea from your phone and get a scored report, a brainstorm and a plan back |
| Each new session starts blind | Decisions, rejected options and risks are recorded for the next agent |

## What you can do with it

### Direct your agent team from Codex

Open **Settings → Connectors → Add to Codex**. Codex can then use Whyline to
brainstorm, write a spec and plan, delegate implementation, tests and review to
Claude, Grok and Antigravity, and run the project's configured release to GitHub
and package registries. Work runs in the background, with progress, pause/resume
and stop available in the chat and Whyline console. The agents use their existing
CLI sign-ins and subscription allowances.

Only enabled providers are used. Saved workflows preserve their project and team,
respect the project's worktree policy, and require an explicit release request
and exact version before publishing.

The existing Claude desktop connector also remains available for read-only
questions and second opinions. See [connector setup and workflow tools](docs/connector.md).

### 🧠 Ask the whole panel

Type `/brainstorm` and choose which models take part. Each one researches the
topic **on its own**. The drafts are merged, the models review each other for
as many passes as you choose, and the model you pick writes the final
synthesis. The result is saved to `docs/brainstorm/`.

It works for anything you'd want several expert opinions on, not just code:

- *"Should we move this service from Postgres to DynamoDB?"*
- *"Review this PRD and list what's missing"* (attach the PDF or screenshots)
- *"Plan a launch strategy for this project"*
- *"What are the failure modes of this trading strategy?"*

### 🛠️ Turn a request into reviewed, tested code

**Relay** runs a Markdown plan task by task with a team you choose:

```text
idea → brainstorm → spec and plan → implement → test → review → verify → commit → you release
```

- **A different agent and model for each role**, for example Grok writes the
  code, Grok runs the tests and Codex reviews.
- **Plan** turns a description, a brainstorm or a document you already have
  into a reviewed document set (PRD, spec or design, plan with test plan, and
  a build record) at three sizes: Small, Feature and Large. You approve or ask
  for changes at each stop, and **Docs** shows every set, its history and an
  **Export pack** as Word and PDF. See [docs/sdlc.md](docs/sdlc.md).
  Each set has a **Done** checklist that warns and never blocks (Release shows
  it too), acceptance criteria (`Given … when … then …`) checked at an
  **Accept** step (accept, accept with follow-ups, or send back to untick the
  covering tasks) where whyline runs the test plan's named `Checks:`/`Test:`
  pytest checks itself (flagging `tester said passed` on a mismatch), lets you
  mark manual checks passed or failed, captures an approved `Demo:` command or
  console screen, and keeps evidence in `docs/sdlc/<slug>/evidence/`, a product
  **Backlog** with read-only **Groom**, task estimates against actual rounds in
  the build record, a retrospective whose proposed rules join the plan rules
  only when you add them, and a warning when one agent both writes and reviews.
- **Auto** runs the same pipeline from a one-line request without the review
  stops: it researches, drafts the documents, runs a full preflight check, and
  launches the run. It still stops for a stuck agent, a question it can't
  answer, a failed preflight and, for a new project, the required Project home
  choice (in both modes).
- **Brainstorm** (Chat `/brainstorm`) asks several models at once. Test planner
  belongs to Plan, not Chat Brainstorm.
- **It pauses instead of guessing** when it hits a question, a risky recovery
  step, a manual check, or a release.
- **Pause safely** with **Pause** (waits for the current turn), **Pause now**
  or **Stop**, then **Resume**. Battery, wake and quit safeguards are in
  Settings → Relay safety or `whyline relay-safety`; see
  [docs/safe-pause.md](docs/safe-pause.md).
- **Resolve** explains why it paused and offers safe options. **Ask agent**
  lets an AI read the logs and propose the fix, and you can reply to it. In
  **Fix** mode the agent may edit files and run checks, but never commit or
  push (whyline enforces that and can **Undo fix**); whyline checks the result
  before the relay continues. Bugs in whyline itself go to the Idea Inbox, and
  **Check** gives a read-only health note on a running relay. See
  [docs/resolve.md](docs/resolve.md).
- **Release** checks, versions, notes, tags and publishes for you to GitHub and,
  if you tick them, PyPI, npm, Docker, Homebrew or your own command, and can
  run from a plan's release task or after a plan finishes. With **Deliver as:
  Pull request** (default on GitHub), relays start from the latest `main` in a
  plan worktree, open a pull request with a **Merge** panel (and **Who merges**
  set to **You** or **Automatic**), and you release from `main` — including
  protected `main` via a small release pull request, **Protect main…** / **Undo**
  in GitHub setup, and post-release **Clean up** of merged `relay/*` branches
  and clean worktrees; see [docs/relay.md](docs/relay.md). With **Straight to
  main**, pressed on a finished relay's branch, it first brings `main` in
  (stopping and aborting cleanly on a conflict), moves finished plans to
  `plans/done/`, offers a never-released current version first, and
  fast-forwards your other `main` checkout afterwards; turn that off with
  **Bring in main before releasing**.
  Set up shows each target's last check. Check retries a slow `gh` or git
  reply once before it counts as not ready. When CI fails it says why (no
  runner, timeout, tests, publish), with **Rerun failed jobs**, **Ask an
  agent** and **Fix with an agent**, a **When GitHub has no runner** setting,
  and `whyline release why`, `rerun` and `ask`. Release notes go through a
  fixed check, then—when another enabled agent is available—a reviewer that
  can only remove or reword and a second fixed check. The check catches agent
  chatter, first-person and process lines, duplicate titles, whole-note code
  fences, secrets, home paths and email addresses. The confirmation says who
  wrote and checked the notes, or that only fixed rules or the grouped
  commit-list fallback was used. Choose
  whether to use a second agent and which reviewer in **Release → Set up**;
  check a hand-written file with `whyline release notes --check <file>`.
  **Resolve…** on a failed Ready check or a stopped release explains what is
  wrong and offers fixes (commit or stash changes, pull, bring in `main`, pick a
  free version), settles merge conflicts file by file in the window, and has a
  box to say what you want instead. Every fix that changes anything is shown
  before it runs (options that only open, copy, set the version or recheck act directly), never
  pushes or deletes, and most can be undone; the same is in
  `whyline release resolve`.
  **Rehearse** (`whyline release run --rehearse`) dry-runs all reversible steps
  in a temporary worktree without pushing, tagging or publishing, and offers
  **Release now** when it passes. Finished releases commit a redacted JSON
  record beside the notes (`docs/releases/v<version>.json`; disable with
  `record = false`). If a published version has a problem, **Release went
  wrong…** (`whyline release recover <version>`) offers confirmed,
  non-destructive recovery — warn users on GitHub, yank on PyPI or deprecate on
  npm, and ship a patch fix — without deleting tags or releases.
  **Release → Set up → Workflows** (`whyline release setup workflows`) previews
  and applies diffs to pin GitHub Actions to commit SHAs, add read-only
  `permissions`, and configure Dependabot; the PyPI template publishes with
  build attestations and attaches a CycloneDX 1.5 SBOM (`whyline release sbom`);
  Set up also suggests lint/type checks from your existing configs (adding
  failing ones as non-blocking `warn_checks`), and offers `SECURITY.md` and a
  generated `CHANGELOG.md` kept up to date on each release.
  Per-target setup, all four notes-summary forms, fallback groups, how to
  check each target by hand and a troubleshooting list are in
  [docs/release.md](docs/release.md).
- **Security checks** run in the Release gate with nothing to install: secrets
  in the commits about to be pushed, vulnerable dependencies (only public
  package names and versions go to OSV.dev), dependency licences (local, never
  blocks), a built-in 10-rule Python AST code check (with `# whyline: allow
  <rule> <reason>`), and the files each package would publish. New repositories
  enable the pre-commit secret hook (with Resolve options if it stops a relay)
  and changed-file deep audit by default, while existing repositories keep
  their saved settings. Test fixtures are skipped by `skip_paths`, and a fake
  secret in a test can be allowed with one reason. GitHub protection is also
  built in. See [docs/security.md](docs/security.md).
- **Files** shows the agent's current output, the live plan, the whole
  repository, a read-only **Chat** tab, and the **RAAID** tab (risks,
  assumptions, actions, issues and dependencies, including Relay's **Issues**
  review rounds under **Issues → This plan**). See [docs/raaid.md](docs/raaid.md).

While a run is going, the console and the Telegram status line show what it is
doing, for example `JOB-24 (2 of 10, 10%) · implementing · claude · round 1 of 24 · 7m 02s`,
and after a rejection `JOB-24 (2 of 10, 10%) · fixing after review 1 · claude · round 3 of 24 · 1m 40s`.
The % counts finished tasks out of all tasks in the plan, not how far the
current task has got. The rerun count needs whyline-relay with RLY-11; without
it the line simply leaves that part out.

### 🔎 Research with sources whyline checks

The **Research** mode takes a question, a depth (Quick, Standard or Deep) and
optionally a knowledge pack, and returns a report. whyline fetches each source
itself and looks for the quoted words on the page, marking sourced claims ✓ or
`not checked`; lines with no source say `(my own reasoning)`, and quotes the
source doesn't say are listed under Couldn't confirm. Show the plan first, ask follow-up questions, tick **Research
first** in the new-plan form, a document set or Auto, or send `research
<question>` from Telegram. Its agent turns are read-only; jobs are kept in `~/.whyline/research`.
It can't read pages behind a login, robot checks or pages that need a browser.
See [Research](docs/research.md).

### 🔁 Keep going when a plan runs out

Each role can have an **ordered backup chain**. When one agent reports a usage
limit, the next one takes over. Resolve names the model that ran out, offers
another, and offers to switch back once the original is signed in again. On a
Mac, **Awake** keeps the computer from sleeping through a long run.

To run several plans in a row, open **Queue** in the console: tick plans, order
them, choose **Release** or **Carry on** after each, and press Start. It
releases, checks the published version installs, and holds with a reason if
anything fails. See [Queue](docs/queue.md).

When a run pauses because an agent hit a usage limit or is signed out, Resolve
shows one **Continue with `<agent>`** button for each agent that is ready. One
tap switches that role to the agent and resumes. Tick **Also use as backup next
time** to add the agent to the role's backup chain as well. In **Set up**, any
role or backup choice that cannot run is labelled with the reason, for example
`antigravity — out of quota until 2026-11-04 18:30`. You can still pick it, and
Check warns about it. For the same readiness from a terminal, run
`whyline relay roles status`.

### 🤖 Agents that work while you don't

A **saved Agent** is a reusable, **read-only** job with its own instructions,
main CLI, backups and timeout:

- **Triggers:** run it now, daily, on weekdays, every few hours, when files
  land in a folder, or from a Mail rule.
- **Delivery:** results arrive by **email or Telegram**, as text or a Word
  document, and every run is kept in history.
- **Unattended safety:** each Agent must be accepted on this computer before
  it runs unattended, and editing it requires a fresh acceptance. It pauses
  itself after repeated failures, or when a CLI is logged out.

- **Tools, skills and knowledge:** the **Tools** library in Agents holds
  **Connectors** (local MCP servers, importable from Claude and codex),
  **Skills**, **Knowledge** packs (files, folders and web pages) and
  **Credentials** (kept in the macOS Keychain; a value is never written to a
  file, log or prompt). Each tool an agent may use is **Allowed** or **Ask
  first**; Ask first calls wait up to 10 minutes for **Approve** or **Deny**,
  and every call is logged. See [Tools for agents](docs/agent-tools.md).
  Add skills from public sources (with a preview and warnings first, and
  nothing from a skill is run), connectors from a catalogue (`not checked by
  whyline yet` until someone has tested the entry), or a **made tool** (a saved
  web request you Test and Accept). Tools have four risk levels, and a tool
  that pays is always Ask first and needs limits. Each CLI gets its own model
  (**Default** lets the CLI decide), and **Browse…** picks folders.

- **Check-ins:** give an Agent a gate (`mail-from`, `event-soon`,
  `ci-failed`, `reminder-overdue` or `changed`) and it runs only when the
  check finds something. Set **Active hours** (held messages arrive when they
  begin), let it answer `NOTHING` to stay silent, and expect at most one
  message per chat per hour. **Test gate now** shows what the gate finds.
  See [check-ins](docs/agents-capabilities.md#check-ins).

- **Schedules and watches:** run an Agent once on a date, weekly, every N
  minutes, hours or days, or several times a day, with From and Until dates
  and a run limit. A finished agent can be **Start again**ed. The `page` gate
  watches up to three web pages (changed, text appears, text is gone, or a
  number below or above a limit) and sends the message itself when you leave
  Instructions empty. **Test** shows what it would do. It can't log in, run a
  browser or get past robot checks, and the Mac must be awake. See
  [schedules](docs/agents-capabilities.md#schedules) and
  [watching a page](docs/agents-capabilities.md#watching-a-web-page).

- **Descriptions, starter prompts, one-off requests and Test:** give each new
  agent a one-line **description** (shown in the Agents list so you can tell
  agents apart at a glance) and up to 4 **starter prompts** (shown as one-tap
  buttons in Telegram and the console Run dialog). Pass a one-off request for a
  single run with `run <agent> <text>` (Telegram or console) or
  `whyline agents run <name> --request "<text>"` (prompt text only, up to
  2,000 characters). Press **Test** in the agent form (or `whyline agents test
  <name>`) to try an agent in a temporary folder with no run record, state
  change, gate, report or delivery, and with all writing/sending/paying tools
  forced to **Ask first**. See [Tools for agents](docs/agent-tools.md).

- **Draft an agent from a description:** in **New agent → Describe it**, write
  what you want (for example, *"Every weekday at 9am, check my open pull
  requests and send me a summary on Telegram"* or *"Review this repository's
  dependencies every Monday morning and flag security updates"*) and press
  **Draft**. Whyline fills the form from your library, lists **What's missing**
  and anything **Changed for safety**, and lets you refine it with **Change
  it** (keeping hand-edited fields). Send `new agent <description>` from
  Telegram to get a summary and open the pending draft in the console, or run
  `whyline agents draft "<description>"` from a terminal. Nothing is saved until
  you check the draft and press **Save**. See
  [Tools for agents](docs/agent-tools.md#drafting-an-agent-from-a-description).

- **Calling other agents (`Can call`):** let an agent call other described
  agents as tools, each set to **Ask first** (default, and forced on drafts) or
  **Allowed**. A called agent uses **only its own tools** and permissions, never
  the caller's. Calls are capped at **depth 2** (no grandchild calls), **5 calls
  per run**, and **no loops**. If a called agent changes later, any caller is
  marked **needs review** until you accept it again. In
  **Agents → Runs** (and `whyline agents runs <name>`), called runs appear
  under their caller so you can inspect each run's detail. Terminal:
  `whyline agents calls <name> [--add <agent> | --remove <agent>] [--allowed]`.
  See [Calling other agents](docs/agent-tools.md#calling-other-agents-can-call).

Examples: a weekday dependency and security watch, a nightly summary of what
changed in a repository, or a weekly review of open issues.

### 📱 Run it from your phone

The **Idea Inbox** connects a private Telegram bot, and authenticated email,
to your Mac:

1. Message an idea and get a card back with buttons: **Brainstorm**, **Quick
   score** or **Cancel**.
2. Scores and brainstorms come back as **Word and PDF** documents, and the
   backlog stays in an **Excel** workbook.
3. Ask for a spec and plan for one of your allowed repositories. If the
   planner has questions, they come to the chat.
4. Tap **Start** to launch Relay. You can check status any time. Pauses
   arrive with **Resolve** options as buttons, and **Stop** is always one
   confirmed tap away.

Reply in plain words instead of tapping a button, and an assistant proposes
the matching card. Nothing changes until you tap **Confirm**.

Just write what you want. A router picks idea, brainstorm, task, question,
chat or research, and asks with three buttons when it can't tell. Start with
`idea:` to save an idea or `?` to ask a question. See
[Plain messages and the router](docs/assistant.md#plain-messages-and-the-router).

When a release or relay stops, or a relay finishes, a card arrives with
**Why**, **Resume** or **Rerun**, and **Ask** buttons that do what the console
does. A push or publish from Telegram takes two taps (**Go on**, then **Yes**)
and pauses after 30 minutes with no answer. Turn each kind of card on or off in
the console (Assistant, **Waiting on you**) or with `whyline idea waiting set`.
The security Allow stays in the console. See
[Waiting on you](docs/assistant.md#waiting-on-you).

The bot answers at once: 👀 on your message means it arrived, 👍 means it was
answered and 😢 means it failed, with a **Try again** button. A `Working on
it…` message covers slow answers. Check the listener with `whyline idea
doctor`, and set reactions and the delay in the console (Assistant,
**Feedback**) or with `whyline idea feedback`. See
[Instant feedback](docs/assistant.md#instant-feedback).

The assistant keeps up to 300 facts in `~/.whyline/ideas/memory.md` (sending at
most 40 matching and recent lines in any prompt) and a redacted one-line daily
log in `~/.whyline/ideas/notes/YYYY-MM-DD.md` (kept for 180 days by default, or
`0` to keep all). Search both at once with `recall <words>` (Telegram, console
Assistant → **Notes**, or `whyline idea recall`). Each night at 21:30, a
read-only tidy-up card proposes facts to **Keep**/**Skip** or **Drop**/**Leave**
so memory only changes when you tap. See
[Memory and daily notes](docs/assistant.md#memory).

**Triggers** let a scheduled gate (for example `ci-failed` on `main` →
`ask_repo`), a local script (`whyline idea trigger fire`), or an optional
`127.0.0.1`-only HTTP endpoint with a show-once rotatable bearer token fire
`run_agent`, `ask_repo`, or `do_task` (with any text passed as data, rate
limited to once per 60 seconds and 60 per day, and `do_task` still requiring a
**Confirm** tap). There is no public webhook. See
[Triggers](docs/assistant.md#triggers).

### 📝 Remember why the code is the way it is

Agents don't share their private conversations. Whyline keeps a small,
committed record of each decision: why it was made, which options were
rejected, and which tests and risks go with it. `whyline init` offers to
install instructions and hooks that point each agent at it, and
`whyline sync` hands the next agent a short summary.

```text
$ whyline explain src/whyline/runner.py:46

src/whyline/runner.py:46

Last touched by   anish
Commit            bc677e4  ·  2026-08-17

Decision          Resolve runner injection points at call time, not in the signature
Because           default arguments bind at import time, so monkeypatching runner.shutil.which had no effect and a test exec'd the real codex binary, replacing the pytest process
Rejected          patch the default argument tuple in tests
                  couples every test to CPython internals

Confidence        High — a recorded decision matches the commit for this line.
```

`git blame` tells you who changed a line. `whyline explain` tells you why.

---

## How it works

```text
              your computer                                  providers
┌─────────────────────────────────────────────┐
│ whyline console  (Chat · Relay · Agents)    │
│        │                                    │
│        ├── claude ── your Claude account ───┼──▶ Anthropic
│        ├── codex  ── your ChatGPT account ──┼──▶ OpenAI
│        ├── grok   ── your Grok account ─────┼──▶ xAI
│        └── agy    ── your Google account ───┼──▶ Google
│                                             │
│ .whyline/    decisions (committed), relay state, repo agents
│ ~/.whyline/  ideas, run history, settings (private)
└─────────────────────────────────────────────┘
```

Whyline starts each agent's own command-line tool, signed in the way you set
it up. It never asks for, stores or forwards your credentials, and there is
no Whyline server for model traffic to pass through.

## Quick start

You need **Python 3.11+**, **Git**, and at least one of these CLIs installed
and signed in: [Claude Code](https://docs.anthropic.com/en/docs/claude-code),
[Codex](https://github.com/openai/codex), Grok, or Antigravity (`agy`).

```bash
uv tool install whyline@latest     # includes the console and Relay
cd your-project
whyline init                       # creates .whyline/ and offers project instructions and hooks
whyline                            # opens the console
```

Then:

1. Press **Settings** and tick the subscriptions Whyline may use.
2. In **Chat**, talk to any agent. Switch agent and model from the bar at the
   top. You can attach images and PDFs.
3. Type `/brainstorm` and ask the panel something.
4. Open **Relay → Set up**, choose a plan and the role for each agent, press
   **Check**, then **Start**.
5. Open **Agents → New agent** to schedule your first read-only job.

Whyline checks PyPI once a day and offers **Update** inside the console.
When a newer whyline is already on disk, the title says
`whyline <version> is installed · restart to use it` and **Restart**
appears. A relay running in this checkout is left running. See
[the console](docs/console.md).

## The console

| Mode | What it's for |
|---|---|
| **Chat** | Talk to any enabled agent, with model, backup chain, timeout, repository and attachments. `/brainstorm` asks several models at once. |
| **Relay** | Plan, Set up, Check, Run, Auto, Resolve, Resume, Stop, Files, and Awake on a Mac. |
| **Agents** | Saved Agents with schedules, history and delivery, plus the **Ideas** backlog and **Inbox** settings for Telegram and email. |

In Relay, the **Chat** tab next to All files answers questions about a running
relay from a read-only agent, and never stops or steers it. See
[docs/relay-chat.md](docs/relay-chat.md); `whyline ask` does the same from a terminal.
While a relay runs, **Agents for this run** also changes agents, models, backups,
the timeout and the round cap; see
[when each change applies](docs/relay-chat.md#changing-agents-while-a-relay-runs).

Everything you set up or run is available in the console without a terminal.
The CLI (`whyline --help`) exposes the same functions for scripts.

**Help** explains the rest. If the console crashed in the last seven days,
Help and `whyline doctor` show
`Last console crash: … (~/.whyline/crash.log)`. Send that file, or **Copy**
then **Copy crash log**, when you report a crash. After an upgrade, press
**Restart** when the title asks you to. See
[the console](docs/console.md).

## Saved Agents in a file

Create Agents in the console, or commit a definition with the repository:

```toml
# .whyline/agents/dependency-watch.toml
name = "dependency-watch"
instructions = """
Review this repository's dependencies and report important security or
compatibility changes. Do not edit files.
"""
runner = "codex"
backup = ["claude", "grok"]
timeout_minutes = 30

[trigger]
kind = "weekdays"
at = "09:00"
```

```bash
whyline agents accept dependency-watch    # approve this exact definition on this computer
whyline agents run dependency-watch
whyline agents history dependency-watch
```

See [verified read-only modes](docs/agents-capabilities.md) and the
[Mail trigger recipe](docs/agents-mail-recipe.md).

## Decision memory for agents

| Command | What it does |
|---|---|
| `whyline sync` | Gives the next agent a short summary: the active handoff, Git state and relevant decisions |
| `whyline note "…" --because "…" --rejected "…"` | Records a decision and the options it beat |
| `whyline explain path:line` | Explains why a line exists |
| `whyline handoff TASK --from codex --to claude …` | Hands work over with changed files, tests and open risks |
| `whyline brief --file src/a.py` | Gives the history behind a file to the next agent |

Decisions live in `.whyline/decisions.md` and are committed with your code.
See [how recording works](docs/recording.md).

## Supported agents and platforms

| Agent | Chat, brainstorm and Relay | Unattended saved Agents | Attachments |
|---|:---:|:---:|---|
| Claude Code | ✅ | ✅ read-only plan mode | images, PDF, RTF |
| Codex | ✅ | ✅ read-only sandbox | images, PDF, RTF |
| Grok | ✅ | ✅ edits and writes denied | images, PDF |
| Antigravity | ✅ after you trust the repository | — no verified read-only mode | images, PDF, RTF |

| Platform | Support |
|---|---|
| **macOS** | Everything: console, Relay, saved Agents, schedules, folder and Mail triggers, the background Inbox, Awake, and Word and PDF documents. |
| **Linux** | Console, Chat, brainstorm, Relay and on-demand Agents. No macOS services. |
| **Windows** | Experimental. |

## Privacy and safety

- **Your plans, your limits.** Whyline runs the official CLIs with your own
  login. Usage counts against your plan's limits and follows each provider's
  terms.
- **Prompts still go to the providers you choose.** Whyline adds no server,
  telemetry or account in between.
- **Unattended means read-only.** Saved Agents and inbox turns use tested
  read-only modes. Only Relay writes code, only in the repository you choose,
  and it stops for you before anything risky or any release.
- **Messages are data, not commands.** Telegram and email are restricted to
  chats and senders you allow. Anything with consequences needs a confirmed
  tap or a reply code. Telegram bot chats are not end-to-end encrypted.
- **Local state.** Ideas, run history and settings stay in `~/.whyline/`.
  Only `.whyline/decisions.md`, `.whyline/raaid.jsonl` and any repository Agent
  definitions are meant to be committed.

## FAQ

**Do I need API keys?** No. Whyline uses the CLIs' own sign-in. A CLI that
you've set up with its own API key also works, and Whyline never sees the key.

**Does it cost anything?** No. Whyline is free and Apache-2.0. You pay only
for the AI plans you already have.

**Is one subscription enough?** Yes. Chat, Relay and saved Agents all work
with one. Brainstorms and cross-model review get better with each plan you
add.

**Can it run while I'm away?** Yes, on a Mac that is on, logged in and awake.
After the Mac wakes or you log in, the latest scheduled run you missed runs
once if it is within 24 hours; older missed runs are recorded as missed. Telegram keeps undelivered messages for about a
day, so the Inbox catches up when the Mac wakes.

**Does it change my code without asking?** Only Relay writes, only after you
start it, and it commits only work that passed review. Releases stay with you.

**The console crashed. What should I send?** Attach `~/.whyline/crash.log`.
**Help** then **Copy** then **Copy crash log** copies the last crash.
`whyline doctor` prints a line for a crash in the last seven days. See
[the console](docs/console.md).

## Learn more

- `whyline --help`, `whyline relay --help`, `whyline agents --help`,
  `whyline idea --help`
- [The console](docs/console.md) ·
  [Projects](docs/projects.md) ·
  [Running a relay](docs/relay.md) ·
  [Idea Inbox setup](docs/idea-inbox.md) ·
  [Research](docs/research.md) ·
  [Queue](docs/queue.md) ·
  [Job search](docs/job-search.md) ·
  [Attachments](docs/attachments-capabilities.md) ·
  [Security](docs/security.md) ·
  [RAAID log](docs/raaid.md) ·
  [Recording](docs/recording.md) ·
  [Measurements](docs/measurement.md)
- [Release notes](https://github.com/anishmoncivarghese/whyline/releases) ·
  [Issues](https://github.com/anishmoncivarghese/whyline/issues)

## License

Apache-2.0.
