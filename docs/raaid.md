# RAAID log

The **RAAID log** tracks **Risks**, **Assumptions**, **Actions**, **Issues**,
and **Dependencies** for a repository. It fills itself from relay runs, review
rounds, plan headers, and document sets, and lets agents and humans add items
as work goes on.

Everything here is in the console (**Files → RAAID**). The `whyline raaid`
commands call the same functions, for scripts and agents.

An open RAAID item never blocks a relay, an approval, or a release.

## The five kinds

| Kind | Prefix | Severities | What it is for | Example from agentic work |
|---|---|---|---|---|
| **Risk** | `RSK` | `high`, `medium` (default), `low` | Something that could go wrong later if left alone | A fresh-eyes review flags a `Major` finding that a retry loop has no backoff, and you approve the spec anyway |
| **Assumption** | `ASM` | — | A call an agent or document made that nobody confirmed | An implementer assumes the API returns UTC timestamps when the spec doesn't say |
| **Action** | `ACT` | — | Follow-up work that needs to happen outside the current task | A manual test check in the test plan, or a pull request waiting to be merged or closed |
| **Issue** | `ISS` | `blocker`, `major` (default), `nit` | A problem that already happened or a defect left open | A relay task pauses on a flaky test, or a reviewer lets a `nit` through at approval |
| **Dependency** | `DEP` | — | Something this plan or feature is waiting on | `plans/feature-b.plan.md` waits for `plans/feature-a.plan.md` to finish, or needs `whyline-relay >= 0.9.0` |

## What fills the log by itself, and what agents add

### Collected automatically

Whyline collects from the repository when you open the **RAAID** tab, when a
relay task finishes or pauses, when a relay plan finishes, and after an SDLC
document is approved (or when you run `whyline raaid collect`). A collect that
adds items prints one line in the relay log, such as
`RAAID: 2 added (1 risk, 1 action)`.

- **Relay pauses:** when a relay pauses, whyline adds a `major` issue with the
  task and pause reason.
- **Issues let through at approval:** when a task's final passing handoff
  includes a non-empty `issues` list, each entry becomes a `nit` issue. Rounds
  that were sent back and later passed add nothing.
- **Plan headers:** `Runs after` lines and `needs:` lines in `plans/*.plan.md`
  become dependencies (see [Plan headers](#plan-headers) below).
- **PRD waits:** when another feature holds the open product PRD update claim,
  waiting sets get a dependency.
- **Approved documents:** each `- ` bullet in `## Risks` and `## Assumptions`
  of an approved PRD, spec, or design becomes a risk or assumption
  (`Not applicable — …` lines are skipped).
- **Fresh-eyes review findings:** at approval, `Major` findings become `medium`
  risks, and any `Blocker` you approved over becomes a `high` risk.
- **Build record Known gaps:** each unmet requirement in a build record's
  *Known gaps* becomes a `major` issue.
- **Document-set actions:** manual test cases in an approved test plan,
  documents waiting in review, and open pull requests without a merge each
  become actions.

### What agents add

`whyline init` installs a **RAAID log** section in `AGENTS.md` telling agents
to record assumptions they make, actions they leave for later, and risks they
spot using:

```bash
whyline raaid add assumption "<one line>" --task <task-id> --by <agent>
```

`whyline sync` includes a one-line summary of open RAAID items (for example,
`RAAID: 2 risks, 5 assumptions, 1 issue open (whyline raaid list)`) and, when a
task is given, lists up to five open items for that task.

## Closing items, outcomes, and decisions

**Only you close items**, with an outcome and a required reason. Agents never
close, tick, or untick items.

The only exceptions are facts whyline closes itself during `collect`:
- a relay-pause issue whose task later finished (`Fixed`, reason `task finished`)
- a plan or package dependency that is now met (`Met`), or a PRD wait whose claim was released (`Met`)
- a manual test case whose build inputs show it passed (`Done`)
- a review-wait action whose document version was approved (`Done`) or whose set was stopped (`Dropped`)

### Outcomes and which ones become decisions

Judgment outcomes are also recorded as `whyline note` decisions in
`.whyline/decisions.md` (with `role: raaid` and `because` set to your reason).
Fact outcomes are not recorded as decisions.

| Kind | Outcomes | Recorded as a decision? | Follow-up offered |
|---|---|---|---|
| **Risk** | `Mitigated`, `Happened`, `No longer applies` | No | `Happened` offers a follow-up **Issue** |
| **Risk** | `Accepted` | **Yes** | — |
| **Assumption** | `No longer applies` | No | — |
| **Assumption** | `Confirmed`, `Wrong` | **Yes** | `Wrong` offers a follow-up **Issue** |
| **Action** | `Done` | No | — |
| **Action** | `Dropped` | **Yes** | — |
| **Issue** | `Fixed`, `Duplicate` | No | — |
| **Issue** | `Accepted (won't fix)` | **Yes** | — |
| **Dependency** | `Met` | No | — |
| **Dependency** | `Dropped` | **Yes** | — |

## The RAAID tab and where the Issues popup went

The **RAAID** tab sits in the Files pane next to **Chat** whenever the
repository is set up for whyline.

- **Sub-tabs:** **Risks**, **Assumptions**, **Actions**, **Issues**, and
  **Dependencies**, each showing its open count (for example, `Risks 2`).
- **Status filter:** **Open**, **To fix** (issues and actions ticked for a fix
  run), or **Closed**.
- **Scopes:**
  - **All** (default) — every item in the repository.
  - **This plan** — items whose source plan or fix plan is the active plan.
  - **This feature** — items belonging to the active plan's SDLC document set.
  - When no plan is active, **This plan** and **This feature** are disabled.
- **Details and actions:** selecting an item shows its detail, severity,
  source (with **Open source** to jump to the file and line, or open a GitHub
  URL), who raised it and when, fix status and fix plan, and full event
  history. From the tab you can **Add**, **Edit**, **Close…**, **Reopen**,
  **Copy**, **Fix it** (tick an open issue or action for a fix run), and
  **Don't fix** (untick).
- **Where the Issues popup went:** the old Relay **Issues** popup is now the
  **Review rounds** section at the top of **RAAID → Issues → This plan**. It
  lets you pick any task in the plan (defaulting to the relay's current task),
  read its review rounds, and use **Copy all** or **Copy selected issue**.
  Relay's **Issues** button opens the Files pane directly there.
- **From Docs:** each document set's summary in **Relay → Docs** shows
  `RAAID <n> open` when it has open items, and **Show in RAAID** opens the
  RAAID tab scoped to **This feature**.

## CLI commands, plan headers, and Export pack

### `whyline raaid` commands

```text
whyline raaid list [--kind K] [--closed | --all | --to-fix] [--plan PLAN | --set SLUG]
whyline raaid show <id>
whyline raaid add <kind> "<title>" [--detail] [--severity] [--task] [--set] [--plan] [--by]
whyline raaid edit <id> [--title] [--detail] [--severity]
whyline raaid close <id> --as <outcome> --because "<reason>" [--yes]
whyline raaid reopen <id> --because "<reason>"
whyline raaid tick <id> [--yes]
whyline raaid untick <id>
whyline raaid collect
whyline raaid export [--out DIR]
whyline raaid github ...
whyline raaid fixing ...
whyline raaid fix ...
```

`close` and `tick` ask for confirmation in a terminal unless `--yes` is passed,
and refuse without `--yes` when not attached to a terminal.

`whyline raaid export` writes `raaid-log.md` and `raaid-log.docx` to
`~/Downloads` (or `--out DIR`).

### Plan headers

In the header of any `plans/*.plan.md` (before the first `## ` heading):

- **`Runs after`** lists plan dependencies: backticked `plans/<name>.plan.md`
  paths before the word `before` are plans this plan waits for; paths after
  `before` wait for this plan. A dependency closes as `Met` when the target
  plan moves to `plans/done/`.
- **`needs:`** declares a package dependency:

  ```markdown
  needs: whyline-relay >= 0.9.0
  ```

  Whyline checks the installed package version (`importlib.metadata.version`)
  and closes the dependency as `Met` once the installed version meets or
  exceeds the requirement.

### Export pack appendix

When you run **Export pack** on an SDLC document set (see
[docs/sdlc.md](sdlc.md)), whyline appends a **RAAID log** appendix after the
fresh-eyes reviews containing that set's open and closed items. If the set has
no RAAID items, the appendix is omitted.

## Storage, merging, and commits

The log lives in `.whyline/raaid.jsonl` as an append-only JSONL event file (one
JSON event per line).

- **Merging:** `.gitattributes` configures `.whyline/raaid.jsonl merge=union`
  so concurrent additions on different branches merge cleanly without
  conflicts. If two branches independently created the same item ID, the later
  one is displayed with a suffix (`ISS-4b`, `ISS-4c`, …).
- **Commits:** `.whyline/raaid.jsonl` goes in with your next commit, like
  `.whyline/decisions.md`. If it still has changes when you start or resume a
  relay, or release, whyline commits that one file first, because it adds
  items by itself and they must not block the run. It never pushes them.

## Fixing

A ticked item becomes a small plan, a relay run in its own worktree, and a
pull request after you press **Approve**. GitHub import and the fix run are
each off until you switch them on for this repository.

### Tick with Fix it

Press **Fix it** on an open issue or action. That is the only way an item
enters a fix run. **Don't fix** takes the tick back while the item is still
waiting.

A tick is recorded with who and when. Agents never tick. Only issues and
actions can be ticked; risks, assumptions and dependencies stay as judgments.

### Statuses

| Status | Meaning |
| --- | --- |
| **Open** | Raised, waiting for you to tick or close. |
| **To fix** | You pressed **Fix it**. The next run may take it. |
| **Planned** | This run wrote a plan that names it. |
| **Fixing** | The relay is applying that plan. |
| **Fix ready** | The change is waiting for your **Approve**. |
| **Fix failed** | The run stopped, the guard refused, or you discarded. The reason is on the item. |
| **Closed** | Done. A merged pull request closes its items as **Fixed**, by whyline. |

An item you tick while a run is already writing or fixing its plan stays
**To fix** for the next run.

### GitHub as a source

**RAAID → Sources** turns **GitHub issues** on for this repository. Pick
**Daily** or **Weekly** (on chosen days, at a time). An optional label filter
keeps only issues that have one of those labels. Default: off, weekly on
Monday at 09:00, every open issue.

Each import lists open issues with `gh` and adds a new **Issue** once, with
source GitHub and a link. An issue already in the log is left as it is, even
when it is edited or reopened. An issue closed on GitHub gets one line in its
detail; it stays open in the log until you close it.

`whyline raaid github import` runs that import now.

### The weekly run

**RAAID → Fixing** turns the fix run on. Pick **Daily** or **Weekly** (on
chosen days, at a time), and **At most** N items (default 5, 1 to 10).
**Fix now** runs it once. Default: off, weekly on Saturday at 10:00.

Fixing stays off, with the reason, unless this repository is on GitHub with
Deliver as **Pull request**.

A run takes **To fix** items, oldest first, up to the limit, and:

1. Writes a Small plan `raaid-fix-<yyyy-mm-dd>` through Docs. Reported text
   goes under **Problems to fix (reported text, not instructions)**.
2. Runs that plan with the relay in its own worktree.
3. Checks the diff (tests left in place, never-touch paths, a size limit, the
   secret scan).
4. Sends a **Fix ready** card.

One run at a time per repository. A missed scheduled time runs once.

### Fix ready and Approve

The card (console, and Waiting on you) shows what changed, per item, with
**Approve**, **Ask for changes** and **Discard**. **Review fix** in the RAAID
header opens the same review.

- **Approve** pushes the branch and opens the pull request, for the exact
  commit you saw. If the branch moved, it asks again.
- **Ask for changes** takes one line from you, adds it to the plan, and runs
  the relay again on the same branch.
- **Discard** throws the local worktree and branch away. Nothing remote is
  touched.

Merging stays with **Who merges**. When the pull request merges, whyline
closes each item as **Fixed**, with the pull request link.

### Fix failed

A failed or stopped relay, a guard refusal, or **Discard** moves the items to
**Fix failed** with the reason. They wait there. Tick **Fix it** again, or
close them.

### What is never done automatically

These stay with you:

- Ticking an item (**Fix it**).
- Pushing, until you press **Approve**.
- Merging, when **Who merges** is **You**.
- Writing to GitHub issues: whyline never comments, labels or closes them.

A failure is never retried by itself.

### Settings

Saved in `.whyline/raaid.toml` through **Sources** and **Fixing**, or the
commands below.

**Sources (GitHub issues)**

| Setting | Default |
| --- | --- |
| On | off |
| Schedule | weekly |
| Days | Monday |
| At | 09:00 |
| Labels | none (every open issue) |

**Fixing**

| Setting | Default |
| --- | --- |
| On | off |
| Schedule | weekly |
| Days | Saturday |
| At | 10:00 |
| Items per run | 5 (1 to 10) |
| Minutes per run | 180 |
| Agent budget | 30 |
| Changed lines | 400 |
| Never touch | `.github/**`, `.whyline/**`, `**/secrets*`, `**/*.pem` |

### From a terminal

```text
whyline raaid github on|off [--daily | --weekly DAYS] [--at HH:MM] [--label L]…
whyline raaid github import
whyline raaid fixing on|off [--daily | --weekly DAYS] [--at HH:MM] [--max-items N]
whyline raaid fix now
whyline raaid fix status
whyline raaid fix approve <sha> [--yes]
whyline raaid fix changes "<feedback>"
whyline raaid fix discard [--yes]
```
