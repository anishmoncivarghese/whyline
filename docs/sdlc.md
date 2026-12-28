# Plan, Brainstorm and the document set

**Relay → Plan** turns an idea into reviewed documents and a plan the relay can
build. Every run makes one *document set* in `docs/sdlc/<slug>/` that you, or a
senior developer or architect, can open and review without asking anyone.

Everything here is in the console (**Relay → Plan** and **Docs**). The
`whyline docs` commands call the same functions, for scripts.

## The pipeline, sizes and modes

Start from a description, a brainstorm (any file in `docs/brainstorm/`, or a
`.md`, `.txt`, `.pdf` or `.docx` you choose), or a PRD or spec you already have.
Stages before the one you bring are skipped. **I have a plan already** still
works as before.

| Size | For | Documents |
|---|---|---|
| **Small** | a bug fix or a tweak to one screen | short spec, plan with test plan |
| **Feature** (default) | a feature | PRD update, spec, plan with test plan |
| **Large** | a new subsystem or architecture change | brainstorm, PRD update, design doc with decision records, design review, plan with test plan |

Every size ends with a **build record** once the relay has built it. A
**Stages** line under the form shows what will run, with each stage's agent.

- **Human in the loop** (default) stops after every document and waits for you.
- **Auto** runs from the request to the end of the build, with no review stops. It
  still stops when an agent is stuck, has a question it can't answer from the
  request, or preflight fails. For a new project, both modes also pause for
  the required Project home choice. While Auto runs, **Pause after this stage** (shown only for
  Auto docs runs) switches back to Human in the loop when the current stage
  finishes. The mode is saved with the set.

**Test planner** belongs to Plan. Chat → Brainstorm has no Test planner field:
it never affected a chat brainstorm.

## The document set and its templates

```text
docs/sdlc/<slug>/
  index.md  brainstorm.md  prd.md  spec.md  design.md
  decisions.md  build-record.md  review-log.md  history/  reviews/  evidence/  docset.json
```

The plan and test plan stay at `plans/<slug>.plan.md` and
`plans/<slug>.tests.md`, because the relay reads them there. The Docs screen
shows them as part of the set.

Each document type has a fixed list of sections (PRD, spec, short spec, design
doc, build record). The PRD, spec, short spec and design templates include an
`## Assumptions` section before `## Risks`; bullets from both feed the
[RAAID log](raaid.md) when the document is approved. The writer fills every
section and writes `Not applicable — <reason>` rather than dropping one.

**Template overrides:** put your own at `.whyline/sdlc/templates/<name>.md`,
where `<name>` is `prd`, `spec`, `short-spec`, `design` or `build-record`. An
override replaces the built-in one for that repository.

Each document has a header, rewritten from `docset.json`, with its status
(Draft, In review, Changes requested, Approved, Out of date, Superseded),
version, who wrote and reviewed it, who approved it and when.

## Where documents live

Documents, the product PRD and the plan are written and committed in a *docs
checkout* on the default branch: the repository itself when it is on the default
branch, an existing worktree of it, or a new one next to your relay worktrees.
Commits touch only the files whyline wrote, and whyline never pushes them.

That is why you can draft and review documents while a relay builds in another
checkout. Docs is read-only only when a relay runs in the docs checkout itself.
Before a relay launches from another checkout, the plan and test plan are copied
there and committed. Only one stage drafts at a time in a repository.

## Reviewing at each stop

When a stage finishes, **Docs** opens on that document:

- **Approve** marks it approved at that version, saves it to `history/`, logs
  it, commits the set and starts the next stage.
- **Ask for changes** takes your comments, optionally for one section. The
  writer revises, the reviewer checks, and it returns as the next version. If
  other sections changed too, it says so (`Also changed: Goals, Risks`).
- **Edit** opens the file in your editor; your change becomes the next version.
- **Redo** brings an out-of-date document into line with the one before it.
- **Stop here** leaves the set In review; **Run the rest on Auto** switches mode.

Questions from the writer stop the stage in both modes; answer them on the
screen. In Auto, the reviewer agent's final review counts as approval and is
recorded as `approved by <agent> (Auto)`; its comments stay in `review-log.md`.

### Out of date

An approved document records the hash of each document before it. If one changes
later, the later ones show **Out of date** with the reason, for example
`PRD changed (v1.2 → v1.3) after this was approved`. Out of date never blocks a
relay already running. A set that has been built keeps the PRD version it was
built on and is never marked by later PRD changes.

### The Docs screen

**Relay → Docs** lists every set, newest first, with a one-line summary (including
`RAAID <n> open` when the set has open RAAID items), and
older plans without a set under **Earlier plans**. It shows the set's documents
with status, version and approval, the selected document as Markdown, and a
**Show in RAAID** button that opens the RAAID tab scoped to **This feature**.
**History** shows versions, the review log and a diff between any two versions.
A read-only **Docs** tab in the Files pane shows the active plan's set.

### Export pack and the `whyline docs` commands

**Export pack** writes a Word file and a PDF of the whole set (cover page,
documents in order, the plan and test plan, the review log, and a **RAAID log**
appendix after the fresh-eyes reviews when the set has RAAID items) to
`~/Downloads`, or `--out DIR`. It is how a reviewer outside whyline gets the
documents; their comments come back through **Ask for changes**. See
[docs/raaid.md](raaid.md) for the RAAID log and `whyline raaid export`.

```text
whyline docs list | show <slug> [doc] | start | resume <slug>
whyline docs approve | change | redo | answer | mode <slug> ...
whyline docs review | findings <slug> <doc>
whyline docs prd [--history]
whyline docs trace | export | close | pr <slug>
whyline docs accept <slug> [--accept | --follow-up "<text>" | --send-back <id> --reason "<why>"]
whyline docs check <slug>
whyline docs demo <slug> [--yes]
whyline docs backlog list | add | set | move | drop | groom
whyline docs owner [<agent> | --clear]
whyline docs names | home | github <slug>
whyline docs done | retro <slug>
whyline docs rules list | add "<text>" | remove <n>
```

`start` takes `--from-description` or `--from-file` (with `--as brainstorm|prd|spec`
to import the file as that document), `--size`, `--prd new|update|none`,
`--major` and `--auto`.

## Traceability

The PRD numbers its requirements R1, R2… and an update never renumbers them. The
spec lists the ones it covers. Each plan task has a `covers: R…` line
(`covers: none (<reason>)` for a task that serves no requirement). Each test
case carries its requirement tags in its title, such as `[R1]` or `[R1][R2]`. The plan review treats a requirement with no task or no test as a
Blocker.

`whyline docs trace <slug>` prints the **coverage line** (what is built and
tested) and the build record's table. The build record has a Requirements,
Tasks, Tests and Result table, and *Known gaps* lists every requirement that
didn't pass.

### Acceptance criteria

The PRD, spec, short spec and design templates include an
`## Acceptance criteria` section. Every requirement needs at least one
criterion, numbered `R<n>.A<m>` and written in `Given … when … then …` form:

```markdown
- R1.A1: Given a signed-out user, when they submit valid credentials, then they land on the dashboard.
```

Approving a spec, short spec or design is refused if any in-scope requirement
has no acceptance criterion.

## Product backlog and Groom

The repository's product backlog lives in `docs/product/backlog.md` as a
Markdown table (`ID`, `Title`, `Outcome`, `Priority`, `Size`, `Source`,
`Status`). Priorities are `Now`, `Next` and `Later`; sizes are `Small`,
`Feature` and `Large`; statuses are `open`, `planned:<slug>`, `done` and
`dropped`.

Items enter the backlog from four sources:

- Typed directly in **Docs → Backlog** or with `whyline docs backlog add`.
- Promoted from the **Idea Inbox** with **To backlog** (`idea <id>`).
- Promoted from the **RAAID** tab with **To backlog** (`RAAID <id>`).
- Created as follow-ups during the **Accept** step (`follow-up <slug>`).

Pressing **Plan this** on an open row opens **Relay → Plan** prefilled with its
title, outcome and size, and marks the row `planned:<slug>` once the document
set is created.

**Groom** (in **Docs → Backlog**, or `whyline docs backlog groom`) runs one
read-only Product owner turn over the open `Now` and `Next` items against the
product PRD's goals and proposes a new order with a one-line reason per item.
It never edits `backlog.md` on its own: you review the proposal and press
**Use this order** (or pass `--yes` in scripts) to save the new order.

The product owner is the writer unless you choose another agent with **Product
owner…** in **Docs → Backlog**, or `whyline docs owner <agent>` (`--clear` goes
back to the writer).

whyline commits its own backlog and acceptance files when a relay or a release
starts, so they never block one.

## The Accept step

Once the build record is approved, sets with acceptance criteria enter the
**Accept** step in **Docs** (or `whyline docs accept <slug>`). It shows a
criteria evidence table—each criterion, its requirement, the covering checks
and their result (`passed`, `failed`, `manual`, `uncovered`, or `not run`),
any mismatch flag, and the covering plan tasks. You can also ask the Product
owner agent for a read-only reading of the table, build record and diff stat:
it marks each criterion `met`, `not met`, or `can't tell` with a one-line
reason. The agent never accepts on its own; you choose one of three outcomes:

- **Accept** (`--accept`) marks the set accepted, writes the `## Acceptance`
  section in the build record, and records a `whyline note`.
- **Accept with follow-ups** (`--follow-up "<text>"`, repeatable) marks the set
  accepted, adds each follow-up to `docs/product/backlog.md` (`Next`, `Small`,
  source `follow-up <slug>`) and as a RAAID action when RAAID is installed,
  updates the build record, and records a `whyline note`.
- **Send back** (`--send-back <criterion> --reason "<why>"`) requires at least
  one criterion and a reason. It unticks the plan tasks covering the affected
  requirement(s) so the relay can rerun only those tasks, clears any prior
  acceptance, writes `Sent back <date>: <criteria> — <reason>` into the build
  record's `## Acceptance` section, and records a `whyline note`.

**Close** refuses to close an unaccepted set that has acceptance criteria
(`Accept it first, or close with --unaccepted`). Closing with `--unaccepted`
records `Closed unaccepted on <date>.` in the build record.

### Checks, evidence and demos

Test scenarios in `plans/<slug>.tests.md` link to acceptance criteria and
runnable tests with two detail lines:

```markdown
- [ ] T1: [R1] Sign in with valid credentials
  Checks: R1.A1
  Test: tests/test_auth.py::test_valid_sign_in
```

`Checks:` lists the criterion IDs (`R<n>.A<m>`) the scenario verifies, and
`Test:` lists one or more pytest node IDs inside the repository. Manual
scenarios (`Kind: manual`) omit `Test:`.

- **How whyline decides each result.** Opening **Accept** (or running
  `whyline docs check <slug>`) runs the named pytest tests directly using the
  repository's configured pytest command (from release checks, defaulting to
  `uv run pytest`) with `--junitxml`, parses the JUnit XML, and evaluates each
  criterion: `passed` when every automated check for it has runnable tests that
  all passed; `failed` when any test failed, was skipped, was missing from the
  JUnit report, had an invalid or missing test path, or the run errored or
  timed out; `manual` when only manual scenarios cover it; `uncovered` when no
  scenario names it in `Checks:`; and `not run` before checks have been run.
  If code was committed since the last run, results are treated as stale and
  rerun automatically when you open **Accept**.
- **The `tester said passed` flag.** If whyline's own check result for a
  criterion is `failed` while a relay handoff in the ledger claimed a pass for
  a covering task, the Accept table, build record and pull request body flag
  that row with `tester said passed`, and whyline records a RAAID issue (when
  RAAID is installed) so the mismatch is not missed.
- **Manual checks.** Scenarios with `Kind: manual` are never run by pytest. In
  **Accept**, you mark each manual check passed or failed directly, which
  updates `plans/<slug>.tests.md`. A manual-only criterion becomes `passed`
  once all of its manual scenarios are marked passed, or `failed` if any is
  marked failed.
- **Demo line and approval.** A plan's header (before the first `##` heading or
  task) may declare `Demo: <command>` and/or `Demo screen: <screen>` (one of
  `mode-relay`, `mode-agents`, `assistant`, `docs`, `release`). Demo commands
  never run automatically and never run through a shell. You must approve the
  exact command in **Accept** or with `whyline docs demo <slug>` (`--yes` in
  scripts); the approved command is stored in `docset.json` (`demo_command`),
  so editing the command requires fresh approval. Command output is capped to
  1 MB, redacted for secrets, and saved to `evidence/demo.txt`. A declared
  `Demo screen:` saves an SVG screenshot of that console screen to
  `evidence/demo.svg`. It is drawn by the repository's own code with an empty
  home folder, so your own chats and settings are never in it.
- **Where evidence is kept.** All evidence for a set lives in
  `docs/sdlc/<slug>/evidence/`: `results.json` (per-test and per-criterion
  results, command, exit code, timestamp and commit), `demo.txt` (redacted command output) and `demo.svg` (screen capture).

### Older sets

Document sets created before acceptance criteria were introduced—with no
criteria on their in-scope requirements—skip the Accept step automatically and
can be closed without accepting. In the Done checklist, criteria, estimates and
evidence lines for older sets appear as `not applicable (older set)`.

## Plan changes, closing, and pull requests

- Ticking tasks is not a change. Tasks added, removed or changed after approval
  are recorded as a new plan version, `amended during build`, and listed in the
  build record.
- **Close** (after the build record is approved) moves the plan and test plan to
  `plans/done/` and marks the set Released (with version and tag) or Built.
- **Open pull request** pushes the relay branch and opens a PR whose body comes
  from the build record. It happens only when you press it and confirm, never in
  Auto. Merging stays with you.

## Roles and the separation warning

The **Stages** line names each role that applies, in this order: Product owner,
Writer, Reviewer, Architect (Large only), Test planner, Implementer, Tester,
Code reviewer, Release, Accept. When one agent both writes and reviews the
documents, or both implements and reviews the code, a warning appears under the
Stages line: `<agent> both writes and reviews the documents` or `<agent> both
implements and reviews the code`. It is a warning only. The start still goes
ahead, and `whyline docs start` prints the same lines. With only one agent
enabled there is no conflict to raise; the line reads `Only <agent> is enabled,
so it reviews its own work`.

## The Done checklist

**Docs** shows a **Done** line for the selected set (`Done`, or `<n> not done:`
and the labels). Open it for the full checklist. Each line is done, not done, or
not applicable with the reason, and each not-done line has a button to where it
is fixed.

| Line | Done when |
|---|---|
| Documents | every document is approved and none is out of date |
| Criteria | every acceptance criterion passed, or is manual and marked passed (`<n> of <m> passing`; `results are older than the code` when stale) |
| Findings | no open blocker finding from the fresh-eyes reviews |
| RAAID | no open blocker issue or high risk scoped to this feature (not applicable when RAAID isn't installed) |
| CI | the latest GitHub run for HEAD passed (not applicable offline or with no remote) |
| Accepted | the set has been accepted |
| Record | the build record exists and is newer than the last task commit |

**The checklist warns and never blocks.** A line that is not done is shown and
you decide. Older sets without criteria, estimates or evidence show those lines
as `not applicable (older set)`. The same checklist goes into the build record
and the pull request body, and Release shows it before its first irreversible
step (see [release.md](release.md#the-done-checklist)). In a terminal,
`whyline docs done <slug>` prints it and exits 0 when everything is done or not
applicable, and 1 otherwise.

## Estimates and the Effort table

The plan stage asks for an estimate on each task, as a detail line
`Estimate: S`, `M` or `L`: S expects one round, M up to three, L more. Once the
plan is approved the Stages line reads `Build (<n> tasks: <s> S, <m> M, <l> L)`.

The build record gets an **Effort** section: a table of task, estimate, rounds,
minutes and tokens, with an `Over` mark when the rounds exceeded the estimate,
and totals. Actuals come from the relay's history and logs and from git. Tokens
appear only where a relay log already holds a total; anything missing shows
`—`. A plan with no estimates gets a table of actuals only.

## Retrospective and plan rules

**Retrospective**, on an accepted set (or `whyline docs retro <slug>`), runs one
read-only agent turn and saves `docs/sdlc/<slug>/retro.md`: **What went well**
(at most 5 lines), **What cost rounds** (at most 5) and **Proposed rules** (at
most 3, each at most 200 characters). Its inputs are the effort table, the tasks
that went over with their review rounds, pause reasons, the Acceptance section
and this feature's RAAID items, passed as labelled data with secrets redacted.

Nothing is added to the plan rules without you. Each proposed rule has **Add to
the plan rules**, **Make it a RAAID action** (when RAAID is installed) and
**Skip**; only those buttons write. The rules live in
`docs/product/plan-rules.md`, which you may edit. Docs has a **Plan rules**
entry that lists them with **Remove** (`whyline docs rules list|add|remove`).
The plan and spec writers receive them as data, newest first, at most 20 rules
and 3000 characters.

## The product PRD

There is **one product PRD per repository**, at `docs/product/prd.md`, with its
history in `docs/product/changelog.md`. Small sets never have one. For Feature
and Large you choose:

- **New** (default when there is no PRD) writes v1.0.
- **Update** (default otherwise) starts from the current PRD and changes only the
  sections the feature affects. Approval makes v1.1, v1.2…, or v2.0 with
  **Major version**. The writer may answer `No PRD change: <reason>` and the
  stage is skipped.
- **No change** skips the stage.

Only **one PRD update is open at a time**. An update whose base version has
since changed must be redone before it can be approved. The changelog records
which feature changed which sections in each version. Specs, designs, plans and
build records stay per feature and record the PRD version they were based on, so
**built sets keep their PRD version**. `whyline docs prd --history` prints the
version, approval and changelog.

## Fresh-eyes review

Each document can get a *fresh-eyes review*: short **lenses** (zoom-out,
comprehension, design-critic, codebase-fit, readiness), each run in a new
read-only agent that sees only the document and the approved documents before
it, never the request, the drafting conversation or earlier reviews. Which
lenses run depends on size and document (a Large design gets all five).
Findings are Blockers, Major or Nits, and anything that didn't run is listed as
*Not run*. Use `whyline docs review` and `whyline docs findings`.

- **Auto gate.** Auto approves only a document with no Blocker and every lens
  run. With Blockers it asks the writer for changes and reviews again, at most
  **2 rounds**; then it stops with "Still has blockers" for you. If a lens
  didn't run it stops rather than guessing.
- **Lens overrides.** Put your own lens at `.whyline/sdlc/lenses/<name>.md` to
  replace the built-in one.
- **Drift check.** After a build, the codebase-fit lens compares the approved
  design (else spec) with what was built and writes `reviews/drift.md`: what was
  promised and not built, and what was built and not in the document. It feeds
  the build record.

The lens texts are adapted from the reviewer personas of the
[Elephant-Goldfish Model](https://github.com/google/elephant-goldfish-model)
(Apache-2.0). See `src/whyline/sdlc/lenses/ATTRIBUTION.md`.

## Project home for a new project

When the set starts a brand new project, you choose where it lives before
anything is built:

- **Name suggestions.** The writer suggests three short names, each with a
  reason (`whyline docs names <slug>`).
- **A new folder or this repository** (`whyline docs home <slug> --new` with
  `--name`, `--folder`, `--parent`, or `--here`). A new folder can't be your
  home folder or an existing non-empty one.
- **What gets created and committed.** A new git project with whyline's
  repository setup, a `README.md` (name and a first paragraph), a `.gitignore`,
  and a copy of the document set, committed as `docs: start <name>`. The old
  copy is marked moved. Choosing this repository records that and commits it.
  Nothing is pushed.
- **Optional GitHub repository** (`whyline docs github <slug>`). Private by
  default (`--public` to change, `--owner`, `--name`). It is created only after
  you confirm what it will do (`--yes` skips the prompt in scripts), needs `gh`
  signed in, adds `origin`, pushes, and records the URL in the set. It is never
  created automatically, and refuses a project that already has a remote.
