<!-- whyline-plan v1 | source: hand | drafted-by: claude | created: 2026-12-25T10:00:00+05:30 -->
# Release hardening: security earlier, a safer release, and a trusted supply chain

Runs after `plans/sdlc-owner-evidence.plan.md`, and before `plans/agent-builder.plan.md`.

This file is the plan Relay runs. Each task is one `- [ ] ID: title` item. Detail lines stay indented. Do not add another checkbox line anywhere in this file. Do not implement from this plan until Relay starts the task.

This plan joins `security-earlier`, `release-safety` and `release-supply-chain` (merged on 2026-12-25) so they run in one relay and ship in one release. The tasks and their ids are unchanged.

There is no publish task. When the relay finishes, press **Release** once for the whole plan.

How to read this plan:
- **A task belongs to the part it is listed under,** and keeps that part's rules. Another part's rules and review focus do not apply to it.
- **A reviewer's bar is the task's own tests plus its own part's review focus list, when it has one.** A gap outside the bar is recorded with `whyline handoff <task> --issue "follow-up: <gap>"` and the task is approved, never rejected for it.
- **Where a part says "this plan", it means that part.** "Part N" of a spec means the spec's own part.

## Part 1: Security earlier: the commit hook by default, a code check, a quicker audit and licences (SEA-1..6)

Spec: `docs/superpowers/specs/2026-11-15-release-hardening-design.md`, Part 2. Read it before every task. Where this plan and the spec differ, this plan wins. In particular:
- **Bandit and Semgrep are not wired in here.** The built-in rules come first. Using those tools when installed is a follow-up.
- **The code check covers Python only.**

Why: `pre_commit` is off by default and the relay commits every task, so a secret committed mid-plan is in git history before the release scan sees it. The agent audit is off by default, and nothing looks at the code for risky patterns. A new dependency's licence is never shown.

What the user gets:
- The secret check runs on every commit for new set-ups, and Release → Set up offers it where it is off.
- When the hook stops a relay's commit, the console says what was found and offers to allow it, open the file, or ask an agent to remove it.
- A built-in check for risky Python patterns, as a warning by default.
- The agent audit on changed files only, as a warning by default.
- New dependencies listed with their licence, and flagged licences warned about.

Rules every task keeps:
- **Console first.** Every setting and action has a console counterpart saving through the same function as its CLI command.
- **Existing repositories keep their settings.** A repository whose config already has a `[security]` table is not changed by an upgrade. New defaults apply only to a config written for the first time.
- **Every finding can be allowed** with a reason, through the existing allowlist (`.whyline/security-allow.toml`), and every level can be set to `warn` or `off`.
- **No secret's value** in a finding, a log, a dialog or a prompt.
- **The hook stays fast:** the staged scan only, no network, no code check and no audit in the hook.
- **Code under test is data.** The code check parses files with `ast` and never imports or runs them.
- **No new dependency.**
- **Tests:** never invoke a real provider or the network. Use temporary repositories and fakes. Keep Python 3.11 compatibility.
- Edit only the files a task names, plus their tests. Each task ends with `uv run pytest -q` passing.
- **Release scope:** no version bump, tag, push or publish.

**Review focus.** Each item is pinned by the test named in its task. This list, plus each task's own tests, is the complete bar for approval. A reviewer who finds a gap outside it records `whyline handoff <task> --issue "follow-up: <gap>"` and approves, and never rejects for it.
- An existing config's security settings are unchanged after upgrade. SEA-1, `test_existing_settings_are_kept`.
- A hook installed by something else is never overwritten. SEA-1, `test_foreign_hook_is_left_alone`.
- A risky pattern inside a comment or a string is not flagged, and a file that doesn't parse is reported, not crashed on. SEA-3, `test_code_check_reads_syntax_not_text`.
- The changed-files audit never sends more than 60 files, and never a file outside the repository. SEA-4, `test_changed_audit_is_bounded`.
- A dependency whose licence can't be read is `unknown`, never treated as fine. SEA-5, `test_unknown_licence_is_flagged`.

- [ ] SEA-1: The commit hook on by default, and offered in Set up
  Edit `src/whyline/security/settings.py`, `src/whyline/security/hook.py`, `src/whyline/release/config.py`, `src/whyline/console/release_screens.py`, `src/whyline/security/cli.py` and their tests only.
  1. When a release config is written for the first time for a repository (no `[security]` table yet), `pre_commit` is True and the hook is installed (`hook.set_installed`). A config that already has the table is read as it is.
  2. A hook that exists and isn't whyline's (`hook.foreign`) is never replaced. Set up then shows `Another pre-commit hook is installed. Add this line to it: whyline security scan --staged --hook` with **Copy**.
  3. Release → Set up shows, where the hook is off: `Secrets are only checked at release. Check every commit?` with **Turn on**. The Ready check lists it as a ready item that warns and never blocks.
  4. The hook script gains a second line so a missing `whyline` never blocks a commit: when the command is not found, it prints `whyline isn't on PATH; the secret check was skipped` and exits 0.
  Tests: `test_existing_settings_are_kept`, `test_foreign_hook_is_left_alone`, a first config turning it on, the Set up line and its button, the Ready item, and the hook script's missing-command line.

- [ ] SEA-2: When the hook stops a relay's commit
  Edit `src/whyline/console/recovery.py`, `src/whyline/security/hook.py`, `src/whyline/security/scan.py` and their tests only.
  1. `hook.STOP_LINE` stays the marker. `scan` writes the staged scan's findings (rule, file, line, fingerprint; no value) to `.git/whyline-security-last.json` when run with `--hook`.
  2. `recovery` gets a problem `hook-stopped`: detected when a paused relay's reason or log tail contains `hook.STOP_LINE`. Its summary is `The secret check stopped the commit: <rule> in <file>:<line>` (the first finding, and `and <n> more`).
  3. Its options:
     - **Allow this**: asks for a reason, adds the allowlist entries for the listed fingerprints, and resumes the relay
     - **Open the file**: opens it at the line in the Files pane
     - **Ask an agent to remove it**: the existing Ask agent option, with the finding (no value) as its context
     - **Cancel**
  4. Allow is refused for a rule the allowlist can't cover (a denied file such as `.env`), with the reason.
  Tests: detection from a pause reason and from a log tail, the summary with one and with several findings, Allow writing the entries with the reason and resuming, the refused case, and no value anywhere in the problem text.

- [ ] SEA-3: A built-in code check
  Create `src/whyline/security/code.py` and `tests/security/test_code.py`. Edit `src/whyline/security/settings.py`, `src/whyline/security/scan.py`, `src/whyline/security/findings.py` and their tests.
  1. `code.check(root, files: list[str] | None = None, *, skip_paths=…) -> list[Finding]` parses each tracked `.py` file with `ast` (all tracked files when `files` is None; tests under `tests/` and paths in `skip_paths` are skipped). Rules, each with an id, a severity and a one-line fix:
     - `shell-true` (high): `subprocess.*` or `os.system`/`os.popen` with `shell=True` or a string command that isn't a literal
     - `eval-exec` (high): `eval` or `exec` on anything but a literal
     - `unsafe-load` (high): `pickle.load(s)`, `marshal.load(s)` on non-literals, `yaml.load` without a `Loader` that is a safe loader
     - `no-verify` (high): `verify=False` in a call, or `ssl._create_unverified_context`
     - `sql-format` (medium): `.execute(` whose first argument is an f-string, a `%` format or a `+` concatenation with a non-literal
     - `weak-hash` (medium): `hashlib.md5`/`sha1` in a function or assignment whose name contains `password`, `token`, `secret` or `sign`
     - `mktemp` (medium): `tempfile.mktemp`
     - `bind-all` (low): a string literal `0.0.0.0` passed as a host or bind argument
     - `assert-auth` (low): an `assert` whose test names `user`, `admin`, `auth` or `permission`
  2. A file that doesn't parse gives one low finding `unparsed` with the syntax error's line, and the check goes on. A file over 1 MB is skipped with a note.
  3. A line ending `# whyline: allow <rule-id> <reason>` is not reported.
  4. `SecuritySettings.code: str = "warn"` with the choices `block-high`, `warn`, `off`. `scan.run` runs the check for the release scope (files changed since the last tag, or all when there is no tag) and gates on it like the others. Findings use a fingerprint of rule, file and the normalised source line, so they survive line-number changes and can be allowed in the allowlist.
  Tests: `test_code_check_reads_syntax_not_text` (each pattern inside a comment, a docstring and a string is not flagged; a syntax error gives `unparsed`), each rule firing and its safe twin not firing, the inline allow, the allowlist, the three levels in the gate, and tests and skip paths left out.

- [ ] SEA-4: The audit on changed files
  Edit `src/whyline/security/audit.py`, `src/whyline/security/scan.py`, `src/whyline/security/settings.py`, `src/whyline/security/cli.py`, `src/whyline/console/security_screens.py` and their tests only.
  1. `SecuritySettings.audit_scope: str = "changed"` (`changed` or `full`). For a config written for the first time, `audit` is `warn`. An existing config keeps its value.
  2. `audit.changed_files(root, since_ref, *, run) -> list[str]`: tracked files changed since the ref, existing, inside the repository, not in `skip_paths`, text files only, ordered by the size of their diff, at most 60. With no ref (first release), the scope falls back to `full`.
  3. `audit.build_prompt` takes the list and tells the agent to review those files and what they call, using the same method files and report schema. The run record stores the scope and the file list.
  4. With `changed` and no changed code files, the audit is skipped with `No code changed since <ref>`.
  5. Console: the Security screen's audit section gets **Scope** (Changed files / Everything) and **Audit everything now**. CLI: `whyline security audit [--full]`, and `whyline security settings audit-scope changed|full`.
  Tests: `test_changed_audit_is_bounded` (200 changed files give 60; a symlink pointing outside and a deleted file are left out), the ordering, the first-release fallback, the skip line, the settings round trip, and console and CLI calling one function.

- [ ] SEA-5: Licences of dependencies
  Create `src/whyline/security/licences.py` and `tests/security/test_licences.py`. Edit `src/whyline/security/settings.py`, `src/whyline/security/scan.py`, `src/whyline/release/ready.py`, `src/whyline/console/security_screens.py`, `src/whyline/security/cli.py` and their tests.
  1. `licences.read(root, deps: list[Dependency], *, metadata=…) -> dict[str, str]` (package → licence): for PyPI packages from installed metadata in the project's environment (`License-Expression`, else `License`, else the `License ::` classifiers), for npm from `package-lock.json`'s `license` fields. Anything unreadable is `unknown`. Values are normalised to short ids (`MIT`, `Apache-2.0`, `GPL-3.0`…) for the common spellings.
  2. `SecuritySettings.licences: str = "warn"` (`warn` or `off`) and `flag_licences: tuple[str, ...]` (default `GPL`, `AGPL`, `LGPL`, `SSPL`, `unknown`; a prefix match).
  3. `licences.new_since(root, ref, *, run) -> list[Dependency]`: dependencies in the lockfile now that were not in it at the ref.
  4. The scan adds a finding per flagged licence (severity low, never blocking). The Ready check lists `New dependencies since <tag>: <name> (<licence>), …` as an informational item.
  5. Console: the Security screen lists dependencies with a flagged licence and the setting. CLI: `whyline security licences [--all]`.
  Tests: `test_unknown_licence_is_flagged`, each metadata source, the normalised spellings, the prefix match, new dependencies since a ref, and the Ready item.

- [ ] SEA-6: Docs
  Edit `docs/security.md` (or the page that documents the security check), `docs/release.md` and `README.md` only.
  Cover: the commit hook and how to turn it off, what happens when it stops a relay, the code check's rules and the inline allow, the audit scope, the licence check, and that existing repositories keep their settings.
  Verify with `uv run pytest -q`.

## Part 2: Release safety: a record of each release, Rehearse, and Release went wrong (SAF-1..6)

Spec: `docs/superpowers/specs/2026-11-15-release-hardening-design.md`, Part 3. Read it before every task. Where this plan and the spec differ, this plan wins. In particular:
- **Rehearse does not build Docker images or run publish targets' own builds** other than the Python and npm package builds the contents check already does.
- **Recover handles GitHub and PyPI fully, and npm's deprecate.** Docker and Homebrew show written steps only.

Why: there is no way to see what a release will do before it does it, nothing helps after a bad version is published, and nothing records who confirmed what in a release.

What the user gets:
- **Rehearse**: everything a release would do up to the first step that can't be undone, in a throwaway copy, with a summary of what would be pushed, tagged and published.
- **Release went wrong**: warn users on the GitHub release, a guided yank on PyPI, and a patch release started for the fix.
- A record file for every release.

Rules every task keeps:
- **Console first.** Every action is in the Release screen through the same functions as `whyline release …`.
- **Rehearse changes nothing** in the user's checkout, its branches, its tags, its release state or any remote. It works in a temporary worktree that is removed afterwards.
- **Recover never deletes.** No tag is removed, no release is deleted, and no history is rewritten. Each of its actions asks first, in every mode.
- **Outward actions use the release's `run`** with argv lists, its timeouts and RCR's retries.
- **No secret's value** in a record, a summary or a log.
- **No new dependency.**
- **Tests:** never call a real `gh`, PyPI, npm or a remote. Use fakes and temporary repositories. Keep Python 3.11 compatibility.
- Edit only the files a task names, plus their tests. Each task ends with `uv run pytest -q` passing.
- **Release scope:** no version bump, tag, push or publish.

**Review focus.** Each item is pinned by the test named in its task. This list, plus each task's own tests, is the complete bar for approval. A reviewer who finds a gap outside it records `whyline handoff <task> --issue "follow-up: <gap>"` and approves, and never rejects for it.
- After a rehearsal the checkout, refs, tags and release state are byte-for-byte what they were. SAF-2, `test_rehearse_leaves_no_trace`.
- A rehearsal never runs a step marked irreversible. SAF-2, `test_rehearse_stops_before_irreversible`.
- Recover makes no delete call of any kind. SAF-4, `test_recover_never_deletes`.
- Each Recover action runs only after its own confirm. SAF-4, `test_recover_actions_ask_first`.
- The release record holds no secret and no home path. SAF-1, `test_record_is_clean`.

- [ ] SAF-1: A record of each release
  Create `src/whyline/release/record.py` and `tests/release/test_record.py`. Edit `src/whyline/release/engine.py`, `src/whyline/release/plan.py` and their tests.
  1. `record.path(root, cfg, version) -> Path`: beside the notes, `docs/releases/v<version>.json` (the notes path with `.json`).
  2. `Record`: `version`, `commit`, `branch`, `started`, `finished`, `mode`, `steps` (id, title, state, started, finished, confirmed_by where a confirm was asked: `console`, `terminal`, `telegram` or `auto`), `checks` (command, exit code, seconds), `security` (counts per kind and level, and the allowed count; no finding text), `notes` (the `Checked.summary` when available), `artifacts` (file name, size, sha256), `targets` (name, state, url), `ci` (workflow, run id, url, attempts).
  3. `record.start`, `record.step`, `record.finish` update `.git/whyline-release/record.json` as the release runs. The `after` step writes the final file to `record.path` and commits it with the message `chore: record release v<version>` only when the release config has `record = true` (new field `ReleaseConfig.record: bool = True`). It is pushed with the next release, never by itself.
  4. Every string written passes `security.secrets.scan_text` redaction, and home paths are replaced by `~`.
  5. `record.load(root, cfg, version) -> Record | None`, and `record.versions(root, cfg) -> list[str]`, newest first.
  Tests: `test_record_is_clean`, a full run's record, a resumed run keeping earlier steps, the confirm source per mode, artifacts hashed, `record = false` writing nothing, and `versions`.

- [ ] SAF-2: Rehearse
  Create `src/whyline/release/rehearse.py` and `tests/release/test_rehearse.py`. Edit `src/whyline/release/engine.py` and its tests.
  1. `rehearse.run(root, cfg, version, *, run, fetch, ask_agent, on_progress=None, cancel_event=None) -> Rehearsal`.
     - It makes a worktree of HEAD in a temporary folder (`git worktree add --detach`), and removes it at the end, on an error and on cancel (`git worktree remove --force`, then `git worktree prune`).
     - It builds the release plan for that worktree and runs its steps in order, stopping before the first step whose `irreversible` is True. Steps that only make sense after it are not run.
     - The release state file is not written: the engine gets a `rehearsal=True` flag that keeps state in memory.
     - The notes step uses the real notes path inside the worktree. The checks and the security scan run there.
  2. `Rehearsal`: `ok`, `stopped_at` (the first irreversible step's title), `failed` (step title and reason, when a step failed), `version`, `commits` (subjects), `notes` (the text and the summary), `checks`, `security` (counts), `artifacts` (name, size, file count), `would` (plain lines: `Push 14 commits to origin/main`, `Tag v0.3.74`, `Create the GitHub release`, `Publish to PyPI`).
  3. A rehearsal is refused while a release is running in the checkout (`State.running` with a live pid).
  Tests: `test_rehearse_leaves_no_trace` (compare `git status --porcelain`, `git for-each-ref`, the worktree list and the state file before and after, on success, failure and cancel), `test_rehearse_stops_before_irreversible`, a failing check reported as `failed`, the `would` lines for Direct flow, and the refusal during a release.

- [ ] SAF-3: Rehearse in the console and CLI
  Edit `src/whyline/console/release_screens.py`, `src/whyline/console/tui.py`, `src/whyline/release/cli.py` and their tests only.
  1. A **Rehearse** button beside Release (and in the release start dialog). It shows progress like a release does, then a result window: the `would` lines first, then version, commits, notes with their summary, checks, security counts and artifacts, with **Release now** (starts the real release with the same version) and **Close**. A failure shows the step and reason with **Close**.
  2. CLI: `whyline release run --rehearse [--version X]` prints the same result and exits 0 when ok, 1 when a step failed.
  3. All result text is shown with `markup=False`.
  Tests: the button calling `rehearse.run`, the result window's sections, **Release now** passing the version, the failure view, and the CLI exit codes.

- [ ] SAF-4: Release went wrong
  Create `src/whyline/release/recover.py` and `tests/release/test_recover.py`. Edit `src/whyline/release/targets/pypi.py`, `src/whyline/release/targets/npm.py` and their tests.
  1. `recover.status(root, cfg, version, *, run, get) -> Status`: whether the GitHub release exists, is marked pre-release and already has a notice; whether PyPI shows the version and whether it is yanked (the version JSON's `yanked` field); the same for npm (`npm view <pkg>@<version> deprecated`).
  2. `recover.warn(root, version, reason, *, prerelease: bool, run) -> str`: prepends `> **Do not use this version.** <reason>` to the GitHub release's notes with `gh release edit --notes-file`, and sets `--prerelease` when asked. It never calls `gh release delete`. Running it twice replaces the notice, never stacks it.
  3. `recover.yank_steps(name, version, reason) -> Steps` for PyPI: the manage URL `https://pypi.org/manage/project/<name>/release/<version>/`, and the exact steps in words (Options → Yank, type the reason). `recover.wait_yanked(name, version, *, get, sleep, minutes=10) -> bool` polls the JSON API.
  4. `recover.deprecate_npm(name, version, reason, *, run) -> str`: `npm deprecate <name>@<version> <reason>`.
  5. `recover.patch_base(root, version, *, run) -> PatchBase`: the previous release tag, and whether the current branch contains the bad tag. It only reports. Starting the patch release is the normal Release with its version set to the next patch and a first notes line `Fixes a problem in v<version>: <reason>` passed as a hint to the notes writer.
  6. Each action writes a `whyline note` (`--role release`) and appends to the release record's `recovery` list.
  Tests: `test_recover_never_deletes` (search the recorded argv for `delete`, `-d`, `--delete`, `push --force`, `tag -d`), the notice replaced not stacked, the yank steps' URL, `wait_yanked` true and timing out, npm's argv, `patch_base`, and the note and record entries.

- [ ] SAF-5: Release went wrong in the console and CLI
  Edit `src/whyline/console/release_screens.py`, `src/whyline/release/cli.py` and their tests only.
  1. The Release screen lists recent releases from `record.versions` (and tags when there is no record), each with **Release went wrong…**. It opens a window showing `recover.status` and three actions, each with its own confirm:
     - **Warn users**: a reason box and a **Mark as pre-release** checkbox
     - **Yank from PyPI**: the steps, **Open the page**, then `Waiting for PyPI to show it as yanked…` and the result. For npm, **Deprecate on npm**. For Docker and Homebrew, the written steps.
     - **Ship a fix**: shows `patch_base`, then **Start patch release v<next>**
  2. CLI: `whyline release recover <version>` prints the status. `--warn "<reason>" [--prerelease]`, `--yank "<reason>"` (prints the steps and waits), `--deprecate "<reason>"` and `--patch` each ask `[y/N]` unless `--yes`.
  Tests: `test_recover_actions_ask_first` (console and CLI), each action calling its function, a version with no GitHub release showing only what applies, and the patch release started with the next version and the hint.

- [ ] SAF-6: Docs
  Edit `docs/release.md` and `README.md` only.
  Cover: the release record and turning it off, Rehearse and what it does and doesn't run, Release went wrong and its three actions, why nothing is deleted, and what yanking means for people who already installed the version.
  Verify with `uv run pytest -q`.

## Part 3: Release supply chain: pinned actions, least permission, proof of origin, more checks and project files (SUP-1..6)

Spec: `docs/superpowers/specs/2026-11-15-release-hardening-design.md`, Part 4. Read it before every task. Where this plan and the spec differ, this plan wins. In particular:
- **The SBOM is built by whyline from the lockfile** it already reads, in CycloneDX JSON, with no external tool.
- **Attestations are turned on in the workflow template** whyline writes. An existing hand-edited workflow gets the change as a shown diff the user accepts, never silently.

Why: the workflows use actions by tag (`actions/checkout@v4`), which can be moved. Test jobs run with the default token permissions. Nothing keeps the actions current. The published files carry no proof of where they were built. Only tests gate a release, and the repository has no `SECURITY.md` or `CHANGELOG.md`.

What the user gets:
- Release → Set up shows what is unpinned or over-permissioned in the workflows, with a diff and one button to fix each.
- A Dependabot file offered for the actions and the package ecosystem.
- Published files with attestations, and an SBOM on the GitHub release.
- Lint and type checks suggested from what the repository already has.
- `SECURITY.md` offered, and `CHANGELOG.md` built from the release notes.

Rules every task keeps:
- **Console first.** Every action is in Release → Set up through the same functions as `whyline release setup …`.
- **Nothing in the user's repository is rewritten without a shown diff and a yes.** This holds in every mode, and for whyline's own repository too.
- **Workflow files are edited as text, line by line.** Comments, order and formatting outside the changed lines are kept byte for byte. No YAML library rewrites a file.
- **Network calls go through the release's `run`** (`gh api`) with its timeouts and retries. Offline, a status says `couldn't check` and nothing is changed.
- **No new dependency.**
- **Tests:** never call a real `gh` or the network. Use fixture workflow files and fakes. Keep Python 3.11 compatibility.
- Edit only the files a task names, plus their tests. Each task ends with `uv run pytest -q` passing.
- **Release scope:** no version bump, tag, push or publish.

**Review focus.** Each item is pinned by the test named in its task. This list, plus each task's own tests, is the complete bar for approval. A reviewer who finds a gap outside it records `whyline handoff <task> --issue "follow-up: <gap>"` and approves, and never rejects for it.
- Pinning changes only the `uses:` lines it names, and every other byte of the file is unchanged. SUP-1, `test_pin_touches_only_uses_lines`.
- A tag that can't be resolved is left as it is and reported, never guessed. SUP-1, `test_unresolved_tag_is_left`.
- No file is written before the user accepted its diff. SUP-2, `test_nothing_written_before_yes`.
- A suggested check that fails today is added as a warning, not a blocker. SUP-4, `test_failing_suggestion_is_warn`.
- The SBOM lists every dependency in the lockfile once, with its version. SUP-3, `test_sbom_matches_lockfile`.

- [ ] SUP-1: Find and pin unpinned actions
  Create `src/whyline/release/pins.py` and `tests/release/test_pins.py` only.
  1. `pins.scan(root) -> list[Use]` over `.github/workflows/*.yml` and `*.yaml`: each `uses: owner/repo[/path]@ref` line with its file, line number, action, ref and whether the ref is a full 40-character commit sha. Local actions (`./…`) and Docker references (`docker://…`) are listed as not applicable.
  2. `pins.resolve(action, ref, *, run) -> str | None`: the commit sha the tag or branch points at, from `gh api repos/<owner>/<repo>/commits/<ref> --jq .sha`. None on any failure.
  3. `pins.plan(root, *, run) -> list[Change]`: for each unpinned use, the new line `uses: owner/repo@<sha> # <ref>`, keeping the line's indentation, its `- ` prefix and any trailing comment's text after the ref.
  4. `pins.diff(root, changes) -> str` (a unified diff) and `pins.apply(root, changes)`, which rewrites only those lines and checks afterwards that every other line is unchanged, restoring the file if not.
  Tests: `test_pin_touches_only_uses_lines` (a fixture with comments, anchors, odd spacing and CRLF line ends), `test_unresolved_tag_is_left`, an already pinned line left alone, local and Docker uses skipped, a `uses:` inside a string or comment not touched, and the restore on a mismatch.

- [ ] SUP-2: Permissions, Dependabot, and Set up
  Edit `src/whyline/release/pins.py`, `src/whyline/release/workflows.py`, `src/whyline/release/cli.py`, `src/whyline/console/release_screens.py` and their tests only.
  1. `pins.permissions(root) -> list[Finding]`: workflows with no top-level `permissions:` key. `pins.add_permissions(root, file) -> Change` inserts `permissions:\n  contents: read\n` before the top-level `jobs:` line. A workflow whose jobs all set their own `permissions` is reported as fine.
  2. `workflows.dependabot_text(root) -> str`: a `.github/dependabot.yml` with `github-actions` weekly, plus `pip` or `uv` when there is a `pyproject.toml`, and `npm` when there is a `package.json`. When the file exists, only the missing ecosystems are offered, as an appended block.
  3. Release → Set up gets a **Workflows** section with one line per finding and a button: `3 actions are not pinned` → **Pin…**, `ci.yml has no permissions set` → **Set read-only…**, `No Dependabot file` → **Add…**. Each opens the diff with **Apply** and **Cancel**. After Apply the line turns to done. The changes are left uncommitted for the user to review, with the line `Changed .github/…; commit it with your next change.`
  4. CLI: `whyline release setup workflows` prints the findings. `--pin`, `--permissions` and `--dependabot` each print the diff and ask `[y/N]` (`--yes` to skip the question).
  5. The Ready check lists unpinned actions as an item that warns and never blocks.
  Tests: `test_nothing_written_before_yes` (console and CLI, for all three), the permissions insert position, a workflow with per-job permissions reported fine, an existing Dependabot file extended not replaced, and the Ready item.

- [ ] SUP-3: Attestations and an SBOM
  Create `src/whyline/release/sbom.py` and `tests/release/test_sbom.py`. Edit `src/whyline/release/templates/` (the PyPI workflow template), `src/whyline/release/targets/pypi.py`, `src/whyline/release/workflows.py` and their tests.
  1. `sbom.build(root, name, version) -> dict`: CycloneDX 1.5 JSON with the project as the top component and one component per dependency from `security.lockfiles.read_all` (name, version, purl `pkg:pypi/<name>@<version>` or `pkg:npm/…`), each once. `sbom.write(root, name, version, out_dir) -> Path` writes `<name>-<version>.cdx.json`.
  2. The PyPI workflow template:
     - publishes with attestations on (`uv publish --trusted-publishing always` with the attestations flag the installed uv supports; when it has none, the `pypa/gh-action-pypi-publish` step with `attestations: true`, pinned by sha)
     - adds `attestations: write` to the publish job's permissions and an `actions/attest-build-provenance` step (pinned by sha) for `dist/*`
     - runs `whyline release sbom --out dist-sbom/` and attaches the file to the GitHub release
  3. For a repository whose workflow differs from the old template, Set up shows `Your publish workflow doesn't attest its files` with **Show the change**, a diff of the three additions against the user's file, applied only on yes. When the additions can't be placed safely (the publish job isn't found), it shows the lines to add by hand.
  4. The PyPI target's `verify` adds a check that the version's files have attestations (`https://pypi.org/integrity/<name>/<version>/<file>/provenance` answers 200), reported as a warning when missing, never as a failed release.
  5. CLI: `whyline release sbom [--out DIR]`.
  Tests: `test_sbom_matches_lockfile`, the purl forms, a project with no lockfile giving the top component only, the template's three additions, the diff against a customised workflow, the unplaceable case, and verify's warning.

- [ ] SUP-4: Suggest lint and type checks
  Edit `src/whyline/release/config.py`, `src/whyline/release/ready.py`, `src/whyline/release/cli.py`, `src/whyline/console/release_screens.py` and their tests only.
  1. `ready.suggest_checks(root) -> list[Suggestion]` (`name`, `command`, `why`), from files present:
     - `ruff` when `pyproject.toml` has `[tool.ruff]` or a `ruff.toml` exists: `uv run ruff check .`
     - `mypy` when `[tool.mypy]` or `mypy.ini` exists: `uv run mypy .`
     - `pyright` when `pyrightconfig.json` exists: `uv run pyright`
     - `eslint` when an eslint config exists: `npx eslint .`
     - `tsc` when `tsconfig.json` exists: `npx tsc --noEmit`
     A suggestion already in `cfg.checks` is left out. Nothing is suggested for a tool with no config: whyline does not introduce a linter.
  2. `ReleaseConfig.warn_checks: tuple[str, ...] = ()`: checks that run and report but never stop a release. The checks step runs them after `checks` and lists failures as warnings in the release log and the record.
  3. Set up → Checks lists the suggestions, each with **Try it** (runs it once and shows the last 20 lines) and **Add**. A suggestion whose try failed is added to `warn_checks` with the line `It fails today, so it's added as a warning. Move it to Checks once it passes.` One that passed is added to `checks`.
  4. CLI: `whyline release settings checks suggest`, and `whyline release settings checks add "<command>" [--warn]`.
  Tests: `test_failing_suggestion_is_warn`, each detection, a tool with no config not suggested, a warn check's failure not stopping the release, and round trip of `warn_checks`.

- [ ] SUP-5: SECURITY.md and CHANGELOG.md
  Create `src/whyline/release/projectfiles.py` and `tests/release/test_projectfiles.py`. Edit `src/whyline/release/plan.py` (the commit step), `src/whyline/release/config.py`, `src/whyline/release/cli.py`, `src/whyline/console/release_screens.py` and their tests.
  1. `projectfiles.security_text(contact: str, *, private_reporting: bool) -> str`: a short `SECURITY.md` with supported versions (`the latest release`), how to report (GitHub's private vulnerability reporting when on, else the contact), and what to expect. The contact is the user's choice, typed in the dialog. It is never taken from git config without being shown.
  2. `projectfiles.changelog(root, cfg) -> str`: `# Changelog`, then each version's notes file under `## v<version> — <date of its tag>`, newest first, with each file's own `# v<version>` title removed. Versions with no notes file are listed with `No notes.`
  3. `ReleaseConfig.changelog: bool = False`. When on, the release's commit step rewrites `CHANGELOG.md` with the new version included, in the same commit as the version bump. A `CHANGELOG.md` that whyline didn't write (no marker comment on its first line) is never overwritten: Set up says so and offers `CHANGELOG.whyline.md` instead.
  4. Set up shows `No SECURITY.md` → **Add…** (contact box, the text, **Create**), and `No changelog` → **Build from release notes…** (the text, **Create and keep it updated**). CLI: `whyline release setup security-md --contact "<text>"` and `whyline release setup changelog`, each printing the text and asking.
  Tests: the changelog order and the removed titles, a version with no notes, the marker and a foreign file left alone, the commit step including the file when on and not when off, and nothing written before yes.

- [ ] SUP-6: Docs
  Edit `docs/release.md`, `docs/security.md` (or the page that documents the security check) and `README.md` only.
  Cover: why actions are pinned and how to update a pin, the permissions change, Dependabot, attestations and how a user can check them, the SBOM, suggested checks and warning checks, `SECURITY.md` and the generated changelog.
  Verify with `uv run pytest -q`.
