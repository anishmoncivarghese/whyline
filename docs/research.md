# Research

Research takes a question and returns a report whose sourced claims each point at
a source, with a mark showing whether whyline found the quoted words on that
page. Lines the writer adds without a source say `(my own reasoning)`. Run `whyline console`, choose the **Research** mode. Console steps come
first below. The command line is for scripts and comes second.

## What it does, and what it doesn't

Research asks one of your agent CLIs to search the web (or read the knowledge
packs you pick), has whyline fetch each page itself, and checks every quote
against the fetched text. It goes back for what is still unknown, then writes a
report with sources and follow-up answers.

It does not:

- write anywhere except its own job folder (every agent turn is read-only);
- trust an agent's word that a quote is on a page: the mark comes only from
  whyline's own check;
- follow instructions found in a page. Page text is cleaned and given to the
  agent as data only;
- install anything, send anything, or change your repositories. The one copy it
  makes is the report a document set takes into that repository's docs.

## Depths and their limits

| Depth | Rounds | Minutes | Sources |
| --- | --- | --- | --- |
| Quick | 1 | 10 | 8 |
| Standard | 3 | 30 | 20 |
| Deep | 6 | 90 | 40 |

These are hard limits. A job that reaches one stops, still writes the report,
and says `stopped at the limit` under **How this was made**. A job also stops
early when a round adds no new checked finding or has no open sub-question.
Standard is the default in the console. Telegram defaults to Quick.

## Plan first

Tick **Show me the plan first** and the job stops after planning. You see the
sub-questions as editable lines: change them, **Add line**, then **Start**
(1 to 10 lines, each at most 300 characters). **Cancel** drops the job.
Command line: `whyline research "<question>" --plan-first`, then
`whyline research plan <id> --question "<line>" …`.

## Reading the marks

Claims in the Answer and Findings carry one of these marks:

| Mark | Meaning |
| --- | --- |
| `[n] ✓` | The quote was found on the fetched page. |
| `[n] not checked` | The page was blocked or couldn't be fetched, so the quote could not be looked for. |
| `(my own reasoning)` | A line the writer added with no source. Treat it as opinion. |

"The source doesn't say this" is not printed as a mark. It is what an entry
under **Couldn't confirm** means: the page was read and the quote isn't on it
(below).

The **Answer** lists checked claims first. A line that cites a source number the
job doesn't have gets ` (source missing)`.

## Couldn't confirm

Claims whose quote was not on the page are never shown as checked. They are
listed under **Couldn't confirm**, so you can see what the agent believed but
whyline couldn't back up. The report also has **Open questions** (still
unknown), **Sources** (each with how many quotes were checked) and **How this
was made** (depth, rounds, agents, minutes, whether the web was searched).

## Follow-up questions

Select a report, type in the follow-up box and press **Ask**. The answer comes
from that job's report, findings and pages, using its source numbers only, and
is appended to `followups.md` in the job folder. If the answer needs pages the
job never read, you get `This needs new sources. Research it?`.
Command line: `whyline research ask <id> "<question>"`.

## Check web search

Not every agent CLI can search the web. In **Set up**, choose a main and a
backup agent and press **Check web search** beside each: whyline runs one tiny
search turn and saves yes or no (`not checked` until you try). With no agent
that can search, a job uses knowledge packs only, and with no packs it fails
with `Nothing to research with`.
Command line: `whyline research agents --main NAME --backup NAME` and
`whyline research check-search [NAME]`.

## Research first

- **New-plan form:** tick **Research first** under **Brainstorm first** and pick
  a **Depth**. A research job runs on the topic, its progress shows in the same
  log, and `report.md` is attached to the brainstorm and the plan request. If the
  research fails or is cancelled, the form stays filled and shows why.
- **Document set:** `research` is a stage before `brainstorm`. It runs when the
  set starts at Research or its roles hold a research depth. The report is
  copied into the set's docs as `research.md` and attached to every later stage.
- **Auto:** the Auto form has **Research first** and a depth. The research phase
  runs before the brainstorm and is not run again on resume once finished. If it
  fails, Auto pauses with `Research stopped: <reason>`.
- **From a report:** **Use in brainstorm** and **Make a plan from this** open
  those forms with the report attached.

## From Telegram

Send `research <question>`. Optional leading words: `quick`, `deep` and
`pack:<name>` (one per pack). One status message is edited with progress, at
most every 10 seconds. At the end you get the answer text, `report.md` and,
when PDF export succeeds, `report.pdf`, and three buttons: **Ask about it** (your next message is the
follow-up), **Brainstorm it** (captures an idea from the question and opens its
brainstorm card) and **Deeper** (a Standard job on the same question). A failure
replies `Research failed: <reason>` with **Try again**.

Idea cards in `captured` and `scored` also have **Research**, beside
**Brainstorm**. It starts a Quick job on the idea's text, and the card shows
`Researched` once a finished job exists for that idea. The Telegram command is
turned on or off in Actions like the other verbs: see
[The assistant](assistant.md).

## Where jobs are kept

Each job is a folder, `~/.whyline/research/<id>/` (your account's default file
permissions apply),
holding `job.json`, `plan.json`, `rounds/`, `pages/`, `logs/`, `report.md`,
`followups.md` and, when PDF export succeeds, `report.pdf`. It never depends on the repository selected in the console. Past
jobs are listed in the console and by `whyline research list` and
`whyline research show <id>`. A job runs as a detached child, so the terminal
and console can close. **Cancel** (or `whyline research cancel <id>`) leaves the job `cancelled` and
keeps what was found. It writes `report.md` only when the running child is
still alive and can write one; if the plan is still awaiting review or the
child has died, the job is just marked cancelled and may have no report.

## What can't be read

whyline fetches pages itself, so it can't read:

- pages behind a login;
- pages that put up a robot check (it doesn't try to get past one);
- pages that need a browser to show their content.

Findings from such a page are marked `not checked`. The Mac must be on and
awake while a job runs, and the agent CLI you choose has its own terms of use.
