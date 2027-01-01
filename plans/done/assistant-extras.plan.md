<!-- whyline-plan v1 | source: hand | drafted-by: claude | created: 2026-12-25T10:00:00+05:30 -->
# Assistant extras: memory and triggers

Runs after `plans/agent-builder.plan.md`, and before `plans/github-comments.plan.md`. Each part adds the next database version to `src/whyline/ideas/store.py`; never run this plan beside another that does.

This file is the plan Relay runs. Each task is one `- [ ] ID: title` item. Detail lines stay indented. Do not add another checkbox line anywhere in this file. Do not implement from this plan until Relay starts the task.

This plan joins `assistant-memory` and `assistant-triggers` (merged on 2026-12-25) so they run in one relay and ship in one release. The tasks and their ids are unchanged.

There is no publish task. When the relay finishes, press **Release** once for the whole plan.

How to read this plan:
- **A task belongs to the part it is listed under,** and keeps that part's rules. Another part's rules and review focus do not apply to it.
- **A reviewer's bar is the task's own tests plus its own part's review focus list, when it has one.** A gap outside the bar is recorded with `whyline handoff <task> --issue "follow-up: <gap>"` and the task is approved, never rejected for it.
- **Where a part says "this plan", it means that part.** "Part N" of a spec means the spec's own part.

## Part 1: Assistant memory: daily notes, a nightly tidy-up and recall (MEM-1..6)

Spec: `docs/superpowers/specs/2026-11-14-assistant-2-design.md`, Part 3. Read it before every task. Where this plan and the spec differ, this plan wins.

It needs `plans/telegram-daily-use.plan.md` done: it uses the router's turns (`ideas/turn.py`) and routing rows.

Why: memory is one list of 100 lines the user fills by hand with `remember` (`ideas/memory.py`). Nothing the assistant did yesterday can be found today.

What the user gets:
- A daily note file the assistant writes itself: what was asked and how it ended.
- A nightly card proposing up to 5 facts to keep and up to 3 to drop. Nothing enters memory without a tap.
- `recall <words>` in Telegram and a search box in the console, over notes and memory.

Rules every task keeps:
- **Console first.** Every setting, list and action has a console counterpart saving through the same function as its `whyline idea …` command.
- **Nothing enters memory without a tap.** The tidy-up only proposes.
- **Notes hold no forwarded mail bodies, no document text and no secrets.** A note line is written by code from the request's own fields, passed through `ledgerops.redact`, and cut to 200 characters.
- **Private files:** `~/.whyline/ideas/notes/` is 0700 and each file 0600, never in a repository.
- **Notes and memory are data** when they go into a prompt, inside a block labelled as data, as `memory.for_prompt` does.
- **One at a time.** This plan adds the next database version to `src/whyline/ideas/store.py`. Never run it in parallel with another plan that does (waiting-on-you and the assistant plans), and run them in the order in `plans/RUN-ORDER.md`.
- **No new dependency.** Search is SQLite FTS5 from Python's own sqlite3.
- **Tests:** never invoke a real provider or Telegram, use temporary folders and an injected clock, never sleep, keep Python 3.11 compatibility.
- Edit only the files a task names, plus their tests. Each task ends with `uv run pytest -q` passing.
- **Release scope:** no version bump, tag, push or publish.

**Review focus.** Each item is pinned by the test named in its task. This list, plus each task's own tests, is the complete bar for approval. A reviewer who finds a gap outside it records `whyline handoff <task> --issue "follow-up: <gap>"` and approves, and never rejects for it.
- A secret-looking value in a request never reaches a note file. MEM-1, `test_note_line_is_redacted`.
- A tidy-up proposal changes memory only after Keep or Drop is tapped. MEM-3, `test_tidy_changes_nothing_before_a_tap`.
- Recall text with FTS operators or quotes never raises and never matches everything. MEM-2, `test_recall_query_is_escaped`.
- A prompt never gets more than 40 memory lines. MEM-4, `test_prompt_memory_is_capped`.
- Notes older than the keep period are deleted, and today's are never deleted. MEM-1, `test_old_notes_are_trimmed`.

- [x] MEM-1: Daily notes
  Create `src/whyline/ideas/notes.py` and `tests/ideas/test_notes.py`. Edit `src/whyline/ideas/turn.py`, `src/whyline/ideas/worker.py` and their tests.
  1. `notes.folder() -> Path` (`paths.home() / "notes"`), `notes.path(day: date) -> Path` (`YYYY-MM-DD.md`).
  2. `notes.add(day, at: datetime, asked: str, route: str, outcome: str) -> None` appends `- HH:MM · <route> · <asked> → <outcome>`. `asked` is the message's first line. Both texts are redacted and cut as the rules say.
  3. `notes.read(day) -> list[str]`, `notes.days() -> list[date]` (newest first), `notes.remove_line(day, n)`.
  4. `notes.trim(today, keep_days: int) -> int` deletes files older than `keep_days` (kv `notes_keep_days`, default 180, 0 keeps everything).
  5. `turn.run` calls `notes.add` when a turn ends, with the outcome `done`, `asked what to do`, `saved as idea`, `waiting for a tap` or `failed: <reason>`. A finished request (`requests.finish`) adds a line the same way from the worker. A `summarise` request's note says `summarised a forwarded message` and never includes its text.
  6. The worker calls `notes.trim` once a day.
  Tests: `test_note_line_is_redacted`, `test_old_notes_are_trimmed`, file and folder modes, one line per turn, the summarise wording, and `remove_line`.
  Also (checked against the code on 2026-12-31; this wins over the text above):
  - Redaction: use `whyline.ledgerops.redact` (it already covers tokens, `password=…` and email addresses), not `security.secrets.scan_text`, which only reports a masked preview. Its `[redacted]` mark is fine in place of `•••`.
  - `turn.run` has several ends: `fail`, `_keep_unread` (saved as idea), `_ask_card` and `_facts_card` (asked what to do), a request left `waiting_tap`, and done. Return the outcome from `_route` rather than guessing it from the outbox. A note that can't be written is logged and never fails the turn.
  - Requests are finished in many places through `requests.finish`. Add the note inside one small helper called by `worker.request` after the row is finished, so each action does it once. `run_agent`, `ask_repo`, `research`, `do_task`, `summarise` and `draft_agent` all go through there.
  - The turn process and the request process can write at the same moment: append with one `write` on a file opened with `O_APPEND`.
  The names a task uses were checked on 2026-12-31. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder under pytest's `tmp_path` (real SQLite file, real files, real imports; never the network, a real provider, Telegram, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Real runs: any `whyline` command or script run by hand, by any role, sets both `HOME` and `WHYLINE_IDEAS_HOME` to a temporary folder. This plan raises the database version, and one run against the real `~/.whyline/ideas` would lock the user's installed whyline out of its own database.
  Windows: tests run there too. Set `USERPROFILE` wherever a test sets `HOME`, check file modes only when `os.name != "nt"`, and open files with `encoding="utf-8"`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

- [x] MEM-2: Search over notes and memory
  Create `src/whyline/ideas/recall.py` and `tests/ideas/test_recall.py`. Edit `src/whyline/ideas/store.py` (schema), `src/whyline/ideas/notes.py`, `src/whyline/ideas/memory.py` and their tests.
  1. An FTS5 table `recall_index(source, ref, text)` as the next schema version. `source` is `note` or `memory`. `ref` is `YYYY-MM-DD:<line>` or the memory line number.
  2. `recall.reindex(conn)` rebuilds it from the note files and memory. `notes.add`, `notes.remove_line`, `memory.add`, `memory.edit`, `memory.forget` and `memory.clear` update it. A failure to index never fails the write.
  3. `recall.search(conn, words: str, limit=10) -> list[Hit]` (`source`, `ref`, `text`). Each word is quoted as a literal, so operators and punctuation in the user's text are never read as FTS syntax. An empty query returns nothing.
  4. When FTS5 is not available in this sqlite3, `search` falls back to a case-insensitive substring match over the same rows.
  Tests: `test_recall_query_is_escaped` (`"`, `*`, `OR`, `NEAR(`, a lone `-`), hits from notes and from memory, the index follows an add and a forget, the fallback path, and `reindex` after files changed on disk.
  Also (checked against the code on 2026-12-31; this wins over the text above):
  - `SCHEMA_VERSION` is 10 today, so this is `_apply_schema_11`. Creating an FTS5 table fails on a sqlite3 without it: the migration must still succeed, with a plain table of the same columns for the fallback.
  - `memory.edit` and `memory.clear` exist. `memory.*` takes no connection today: open one inside the index update, and only when the database file already exists, so `memory.add` never creates a database.
  - Forgetting a line renumbers the rest, so re-index all memory rows after any memory change instead of patching one.
  The names a task uses were checked on 2026-12-31. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder under pytest's `tmp_path` (real SQLite file, real files, real imports; never the network, a real provider, Telegram, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Real runs: any `whyline` command or script run by hand, by any role, sets both `HOME` and `WHYLINE_IDEAS_HOME` to a temporary folder. This plan raises the database version, and one run against the real `~/.whyline/ideas` would lock the user's installed whyline out of its own database.
  Windows: tests run there too. Set `USERPROFILE` wherever a test sets `HOME`, check file modes only when `os.name != "nt"`, and open files with `encoding="utf-8"`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

- [x] MEM-3: Nightly tidy-up
  Create `src/whyline/ideas/tidy.py` and `tests/ideas/test_tidy.py`. Edit `src/whyline/ideas/worker.py`, `src/whyline/ideas/bot.py`, `src/whyline/ideas/intent.py` and their tests.
  1. `tidy.propose(conn, day, *, run_fn=None) -> Tidy | None`.
     - One read-only turn on the assistant's main then backup agent (`router.order`), 120 seconds, given the day's notes and the current memory as data.
     - It asks for a JSON block: `keep` (at most 5 new facts, each at most 300 characters) and `drop` (at most 3 existing memory line numbers).
     - Anything over the limits is cut, a fact equal to an existing line is removed, and a drop number that doesn't exist is removed.
     - None when there are no notes for the day, when nothing is proposed, or when no agent answered.
  2. The proposal is stored (kv `tidy:<day>`) and sent as one card: each fact as a line with **Keep** and **Skip**, each drop as the existing line with **Drop** and **Leave**. Each button carries a `confirm.issue` code.
  3. A tap applies that one line through `memory.add` or `memory.forget` and edits the card to show it as handled. Drops are applied by matching the line's text, not its number, so an earlier drop can't shift a later one. A stale tap answers `This card is out of date.`
  4. The worker runs the tidy once a day at kv `tidy_at` (default `21:30`, empty turns it off), for today's notes. A day is never proposed twice.
  Tests: `test_tidy_changes_nothing_before_a_tap`, the limits, duplicates removed, Keep adds and Drop forgets the right line after another drop, memory full shows `memory.MEMORY_FULL` on that line, no card on an empty day, and once per day.
  Also (checked against the code on 2026-12-31; this wins over the text above):
  - The worker's loop also answers Telegram, so a 120-second turn must not run inside it. Start the tidy as its own detached process the way turns are started (`_spawn_detached`, with a hidden `whyline idea tidy-run <id>`-style command), mark the day as started before spawning, and let that process send the card.
  - `run_once` returns early when the inbox is off, and the Mac may be asleep at 21:30: run the tidy at the first pass after that time on the same day, and skip a day that has passed.
  - `confirm.issue` codes last 30 minutes by default. A card sent at night is read in the morning: issue these with `ttl_minutes=24 * 60`.
  - `callback_data` is at most 64 bytes (`bot.CALLBACK_DATA_LIMIT`); keep the facts in kv and put only the day, the line index and the code in the button. A card's text is at most 4,096 characters.
  - Only send to chats in `telegram_in.allowed_chats`; with none, store the proposal so the console can show it, and send nothing.
  - Proposed facts are written by an agent: pass them through `ledgerops.redact` too, and make each one line.
  The names a task uses were checked on 2026-12-31. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder under pytest's `tmp_path` (real SQLite file, real files, real imports; never the network, a real provider, Telegram, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Real runs: any `whyline` command or script run by hand, by any role, sets both `HOME` and `WHYLINE_IDEAS_HOME` to a temporary folder. This plan raises the database version, and one run against the real `~/.whyline/ideas` would lock the user's installed whyline out of its own database.
  Windows: tests run there too. Set `USERPROFILE` wherever a test sets `HOME`, check file modes only when `os.name != "nt"`, and open files with `encoding="utf-8"`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

- [x] MEM-4: Recall in Telegram and in the router
  Edit `src/whyline/ideas/intent.py`, `src/whyline/ideas/actions.py`, `src/whyline/ideas/bot.py`, `src/whyline/ideas/router.py`, `src/whyline/ideas/memory.py` and their tests.
  1. A `recall` command and action (`writes=False`, approval `none`): `recall <words>` replies with up to 10 hits, each `<date or "memory"> · <text>`, or `Nothing found for "<words>".`
  2. `memory.MAX_LINES` rises to 300. `memory.for_prompt(match: str = "")` returns at most 40 lines: the lines `recall.search` matches for `match` first, then the most recently added.
  3. `router.decide` passes the message text as `match`, and adds up to 3 note hits to the prompt as data.
  Tests: `test_prompt_memory_is_capped` (300 lines stored, 40 in the prompt, matched lines first), the recall replies, and the router prompt holds the note hits inside a data block.
  Also (checked against the code on 2026-12-31; this wins over the text above):
  - The router prompt is built in `turn._route`, which passes `memory=""` today, and `router.decide` receives the finished prompt. So pass `memory.for_prompt(routed.text)` and the note hits from `turn._route` (and from `router.preview`'s caller), and leave `decide` alone. Add `turn.py` to the files this task edits.
  - `memory.for_prompt()` is also used by `assistant._prompt` and by the morning brief (`brief.py`). Both keep working with no argument, now with at most 40 lines.
  - `recall` is a keyword command answered at once like `remember`. Add it to `HELP`, to the router's allowed kinds only if a keyword can't be reached otherwise, and cut the reply to 4,096 characters.
  The names a task uses were checked on 2026-12-31. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder under pytest's `tmp_path` (real SQLite file, real files, real imports; never the network, a real provider, Telegram, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Real runs: any `whyline` command or script run by hand, by any role, sets both `HOME` and `WHYLINE_IDEAS_HOME` to a temporary folder. This plan raises the database version, and one run against the real `~/.whyline/ideas` would lock the user's installed whyline out of its own database.
  Windows: tests run there too. Set `USERPROFILE` wherever a test sets `HOME`, check file modes only when `os.name != "nt"`, and open files with `encoding="utf-8"`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

- [x] MEM-5: Notes and tidy-up in the console and CLI
  Edit `src/whyline/ideas/cli.py`, `src/whyline/console/assistant_screen.py` and their tests.
  1. CLI:
     - `whyline idea notes [YYYY-MM-DD]` prints a day (today by default). `whyline idea notes days` lists days.
     - `whyline idea recall <words>` prints hits.
     - `whyline idea tidy` runs the tidy-up now and prints the proposal. `whyline idea tidy at <HH:MM|off>` saves the time.
     - `whyline idea notes keep <days>` saves the keep period.
  2. Assistant screen: a **Notes** section with a day list, the day's lines, **Delete line**, a search box showing `recall.search` hits, the tidy-up time, **Tidy now**, and the keep period. Each saves through the function its command calls.
  Tests: CLI and console call the same functions, a bad time or a negative keep period is refused, and **Tidy now** with no notes says `Nothing to tidy today.`
  Also (checked against the code on 2026-12-31; this wins over the text above):
  - The Assistant screen's existing **Memory** section and its tests stay as they are. Deleting a note line and **Tidy now** must not block the screen: run the tidy in a worker thread with `exit_on_error=False` and show its error in the section.
  - The console also shows a stored proposal (each fact with **Keep**/**Skip**, each drop with **Drop**/**Leave**) through the same function the Telegram tap uses, so the tidy-up works without Telegram.
  The names a task uses were checked on 2026-12-31. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder under pytest's `tmp_path` (real SQLite file, real files, real imports; never the network, a real provider, Telegram, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Real runs: any `whyline` command or script run by hand, by any role, sets both `HOME` and `WHYLINE_IDEAS_HOME` to a temporary folder. This plan raises the database version, and one run against the real `~/.whyline/ideas` would lock the user's installed whyline out of its own database.
  Windows: tests run there too. Set `USERPROFILE` wherever a test sets `HOME`, check file modes only when `os.name != "nt"`, and open files with `encoding="utf-8"`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

- [x] MEM-6: Docs
  Edit `docs/assistant.md` and `README.md` only.
  Cover: what a note holds and what it never holds, where the files are, the nightly card, `recall`, the 300-line memory with 40 in a prompt, and the keep period.
  Verify with `uv run pytest -q`.
  The names a task uses were checked on 2026-12-31. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder under pytest's `tmp_path` (real SQLite file, real files, real imports; never the network, a real provider, Telegram, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Real runs: any `whyline` command or script run by hand, by any role, sets both `HOME` and `WHYLINE_IDEAS_HOME` to a temporary folder. This plan raises the database version, and one run against the real `~/.whyline/ideas` would lock the user's installed whyline out of its own database.
  Windows: tests run there too. Set `USERPROFILE` wherever a test sets `HOME`, check file modes only when `os.name != "nt"`, and open files with `encoding="utf-8"`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

## Part 2: Assistant triggers: something happens, an action follows (TRG-1..5)

Spec: `docs/superpowers/specs/2026-11-14-assistant-2-design.md`, Part 6. Read it before every task. Where this plan and the spec differ, this plan wins. In particular:
- **No public webhook server and no tunnel.** GitHub, mail and calendar are watched through the check-in gates. The only inbound door is an endpoint on `127.0.0.1` for the user's own scripts.

It needs the gates (`plans/watch-agents.plan.md`, CKN-1) and the action registry.

Why: only a Telegram message, an email or a clock can start anything. A failed CI run, a script finishing or a file landing in a folder can't.

What the user gets:
- A **trigger**: a name, a source (a gate, or "called by a script"), and one action from the registry.
- `whyline idea trigger fire <name>` and a localhost endpoint, for the user's own scripts.
- A Triggers list in the console with last fired and **Fire now**.

Rules every task keeps:
- **Console first.** Triggers are created, listed, fired and removed in the console through the same functions as `whyline idea trigger …`.
- **A trigger's action comes from `actions.REGISTRY`**, with arguments checked by `assistant.validate` when the trigger is saved. An action that writes (`do_task`, `stop`, and the `*_resume`/`*_rerun` actions) still sends its tap card. A trigger never skips an approval.
- **Text handed to a trigger is data.** It is cut to 1000 characters, passed through `ideas.guard.clean`, and given to the action as its text argument. It never picks the action, a repo, a path or a recipient.
- **The endpoint listens on 127.0.0.1 only**, needs a token, and accepts only `POST /trigger/<name>` for a name that exists. Everything else gets 404 with no detail.
- **The token** is made by whyline, kept through `whyline.credentials` (the Keychain), and never printed after it is first shown.
- **Rate limit:** a trigger fires at most once per 60 seconds, and 60 times a day. Extra calls are counted and dropped.
- **One at a time.** This plan adds the next database version to `src/whyline/ideas/store.py`. Never run it in parallel with another plan that does (waiting-on-you and the assistant plans), and run them in the order in `plans/RUN-ORDER.md`.
- **No new dependency.** The endpoint is `http.server` from the standard library.
- **Tests:** never open a real socket beyond `127.0.0.1` on an ephemeral port, never call `gh`, osascript, Telegram or a provider. Use fakes and an injected clock. Never sleep. Keep Python 3.11 compatibility.
- Edit only the files a task names, plus their tests. Each task ends with `uv run pytest -q` passing.
- **Release scope:** no version bump, tag, push or publish.

**Review focus.** Each item is pinned by the test named in its task. This list, plus each task's own tests, is the complete bar for approval. A reviewer who finds a gap outside it records `whyline handoff <task> --issue "follow-up: <gap>"` and approves, and never rejects for it.
- A request without the right token, to an unknown name, with another method or another path gets 404 and fires nothing. TRG-3, `test_endpoint_refuses_everything_else`.
- The server binds to 127.0.0.1 and never to all interfaces. TRG-3, `test_endpoint_binds_localhost_only`.
- A trigger whose action writes produces a tap card, not a run. TRG-2, `test_writing_action_still_needs_a_tap`.
- Trigger text can't change the action or its allowlisted arguments. TRG-2, `test_trigger_text_is_only_data`.
- A trigger fired twice within 60 seconds runs once. TRG-2, `test_trigger_rate_limit`.

- [x] TRG-1: Trigger definitions
  Create `src/whyline/ideas/triggers.py` and `tests/ideas/test_triggers.py`. Edit `src/whyline/ideas/store.py` (schema) and its tests.
  1. A `triggers` table as the next schema version: `name` (primary key, `^[a-z][a-z0-9-]{0,39}$`), `source` (`script` or `gate`), `gate`, `gate_args` (JSON), `every_minutes`, `action`, `args` (JSON), `chat_id`, `enabled`, `gate_state` (JSON), `last_fired`, `fired_today`, `dropped`, `created`.
  2. `triggers.save(conn, *, name, source, action, args, chat_id, gate="", gate_args=None, every_minutes=15) -> Trigger`. It validates:
     - the name
     - the action is in `actions.REGISTRY`, and its arguments pass `assistant.validate`
     - a `gate` source has a gate that passes `agents.gates.validate`, and `every_minutes` from 5 to 720
     - the chat is in `telegram_in.allowed_chats`
  3. `triggers.list_all(conn)`, `triggers.get(conn, name)`, `triggers.remove(conn, name)`, `triggers.set_enabled(conn, name, on)`.
  Tests: round trip, a bad name, an unknown action, an argument the allowlist refuses, an unknown gate, a chat that isn't allowed, and remove.
  Also (checked against the code on 2026-12-31; this wins over the text above):
  - This is `_apply_schema_12` (MEM-2 took 11).
  - **Which actions a trigger may use:** only the ones `worker.request` can run by itself: `run_agent`, `ask_repo` and `do_task`. Name them in `triggers.ACTIONS`. Every other registry action (instant ones answered inside a chat, and the `CARD_ONLY` ones bound to a card) is refused with `A trigger can't use <action>.` This narrows the plan's rule above.
  - `assistant.validate` takes a `Proposal` and an `Allowed` (`assistant.allowlist(conn)`), and `assistant._action_args` turns its fields into a request's arguments; use both.
  - `ask_repo` needs a saved question, and `run_agent` an existing personal agent.
  The names a task uses were checked on 2026-12-31. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder under pytest's `tmp_path` (real SQLite file, real files, real imports; never the network, a real provider, Telegram, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Real runs: any `whyline` command or script run by hand, by any role, sets both `HOME` and `WHYLINE_IDEAS_HOME` to a temporary folder. This plan raises the database version, and one run against the real `~/.whyline/ideas` would lock the user's installed whyline out of its own database.
  Windows: tests run there too. Set `USERPROFILE` wherever a test sets `HOME`, check file modes only when `os.name != "nt"`, and open files with `encoding="utf-8"`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

- [x] TRG-2: Firing a trigger
  Edit `src/whyline/ideas/triggers.py`, `src/whyline/ideas/worker.py` and their tests.
  1. `triggers.fire(conn, name, *, text="", by: str, now) -> Fired`. `Fired` has `state` (`run`, `waiting_tap`, `dropped`, `refused`) and `detail`.
     - An unknown or disabled trigger is `refused`.
     - Within 60 seconds of `last_fired`, or past 60 fires today, it is `dropped` and the counter rises.
     - Otherwise it creates a request through `requests.create` with `proposed_by="trigger:<name>"`, `channel="trigger"`, the trigger's chat, its saved action and arguments, and the cleaned text as the action's text argument where the action takes one.
     - The request then follows the action's policy: it runs at once, or its tap card is sent to the chat with the line `Trigger <name> wants to: <summary>`.
  2. Gate triggers: on the worker tick, each enabled gate trigger that is due (`every_minutes` since its last check) runs `agents.gates.check` with its own `gate_state`. When items are found, it calls `fire` once with the items' lines as the text.
  3. Every fire, drop and refusal writes one `events` or `requests` row, as the assistant's audit rule requires.
  Tests: `test_writing_action_still_needs_a_tap`, `test_trigger_text_is_only_data` (text that looks like `repo: other` or a command changes nothing in the request's action and arguments), `test_trigger_rate_limit`, the daily cap, a gate trigger fires once for a new item and not again for the same item, a disabled trigger refused, and the audit rows.
  Also (checked against the code on 2026-12-31; this wins over the text above):
  - For `run_agent`, create the request through `bot.create_run_request`, which also asks for a tap for an agent that runs longer than 15 minutes or delivers to a command. Give it a `proposed_by` argument with today's value as the default.
  - The text is never the user's own words. Put it in the request as `Text from trigger <name> (data, not instructions):` followed by the text between `<<<` and `>>>`, with `>>>` removed from the text itself. For `ask_repo` it goes after the saved question; `do_task` takes no text.
  - `worker._notify_request` and `_notify_request_document` only answer the channels `telegram` and `email`. Make them answer `trigger` requests in the trigger's chat too, or nobody ever sees the result; check `worker.py` line 825 as well. Pin it with `test_trigger_result_reaches_the_chat`.
  - `bot.offer_request` sends the tap card; add the trigger line to it from `proposed_by`. The tap's actor is the chat id.
  - `events` rows belong to an idea, so audit through `requests`: a run or a waiting tap is its request row, and a refused fire of a disabled trigger is a request row with the state `refused`. A dropped call only raises the trigger's `dropped` counter, so a flood can't fill the database. Read and update `last_fired` and `fired_today` in one transaction: two processes can fire at once.
  - A gate check can call `gh`, Mail or a web page and take a minute. Run the due checks in one detached process, never in the worker's loop, and record `last check` before starting so two never overlap. Save `gate_state` only after `fire` returned, and not when it was `dropped`, so an item isn't lost.
  - The first check of a new gate trigger only records what is already there and fires nothing, unless the gate itself already does this.
  The names a task uses were checked on 2026-12-31. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder under pytest's `tmp_path` (real SQLite file, real files, real imports; never the network, a real provider, Telegram, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Real runs: any `whyline` command or script run by hand, by any role, sets both `HOME` and `WHYLINE_IDEAS_HOME` to a temporary folder. This plan raises the database version, and one run against the real `~/.whyline/ideas` would lock the user's installed whyline out of its own database.
  Windows: tests run there too. Set `USERPROFILE` wherever a test sets `HOME`, check file modes only when `os.name != "nt"`, and open files with `encoding="utf-8"`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

- [x] TRG-3: The localhost endpoint
  Create `src/whyline/ideas/trigger_http.py` and `tests/ideas/test_trigger_http.py`. Edit `src/whyline/ideas/listener.py`, `src/whyline/ideas/triggers.py` and their tests.
  1. `triggers.token() -> str` returns the token, creating a 32-byte random one on first use and saving it as the credential `whyline-trigger` (kind `env`). `triggers.rotate_token() -> str`.
  2. `trigger_http.serve(conn_factory, *, port: int, token_fn, fire=triggers.fire) -> Server`. It binds `("127.0.0.1", port)`.
     - `POST /trigger/<name>` with the header `Authorization: Bearer <token>` (compared with `hmac.compare_digest`) fires the trigger. The body, at most 4 KB of UTF-8 text, is the trigger text. It answers 200 with `{"state": "<state>"}`.
     - Any other method, path, missing or wrong token, unknown name, or larger body answers 404 with an empty body.
     - Nothing from the request is logged except the trigger name and the state.
  3. The listener (`ideas/listener.py`) starts the endpoint when kv `trigger_port` is set (1024 to 65535, unset by default, so the endpoint is off until the user turns it on). A port that is in use is recorded for the doctor and never stops the listener.
  Tests: `test_endpoint_refuses_everything_else`, `test_endpoint_binds_localhost_only`, a good call fires and returns the state, a 5 KB body refused, the token created once and stable, `rotate_token` invalidates the old one, and a busy port leaves the listener running.
  Also (checked against the code on 2026-12-31; this wins over the text above):
  - Start the server in `listener.run` in its own daemon thread, before `worker.run_once(forever=True)`, and shut it down in a `finally`. Each request opens and closes its own database connection: SQLite connections can't be shared between threads.
  - `credentials.value` reads the Keychain by running a command. Read the token once per start and again after a failed match at most every 10 seconds, so wrong tokens can't start a process each time, while a rotated token still takes effect.
  - Also refuse: a missing or bad `Content-Length`, chunked bodies, and any request with an `Origin` header (a web page in the user's browser can reach 127.0.0.1). Set a 5-second socket timeout. Tests use port 0, so allow it as an argument though the setting doesn't.
  The names a task uses were checked on 2026-12-31. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder under pytest's `tmp_path` (real SQLite file, real files, real imports; never the network, a real provider, Telegram, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Real runs: any `whyline` command or script run by hand, by any role, sets both `HOME` and `WHYLINE_IDEAS_HOME` to a temporary folder. This plan raises the database version, and one run against the real `~/.whyline/ideas` would lock the user's installed whyline out of its own database.
  Windows: tests run there too. Set `USERPROFILE` wherever a test sets `HOME`, check file modes only when `os.name != "nt"`, and open files with `encoding="utf-8"`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

- [x] TRG-4: Triggers in the console and CLI
  Edit `src/whyline/ideas/cli.py`, `src/whyline/console/assistant_screen.py`, the assistant doctor in `ideas/cli.py`, and their tests.
  1. CLI:
     - `whyline idea trigger add <name> --action <action> [--arg key=value …] [--gate <gate> --gate-arg key=value … --every <minutes>]`
     - `whyline idea trigger list` (name, source, action, last fired, fired today, dropped)
     - `whyline idea trigger fire <name> [--text <text>]`
     - `whyline idea trigger on|off <name>`, `whyline idea trigger remove <name>`
     - `whyline idea trigger endpoint on <port> | off | token | rotate`. `token` prints the token once, with a ready `curl` line for `127.0.0.1`.
  2. Assistant screen: a **Triggers** section with the list, **New trigger** (name, source, gate and its arguments, action and its arguments), **Fire now**, **On/Off**, **Remove**, and an **Endpoint** line with the port, **Turn on/off**, **Show token** and **New token**. Each calls the same function as its command.
  3. Doctor: `Triggers: <n> on; endpoint 127.0.0.1:<port>` or `endpoint off`, and `endpoint port <port> is in use` when it failed to bind.
  Tests: CLI and console call the same functions, **Fire now** goes through `triggers.fire` with `by="console"`, a bad port refused, and the doctor lines.
  Also (checked against the code on 2026-12-31; this wins over the text above):
  - `endpoint token` and **Show token** make the token on first use and show it; later they say it already exists and offer a new one, because the rule is that it is shown once.
  - The `curl` line shows the header with the token in place, so it is printed only at that moment.
  The names a task uses were checked on 2026-12-31. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder under pytest's `tmp_path` (real SQLite file, real files, real imports; never the network, a real provider, Telegram, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Real runs: any `whyline` command or script run by hand, by any role, sets both `HOME` and `WHYLINE_IDEAS_HOME` to a temporary folder. This plan raises the database version, and one run against the real `~/.whyline/ideas` would lock the user's installed whyline out of its own database.
  Windows: tests run there too. Set `USERPROFILE` wherever a test sets `HOME`, check file modes only when `os.name != "nt"`, and open files with `encoding="utf-8"`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Codex's sandbox: three tests in `tests/console/test_awake.py` fail there only because it denies `ps`. They pass outside it (checked 2027-01-01). Note them under `--risk` and decide on the rest; never hand off `blocked` or `rejected` because of them.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.

- [x] TRG-5: Docs
  Edit `docs/assistant.md` and `README.md` only.
  Cover: what a trigger is, gate triggers with an example (CI failed on main → the Why card), firing from a script with the CLI and with `curl` on `127.0.0.1`, the token and rotating it, the rate limit, that writing actions still ask for a tap, and why there is no public webhook.
  Verify with `uv run pytest -q`.
  Also (checked against the code on 2026-12-31; this wins over the text above):
  - The gate example is: CI failed on main → ask the repository why (`ask_repo`), not the Why card, which only a waiting card can open. Say which three actions a trigger can use and that the text is passed as data.
  The names a task uses were checked on 2026-12-31. Where the code and this text still differ, use what the code has, keep the behaviour asked for, and note the difference in the handoff.
  Tester: besides the tests, run what this task built once for real in a temporary folder under pytest's `tmp_path` (real SQLite file, real files, real imports; never the network, a real provider, Telegram, this repository's own settings, or `~/.whyline`). Report a name that doesn't exist or a crash as `failed`.
  Real runs: any `whyline` command or script run by hand, by any role, sets both `HOME` and `WHYLINE_IDEAS_HOME` to a temporary folder. This plan raises the database version, and one run against the real `~/.whyline/ideas` would lock the user's installed whyline out of its own database.
  Windows: tests run there too. Set `USERPROFILE` wherever a test sets `HOME`, check file modes only when `os.name != "nt"`, and open files with `encoding="utf-8"`.
  Full suite: a single `uv run pytest -q` takes over 30 minutes and is cut off by a 10-minute command limit. Run these nine parts instead. In Claude Code, start two parts in one message, each as its own Bash call with `run_in_background: true` and a 600000 ms timeout, wait for both completion notices, read each result, then start the next two, and so on. Never run more than two at once: this Mac has 8 GB of memory and four at once made every part hit the limit. Other agents run the parts one at a time in the foreground. Never hand off or end your turn before all nine have finished. A part stopped at the limit is not a failure and not a reason to report `blocked`: rerun it on its own, split by file if it is stopped again. Together they are the full suite, so don't also run it whole: `uv run pytest -q tests/console/test_tui*.py`; `uv run pytest -q tests/console/test_[a-c]*.py`; `uv run pytest -q tests/console/test_[d-o]*.py`; `uv run pytest -q tests/console/test_[pq]*.py tests/console/test_ra*.py tests/console/test_rec*.py`; `uv run pytest -q tests/console/test_rela*.py`; `uv run pytest -q tests/console/test_rel[b-z]*.py`; `uv run pytest -q tests/console/test_re[m-z]*.py tests/console/test_r[i-z]*.py tests/console/test_s*.py tests/console/test_t[a-t]*.py tests/console/test_[u-z]*.py`; `uv run pytest -q tests/agents tests/connector tests/ideas tests/jobs tests/queue tests/raaid tests/relaychat`; `uv run pytest -q tests/release tests/research tests/sdlc tests/security tests/tools tests/workflows tests/test_*.py`.
  Codex's sandbox: three tests in `tests/console/test_awake.py` fail there only because it denies `ps`. They pass outside it (checked 2027-01-01). Note them under `--risk` and decide on the rest; never hand off `blocked` or `rejected` because of them.
  Reviewer's outcome: hand off with the status `approved` or `rejected`. Never use `changes-requested`: the relay doesn't know it and stops.
