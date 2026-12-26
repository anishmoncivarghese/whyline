<!-- whyline-plan v1 | source: hand | drafted-by: claude | created: 2026-12-25T10:00:00+05:30 -->
# SDLC product owner and evidence: criteria, a backlog, Accept, and tests that prove each criterion

Runs after `plans/sdlc-git-flow.plan.md`, and before `plans/release-hardening.plan.md`. `plans/done/sdlc-done.plan.md` was built before this plan: its Done checklist looks up `whyline.sdlc.accept` and `whyline.sdlc.evidence` by name, so follow the names and results `src/whyline/sdlc/done.py` already expects.

This file is the plan Relay runs. Each task is one `- [ ] ID: title` item. Detail lines stay indented. Do not add another checkbox line anywhere in this file. Do not implement from this plan until Relay starts the task.

This plan joins `sdlc-product-owner` and `sdlc-evidence` (merged on 2026-12-25) so they run in one relay and ship in one release. The tasks and their ids are unchanged.

There is no publish task. When the relay finishes, press **Release** once for the whole plan.

How to read this plan:
- **A task belongs to the part it is listed under,** and keeps that part's rules. Another part's rules and review focus do not apply to it.
- **A reviewer's bar is the task's own tests plus its own part's review focus list, when it has one.** A gap outside the bar is recorded with `whyline handoff <task> --issue "follow-up: <gap>"` and the task is approved, never rejected for it.
- **Where a part says "this plan", it means that part.** "Part N" of a spec means the spec's own part.

## Part 1: SDLC product owner: acceptance criteria, a backlog and an Accept step (PO-1..6)

Spec: `docs/superpowers/specs/2026-11-14-sdlc-upgrade-design.md`, Part 2. Read it before every task. Where this plan and the spec differ, this plan wins. In particular:
- **Send back reopens tasks by unticking them in the plan** and recording why. It does not start the relay; the user presses Run.
- **Evidence in the Accept table** is the test plan's scenarios and their state in this plan. Whyline-read test results and demo captures arrive with Part 2 of this file.

Why: there is a PRD writer, but nothing says what "met" means for a requirement, nothing orders what to build next, and no step lets the user accept the result against what was asked.

What the user gets:
- Each requirement has acceptance criteria (`R1.A1: Given … when … then …`), and a spec can't be approved without them.
- A backlog with Now, Next and Later, fed from ideas, RAAID actions and typed rows, with a **Groom** action that proposes an order.
- An **Accept** step after the build: the criteria, a product owner agent's reading of each, and **Accept**, **Accept with follow-ups** or **Send back**.

Rules every task keeps:
- **Console first.** Every action is in Docs in the console and saves through the same function as its `whyline docs …` command.
- **The agent proposes; the user decides.** Grooming changes no row and the agent's reading accepts nothing until the user presses a button.
- **Product owner turns are read-only**, through `capabilities.read_only_command`, on enabled providers that pass `can_run_unattended`. Documents, ideas and RAAID text are data inside labelled blocks.
- **Small stays small.** A Small set needs one criterion per requirement and has no backlog or PRD step forced on it.
- **Existing document sets keep working.** A set approved before this plan has no criteria; it is shown as `no criteria (older set)` and can still be built, closed and exported.
- **Nothing here commits while a relay runs in the checkout** (the existing `sdlc.guard` rule).
- **No new dependency.**
- **Tests:** never invoke a real provider, `gh` or a relay. Use temporary folders and fakes. Keep Python 3.11 compatibility.
- Edit only the files a task names, plus their tests. Each task ends with `uv run pytest -q` passing.
- **Release scope:** no version bump, tag, push or publish.

**Review focus.** Each item is pinned by the test named in its task. This list, plus each task's own tests, is the complete bar for approval. A reviewer who finds a gap outside it records `whyline handoff <task> --issue "follow-up: <gap>"` and approves, and never rejects for it.
- A spec with a requirement that has no criterion can't be approved, and the message names the requirement. PO-1, `test_requirement_without_criterion_blocks_approval`.
- A set approved before this plan still loads, builds and closes. PO-1, `test_older_set_without_criteria_still_works`.
- Grooming never reorders or edits the backlog by itself. PO-3, `test_groom_only_proposes`.
- Nothing is recorded as accepted without the user's button, whatever the agent's reading says. PO-4, `test_agent_reading_never_accepts`.
- Send back unticks only the tasks that cover the named criteria. PO-4, `test_send_back_reopens_only_covering_tasks`.

- [ ] PO-1: Acceptance criteria in the documents and in trace
  Edit `src/whyline/sdlc/trace.py`, `src/whyline/sdlc/templates/prd.md`, `spec.md`, `short-spec.md`, `design.md`, `src/whyline/sdlc/review.py`, the writer prompt in `src/whyline/sdlc/runner.py`, and their tests.
  1. `trace.criteria(text) -> dict[str, list[Criterion]]`: under an `Acceptance criteria` heading, lines `R<n>.A<m>: <text>` (`Criterion` has `id`, `requirement`, `text`). A criterion for a requirement not in `trace.requirements(text)` is returned under the key `""`.
  2. The templates get an `## Acceptance criteria` section with one example line and the sentence `Every requirement needs at least one. Write each as: Given … when … then …`.
  3. The writer prompt for spec, short spec and design asks for criteria for every requirement. The PRD template has the section as optional.
  4. `review.approve` for `spec` and `design` refuses when a requirement in scope has no criterion: `R3 has no acceptance criterion`. It also refuses a criterion whose requirement doesn't exist: `R9.A1 names a requirement that isn't listed`. A set whose spec was approved before this change is not re-checked.
  5. `trace.Coverage` gains `criteria: list[str]` and `no_criteria: list[str]` (requirements without one), and its summary line mentions them.
  Tests: `test_requirement_without_criterion_blocks_approval`, `test_older_set_without_criteria_still_works`, parsing with several criteria per requirement, the orphan criterion, a Small set with one requirement and one criterion approved, and the coverage summary.

- [ ] PO-2: The backlog
  Create `src/whyline/sdlc/backlog.py` and `tests/sdlc/test_backlog.py`. Edit `src/whyline/sdlc/cli.py` and its tests.
  1. `docs/product/backlog.md` in the docs checkout, a Markdown table whyline reads and rewrites: `ID` (`B1`, `B2`…), `Title`, `Outcome` (one line), `Priority` (`Now`, `Next`, `Later`), `Size` (`Small`, `Feature`, `Large`), `Source`, `Status` (`open`, `planned:<slug>`, `done`, `dropped`). Text a user wrote above or below the table is kept.
  2. `backlog.rows(docs)`, `backlog.add(docs, *, title, outcome, priority="Later", size="Feature", source="typed") -> Row`, `backlog.update(docs, row_id, **fields)`, `backlog.move(docs, row_id, before_id | None)` (order within a priority), `backlog.drop(docs, row_id, reason)`.
  3. A `|` or a line break in a field is replaced so the table can't break. Title is cut to 80 characters and outcome to 200.
  4. `backlog.from_idea(docs, idea)` and `backlog.from_raaid(docs, item)` add a row with the source `idea <id>` or `RAAID <id>`. The same source is never added twice. `from_raaid` is available only when `whyline.raaid` is importable.
  5. CLI: `whyline docs backlog list`, `add "<title>" --outcome … [--priority …] [--size …]`, `set <id> <field> <value>`, `move <id> [--before <id>]`, `drop <id> --reason …`.
  Tests: round trip, the user's surrounding text kept, a `|` in a title, ids never reused after a drop, `move` within and across priorities, no duplicate source, and each CLI command calling its function.

- [ ] PO-3: The product owner role, and Groom
  Create `src/whyline/sdlc/owner.py` and `tests/sdlc/test_owner.py`. Edit `src/whyline/sdlc/stages.py`, `src/whyline/sdlc/docset.py` (roles), `src/whyline/sdlc/cli.py` and their tests.
  1. A `product_owner` role on a document set and as a repository default (kv or the docs settings the other roles use). Default: the writer. `stages.stages_line` shows `Product owner (<agent>)` first and `Accept (<agent>, you decide)` last.
  2. `owner.groom(docs, *, agent, run_fn=None) -> Proposal | None`: one read-only turn given the open Now and Next rows and the product PRD's goals. It returns an order for those rows and one reason line each (at most 200 characters). Rows it names that don't exist are dropped. Rows it leaves out keep their place after the named ones. None when the agent gives nothing readable.
  3. `owner.apply(docs, proposal)` reorders through `backlog.move`. It is called only from the user's **Use this order**.
  4. CLI: `whyline docs backlog groom` prints the proposal and asks `Use this order? [y/N]`. `--yes` applies it.
  Tests: `test_groom_only_proposes` (the file is unchanged after `groom`), unknown rows dropped, unnamed rows kept in place, the reason cut, `apply` reorders, and the Stages line.

- [ ] PO-4: The Accept step
  Create `src/whyline/sdlc/accept.py` and `tests/sdlc/test_accept.py`. Edit `src/whyline/sdlc/owner.py`, `src/whyline/sdlc/record.py`, `src/whyline/sdlc/stages.py`, `src/whyline/sdlc/cli.py` and their tests.
  1. `accept.table(root, docs, docset) -> list[Line]`: one line per criterion with its requirement, the test plan scenarios that cover the requirement and their state (passed, failed, open manual check), and the tasks that cover it (`trace.plan_covers`).
  2. `owner.read(root, docs, docset, *, agent, run_fn=None) -> dict[str, Reading]`: one read-only turn given the table, the build record and the diff stat. Per criterion: `met`, `not met` or `can't tell`, and a reason of at most 200 characters. A criterion it doesn't mention is `can't tell`.
  3. `accept.decide(root, docs, docset, decision, *, by, follow_ups=(), criteria=(), reason="") -> Outcome`:
     - `accept`: marks the set accepted with the time and who.
     - `follow_ups`: the same, and each follow-up becomes a backlog row (source `follow-up <slug>`) and, when `whyline.raaid` is importable, a RAAID action.
     - `send_back`: needs at least one criterion and a reason. It unticks, in the plan file, the tasks whose covers line includes those criteria's requirements, and appends `Sent back <date>: <criteria> — <reason>` to the build record. The set is not accepted.
     - Each decision is recorded with `whyline note` (`--actor <by> --role product-owner`).
  4. `stages.next_stage` returns an `accept` stage after `release` (or after `review` when the set doesn't release) and before the set can be closed. `sdlc.close.close` refuses an unaccepted set with `Accept it first, or close with --unaccepted`, and `--unaccepted` records that in the build record. A set with no criteria (an older set) skips the stage.
  5. The build record gets an `## Acceptance` section: the table, the readings, and the decision.
  6. CLI: `whyline docs accept <slug>` prints the table and readings. `--accept`, `--follow-up "<text>"` (repeatable) and `--send-back R1.A2 [--send-back …] --reason "<text>"` decide.
  Tests: `test_agent_reading_never_accepts`, `test_send_back_reopens_only_covering_tasks`, follow-ups create backlog rows once, close refused until accepted and `--unaccepted`, an older set skips the stage, the note recorded, and the Acceptance section.

- [ ] PO-5: Backlog and Accept in the Docs screen
  Edit `src/whyline/console/docs_screen.py`, `src/whyline/console/tui.py` (the Plan form's prefill), and their tests.
  1. A **Backlog** entry in the left column of Docs: the rows grouped by priority, **Add**, **Edit**, **Up**/**Down**, **Now**/**Next**/**Later**, **Drop**, **Groom** (shows the proposed order with reasons and **Use this order** / **Keep mine**), and **Plan this**, which opens the Plan form with the name, description and size filled in and marks the row `planned:<slug>` when the set is created.
  2. In the Idea Inbox screen and the RAAID tab (when present), **To backlog** on a selected idea or action calls `backlog.from_idea` / `from_raaid`.
  3. For a set waiting at the `accept` stage, Docs shows the table with the agent's reading per line, **Read again**, **Accept**, **Accept with follow-ups…** (one line per follow-up) and **Send back…** (tick the criteria, type the reason). Each calls `accept.decide`.
  4. While a relay runs in the docs checkout these actions are off, as the Docs screen's other actions are.
  Tests: each button calls the function its CLI command calls, **Plan this** prefills and marks the row, Send back needs a criterion and a reason, and the actions are off during a relay.

- [ ] PO-6: Docs
  Edit `docs/sdlc.md` (or the page that documents the pipeline) and `README.md` only.
  Cover: acceptance criteria and how to write one, the backlog and its sources, Groom, the Accept step and its three outcomes, what Send back does, and how older sets behave.
  Verify with `uv run pytest -q`.

## Part 2: SDLC evidence: every criterion names its test, and whyline reads the result (EVD-1..5)

Spec: `docs/superpowers/specs/2026-11-14-sdlc-upgrade-design.md`, Part 3. Read it before every task. Where this plan and the spec differ, this plan wins. In particular:
- **Whyline runs the named tests once per feature, before Accept, and on demand**, not after every task. A run after each task would double the relay's test time.
- **Demo capture covers a command's text output and a Textual screen.** Web page capture through an agent's browser tool is a follow-up.
- **The tester's prompt is not changed** (that would need a whyline-relay release). The criteria and their tests reach the tester through the test plan file it already reads.

Why: `trace.coverage` shows which requirement a test plan scenario covers, but nothing checks that a named test exists, ran and passed. The tester's "passed" is taken on trust, and nothing shows the feature working.

What the user gets:
- The test plan maps each acceptance criterion to an automated test id or a manual check.
- Before Accept, whyline runs the named tests itself and shows its own results in the table. A test that is missing or didn't run counts as failed.
- An optional demo: a command's output, or a console screen, saved with the document set and linked from the build record and the pull request.

Rules every task keeps:
- **Console first.** Running the checks, seeing results and capturing a demo work from Docs through the same functions as `whyline docs …`.
- **Whyline's result wins.** The table shows what whyline read from the result file. The tester's claim is shown beside it only when it differs.
- **Test ids are data.** A test id must match `^[\w./-]+(::[\w\[\]. -]+)*$` and resolve to a file inside the repository. It is passed as an argv element, never through a shell.
- **The test command comes from Release → Set up** (`ReleaseConfig.checks`) or the default `uv run pytest`. A plan or a document never supplies a command to run for tests.
- **A demo command is run only after the user approves it** once per document set, shown in full. It runs in the repository with a time limit, an argv list and no shell. Its output passes `security.secrets.scan_text` redaction before it is saved.
- **Evidence files** live in `docs/sdlc/<slug>/evidence/`, each at most 1 MB.
- **No new dependency.** JUnit XML is read with `xml.etree.ElementTree`.
- **Tests:** never run a real provider or a real nested test suite (use a fake runner writing a result file). Use temporary folders. Keep Python 3.11 compatibility.
- Edit only the files a task names, plus their tests. Each task ends with `uv run pytest -q` passing.
- **Release scope:** no version bump, tag, push or publish.

**Review focus.** Each item is pinned by the test named in its task. This list, plus each task's own tests, is the complete bar for approval. A reviewer who finds a gap outside it records `whyline handoff <task> --issue "follow-up: <gap>"` and approves, and never rejects for it.
- A named test that doesn't exist, or isn't in the result file, is failed, never passed. EVD-2, `test_missing_test_is_a_failure`.
- A test id with shell characters or a path outside the repository is refused and never run. EVD-1, `test_bad_test_ids_are_refused`.
- A demo command never runs before the user approved exactly that command. EVD-4, `test_demo_needs_approval_of_this_command`.
- A secret in demo output is redacted before the file is written. EVD-4, `test_demo_output_is_redacted`.
- A criterion with no check is shown as uncovered, and Accept still lets the user decide. EVD-3, `test_uncovered_criterion_is_shown`.

- [ ] EVD-1: Criteria in the test plan
  Edit `src/whyline/sdlc/trace.py`, the test plan part of the plan-stage prompt in `src/whyline/sdlc/runner.py`, and their tests.
  1. A scenario in the test plan may carry a line `Checks: R1.A1, R1.A2` and, for an automated one, `Test: tests/x/test_y.py::test_name` (one or more, comma separated). Read them from the scenario's detail lines without changing `whyline_relay.testplan`.
  2. `trace.checks(tests_text, root) -> dict[str, list[Check]]` keyed by criterion id. `Check` has `scenario`, `kind` (`auto` or `manual`), `tests: tuple[str, ...]` and `problem: str`. A test id that fails the pattern, or whose file is outside the repository or missing, gets a `problem` and is never returned as runnable.
  3. `trace.Coverage` gains `unchecked: list[str]` (criteria with no check) and `manual_only: list[str]`.
  4. The plan-stage prompt asks the test planner to give every criterion a scenario with `Checks:` and, for automated ones, `Test:` with the exact test id it expects the implementer to write.
  5. `review.approve` for the plan warns (it does not refuse) when a criterion has no check: the approval dialog lists them.
  Tests: `test_bad_test_ids_are_refused` (`;`, `$(…)`, backticks, `..`, an absolute path), parsing several tests, `unchecked` and `manual_only`, and the warning list.

- [ ] EVD-2: Whyline runs the named tests and reads the result
  Create `src/whyline/sdlc/evidence.py` and `tests/sdlc/test_evidence.py` only.
  1. `evidence.folder(docs, slug) -> Path`.
  2. `evidence.run_checks(root, docs, docset, *, run=…, timeout_minutes=20) -> Results`:
     - collects the runnable test ids from `trace.checks`
     - runs the repository's test command with the ids and `--junitxml=<evidence>/results.xml` appended (the first entry of `ReleaseConfig.checks` that starts with `uv run pytest` or `pytest`, else `uv run pytest`)
     - parses the XML into `{test id: passed | failed | skipped | missing}`, matching a result to an id by file and test name
  3. `Results` has `per_test`, `per_criterion` (`passed` only when every test of every automated check passed; `failed` when any failed, is missing or was skipped; `manual` when only manual checks cover it; `uncovered`), `ran_at`, `command` and `exit_code`. It is saved as `evidence/results.json`.
  4. When the command can't run or times out, every automated criterion is `failed` with the reason.
  5. `evidence.load(docs, slug) -> Results | None`, and `evidence.stale(root, results) -> bool` (HEAD moved since `ran_at`'s commit).
  Tests: `test_missing_test_is_a_failure`, a parametrised test id matched, a skipped test counted as failed, the command chosen from the release config, the timeout, and `stale`.

- [ ] EVD-3: Results in the Accept table, the build record and the pull request
  Edit `src/whyline/sdlc/accept.py`, `src/whyline/sdlc/owner.py`, `src/whyline/sdlc/record.py`, `src/whyline/release/pullrequest.py`, `src/whyline/sdlc/cli.py`, `src/whyline/console/docs_screen.py` and their tests.
  1. `accept.table` lines gain whyline's result per criterion and, where the relay's handoff for the covering task claimed a pass that whyline read as failed, the flag `tester said passed`. A flagged line raises a RAAID issue when `whyline.raaid` is importable (once per criterion).
  2. Entering the Accept stage runs `evidence.run_checks` when there are no results or they are stale. `owner.read` is given whyline's results.
  3. Manual checks are listed with **Passed** and **Failed** (with a note), saved through `whyline_relay.testplan.mark_passed` / `mark_failed` on the test plan file.
  4. The build record's Acceptance section and the pull request body get the table: criterion, check, result.
  5. CLI: `whyline docs check <slug>` runs the checks and prints the table. Docs: **Run checks** and the table on the Accept view.
  Tests: `test_uncovered_criterion_is_shown`, the mismatch flag and its single RAAID issue, stale results rerun, manual pass and fail written to the test plan, and the table in the build record and the pull request body.

- [ ] EVD-4: Demo capture
  Create `src/whyline/sdlc/demo.py` and `tests/sdlc/test_demo.py`. Edit `src/whyline/sdlc/cli.py`, `src/whyline/console/docs_screen.py` and their tests.
  1. A plan may have, in its header area, a line `Demo: <command>` and optionally `Demo screen: <console screen name>`. `demo.declared(plan_text) -> Demo | None`.
  2. `demo.approved(docs, slug) -> str | None` and `demo.approve(docs, slug, command)`: the exact command the user approved, stored in the set's manifest. A changed command needs a new approval.
  3. `demo.capture_command(root, docs, slug, command, *, run=…, timeout_seconds=120) -> Path`: refuses unless `command == demo.approved(...)`. Splits with `shlex.split`, runs without a shell, redacts, cuts to 1 MB, and writes `evidence/demo.txt` with the command, the exit code and the output.
  4. `demo.capture_screen(root, docs, slug, screen: str) -> Path`: for a repository that is whyline itself or another Textual app exposing a test pilot, saves an SVG (`App.export_screenshot`) of the named screen to `evidence/demo.svg`. A screen name is one of a list the console exposes (`mode-relay`, `mode-agents`, `assistant`, `docs`, `release`); anything else is refused. When the app can't be driven, it returns the reason and writes nothing.
  5. CLI: `whyline docs demo <slug>` shows the declared command and asks to approve and run. `--yes` approves this command. Docs: **Demo** on the Accept view with the same approve-then-run flow, and the captured text or `Screenshot saved: <path>`.
  6. The build record and pull request body link the evidence files.
  Tests: `test_demo_needs_approval_of_this_command` (a changed command is refused), `test_demo_output_is_redacted`, the 1 MB cap, the timeout, an unknown screen refused, and no demo declared shows `No demo for this feature.`

- [ ] EVD-5: Docs
  Edit `docs/sdlc.md` (or the page that documents the pipeline) and `README.md` only.
  Cover: `Checks:` and `Test:` lines in a test plan, how whyline's result is decided, the `tester said passed` flag, manual checks, the demo line and its approval, and where evidence is kept.
  Verify with `uv run pytest -q`.
