# The assistant

The assistant answers messages from your allowed Telegram chats and email
senders. Set up the inbox first: see [Capture ideas from Telegram](idea-inbox.md).
Console steps come first below. The command line is for scripts and comes second.

Run `whyline console`, choose the Assistant mode, then press Assistant…. The screen has Actions,
Reminders, Memory, Notes, Morning brief, Triggers, History, and a Check button.

## Verbs

Send a verb as the first word of a message. Anything else is an idea and is
captured.

| Verb | Example | What it does |
| --- | --- | --- |
| `idea` | `idea an app for swaps` | Captures an idea. |
| `brainstorm` | `brainstorm 3` | Runs a brainstorm on idea 3. |
| `status` | `status` | Shows what is running and what is paused. |
| `run` | `run morning-brief` | Runs a saved agent now. |
| `ask` | `ask agentdock where is retry handled` | Asks about an allowed repository. |
| `summarise` | `summarise` (reply to a message) | Summarises that message. |
| `remind` | `remind in 2h call Sam` | Sets a reminder. Also `remind 17:30 ...` and `remind tomorrow 9:00 ...`. |
| `remember` | `remember my gym days are Tue and Thu` | Saves a fact to memory. |
| `forget` | `forget 2` | Forgets memory line 2. |
| `recall` | `recall morning calls` | Searches your daily notes and memory and replies right away. |
| `do` | `do agentdock ASST-17` | Starts that unchecked task of the repo's relay plan, after a tap. Free text after `do` is saved as an idea. |
| `stop` | `stop 12` | Stops a running job. |
| `research` | `research deep pack:docs how do queues retry` | Researches a question with checked sources. See [Research](research.md#from-telegram). |

Five more verbs are fixed. They are always on, and `/help` lists them:

| Verb | Example | What it does |
| --- | --- | --- |
| `list` | `/list` | Lists your ideas. |
| `excel` | `/excel` | Sends the ideas as a spreadsheet. |
| `plan` | `/plan 3` | Shows or builds the plan for idea 3. |
| `drop` | `/drop 3` | Drops idea 3. |
| `help` | `/help` | Lists every enabled verb with an example, plus the settings template. |

Unlike the verbs in the first table, these five cannot be switched off and
cannot be given an approval. They do not appear in Actions.

Command line: `whyline idea actions list` shows every configurable verb, whether
it is on, and its approval.

## Approval

- `do` and `stop` change things, so they always need a tap on Confirm. This
  cannot be turned off.
- `brainstorm` needs a tap by default and cannot go lower.
- The rest need no tap by default. Each can be switched off.

Console: in Assistant, Actions, change the On box or the Approval choice and
press Save. A refused change stays open with the reason. Command line:
`whyline idea actions set remind --off`, or `--approval tap`.

## Email provider check

Email is accepted only from allowed senders whose mail passes your provider's
authentication check. whyline needs to know which provider's check to trust.

Console: Agents, Inbox, Email provider check. Type `mx.google.com` for Gmail,
`icloud.com` for iCloud or `mx.microsoft.com` for Microsoft, or the id from
a message's `Authentication-Results` header. Command line:
`whyline idea email authserv mx.google.com`.

Until it is set, email is ignored and Check warns.

## The Mail rule

Mail.app hands each message to whyline through a rule.

1. Console: Agents, Inbox, Install Mail rule. Command line:
   `whyline idea email mail-script`.
2. Open Mail, then Settings, then Rules, then Add Rule.
3. Set the conditions, for example From is an address you allowed.
4. Set the action to Run AppleScript and choose `whyline-idea.applescript`.
5. Save the rule. Allow the addresses with `whyline idea email allow you@example.com`
   or in Inbox.

Check reports `mail rule script` as missing until step 1 is done.

## Memory

Memory is a numbered list of facts in `~/.whyline/ideas/memory.md` (mode `0600`),
up to **300 lines** (300 characters each). When it is full, adding a fact asks
you to forget something first.

Each prompt receives at most **40 lines** of memory, wrapped as user data (not
instructions): lines that match your message come first, followed by the most
recently added lines. Plain-message routing also includes up to 3 matching past
note lines as data.

Send `remember ...` or `forget 2`. Console: Assistant, **Memory**, where you can
Add, Edit, Forget and Clear all. Command line: `whyline idea memory show`,
`add`, `forget <n>` and `clear`.

## Daily notes, recall and nightly tidy-up

### What a note holds and where the files are

Each day has a private Markdown file at `~/.whyline/ideas/notes/YYYY-MM-DD.md`
(mode `0600` inside a `0700` folder). Every finished turn or request appends one
redacted line: the time, route, first line of what you asked (up to 120
characters), and a short outcome (up to 160 characters).

A note **never** holds full replies, attachments, raw email or calendar bodies,
or secrets (text is redacted before writing).

### Keep period

Daily note files are kept for **180 days** by default; older files are trimmed
automatically. Set the keep period to `0` to keep all notes.

- Console: Assistant, **Notes** — pick a day to read its lines, press **Delete
  line** to remove one, or change the keep period and save.
- Command line: `whyline idea notes` (today), `whyline idea notes YYYY-MM-DD`,
  `whyline idea notes days`, and `whyline idea notes keep <days>`.

### Recall

`recall` searches both your daily notes and `~/.whyline/ideas/memory.md` through
a local SQLite FTS5 index (with a case-insensitive substring fallback).

- Telegram: send `recall <words>` (for example `recall morning calls`) to get up
  to 10 matching lines right away, labelled `memory` or `YYYY-MM-DD`, without
  running an agent turn.
- Console: Assistant, **Notes** — type in **Search notes and memory** and press
  **Search**.
- Command line: `whyline idea recall <words>`.

### Nightly tidy-up card

Once a day (at **21:30** by default), a single read-only agent turn reviews
today's notes and your current memory (both framed as data, not instructions)
and sends a Telegram card proposing up to **5** facts to keep and up to **3**
memory lines to drop.

Nothing in `memory.md` changes until you tap a button: **Keep** or **Skip** for
each proposed addition, and **Drop** or **Leave** for each proposed removal.

- Console: Assistant, **Notes** — set the tidy time (`HH:MM` or `off`), press
  **Tidy now** to run a review immediately, and use **Keep** / **Skip** /
  **Drop** / **Leave** on the proposal directly without Telegram.
- Command line: `whyline idea tidy` (run now) and `whyline idea tidy at
  <HH:MM|off>`.

## Reminders

Send `remind in 30m stretch`. whyline sends the reminder to the same Telegram
chat when it is due. Console: Assistant, Reminders, type the time and text,
then Add; each row has a Cancel button. Command line:
`whyline idea remind list` and `whyline idea remind cancel <id>`.

A reminder more than two hours late, because the Mac was asleep, is sent
with a note saying so.

## The morning brief

Each weekday at the time you choose, an agent called `morning-brief` reads
today's calendar, unread and flagged mail, and due reminders, writes the
brief, and sends it to your Telegram chat. It also offers up to five
suggested reminders as Confirm/Cancel cards. Nothing is created until you
tap Confirm.

Console: Assistant, Morning brief.

1. Press "Grant Calendar access and preview" and answer the macOS prompt.
2. Pick the calendars to include.
3. Press "Grant Mail and Reminders access and preview", answer the prompts,
   and tick the mailboxes to read. No mailbox is read until you tick one. Mail
   must be running; whyline never launches it.
4. Choose the time, the provider that writes the brief, an optional backup, and
   the Telegram chat, then press Create morning brief. Read the warning first.
5. Press Check. It reports Calendar, Mail and Reminders access, whether Mail is
   running, whether the agent exists and is accepted, the last brief's
   outcome, and the next run.

### If macOS refuses access

macOS asks the app whyline runs in (Terminal, iTerm, Ghostty, your editor's
terminal) for permission, not whyline itself. When access is refused, the
console names that app, lists the steps, and shows **Open System Settings**,
which opens the right page:

- Calendar: Privacy & Security > Calendars. Turn on your terminal app.
- Reminders: Privacy & Security > Reminders. Turn on your terminal app. (The
  Automation switch for Reminders is not enough to read them.)
- Mail: Privacy & Security > Automation. Open your terminal app and turn on
  Mail.

The "Access" line above the Grant buttons shows whether Calendar and Reminders
are granted, denied or not asked yet, and Mail's result once a Grant button
has read it. Command line: `whyline idea brief access`.

If your terminal app is not listed, quit and reopen it, then press the Grant
button again so macOS can ask. The scheduled brief runs in the background; if
it reports a refusal later, turn on whyline or python3 in the same list.
Command line: `whyline idea brief open-settings calendars`, `... reminders` or
`... automation`.

Command line: `whyline idea brief calendar --preview`, `brief mail --preview`,
`brief tasks --preview`, then
`whyline idea brief setup --at 07:00 --runner claude --chat <id>`, and
`whyline idea doctor` for the checks.

### Scheduled runs need their own permission

To macOS, the terminal you type in and the scheduled brief are different apps.
A grant you gave your terminal covers only things started from it. The
scheduled brief is started in the background by the scheduler, through its own
Python program, and macOS asks about that program separately. So the brief can
work when you press Preview and still be refused at 07:00.

Grant access to the scheduled program:

1. In the console, press **Grant access for scheduled runs** (Assistant,
   Morning brief) and answer the macOS prompts. Do this first.
2. Without the console: `whyline idea brief access --scheduled --grant`.
3. Press Check. The "brief scheduled access" line shows what scheduled runs
   can read.

If a scheduled run is refused, the failure alert names what was blocked and
which program, for example:

    macOS blocked Calendar for whyline's scheduled runs (python3, <path>).
    Open whyline console → Assistant → Morning brief → Grant access for
    scheduled runs, or turn on python3 in System Settings → Privacy &
    Security → Calendars.

Runs that never start now alert too. If the Mac was asleep or the scheduler
was off at the brief time, you get "morning-brief missed the 07:00 run: the
Mac was asleep or the scheduler was off." A run that is skipped, or that fails
to start, alerts as well. Each missed or failed occurrence alerts once, not
on every scheduler tick, and only for agents whose failure setting is alert.

### If the Mac sleeps at the brief time

A sleeping Mac cannot run the brief. Check shows a hint. Either set a
scheduled wake in System Settings, Battery (or Energy), Schedule, or run this
yourself, a few minutes before the brief time:

    sudo pmset repeat wakeorpoweron MTWRF 06:55:00

This is your choice. whyline never runs it.

## Check-ins

A saved agent can be a **check-in**: whyline runs a fixed check (a gate) on a
timer and starts the agent only when it finds something, so a quiet inbox
costs nothing. Gates: `mail-from` (sender), `event-soon` (minutes ahead),
`ci-failed` (repo), `reminder-overdue` and `changed` (path). Results come to
your Telegram chat or email like any agent's.

- **Active hours** (for example `09:00-17:00 mon-fri`): outside them nothing
  is sent. What the agent found is held and arrives as one message when the
  hours begin.
- **Stay silent when there's nothing:** an answer of `NOTHING` sends nothing,
  and the run is still recorded.
- **Hourly limit:** at most one check-in message per chat per hour; extra
  ones are held and sent together.

Console: Agents, New agent or Edit agent, Check-in section, then **Test gate
now** to see what the gate finds without running the agent. Command line:
`whyline agents checkin add|list|test|off`. See
[Agent CLI capabilities](agents-capabilities.md#check-ins) for the details.

## Watching a page

A saved agent can also watch a web page, run once on a date, run weekly, run
only between two dates, or stop after a number of runs. whyline fetches the
page itself and starts an agent only when the rule fires: the page changed,
a text appears, a text is gone, or a number crosses a limit. With the
Instructions box empty (for the first three), whyline sends the message
itself and no agent runs. For a number, the agent answers with `VALUE:
<number>` and whyline does the comparison. Press **Test** to see what would
happen before turning it on. After a hit, **Stop after the first time**
finishes the agent, and **Start again** turns it back on.

Limits: at most one fetch of a page per 5 minutes; pages that need a login
or a browser can't be read; whyline does not get past robot checks; and the
Mac has to be on and awake. See
[Watching a web page](agents-capabilities.md#watching-a-web-page) and
[Schedules](agents-capabilities.md#schedules).

## Waiting on you

When a release or a relay stops and needs you, the assistant sends a card to
your allowed Telegram chats. One card is sent for each stop. When the stop
clears, the card is edited to end with `Done ✓` and its buttons go away. A
different stop in the same repository sends a new card. Text in a card is
cleaned of anything that looks like a secret and cut to at most 20 lines.

| Card | Sent when | Buttons |
|------|-----------|---------|
| Release stopped | a release failed, or you stopped it, and it is not running | **Why**, then **Rerun** (when a CI check failed) or **Resume**, then **Ask agent** |
| Relay stopped | a relay is paused or stopped before its plan is done | **Why**, **Resume**, **Ask** |
| Relay finished | every task in a plan is ticked | none |

**Buttons do what the console does.** They call the same functions, so Why
shows what `whyline release why` prints, Ask is the same agent as Ask in the
console, and Resume and Rerun start the same detached run. If the release or
relay is already running (started in the console), the tap does nothing and
answers `Already running (started in the console).` Rerun on a failed test
first asks `Rerun anyway?`, because rerunning won't fix a real failure. A tap
on an old card answers `This card is out of date.` A typed word never acts;
only a tap on a current card does.

**A push or publish takes two taps.** A release resumed from Telegram asks
before each step that can't be undone. The first card says the release is
ready to push, tag, release or publish (a push shows the commit count), with
**Go on** and **Stop**. **Go on** brings a second card, `… This can't be
undone.`, with **Yes, <verb>** and **Stop**. Only **Yes** goes ahead. If you
don't answer within 30 minutes the release pauses and the card says so; press
Resume on the stopped card to go on. The release notes come the same way, with
**Approve notes** and **Stop**.

**Turning cards on and off.** All three kinds are on by default.

- Console: Assistant, **Waiting on you**: one checkbox per kind, and a table
  of the cards that are open now.
- Command line: `whyline idea waiting` lists open cards and the settings, and
  `whyline idea waiting set <kind> on|off` changes one. The kinds are
  `release_stopped`, `relay_stopped` and `relay_finished`.

Both save the same setting. `whyline idea doctor` shows which kinds are on and
when the last card was sent.

**Queue cards.** A [plan queue](queue.md#telegram-cards) sends a card when it
holds (**Resume**), when it waits for your go-ahead (**Publish**, then **Yes,
publish**, or **Hold**; sent again after 6 hours) and when it finishes. They
follow the Relay stopped, Release stopped and Relay finished settings above.
A tap on a card the queue has moved past answers `That card is out of date.`

**The security Allow stays in the console.** A security finding that needs
your Allow is never sent to Telegram and can't be answered from it. Decide it
in the console before the release starts.

## Triggers

A **trigger** fires one of three saved assistant actions — `run_agent`,
`ask_repo`, or `do_task` — and delivers the result (or confirmation card) to an
allowed Telegram chat. Any text passed when a trigger fires (from a gate
finding, `--text`, or an HTTP body) is cleaned and passed as **data, not
instructions** for `run_agent` and `ask_repo`, and ignored for `do_task`.

Console: Assistant, **Triggers** (list, enable/disable, remove, create a new
trigger, and control the localhost endpoint). Command line:
`whyline idea trigger add|list|fire|on|off|remove|endpoint`.

### Gate triggers

A **gate trigger** runs a fixed gate check (`mail-from`, `event-soon`,
`ci-failed`, `reminder-overdue`, `changed`, or `page`) on a schedule (every 5
to 720 minutes, default 15) and fires only when the gate finds something new.

Example — when CI fails on `main`, ask the repository why (`ask_repo`, not the
Why card, which only a waiting card can open):

- Console: Assistant, **Triggers** — enter a name such as `ci-main`, choose
  source `gate`, action `ask_repo`, gate `ci-failed`, gate args
  `repo=agentdock`, every `15` minutes, action args
  `repo=agentdock, question=Why did CI fail on main?`, then press **New
  trigger**.
- Command line:

```bash
whyline idea trigger add ci-main \
  --gate ci-failed --gate-arg repo=agentdock --every 15 \
  --action ask_repo --arg repo=agentdock --arg "question=Why did CI fail on main?"
```

### Firing from a script

A **script trigger** fires on demand from local scripts, git hooks, or cron.

1. Create it in Assistant, **Triggers** (source `script`), or on the command
   line:

```bash
whyline idea trigger add deploy-check --action run_agent --arg agent=morning-brief
```

2. Fire it with the CLI:

```bash
whyline idea trigger fire deploy-check --text "build 42 finished"
```

3. Or fire it with `curl` over the optional localhost HTTP endpoint on
   `127.0.0.1` (off by default). Turn it on in Assistant, **Triggers** by
   entering a port (`1024`–`65535`) next to **Endpoint** and pressing **Turn
   on**, or with `whyline idea trigger endpoint on <port>`:

```bash
curl -X POST http://127.0.0.1:<port>/trigger/deploy-check \
  -H "Authorization: Bearer <token>" \
  -d "build 42 finished"
```

Requests must be `POST /trigger/<name>` with a `Content-Length` up to 4,096
bytes, no `Origin` or `Transfer-Encoding` header, and a valid bearer token.
Any invalid or unauthorised request returns an empty `404`. Turn the endpoint
off with **Turn off** or `whyline idea trigger endpoint off`.

### Bearer token and rotation

The endpoint token is stored in the system credential store (`whyline-trigger`),
never in a file or log.

- **Show once:** press **Show token** in Assistant, **Triggers** (or run
  `whyline idea trigger endpoint token`). On first use it creates and prints
  the token and a ready `curl` command. Calling it again will not reveal the
  existing token.
- **Rotate:** press **New token** (or run `whyline idea trigger endpoint
  rotate`) to generate a fresh token and print the updated `curl` command. The
  running listener picks up the new token within 10 seconds of a mismatch.

### Rate limit and approval

- **Rate limit:** each trigger can fire at most **once every 60 seconds** and
  at most **60 times per day**. Extra fires are dropped (not queued) and
  counted in the trigger's `dropped` total (`whyline idea trigger list`).
- **Writing actions still ask for a tap:** triggers follow the same approval
  policy as Telegram messages. `do_task` writes to a repository, so it always
  sends a Telegram card and waits for your **Confirm** tap before anything
  runs.

### Why there is no public webhook

The HTTP endpoint binds only to `127.0.0.1` and is off by default. Exposing a
public webhook from your Mac would open it to unauthenticated internet traffic,
prompt-injection attempts, and tunnel or TLS maintenance. Local tools can call
`127.0.0.1` or `whyline idea trigger fire`, and external events (such as CI
failures or mail) can be polled safely with a gate trigger.

## Plain messages and the router

Just write what you want. A router reads each plain message and picks a route:

| Route | What happens |
| --- | --- |
| idea | The message is saved as an idea card. |
| brainstorm | An idea is explored in depth. |
| task | A registered action runs, as a card or a request that waits for your tap. |
| question | A short reply. |
| chat | Small talk or thanks, a short reply. |
| unclear | Three buttons: **Save as idea**, **Do it**, **Just answer**. Nothing happens until you tap one, and your choice teaches the router. |
| research | A question about the outside world that needs looking up, with sources. |

The first six are the routes the router always had. **research** is the seventh:
it starts a [Research](research.md) job.

**Shortcuts.** Start a message with `idea:` (or 💡) to save it as an idea
without asking the router. Start with `?` to say it is a question. A message
starting with `research` is the command and never reaches the router.

### Research, Brainstorm or Both

When an idea depends on facts you haven't given (prices, competitors, laws, what
exists already), the reply is `This may need some facts first.` with three
buttons: **Research**, **Brainstorm** and **Both**. Nothing starts before a tap.
The setting **A brainstorm that needs facts** chooses what happens without
asking: `ask` (the default) shows the buttons, `both` researches first and opens
the brainstorm when the job ends, and `brainstorm` goes straight to the
brainstorm. Console: Assistant, Router. Command line:

```
whyline idea router facts ask      # or both, or brainstorm
```

### Automatic research

By default a research route the router is not sure about (under 0.9
confidence) is answered as a question with a **Research this** button under it.
Tick **Research without asking** in Assistant, Router, to start the job at once.
Command line:

```
whyline idea router auto-research on    # or off
```

### Main and backup

The router uses the assistant's main agent and a backup. If the main fails or is
out of usage, the backup answers, and the reply ends `answered by <agent> (<main>
is out of usage until <time>)`. An agent that is out of usage is skipped until
its reset time, so later messages don't wait on it. `whyline idea doctor` shows
`Router: <main>, backup <backup>` and `<agent> is out of usage until <time>`
for each remembered limit. If both fail, the message is saved as an idea so it
isn't lost, with a **Try again** button.

### The Routing table

Console: Assistant, Routing lists the newest routed messages with the route,
agent, time taken and text. Press **Wrong?** on a row to refile it as idea,
task or question: the router learns from it, and a message refiled as an idea is
saved. Command line:

```
whyline idea routes                      # list
whyline idea routes refile 12 idea       # or task, or question
whyline idea route "what's the weather"  # preview, without acting
```

## Instant feedback

The assistant shows it got your message before the answer is ready.

| You see | It means |
| --- | --- |
| 👀 on your message | The assistant received it. |
| 👍 on your message | The turn finished and the answer was sent. |
| 😢 on your message | The turn failed. A reply says why and carries a **Try again** button. |

- **Typing…** shows while a free-text message is being answered.
- **`Working on it… (<agent>)`** appears if the answer takes longer than a few
  seconds (8 by default). The answer later replaces it, so the chat stays
  tidy.
- **Try again** queues one new turn for the same text. Tapping it a second time
  answers `Already trying again.`

### The listener

The listener is the background process that polls Telegram and starts each
turn. Without it, nothing is answered, and no 👀 appears. To check it, press
Check in the Assistant screen, or run `whyline idea doctor`. The Listener line
says `running, last poll <time>`, or `not running` with a warning if the inbox
is off. The Turns line counts turns running now and turns that failed in the
last day.

### Settings

Console: Assistant, **Feedback**. Tick or untick **Reactions**, set the
**Working on it** delay in seconds (0 to 60, and 0 turns the message off), then
press Save. Command line:

```
whyline idea feedback                  # show both settings
whyline idea feedback reactions off    # or on
whyline idea feedback delay 15         # 0 turns Working on it… off
```

## Limits

- The Mac must be on and awake. A brief or reminder due while it sleeps runs
  when it wakes, or is skipped if it is too old.
- Telegram keeps undelivered messages for about 24 hours. Messages you sent
  while the Mac was off for longer than that are lost.
- The provider you choose (Claude, Codex, Gemini and so on) has its own terms
  of use. Check that unattended, scheduled use is allowed on your plan.
- The brief sends your calendar, email excerpts, reminders and memory to that
  provider, and the result goes through Telegram. Do not put anything in memory
  you would not send to both.
- The assistant never sends email or messages to other people, and never
  creates, accepts or edits calendar events. Suggested reminders are only
  whyline reminders.
