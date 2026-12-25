<!-- whyline-plan v1 | source: hand | drafted-by: claude | created: 2026-12-25T10:00:00+05:30 -->
# Job search, part 6: run results, the apply pack, and after you apply

Runs after `plans/job-search-5-setup.plan.md`, and before `plans/self-improvement-1-find.plan.md`. JAA-8 needs `plans/done/research.plan.md`. This file builds Parts 5 to 12 (JRUN-1..5, PACK-1..2, ASF-1, JSD-1, JAA-1..10).

This file is the plan Relay runs. Each task is one `- [ ] ID: title` item. Detail lines stay indented. Do not add another checkbox line anywhere in this file. Do not implement from this plan until Relay starts the task.

This plan joins `job-search-5c-results-apply` and `job-search-5d-after-apply` (merged on 2026-12-25) so they run in one relay and ship in one release. The tasks and their ids are unchanged.

There is no publish task. When the relay finishes, press **Release** once for the whole plan.

This file is the plan Relay runs. Each task is one `- [ ] ID: title` item. Detail lines stay indented. Do not add another checkbox line anywhere in this file. Do not implement from this plan until Relay starts the task. Each part keeps its own intro and rules. Read the intro of the part a task is in before starting it.

What the user gets, end to end:
1. **Jobs opens on a list of saved searches**, such as "Anish Job search" and "Anish_Data_job". You can create, open, edit, duplicate, rename or delete a search. Each search has its own CV, Word template, preferences, companies, schedule and delivery.
2. **Opening a search shows five steps** with a ✓ or ✗ on each: CV → Preferences → Companies → Schedule and delivery → Check. **Check** lists everything that is ready or wrong, each with a fix button. Examples are 27 companies with no job board, an agent that isn't accepted, or Telegram not connected. Then **Close**.
3. **In Agents**, each saved search is its own agent with the search's name. You pick "Anish Job search" and run or schedule it.
4. **After a run**, **Results** shows every job with its score, company, role, location, why it matched, an **Apply** link and **Tailor CV**. A finished tailored CV has **Save to Downloads**, **Open** and **Email it to me**.
5. **Each run tailors the top 3 jobs** that score 80 or more, in your own Word template. It attaches them, with an Excel shortlist if you want one, to the email and the Telegram message. In Telegram, `/cv 5` tailors job 5 from the last message and sends the Word file back.
6. **An apply pack per job**: tailored CV, cover letter, and ready answers to the usual form questions to copy in. whyline never submits an application. Assisted form filling is designed in ASF-1 and built in a later plan.

Rules every task keeps, on top of each part's own rules:
- Console first. Every CLI command or setting gets its console counterpart in the same task, saving through the same function.
- Everything under `~/.whyline/jobs/` is private user data: files mode 0600, folders mode 0700. Writes go to a temporary file and then `os.replace`.
- No new dependency in Parts 1 to 6. No whyline-relay change.
- Tests never use the real home folder, a real provider, the network or a real browser. They never sleep and never contain "/Users/".
- Each task ends with `uv run pytest -q` passing.

## Part 5: Run results and tailored CVs

Builds on CVT (Part 2), the tracker's `run_id` and `rank` (SRCH-3), and `apply.draft` / `apply.build_cv`.

Rules for this part:
- Tailoring runs an AI. It's never started without a reason the user set up or a click.
- Auto-tailoring never delays the run's delivery by more than its time budget.
- A job's number in Results, in the email and in the Telegram message is the same `rank`.

- [ ] JRUN-1: The Results screen for a run
  Edit `src/whyline/console/jobs_screens.py`, `src/whyline/console/agents_screens.py` (only to add the entry point) and their tests only.
  1. Add `JobRunResultsScreen(search, run_id)`. It shows the run's tracked rows ordered by rank, with columns #, Score, Company, Role, Location, Posted, Status, CV and Why. CV is ✓ when a tailored `.docx` exists for that job.
  2. A **Run** select at the top lists that search's runs, newest first, labelled like `Today 07:30 · 14 jobs`. It defaults to the newest run.
  3. Buttons for the highlighted job:
     - **Apply**: opens the link, same path as `_open_job_link`.
     - **Tailor CV**
     - **Open CV**
     - **Save to Downloads**
     - **Email it to me**
     - **Status…**: the tracker statuses, same function as `TrackedJobsScreen`.
     - **Apply pack**: Part 6. Disabled until PACK-2.
  4. The detail area under the table shows the full reason, plus `missing:` items when the agent gave them.
  5. Entry points:
     - **Results** on the search page
     - **Results** on a job-search agent's row in Agents
     - **Show results** after **Fetch now** or a run finishes in the console
  Tests:
  - rows by rank
  - the run select
  - button enabled states with and without a CV
  - Apply opens the link
  - Status saves through the tracker
  - each entry point opens the screen with the right search and run
  Change nothing else.

- [ ] JRUN-2: Tailor, save and email one job's CV
  Edit `src/whyline/jobs/apply.py`, `src/whyline/agents/deliver.py` (a small `send_files` helper only), `src/whyline/console/jobs_screens.py`, `src/whyline/jobs/cli.py` and their tests only.
  1. **Tailor CV** runs `apply.draft` for the job in a thread worker. It shows progress and can be stopped like **Draft application**. When it finishes, the row's CV becomes ✓ and the status line says `Tailored CV ready: <file name> (N changes, M refused).`
     Without a Word template, the status line says `No Word template. Import your CV as .docx first.` and offers **Import CV**.
  2. **Save to Downloads** copies the `.docx` to `~/Downloads/<file name>`, adding ` (2)` and so on rather than overwriting. It then shows the path and a **Show in Finder** button.
  3. **Email it to me** sends the `.docx` and `cv-changes.md` to the search's delivery email through `deliver.send_files(delivery, subject, body, files)`. The subject is `Tailored CV: <Role> at <Company>`. With no email set, it says `Set an email in Schedule and delivery first.`
  4. CLI:
     - `whyline jobs cv-save <ref> [--to DIR]`
     - `whyline jobs cv-email <ref>`
     Both call the same functions.
  Tests:
  - tailor success, failure and stop
  - no template
  - Downloads name clash
  - email with and without an address, using a stub mailer
  - the CLI
  Change nothing else.

- [ ] JRUN-3: Auto-tailor the top jobs after each run
  Edit `src/whyline/jobs/searches.py` (settings only), `src/whyline/agents/after.py`, `src/whyline/jobs/apply.py` and their tests only.
  1. Per-search settings in `searches.toml`, all validated:
     - `auto_tailor` (0 to 5, default 3)
     - `auto_tailor_min_score` (0 to 100, default 80)
     - `auto_tailor_minutes` (5 to 60, default 15)
  2. After `_jobs_track` records a succeeded run, tailor the highest-ranked jobs whose score meets the minimum, up to `auto_tailor`. Run them one at a time, and stop starting new ones once the time budget is used. Skip jobs that already have a tailored CV, and searches without a Word template.
  3. Write `tailored.json` in the run folder listing each job's rank, file and note, plus the skipped ones with why.
  4. A tailoring failure never fails the run.
  5. This happens before delivery, because `_post_run` runs before `deliver.after_run`; keep that order.
  6. The console search page shows these settings under Schedule and delivery, saved through the same function as `whyline jobs searches set NAME --auto-tailor N --min-score N --minutes N`. Add that CLI here.
  Tests:
  - the top N by score
  - min score
  - an existing CV skipped
  - the budget stops further jobs
  - no template
  - a failure keeps the run succeeded
  - `tailored.json`
  - the settings in both console and CLI
  Change nothing else.

- [ ] JRUN-4: Deliver the shortlist with numbers, tailored CVs and an optional Excel file
  Edit `src/whyline/agents/deliveries.py`, `src/whyline/agents/deliver.py`, `src/whyline/agents/telegram.py`, `src/whyline/jobs/tracker.py`, the delivery editor in `src/whyline/console/agents_screens.py` and their tests only.
  1. Two new delivery settings for job-search agents:
     - `attach_cvs` (default true): attach the run's tailored CVs.
     - `attach_excel` (default false): attach `shortlist-<date>.xlsx` of this run's rows, built with `tracker.export_xlsx`, filtered to the run.
     Both are validated and shown in the console delivery editor, for job-search agents only.
  2. Email sends all attachments in one message. Telegram sends the shortlist text first, then one document per file.
  3. Every job line in the email and Telegram body starts with its rank, for example `5. 86 · Data Engineer · Acme · Apply: <link>`. A job with a tailored CV ends with `· CV attached`.
  4. The Telegram body ends with `Reply /cv <number> for a tailored CV of any job.`
  5. When the total attachment size would pass 20 MB, attach the shortlist only, and say so in the body.
  Tests:
  - attachment lists for each setting
  - the size cap
  - numbered lines
  - Telegram sending several documents
  - an old deliveries file without the new keys
  Change nothing else.

- [ ] JRUN-5: Telegram `/cv N`
  Edit `src/whyline/ideas/intent.py`, `src/whyline/ideas/bot.py`, `src/whyline/jobs/apply.py` (a lookup helper only) and their tests only.
  1. Add a `cv` command: `/cv 5`, or `/cv <search name> 5`.
     - Without a search name, it uses the job-search run most recently delivered to this chat.
     - It finds the job by rank in that run.
  2. Queue the work the way `/run` queues a run request, so the bot loop never blocks. Reply at once with `Tailoring CV for Data Engineer at Acme… (about 2 minutes)`.
  3. When it's done, send the `.docx` and `cv-changes.md` to that chat. An existing tailored CV is sent at once without running again. On failure, send the reason in one line.
  4. Only chats already allowed by the bot can use it. A number that isn't in the run replies `No job 5 in the last shortlist (1-14).`
  5. Add `cv` to the help text.
  Tests, with a stub `apply.draft` and a stub Telegram:
  - parsing, with and without a search name
  - an unknown number
  - a reused CV
  - queued vs immediate
  - a disallowed chat
  Change nothing else.

## Part 6: Apply pack

whyline never submits applications. The apply pack puts everything for one application in one place, ready to copy.

- [ ] PACK-1: Saved answers to the usual application questions
  Add `src/whyline/jobs/answers.py`. Edit `src/whyline/jobs/cli.py`, `src/whyline/console/jobs_screens.py` and tests only.
  1. `~/.whyline/jobs/answers.toml` is shared across searches. It holds:
     - full name, email, phone, city, country
     - LinkedIn, GitHub, portfolio
     - notice period
     - current and expected salary, as free text
     - work authorisation and visa sponsorship needed (yes/no)
     - willing to relocate, years of experience, highest education
     - an extra `[[custom]]` list of question and answer pairs
     Every field is optional and validated for length, and the file is mode 0600.
  2. Console: **Answers…** on the search list and on the search page, an editable form saved through `answers.save`.
  3. CLI: `whyline jobs answers show|set KEY VALUE|unset KEY`.
  4. Never send these anywhere except into the apply pack file.
  Tests: round trip, validation, custom pairs, the file mode, and console and CLI saving the same way. Change nothing else.

- [ ] PACK-2: The apply pack for a job
  Edit `src/whyline/jobs/apply.py`, `src/whyline/console/jobs_screens.py`, `src/whyline/jobs/cli.py` and their tests only.
  1. Add `apply.build_pack(ref) -> Path`. It writes `apply-pack.md` in the job's application folder with:
     - the job title, company and Apply link
     - the tailored CV file name (or `none yet`)
     - the cover letter from `final.md` or `draft.md` when present
     - every saved answer as `Question: answer` lines
     - the job description's own screening questions when the posting text has a "questions" section, listed with the saved answer that matches by keyword, or `(answer this one yourself)`
  2. **Apply pack** in Results (JRUN-1) builds the pack, opens it, and opens the Apply link. It also offers **Tailor CV first** when there is no tailored CV.
  3. Set the job's tracker status to `shortlisted` when the pack is first built. Setting `applied` stays a deliberate choice in **Status…**.
  4. CLI: `whyline jobs pack <ref>` prints the path.
  Tests:
  - the pack with and without a CV, cover letter and answers
  - keyword matching
  - status set once
  - CLI and console calling the same function
  Change nothing else.

## Part 7: Assisted form filling, design only

The user wants whyline to help fill application forms in the browser. This part only designs it. The build is a separate plan written from the approved design.

- [ ] ASF-1: Design assisted form filling, and draft its plan
  Write `docs/superpowers/specs/<today>-assisted-apply-design.md` and `plans/assisted-apply.plan.md` only. Change no code.
  1. Compare at least three ways, with what each needs installed, how it reaches a logged-in browser, and how fragile it is:
     - (a) Playwright, or another browser driver, attached to the user's own Chrome profile
     - (b) a small Chrome extension that reads the apply pack from a local whyline endpoint
     - (c) a bookmarklet or userscript filled from the apply pack
     Cover Workday, Greenhouse, Lever, Ashby, LinkedIn Easy Apply and Naukri.
  2. Recommend one.
  3. Hard rules the design must keep:
     - It never presses Submit, Apply or Next on the last page.
     - It never solves a CAPTCHA.
     - It never types a password or creates an account; the user logs in themselves.
     - It fills only fields it matches with confidence, and highlights each filled field.
     - It uploads the tailored CV only when the user confirms the file.
     - It stops at the first page it doesn't recognise.
     - It respects each site's terms; say which sites forbid automation, and leave those to copy and paste from the apply pack.
  4. The draft plan follows this file's format, with small tasks, and starts with a manual test checklist for each site.
  5. The plan is not run until the user approves the design.
  Verify that `uv run pytest -q` still passes. Change nothing else.

## Part 8: Docs and release

- [ ] JSD-1: Docs for saved searches, Check, Results, auto-tailoring, `/cv` and the apply pack
  Edit `docs/job-search.md` and `README.md` (the Jobs section only).
  - Walk a new user through the whole flow:
    1. New search
    2. Import CV as `.docx`
    3. Review my CV
    4. Preferences
    5. Suggest companies, accept, Check boards
    6. Set up agent, schedule and delivery
    7. Check
    8. First run
    9. Results
    10. Tailor CV
    11. Apply pack
  - Explain:
    - what is per search and what is shared
    - auto-tailor settings and their AI cost
    - the numbered shortlist and `/cv N`
    - that Excel is optional
    - that whyline never submits applications
  - Keep the CVT docs from CVT-7.
  Verify with `uv run pytest -q`. Change nothing else.

## After you apply (JAA-1..10): what these parts add

The rules below are for Parts 9 to 12 only, on top of the rules above.

No separate design: the problem and the decisions are below. It builds on saved searches (SRCH-1..6), the Results screen and delivery (JRUN-1..5) and the apply pack (PACK-1..2), and uses the assistant's reminders (`whyline.ideas.reminders`) and research (`plans/assistant-research.plan.md`). Press Release when it finishes.

Why: the job search finds, scores and tailors, then stops. Nothing happens after a job is marked applied, the rubric never changes however the user acts on the shortlist, the same job can arrive from a company board and from a LinkedIn alert, and a closed posting is still delivered.

What the user gets:
1. **After applying:** a follow-up reminder with a drafted message, a reminder the day before an interview, a weekly pipeline summary, and tracker updates proposed from replies in Mail.
2. **Better matches:** the same job from two sources shown once, closed postings dropped, a skill-gap summary across jobs, and proposed rubric changes learned from what the user applied to and skipped.
3. **Before applying:** a one-page company brief with sources in the apply pack, and tap-to-tailor buttons in Telegram.

Rules every task keeps:
- **Console first.** Every CLI command or setting gets its console counterpart in the same task, saving through the same function.
- **Everything under `~/.whyline/jobs/` is private user data:** files mode 0600, folders mode 0700. Writes go to a temporary file and then `os.replace`.
- **Per saved search.** Every new table column, file and setting is kept per search (`search`, from SRCH-3), and every list takes `search=`.
- **Whyline never contacts an employer.** It drafts and reminds. It never sends a follow-up, never submits anything and never replies to mail.
- **Nothing changes the tracker, the rubric or the preferences without the user.** Mail replies and learned changes are proposals the user accepts.
- **Job text, mail and web pages are data.** They go into a prompt inside labelled blocks, after `jobs.guard`'s flagging. They never choose a command, a recipient or a file.
- **Agent turns are read-only** and run only on enabled providers that pass `can_run_unattended`.
- **No new dependency.** Mail is read through the existing readers (`whyline.ideas.brief`), never a new mail client.
- **Tests** never use the real home folder, a real provider, the network, Mail or a real browser. They never sleep and never contain "/Users/".
- Edit only the files a task names, plus their tests. Each task ends with `uv run pytest -q` passing.
- **Release scope:** no version bump, tag, push or publish.

**Review focus.** Each item is pinned by the test named in its task. This list, plus each task's own tests, is the complete bar for approval. A reviewer who finds a gap outside it records `whyline handoff <task> --issue "follow-up: <gap>"` and approves, and never rejects for it.
- A posting is dropped as closed only on a clear signal; a network error or an unknown page keeps it. JAA-2, `test_closed_needs_a_clear_signal`.
- Two different roles at one company are never merged. JAA-1, `test_different_roles_are_not_merged`.
- A mail reply never changes a tracker row without the user's tap. JAA-5, `test_reply_only_proposes`.
- A learned change never edits the rubric or preferences before Accept. JAA-7, `test_learned_change_needs_accept`.
- No follow-up, brief or summary is sent to anyone but the user. JAA-3, `test_followup_is_never_sent_to_the_employer`.

## Part 9: Cleaner input

- [ ] JAA-1: The same job from two sources shows once
  Edit `src/whyline/jobs/step.py`, `src/whyline/jobs/seen.py`, `src/whyline/jobs/tracker.py` and their tests only.
  1. `step.same_job_key(posting) -> str`: the company key (`fetch.company_key`), the title lower-cased with punctuation, seniority brackets and gender markers such as `(m/f/d)` removed and whitespace collapsed, and the city (the first part of the location, lower-cased; empty when remote or unknown).
  2. In `jobs_fetch`, postings with the same key in one run are merged into one: the one from a company board wins over one from an alert email, and the longer description is kept. The others' links are kept in a new `also` list on the posting and written to the job file as `Also listed at: <link>`.
  3. The seen table gets a `same_key` column. A new posting whose key matches a posting already seen for this search in the last 60 days is not delivered again. It is recorded as dropped with the reason `same job as <uid>`.
  4. The tracked row gets `also_urls` (newline separated), shown in Results as `Also on: LinkedIn`.
  Tests: `test_different_roles_are_not_merged` (`Data Engineer` and `Senior Data Engineer`, the same title in two cities), the board winning over an alert, `(m/f/d)` and punctuation ignored, a repeat within 60 days dropped with the reason, one after 60 days delivered, and the migration keeping old rows.

- [ ] JAA-2: Drop postings that have closed
  Create `src/whyline/jobs/closed.py` and `tests/jobs/test_closed.py`. Edit `src/whyline/jobs/step.py`, `src/whyline/jobs/tracker.py` and their tests.
  1. `closed.check(posting, *, client, board_ids: set[str] | None) -> str`: `open`, `closed` or `unknown`.
     - a posting from a board whose current list was fetched this run and no longer has its id: `closed`
     - its link answering 404 or 410: `closed`
     - its page text (through `fetch.html_to_text`, first 20,000 characters) containing one of a fixed list of phrases (`no longer accepting applications`, `this job is no longer available`, `position has been filled`, `job has expired`, and their LinkedIn and Indeed wordings): `closed`
     - a timeout, any other status, a redirect to a login page, or anything else: `unknown`
  2. `jobs_fetch` checks each new posting before writing its job file, at most 40 checks per run and 10 seconds each. `closed` ones are recorded as dropped with the reason `closed` and not sent to the agent. `unknown` ones are kept.
  3. `closed.recheck(search, *, client) -> int`: for tracked rows with status `shortlisted` (not yet applied) older than 3 days, the same check. A closed one gets the note `Closed on <date>` and the status `archived`. It runs as part of each search's run, at most 30 rows.
  4. A setting per search, `drop_closed` (default on), in the search's page and `whyline jobs search set <name> drop-closed on|off`.
  Tests: `test_closed_needs_a_clear_signal` (timeout, 500, 403, a login redirect and an ordinary page all stay), each closed signal, the caps, the recheck archiving only shortlisted rows, and the setting off skipping both.

## Part 10: After you apply

- [ ] JAA-3: Applied and interview dates, and follow-up reminders
  Create `src/whyline/jobs/followup.py` and `tests/jobs/test_followup.py`. Edit `src/whyline/jobs/tracker.py`, `src/whyline/jobs/cli.py`, the Results screen in the console (the file JRUN-1 created) and their tests.
  1. The tracked table gets `applied_at`, `interview_at`, `follow_up_at` and `last_reply_at` (ISO text, empty by default), with a migration. `set_status(ref, "applied")` sets `applied_at` when empty. `tracker.set_interview(ref, when)` sets the status to `interview` and `interview_at`.
  2. `followup.schedule(row, *, days: int, conn) -> int | None`: adds a reminder through `whyline.ideas.reminders.add` for `days` after `applied_at`, with the text `Follow up on <title> at <company> (applied <date>). Reply: followup <row>`. It stores `follow_up_at`. With no allowed Telegram chat it adds nothing and returns None, and the row shows `No reminder: Telegram isn't set up`.
  3. A per-search setting `follow_up_days` (default 7, 0 turns it off). Marking a row applied calls `schedule`. Setting an interview adds a reminder for 18:00 the day before: `Interview tomorrow: <title> at <company>. Prep: whyline jobs interview <row>`.
  4. A reminder is cancelled when the row moves to `interview`, `offer`, `rejected` or `archived`, or when `last_reply_at` is set after `applied_at`.
  5. `followup.draft(row, *, run_fn=None) -> str`: one read-only turn (the apply agent's CLI) writing a short follow-up message from the row, the posting and the user's profile, as text for the user to send. It is saved in the job's application folder as `follow-up.md` and never sent.
  6. Results: **Mark applied**, **Interview on…** (a date and time box), and **Draft follow-up** on an applied row, showing the text with **Copy**. CLI: `whyline jobs applied <row>`, `whyline jobs interview-on <row> "<when>"`, `whyline jobs followup <row>`. Telegram: `followup <row>` replies with the draft.
  Tests: `test_followup_is_never_sent_to_the_employer` (no mail-send or Telegram call with any address or chat but the user's own, searched in the recorded calls), the reminder text and day, the interview reminder, each cancel case, no chat giving no reminder, and the migration.

- [ ] JAA-4: The pipeline summary
  Create `src/whyline/jobs/pipeline.py` and `tests/jobs/test_pipeline.py`. Edit `src/whyline/jobs/cli.py`, the Jobs screens in the console, `src/whyline/ideas/intent.py`, `src/whyline/ideas/bot.py` and their tests.
  1. `pipeline.summary(search=None, *, days=30, now) -> Summary`: counts of rows found, shortlisted, applied, interview, offer and rejected whose `updated_at` (or the stage's own date) is in the window; the rate from each stage to the next; `waiting` (applied more than 14 days ago with no reply, oldest first, at most 10); and `no_reply_companies`.
  2. `pipeline.text(summary) -> str`: a short block, for example `Last 30 days: 212 found → 31 shortlisted → 9 applied → 2 interviews → 0 offers`, then `Waiting more than 14 days: Acme (Data Engineer, 21 days), …`, then one line naming the weakest step (`Most shortlisted jobs aren't applied to: 9 of 31`).
  3. Console: a **Pipeline** panel on the search's page and on the saved-search list (all searches), with the window choice 7, 30 or 90 days. CLI: `whyline jobs pipeline [--search NAME] [--days N]`. Telegram: the command `jobs pipeline`.
  4. A per-search setting `weekly_summary` (default off): on Mondays the search's run appends the 7-day block to its delivery.
  Tests: the counts and rates across a window edge, the waiting list order and cap, the weakest-step line for each stage, all-searches totals, the weekly line only on Monday and only when on, and the Telegram command.

- [ ] JAA-5: Tracker updates proposed from replies in Mail
  Create `src/whyline/jobs/replies.py` and `tests/jobs/test_replies.py`. Edit `src/whyline/ideas/brief.py` (a reader for recent messages), `src/whyline/ideas/actions.py`, `src/whyline/ideas/bot.py`, the Results screen and their tests.
  1. `brief.recent_mail(*, days: int, mailboxes, run) -> list[Message]`: sender, subject, date and the first 500 characters of the body of messages received in the last `days`, from the mailboxes already chosen for the morning brief, through the existing osascript path. At most 200 messages.
  2. `replies.match(messages, rows) -> list[Match]`: a message matches an applied or interview row when its sender's domain or display name contains the row's company key, or its subject contains both the company name and a word of four or more letters from the title. A message can match one row only (the most recent applied).
  3. `replies.classify(message) -> str`, by fixed phrases and no model: `received` (`we received your application`, `thank you for applying`), `interview` (`schedule`, `interview`, `availability`, `invite you`), `rejected` (`unfortunately`, `not moving forward`, `other candidates`, `regret`), else `other`.
  4. `replies.propose(search, *, now, mail) -> list[Proposal]`: for each match not proposed before (kept by message id), a proposal: `received` sets `last_reply_at` only; `interview` proposes status `interview`; `rejected` proposes `rejected`. `other` is listed as `A reply from <company>` with no status change.
  5. Proposals show in Results as a **Replies** list with **Accept** and **Ignore** per line, and arrive in Telegram as one card per proposal with the same two buttons (action `job_reply`, `writes=True`, approval `tap`). Accept calls `tracker.set_status` or sets the date. Nothing changes before it.
  6. A per-search setting `read_replies` (default off; it needs the Mail access the morning brief uses). When off, or when Mail access is denied, the Replies list says why.
  Tests: `test_reply_only_proposes`, each class, the matching rules and the one-row rule, a message proposed once, Accept and Ignore, mail text never reaching a prompt (no agent call in this module), and the off and denied wording.

## Part 11: Better matches

- [ ] JAA-6: Gaps as data, and the skill-gap summary
  Edit `src/whyline/agents/templates/job-search/` (the instructions), `src/whyline/jobs/tracker.py`, `src/whyline/jobs/cli.py`, the Jobs screens and their tests. Create `src/whyline/jobs/gaps.py` and `tests/jobs/test_gaps.py`.
  1. The scoring instructions add `"gaps": ["…"]` to each object of the `scores` block: at most 5 short skill or requirement names the candidate lacks for that job, each at most 40 characters, lower-case. `tracker.parse_scores` accepts the key, cuts it to the limits and ignores it when malformed. Existing searches' agents get the new instructions through the template update path SRCH-4 uses, and show `needs review` until accepted.
  2. The tracked table gets `gaps` (newline separated).
  3. `gaps.summary(search=None, *, days=30, verdicts=("shortlist", "maybe")) -> list[Gap]`: each gap with the number of jobs it appeared in and the total jobs, most frequent first. Near-duplicates are merged by a small fixed alias table (`k8s` → `kubernetes`, `js` → `javascript`, `postgres` → `postgresql`) and by ignoring case, hyphens and a trailing `s`.
  4. Console: a **Gaps** panel on the search's page: `kubernetes · 14 of 30 shortlisted jobs`. CLI: `whyline jobs gaps [--search NAME] [--days N]`. The Monday weekly summary (JAA-4) adds the top 3.
  Tests: the block parsed with and without `gaps`, the limits, the alias merges, the counts, an agent needing review after the template change, and the migration.

- [ ] JAA-7: Learn from what you applied to and what you skipped
  Create `src/whyline/jobs/learn.py` and `tests/jobs/test_learn.py`. Edit `src/whyline/jobs/review.py`, `src/whyline/jobs/cli.py`, the search's page in the console and their tests.
  1. `learn.evidence(search, *, days=60) -> Evidence`, with no model: for shortlisted jobs, how many were applied to and how many were left or archived, split by location, by remote/hybrid/on-site words in the posting, by each gap (JAA-6), by company, and by score band. Only splits with at least 5 jobs are kept.
  2. `learn.propose(search, evidence, *, run_fn=None) -> list[Change]`: one read-only turn given the evidence, the current rubric and the preferences as data. It returns at most 3 changes, each with `kind` (`deal_breaker`, `weight`, `min_score`, `preference`), the exact text to add or change, and the evidence line it rests on. A change that names a split not in the evidence is dropped. With fewer than 20 shortlisted jobs in the window it returns nothing and says `Not enough history yet (<n> of 20 shortlisted jobs)`.
  3. `learn.accept(search, change)` applies one change by building a rubric or preferences draft and passing it through the existing `review.accept` path, so the user sees the diff there. `learn.dismiss(search, change)` remembers it for 90 days so it isn't proposed again.
  4. Console: **Suggestions** on the search's page with the change, its evidence, **See the change**, **Accept** and **Not now**. CLI: `whyline jobs learn [--search NAME]`, `whyline jobs learn accept <n>`, `whyline jobs learn dismiss <n>`. It runs when asked, and once a month with the search's run when `learn_monthly` is on (default off), delivering the suggestions as text.
  Tests: `test_learned_change_needs_accept` (the rubric and preferences files are byte-identical after `propose`), the 5-job and 20-job floors, a change naming unknown evidence dropped, the 3-change cap, dismiss remembered, and Accept going through `review.accept`.

## Part 12: Before you apply

- [ ] JAA-8: A company brief in the apply pack
  Create `src/whyline/jobs/brief.py` and `tests/jobs/test_company_brief.py`. Edit `src/whyline/jobs/apply.py` (the pack), `src/whyline/jobs/cli.py`, the Results screen and their tests.
  1. `brief.available() -> tuple[bool, str]`: true when `whyline.research` is importable and an agent in `research.agents.order()` can search (`agents.can_search`); else the reason.
  2. `brief.start(row) -> int` starts a Quick research job (`whyline.research.jobs.create` and the detached child from RSR-6) with a fixed question built from the company name and the role title only: what the company does, its size and stage, news from the last 12 months, the tech or tools named in its public job posts, and likely interview topics for the role. The posting's own text is not put in the question.
  3. When the job is `done` (checked with `jobs.load`), the report is copied into the job's application folder as `company-brief.md` (and PDF when the research made one), and the apply pack lists it. A brief for the same company made in the last 30 days is reused.
  4. Results and the apply pack: **Company brief** (or its reason when unavailable), showing `Researching…`, then the brief's first lines with **Open**. CLI: `whyline jobs brief <row>`. A per-search setting `auto_brief` (default off) starts one for each auto-tailored job (JRUN-3), at most 3 per run.
  Tests: the question holding only the company and title, reuse within 30 days, the unavailable reasons, the file in the pack, the cap of 3, and a failed research job leaving the pack usable.

- [ ] JAA-9: Tap to tailor in Telegram
  Edit `src/whyline/agents/deliver.py`, `src/whyline/agents/telegram.py`, `src/whyline/ideas/bot.py`, `src/whyline/ideas/intent.py` and their tests only.
  1. The Telegram shortlist message for a job-search agent gets one button per job for the first 8 jobs without a tailored CV: `CV 1`, `CV 2`…, four to a row. Each callback carries the run id and the rank, within the callback limit.
  2. A tap runs the same function `/cv <number>` runs (JRUN-5), answers `Tailoring a CV for <title> at <company>…`, and edits that button to `CV 1 ✓` when the file is sent. A tap for a run that is no longer the search's latest still works for 7 days, then answers `That shortlist is too old. Run the search again.`
  3. `/cv <number>` keeps working. The line `Reply /cv <number>…` stays for jobs past the eighth.
  4. Each job line with a finished CV also gets no button, and jobs marked closed (JAA-2) get none.
  Tests: the buttons for 3, 8 and 12 jobs, the callback size, a tap calling the `/cv` function with the right run and rank, the edited button, the 7-day limit, and no button for a job that already has a CV.

- [ ] JAA-10: Docs
  Edit `docs/jobs.md` (or the page that documents the job search) and `README.md` only.
  Cover: one job from two sources, closed postings, applied and interview dates with their reminders, drafting a follow-up, the pipeline summary, replies from Mail and what access it needs, gaps, suggestions learned from your choices, the company brief, tap to tailor, and every new per-search setting with its default.
  Verify with `uv run pytest -q`.

## Later, not in this plan

- Save the tailored CV as PDF directly. Use LibreOffice (`soffice --headless --convert-to pdf`) when it's installed, or Word through AppleScript, and add the PDF only when the conversion is exact.
- Tailored cover letter in a Word letter template the user imports.
- Editing paragraphs inside text boxes. It needs both the `mc:Choice` and `mc:Fallback` copies changed together, and tests against Word, Pages and Google Docs.
- Assisted form filling: build it from `plans/assisted-apply.plan.md` once ASF-1's design is approved.
- Tap-to-tailor buttons in Telegram, instead of typing `/cv N`.
- Expired-posting check before delivery: re-fetch each link and drop jobs that are closed.
