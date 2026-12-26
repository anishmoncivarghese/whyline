<!-- whyline-plan v1 | source: hand | drafted-by: claude | created: 2026-12-25T10:00:00+05:30 -->
# Self-improvement, part 2: report, schedule, CLI, console and docs

Runs after `plans/self-improvement-1-find.plan.md`, and before `plans/trading-desk.plan.md`.

This file is the plan Relay runs. Each task is one `- [ ] ID: title` item. Detail lines stay indented. Do not add another checkbox line anywhere in this file. Do not implement from this plan until Relay starts the task.

This was `self-improvement-3-report-console`. On 2026-12-25 the steps that `raaid-fix` already does were removed.

There is no publish task. When the relay finishes, press **Release**.

Design: `docs/superpowers/specs/2026-11-02-self-improvement-design.md`, changed by the self-improvement parts of `docs/superpowers/specs/2026-12-15-raaid-fix-design.md`. Read both before any task. Where they differ, the 2026-12-15 design wins; where this plan and a design differ, this plan wins. Where a name in the repository has moved, follow the repository and keep the design's behaviour.

**Self-improvement finds and reports. It never fixes.** Fixing is the RAAID fix run's job (`plans/done/raaid-fix.plan.md`), and only for items the user ticks. The first design's own plan, fix, guard and approval steps were built there, so they are not in this plan:
- **Levels** are **Report only** (digest and report) and **Report and log** (the default; also adds findings to the repository's RAAID log).
- **Findings go to the RAAID log.** A finding chosen for action (IMP-12) is added with `whyline.raaid.store.add(repo.path, "issue", <title>, detail=<evidence and suggested fix>, severity=<blocker|major|nit from the finding>, source={"type": "self-check", "ref": <finding id>}, key="self-check:<finding fingerprint>", by="whyline self-check")`; a vulnerability likewise, with severity blocker for high or critical, else major, and key `self-check:vuln:<id>:<package>`. The key is built only by `review.log_key` (IMP-12), from `dismissed.key` (IMP-39). A finding already in the log is skipped before the run picks what to add, so it never uses up one of the `max_fixes` places. A dismissed or disputed finding (IMP-42) is not added. This append to the user's `.whyline/raaid.jsonl` is the one write self-improvement makes to the user's checkout.

What the user gets:
- **Settings → Self-improvement** in the console: an **On / Off** switch, a Daily, Weekly or Monthly schedule, messages and delivery, limits, and the repos it looks after, each at a level. **Relay → Set up** shows the current repo's line, with a link into that tab.
- On each scheduled run, one repo at a time, it:
  1. pulls the latest default branch into its own clone and checks it: tests, extra checks, and CI on the default branch
  2. looks up newly published **vulnerabilities** in its dependencies (OSV.dev, plus Dependabot alerts when available)
  3. reviews it with a read-only agent, which says how to resolve each problem and vulnerability
  4. adds the chosen findings to the repository's RAAID log, where the user ticks **Fix it** on the ones to fix
- One combined Telegram and/or email message per run, sent even when all is well, with a Word report attached. Immediate alerts for crashes, time limits, missed runs and new high or critical vulnerabilities.
- `whyline improve …` on the command line, calling the same functions.

Rules every task keeps:
- Console first: every console action saves through the same function the CLI calls.
- No new dependency. Word goes through `whyline.agents.docx`. Sending goes through `whyline.agents.deliver.send`. GitHub goes through the `gh` CLI, called with an injectable `run`.
- New non-widget code goes in `src/whyline/improve/`, with tests in `tests/improve/`. Console code goes in the files a task names, with tests in `tests/console/`.
- Edit only the files a task names, plus their tests. Each task ends with `uv run pytest -q` passing.
- Tests never:
  - run a real agent or `gh`, or reach a real remote
  - call Telegram, send mail or open a socket
  - contain "/Users/"

  Use fakes for `run`, the clock, the agent runner and `deliver.send`. Real `git` is allowed only on temporary repos made inside the test.
- Self-improvement never changes code, commits, pushes, opens a pull request or merges. Its one write to the user's checkout is appending findings to `.whyline/raaid.jsonl`.
- Advisory text from OSV and Dependabot is untrusted data, the same as test output.
- No secret appears in a report, digest, log or alert. Redact through `improve.report.redact` (IMP-9).

IMP-1, IMP-13 to IMP-17, IMP-20 to IMP-23 and IMP-27 are gone: raaid-fix built what was still needed of them. The other ids are unchanged.

**Reuse what exists now:**
- **IMP-25 and IMP-26, when messages go out:** digests, alerts and missed-run notices honour the active hours and the one-message-per-hour limit in `whyline.agents.quiet` (CKN-3). A held message goes out when the hours begin. Alerts for a new high or critical vulnerability are not held.
- **IMP-28, `pause improvement` and `resume improvement`:** register them as commands in `ideas/intent.py`, so they never go through the router.

## Part 3: Report, digest and schedule

- [ ] IMP-24: Report
  Edit `src/whyline/improve/report.py` and its tests only. Every text passes through `redact`.
  1. `repo_section(result) -> str` is Markdown:
     - status line and level
     - a table of checks with ✓/✗/flaky
     - **Vulnerabilities:** a table of id, package, version → fixed, severity, new, and the resolution, or `not affected: <why>`
     - findings added to the RAAID log, with their ids, and findings only reported
     - findings already in the log, as one line: `<n> already in the RAAID log: <ids>`
     - **Came back after being fixed:** each finding whose item was closed as Fixed, with its id and `reopen it in the RAAID tab to fix it again`
     - a tail of each failing check in a fenced block
  2. `digest_lines(run) -> list[str]`: one line per repo, with ✅ 🛡 📝 ⏭ ⚠️ ⛔.
     - **🛡** a new vulnerability: `N new vulnerabilities: <pkg> <ver>, <id> (<severity>), fixed in <v> → added to the RAAID log | reported`
     - **📝** `N findings added to the RAAID log → tick Fix it on the ones to fix`
     - **⚠️** `N fixed problems came back: <ids>`
  3. `digest_text(run)` is a header with the date, time and duration, then the lines, then `Full report attached.`
  4. `write_report(run) -> (md_path, docx_path)` uses `whyline.agents.docx.write`.
  Tests: digest text exactly for a run with one repo of each outcome, the vulnerability table, the already-logged line, a finding that came back in both the report and the digest, redaction applied, and the docx written.

- [ ] IMP-25: Sending the digest and alerts
  Create `src/whyline/improve/notify.py` and its tests.
  1. The delivery is `deliveries.get("improve")`.
  2. `send_digest(run, *, send)`:
     - **combined:** one `deliver.send(delivery, subject, digest_text, attachment)`. The attachment is the report (docx or md, from `delivery.attach`).
     - **per-repo:** one send per repo, each with its own section as the attachment
     - It is sent on every run that isn't a dry run, including one where all repos are skipped or all pass. That is the heartbeat.
  3. `alert(text, *, send)` sends one short message with no attachment, when `delivery.on_failure == "alert"`. The runner calls it for:
     - a repo crash
     - the time or agent limit
     - a missed run (IMP-26)
     - a new high or critical vulnerability, once per vulnerability per repo
  4. No delivery set → nothing is sent, and the run's `run.json` says `not delivered: no delivery set`.
  5. Send errors are recorded in `run.json` and never raised.
  Tests: combined with the report attached, per-repo, the heartbeat on all-pass, alert on/off, no delivery, and a send error recorded.

- [ ] IMP-46: Suggestions for findings that are too big, and the run's cost
  Create `src/whyline/improve/suggestions.py` and its tests. Edit `src/whyline/improve/report.py`, `src/whyline/improve/notify.py` and their tests.
  1. A finding left in `report_only` with the reason `too big` becomes a suggestion in `home()/suggestions.json` (0600): `key` (the dismissed-list key), `repo`, `title`, `kind`, `severity`, `evidence`, `fix`, `first_seen`, `last_seen`, `seen` (count), `state` (`open`, `added`, `dismissed`). The same finding on a later run updates `last_seen` and `seen`, and never makes a second row.
  2. `suggestions.to_backlog(key, *, root)` and `suggestions.to_raaid(key, *, root)` add it to that repository's backlog (`whyline.sdlc.backlog.add`, source `self-improvement`) or RAAID log (`whyline raaid add`, kind action). Each is available only when its module is importable, writes to the user's checkout, and is called **only from the user's button or command** (IMP-45). A scheduled run itself writes nothing to the user's checkout except the findings it adds to the RAAID log (IMP-18).
  3. The report and the digest get a `Bigger things to plan` section listing open suggestions for the repo, newest first, at most 5, with `seen <n> times`.
  4. **Cost:** the report and the digest get one line per repo and a total: agent turns, agent minutes, and tokens where a run record or relay log already holds them (else `—`). No new parsing of provider output is added.
  Tests: one row per finding across runs, the count, both adders called only through their functions and never from the runner (search the package), the report section capped at 5, and the cost lines with and without tokens.

- [ ] IMP-26: Schedule through the heartbeat, and missed runs
  Edit `src/whyline/agents/tick.py`, create `src/whyline/improve/tick.py`, and their tests only.
  1. `agents/tick.run_tick` calls `_run_improve(now)` beside `_run_workflows`. A failure there is logged and never stops the tick.
  2. `improve/tick.run(now, *, spawn)`:
     - It uses `improve.schedule.due_times` on `settings.schedule`, from the later of the last claimed due time and the moment the loop was last turned on.
     - It claims each due time once in `home()/state.sqlite` (UNIQUE due_at).
     - It spawns `whyline improve run --scheduled` detached through `agents.tick.detached`.
  3. A due time older than `schedule.freshness` is recorded as missed, and `notify.alert` sends "Self-improvement missed its <time> run (this Mac was asleep or off). Next run: <time>." once per missed time.
  4. `enabled=False` or paused → nothing is spawned and nothing is counted as missed. Turning the loop on doesn't count past due times as missed.
  Tests: due → spawned once across two ticks, missed → one alert, off, paused, turned on just after a due time (no missed alert), weekly and monthly due times, and a tick failure contained.

- [ ] IMP-44: Catch up after a missed run, and stay awake during one
  Edit `src/whyline/improve/tick.py`, `src/whyline/improve/settings.py`, `src/whyline/improve/runner.py` and their tests only.
  1. `Settings` gains `catch_up_hours: int = 12` (0 turns it off, at most 48) and `keep_awake: bool = True`.
  2. **Catch up.** A due time found older than `schedule.freshness` is no longer only recorded as missed:
     - when it is within `catch_up_hours` and no later due time has been claimed, the run starts now, once, as a catch-up, and the digest's first line says `This run was due at <time>; the Mac was asleep or off, so it ran at <now>.`
     - when it is older than that, it is recorded as missed and alerted as IMP-26 says
     - several missed due times give one catch-up run, for the latest
     - a catch-up never starts while a run is already going, or within 30 minutes of the next due time (that run is close enough)
  3. **Stay awake.** With `keep_awake`, a run starts `whyline.console.awake.start()` when nothing is already keeping the Mac awake, and stops it at the end, on a failure and on a time limit. It never stops an Awake the user started. On battery below the relay safety limit (`whyline.relaysafety.load().battery_percent`) the run doesn't start: it is skipped with `on battery at <n>%`, and tried at the next tick while still inside the catch-up window.
  4. The missed-run alert adds one line: `To have the Mac wake for it, set a wake time in System Settings → Battery → Schedule.` Whyline never changes the Mac's wake schedule.
  Tests: a due time 3 hours old runs once as a catch-up with the digest line, one 13 hours old is missed, several missed give one run, no catch-up near the next due time, awake started and stopped on success, failure and time limit, the user's own Awake left running, and the battery skip then retry.

- [ ] IMP-28: `pause improvement` and `resume improvement` from Telegram and email
  Edit `src/whyline/ideas/actions.py`, `src/whyline/ideas/worker.py`, `src/whyline/ideas/intent.py` and their tests only.
  1. Add the verbs `pause improvement` and `resume improvement`, which run at once. Both call `improve.service.pause/resume` (IMP-29).
  2. The reply is "Self-improvement paused. A running check stops at its next step." or "Self-improvement resumed. Next run: <time>."
  Tests: both verbs, by Telegram and email intent, and the reply text.

## Part 4: Service, CLI and console

- [ ] IMP-29: Service
  Create `src/whyline/improve/service.py` and its tests. It is the one API the console and CLI share:
  - `rows()` → `Row(name, level, last_result, last_run_at, logged, new_vulns, paused)`
  - `add_repo(path, level, **fields)`, `update_repo(name, **fields)`, `accept(name)`, `remove_repo(name)` (which also removes its clone)
  - `check_repo(path_or_name, level) -> list[CheckLine(ok, text, fix)]`:
    - git repo with GitHub origin
    - `gh` is signed in, for CI status and Dependabot alerts
    - test command set
    - set up for whyline, so findings can go to its RAAID log (level `log`)
    - the review agent can run read-only and unattended (`agents.capabilities`)
  - `detect(path)`
  - `settings()`, `save_settings(...)`
  - `set_enabled(on) -> str`. Turning the loop on when the agents heartbeat (`agents.launchd.status`) is off turns it on through `agents.launchd.turn_on` and returns a line saying so.
  - `set_schedule(schedule)`, `next_run()`
  - `pause()`, `resume()`
  - `run_now(only=None, dry_run=False)` starts the run detached and returns the run id
  - `history(n)`, `run_detail(run_id)`, `resend(run_id)`
  - `vulns(name) -> list[Vuln]`, from the last run

  Tests: each through fakes, and check lines for each level.

- [ ] IMP-30: CLI
  Create `src/whyline/improve/cli.py`, edit `src/whyline/cli.py`, and add tests.
  Subcommands:
  - `whyline improve status | run [--repo NAME] [--dry-run] [--scheduled] | history [-n N] | show RUN | resend RUN | pause | resume`
  - `whyline improve repos list | add PATH --level L [--test CMD] [--check NAME=CMD]... | set NAME [...] | accept NAME | check NAME | remove NAME`
  - `whyline improve vulns NAME`
  - `whyline improve on | off`
  - `whyline improve schedule daily HH:MM [--weekdays] | weekly mon,thu HH:MM | monthly 1-28|last HH:MM`
  - `whyline improve settings [--digest combined|per-repo] [--run-minutes N] [--max-agent-starts N]`
  - `whyline improve delivery` opens the same editor flow as `whyline agents delivery` for the id `improve`

  Rules:
  - `add` prints the level's lines and asks to accept, unless `--yes` is given.
  - Every subcommand calls `service`.
  - `run --scheduled` runs in the foreground; the tick uses it.

  Tests: parsing, the accept prompt, `--yes`, and each subcommand calling the service.

- [ ] IMP-31: A Self-improvement tab in Settings
  Edit `src/whyline/console/settings_screen.py`, create `src/whyline/console/improve_screens.py`, edit `src/whyline/console/tui.py` where it opens Settings, and add tests in `tests/console/`.
  1. **Tabs:** the Settings modal gets two tabs, **AI providers** (today's content, unchanged in behaviour) and **Self-improvement**. `ProviderSettingsScreen` keeps its constructor. The new tab's widgets come from `improve_screens.SelfImprovementPane`, which takes injected service callables, so the module still doesn't import the main app. Settings opens from every mode, as today.
  2. **The tab's top section:**
     - **Self-improvement loop** switch (Off by default)
     - **How often:** Daily / Weekly / Monthly
     - **Daily:** a **Weekdays only** checkbox
     - **Weekly:** seven day checkboxes
     - **Monthly:** a Select of 1–28 and **Last day**
     - **Time:** HH:MM
     - **Messages:** Combined / One per repo
     - **Limits:** Run limit (minutes) and Max agent starts
     - **Defaults for new repos:** Fix from, Max fixes

     Only the fields for the chosen frequency show.
  3. **Live lines:** under Time, `Next run: <describe>, <date time>` updates as fields change (from `schedule.next_due`), and so does `The Mac must be awake at that time; a missed run is reported when it wakes.` With the loop Off, the line is `Off: nothing runs on a schedule.`
  4. **Save:** Save / Cancel is shared with the providers tab, and both tabs' staged changes save together. Self-improvement saves through `service.set_enabled`, `service.set_schedule` and `service.save_settings`. A bad value shows the `ScheduleError` text beside the field and saves nothing. Turning the heartbeat on shows `service.set_enabled`'s line.
  Tests:
  - both tabs present, with providers behaviour unchanged (the existing tests pass)
  - frequency switching shows the right fields
  - the next-run line for each frequency
  - Save calling the service with the staged values
  - Cancel writing nothing
  - a bad time blocks Save
  - the tab reachable at 80x24 and 120x40

- [ ] IMP-32: Repos in the Self-improvement tab
  Edit `src/whyline/console/improve_screens.py` and its tests only.
  1. **Repo table:** a **Repos** table of `service.rows()`:
     - columns Repo, Level, Last result, Last run
     - ⏸ for a paused repo, 📝 N for findings the last run added to the RAAID log, and 🛡 N for new vulnerabilities
     - buttons **Add repo…**, **Edit…** and **Remove**
  2. **Add repo…** asks for a folder (the existing folder picker) and a level. It then shows **Check** lines from `service.check_repo`, each with ✓/✗ and a fix button where one exists:
     - **Set up whyline** opens the existing set-up for that folder
     - **Sign in to gh** shows the command
  3. **Edit…** shows:
     - level, test command, extra checks (add/remove, and **Detect** which fills suggestions to tick)
     - Fix from and Max fixes (prefilled from the defaults)
     - Paused
  4. **Saving a repo** shows the level's lines from `allows` with **Accept and save** / **Cancel**, and saves through `service.add_repo` / `update_repo` + `accept`. **Remove** asks to confirm.
  5. `open_repo(name)` opens the tab with that repo's editor, for IMP-35.
  Tests: check lines, Detect adding ticked checks, accept needed after a level change, cancel writing nothing, remove confirm, and `open_repo`.

- [ ] IMP-33: Vulnerabilities in the console
  Edit `src/whyline/console/improve_screens.py` and its tests only.
  A 🛡 row has **Vulnerabilities…**, a table of id, package, version → fixed, severity, new, and the resolution, with **Open advisory** links.
  Tests: the table's rows, the links, and the button hidden when there are none.

- [ ] IMP-34: Run now, Pause, Delivery and History in the tab
  Edit `src/whyline/console/improve_screens.py` and its tests only.
  1. **Run now** asks "All repos, or <selected repo>?" with a Dry run checkbox, then calls `service.run_now`. **Pause / Resume** toggles through `service.pause` / `resume`. Both act at once and don't wait for Save; the tab says so.
  2. **Delivery…** opens the existing agent delivery editor for the id `improve`, including **Send test**.
  3. **History** lists runs from `service.history`: Started, Duration, and one short result per repo. Opening a run shows the report Markdown in the existing Markdown viewer, with these buttons, each hidden when there's nothing to open:
     - **Open Word report**
     - **Open RAAID log**, when the run added findings
     - **Open log** per repo
     - **Resend**
  Tests: run now args, the pause toggle, the delivery editor opened with id `improve`, history rows, and resend.

- [ ] IMP-45: Models, focus, second opinion, dismissed and suggestions in the console and CLI
  Edit `src/whyline/improve/service.py`, `src/whyline/improve/cli.py`, the Self-improvement tab in `src/whyline/console/settings_screen.py` (or the file IMP-31 created for it), and their tests only.
  1. Service functions, each called by both the CLI and the console: `set_model_level(step, level)`, `set_focus(value)`, `set_second_opinion(value)`, `set_catch_up(hours)`, `set_keep_awake(on)`, `dismiss(repo, finding_key, *, reason, days=None)`, `undismiss(key)`, `dismissed(repo=None)`, `suggestions(repo=None)`, `suggestion_to_backlog(key)`, `suggestion_to_raaid(key)`, `suggestion_dismiss(key)`.
  2. The tab gets:
     - **Models:** the review, with a **Best** / **Standard** select, and a link `Change which models these are` to Settings → Models (IMP-38). Under it, the agent and model the review would use now.
     - **Review:** **Focus** (Rotate, Off, or one area) and **Second opinion** (Off, Serious findings, All findings), with the line `Uses a second agent at its best model; costs about one more review per run.`
     - **Schedule:** **If a run is missed, catch up within (hours)** and **Keep the Mac awake during a run**.
     - **Dismissed:** the list with repo, title, reason and until, and **Bring back**.
     - **Bigger things to plan:** open suggestions with **Add to backlog**, **Add to RAAID** (each shown only when available) and **Dismiss**.
  3. On a finding in a run's detail: **Don't raise this again…** with a reason and **Always** or **For 30 days**.
  4. CLI: `whyline improve models [set <step> <best|standard>]`, `whyline improve focus <rotate|off|area>`, `whyline improve second-opinion <off|high|all>`, `whyline improve dismissed [--repo NAME]`, `whyline improve dismiss <repo> <finding-key> --reason "<text>" [--days N]`, `whyline improve undismiss <key>`, `whyline improve suggestions [--repo NAME]`, `whyline improve suggest <key> backlog|raaid|dismiss`.
  Tests: every console action calling the service function its command calls, the selects' defaults, a dismiss needing a reason, Bring back, the suggestion buttons hidden when their module isn't importable, and each CLI command.

- [ ] IMP-35: The Self-improvement line in Relay → Set up
  Edit the Relay Set up screen in `src/whyline/console/relay_screens.py` (or where `relay-setup` opens it) and its tests only.
  1. Add one line for the current repo:
     - `Self-improvement: <Level> · <describe(schedule)>` with **Change…** when the repo is in the list
     - `Self-improvement: off for this repo · Turn on…` when it isn't
     - `(loop is off)` added when the loop is off
  2. **Change…** opens Settings on the Self-improvement tab at `open_repo(name)`. **Turn on…** opens **Add repo…** with this folder filled in. Nothing is saved from Set up itself.
  Tests: each text, and both buttons opening the right place.

## Part 5: Prove and document

- [ ] IMP-36: End-to-end test on real git
  Create `tests/improve/test_end_to_end.py` only.
  1. **Setup:** a temporary "user" repo with a bare origin, one failing test, and whyline set up.
  2. **Fakes:**
     - OSV returns one high vulnerability for a pinned dependency, fixed in the next version
     - `gh` answers the default branch, CI status and Dependabot reads, and fails the test on any other call
     - the review agent returns one finding
  3. **Asserts:**
     - after the run, the finding, the failing check and the vulnerability are open items in the user repo's RAAID log with source Self-check, none is ticked, and the digest is sent once with a docx
     - the user repo's other files and its refs are unchanged, and the bare origin has no new branch
     - a second run adds no duplicate items

- [ ] IMP-37: Documentation
  Edit `README.md` and create `docs/self-improvement.md` only.
  Explain in user terms:
  - what Self-improvement does, with the levels table
  - adding a repo
  - schedule and delivery (Telegram and email), and the heartbeat
  - the vulnerability check: what is sent to OSV.dev (names and versions only) and how resolutions are chosen
  - what happens to a finding: it goes to the RAAID log, and is fixed only after you tick **Fix it** (link `docs/raaid.md`)
  - the safety rules (it never changes code or pushes, limits, pause)
  - that the Mac must be awake
  - the CLI

  Use one screenshot placeholder per screen as `<!-- screenshot: … -->`.
