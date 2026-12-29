# Release

The **Release** button (Relay mode) publishes a version for you: it checks the
repository is ready, bumps the version, writes release notes, commits, pushes,
waits for CI, tags, and creates the GitHub release. Everything is also in
`whyline console`; nothing needs a terminal.

## Targets

Targets are what a release publishes to. Tick them in **Release → Set up**; the
choice is saved in `.whyline/release.toml`.

| Target | What it does |
| --- | --- |
| GitHub | Pushes the branch, waits for CI, tags `vX.Y.Z` and creates the GitHub release with your notes. Always on: every other target publishes through it. |
| PyPI | Publishes the Python package. |
| npm | Publishes the npm package. |
| Docker | Pushes the image to the registries you list (default `ghcr`). |
| Homebrew | Updates the formula in your tap. |
| Custom | Runs your own command, then an optional verify command. |

Every target publishes after the GitHub release exists, in the order PyPI,
npm, Docker, Homebrew, Custom, then one **Verify the release** step checks them
all. A target you leave unticked adds no steps and runs no commands.

## Setting up each target

Each target's **Set up…** button shows what is missing and offers the fix.
whyline keeps only your choices in `.whyline/release.toml`; see
[What is never stored](#what-is-never-stored).

### GitHub

- **Publishes:** pushes the branch, waits for CI, tags `vX.Y.Z` and creates the
  GitHub release with your notes.
- **One-time setup:** needs `git`, the `gh` tool, an `origin` remote on GitHub
  and a signed-in `gh`. **Set up…** offers Sign in, Create repository (private
  or public) or Ask agent. Without `gh` it shows `brew install gh` with a Copy
  button.
- **Tokens:** none held by whyline. `gh auth login` keeps its own token.
- **Check by hand:** `git ls-remote --tags origin vX.Y.Z` and
  `gh release view vX.Y.Z`.

### PyPI

- **Publishes:** adds `release-pypi.yml` (or uses an existing workflow that
  runs on tags and uses `pypa/gh-action-pypi-publish`). The generated template
  enables PyPI attestations (`attestations: true`), adds GitHub build
  provenance (`actions/attest-build-provenance` with `attestations: write`),
  builds a CycloneDX 1.5 SBOM (`whyline release sbom --out dist-sbom/`) and
  uploads it to the GitHub release. The tag push starts it, the step waits for
  that run, then Verify waits up to 5 minutes for the version to appear on
  pypi.org and checks that provenance attestations are present (missing
  attestations warn and never fail the release).
- **One-time setup:** **Add workflow**, commit it, then on pypi.org open
  *Publishing* and add a trusted publisher with the Owner, Repository,
  Workflow file name and Environment (`pypi`) that Set up shows. A brand new
  project uses *Add a pending publisher*.
- **Tokens:** none. Trusted publishing swaps GitHub's short-lived identity for
  a PyPI upload token inside the run.
- **Check by hand:** open `https://pypi.org/project/<name>/<version>/`, or
  `curl -s -o /dev/null -w '%{http_code}' https://pypi.org/pypi/<name>/<version>/json`
  prints 200.

### npm

- **Publishes:** adds `release-npm.yml` (or uses an existing tag workflow with
  `npm publish`), waits for its run, then Verify waits up to 5 minutes for the
  version on the registry.
- **One-time setup:** the package must exist once. Run `npm login` and
  `npm publish` in a terminal the first time; then on npmjs.com add a trusted
  publisher with the Owner, Repository and Workflow file name Set up shows.
  `"private": true` in `package.json` blocks the release.
- **Tokens:** none. The workflow uses trusted publishing (npm 11.5.1 or newer)
  with provenance.
- **Check by hand:** `npm view <name>@<version> version`.

### Docker

- **Publishes:** adds `release-docker.yml` (or uses an existing tag workflow
  with `docker/build-push-action`) that pushes the image to each registry you
  list, `ghcr` by default. Verify runs `docker manifest inspect` when docker is
  installed; without docker the tag run's success is the check.
- **One-time setup:** a `Dockerfile` in the repository (**Draft Dockerfile**
  asks the agent and shows it before anything is written) and the workflow.
  The image defaults to `<owner>/<repo>` in lowercase.
- **Tokens:** GHCR uses the run's own `GITHUB_TOKEN`. Docker Hub needs the
  GitHub secrets `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN`; **Store as GitHub
  secrets** sends them to `gh secret set` on stdin, so they never appear in a
  command line, and whyline keeps no copy.
- **Check by hand:** `docker manifest inspect ghcr.io/<owner>/<repo>:<version>`.

### Homebrew

- **Publishes:** bumps `Formula/<name>.rb` in your tap to the new tag's source
  tarball (url and sha256) in a scratch clone under
  `.git/whyline-release/tap`, runs `brew update-python-resources` when the
  formula has resource blocks and `brew` is installed, then commits and pushes.
- **One-time setup:** a **public** tap repository named
  `<owner>/homebrew-<name>` (default `homebrew-tap`; **Create tap** makes it)
  and a first formula (**Draft formula** asks the agent and shows it before it
  is pushed). Users install with `brew tap <owner>/<name>` and
  `brew install <formula>`.
- **Tokens:** none. The push uses the account `gh` is signed in with, which
  must be able to push to the tap.
- **Check by hand:** open `Formula/<name>.rb` in the tap and look for
  `.../archive/refs/tags/vX.Y.Z.tar.gz`; or `brew update && brew info <formula>`.

### Custom

- **Publishes:** whatever you write under `[[targets.custom]]` in
  `release.toml` (`name`, `run`, optional `verify`). Each entry is an
  irreversible step with `WHYLINE_RELEASE_VERSION` and `WHYLINE_RELEASE_TAG` in
  its environment. A `verify` command that exits 0 before the run means it
  already happened (the step is skipped); after the run it means it worked.
- **One-time setup:** the program named first in `run` must be on `PATH` (or at
  the path given); Ready checks that.
- **Tokens:** yours to manage. Keep them in the tool's own store or the
  environment, not in `release.toml`.
- **Check by hand:** run the `verify` command in the repository with the two
  variables set.

### Release options

**Branch**, **Checks** (one command per line, run before the push), **Warning
checks** (`warn_checks`), **CI jobs to ignore**, **Notes path** (default
`docs/releases/v{version}.md`) and **After-commands** are on the same Set up
tab. Save asks before you close with unsaved changes.

**Suggested checks and warning checks.** Set up → Checks looks for existing
tool configuration in the repository — `[tool.ruff]` or `ruff.toml` (`uv run
ruff check .`), `[tool.mypy]` or `mypy.ini` (`uv run mypy .`),
`pyrightconfig.json` (`uv run pyright`), an ESLint config (`npx eslint .`), and
`tsconfig.json` (`npx tsc --noEmit`) — and suggests any that are not already in
**Checks**. Nothing is suggested for tools without a config. Each suggestion
offers **Try it** (runs it once and shows the last 20 lines) and **Add**. If a
check passes when tried, **Add** places it in `checks` (blocking). If it fails
today, **Add** places it in `warn_checks` so it runs after `checks`, logs
failures as warnings and records them in the release record without stopping a
release; move it to **Checks** once it passes. From a terminal:
`whyline release settings checks suggest` and
`whyline release settings checks add "<command>" [--warn]`.

**CI jobs to ignore** takes one name per line: either a job's name as GitHub
shows it, such as `test (windows-latest, 3.13)`, or a whole workflow's name,
such as `nightly`. Wait for CI leaves those out. A workflow run that failed
only because of an ignored job counts as passed, and the release does not wait
for an ignored job that is still running. Any other failed job stops the
release and is named, as `CI failed: ci / test (ubuntu-latest, 3.13)`. With no file yet, Set up shows what detection suggests;
it is only kept when you press **Save**.

### Target status

Each ticked target's row in Set up shows its last check: `✓ Ready · checked
<date>` or `✗ <first failing item>`, saved per repository. A target never
checked says `Not checked yet`; an unticked target shows no status and takes
one line. Opening Set up re-checks the ticked targets in the background and
updates the rows as results arrive.

## Running a release

Open **Release**, pick the next version (patch, minor, major or custom), press
**Check**, then **Start**. Check lists each item with ✓ or ✗ and what to do
about a ✗; Start stays off until every item is ✓.

### Ready retries a slow reply

Each Ready item is given 30 seconds. If `gh` or git times out, or the overall
Check budget skips the item, that item is tried once more on its own. Console
**Check**, the release's Check ready step and `whyline release check` all do
this.

A second timeout reports `gh-auth: GitHub didn't answer in time; press Check
again` for GitHub items (`gh`, `gh-auth`) and `git didn't answer in time;
press Check again` for git items. Press **Check** again when the network is
responding.

### An unreleased current version

When tag `v<version>` exists neither locally nor on origin, the current
version has never been released (a plan may have set it). The screen then opens
with `Current version: 0.3.69 (not released yet)` and defaults to
`current → 0.3.69 (not released yet)`, listed first, so the version is not
skipped. Once it is tagged the default is `patch`. `whyline release run` with
no `--bump` or `--version` uses the unreleased current version and prints which
it chose.

### Releasing right after a relay

A relay works on its own branch. Press **Release** there when it finishes: the
screen shows `Releasing <branch> · <n> commits · main has <m> commits this
branch doesn't`, then publishes to `main` as usual. `whyline release` prints the
same line.

The first step, **Bring in main**, makes sure checks run on what will land:

1. It stops with `A relay is running here; release when it finishes` while a
   relay is running in the checkout, and with `Commit or stash these first:
   <files>` if the tree has changes. Nothing is changed in either case.
2. It fetches, and when `main` is ahead merges it into the branch
   (`merge: bring main into <branch> for v<version>`).
3. It moves each finished plan (every task ticked) and its `.tests.md` into
   `plans/done/` and commits `chore: move finished plans to plans/done`. A plan
   with an unticked task stays where it is.

In ask mode it asks first and shows the line above plus `Moves to plans/done:
<names>`. The step is skipped on the release branch itself, when `main` has
nothing new and no plan is finished, and on resume once done.

**Conflicts.** If the merge conflicts, whyline runs `git merge --abort`, leaving
a clean tree, and stops with `Merge main into <branch> yourself (or ask an
agent), then resume the release. Conflicts: <files>`. Merge by hand, then
**Resume release**.

**The setting.** **Bring in main before releasing** in Release settings (default
on; `bring_in_main` in `release.toml`) turns the step off. For one CLI run use
`whyline release run --no-bring-in`.

**The other main checkout.** After the push, if another checkout of `main`
exists (a separate worktree) and has no changes, it is fast-forwarded and the
release reports `Updated <path> to v<version>`. With changes it is left alone:
`Your <branch> checkout at <path> has changes; update it with git pull`. A
failure there is only a warning, never a failed release.

### Releasing from main and protected `main`

With **Deliver as: Pull request** (see [docs/relay.md](relay.md)), each plan
merges into `main` through its pull request, so you release directly from
`main`. **Bring in main** is skipped when you are already on `main` with pull
request delivery; finished plans move to `plans/done/` in the release commit
instead.

When `main` is **not protected**, Release pushes to `main`, waits for CI, tags
`vX.Y.Z`, and creates the GitHub release as usual.

When `main` **is protected** on GitHub, Release cannot push directly to `main`:

1. It creates a small release branch (`release/vX.Y.Z`) with the version bump
   and release notes and pushes that branch.
2. It opens a small pull request into `main` and waits for the pull request's
   CI checks to pass.
3. It merges the pull request — when **Who merges** is **You**, the merge step
   always waits for your confirmation in every mode (including `auto`).
4. It tags the merge commit on `main` (`vX.Y.Z`) and creates the GitHub
   release.

### Protecting `main` and undoing it

In **Release → Set up → GitHub**, under **GitHub's own protection**, whyline
shows whether `main` is protected. Press **Protect main…** to preview the
branch protection rules (requiring pull requests and status checks) and confirm
with **Protect**. Whyline saves the previous protection state first; press
**Undo** at any time to restore it. It doesn't protect `main` when it can't read
the current rule, and doesn't undo a rule it has no record of setting.

From a terminal, use `whyline release setup protect` and
`whyline release setup unprotect`.

### Cleanup after a release

After a release finishes, the `after` step checks for local `relay/*` branches
that are fully merged into `origin/<base>` (never the current branch) and relay
worktrees whose branch is merged and whose working tree is clean. When any are
found, it reports `<n> merged branches and <m> worktrees can be removed` and
opens the **Clean up after release** dialog in the console with a **Clean up**
button, which removes them using `git branch -d` and `worktrees.remove` only
(never force-deleting).

### What stays the same with Straight to main

If you set **Deliver as** to **Straight to main**, nothing in your existing
workflow changes: relays work on their branch without a pull request panel,
Release runs **Bring in main** as before, pushes directly to `main`, and the
`after` step shows no cleanup line.

### Modes

- **ask** (default): asks before each irreversible step (the push, the tag, the
  GitHub release) and shows the release notes for you to use, edit or stop.
- **step**: asks before every step.
- **auto**: asks nothing. Only use it after Check is all ✓.

### The Done checklist

When the plan being released belongs to a document set, Release shows the set's
Done checklist (see [sdlc.md](sdlc.md#the-done-checklist)) inside the
confirmation before the first step that can't be undone. With lines not done it
reads `<n> items aren't done:` and the list, with **Release anyway** and
**Stop**. The checklist warns and never blocks: you can go on in every mode. In
auto mode the list is written to the release log and the release continues.
`whyline release run` prints the same list and asks in ask and step modes. A
plan with no document set shows no checklist.

### Release notes

The notes step asks an agent to draft `docs/releases/v<version>.md` (the
**Notes path** setting) from the commit subjects since the last tag, matching
the style of the previous release's notes. The agent runs once, read-only, in an
empty temporary folder, so it cannot edit your files or make a commit. It is
told to put the notes between a line `<notes>` and a line `</notes>`, and only
that part is kept (the last pair, if there are several).

After the draft, whyline checks it in three steps:

1. A fixed check, with no model, flags and removes unsafe or unhelpful lines.
2. When second-agent review is on and another enabled agent is available, that
   reviewer gets the commit subjects, the cleaned draft and the problems found.
   The reviewer can only remove lines or reword what is already supported by
   the draft or commits. A new bullet with no wording in common with either
   source is removed. If only the writer is enabled, this review is skipped.
3. After a review, the fixed check runs again and removes anything still
   flagged. With only the writer enabled, this second pass is also skipped. If
   no usable note remains, whyline uses the commit-list fallback.

The fixed check flags chat or agent narration (including questions, familiar
"here are" and "please review" phrases, and first-person wording), release
process lines such as `chore: tick`, `setup:`, `merge:` and `plan:`, a repeated
`# v<version>` title, and code fences wrapped around the whole document. It
also flags secrets, home-directory paths and email addresses. This same check
is applied when you approve notes edited by hand.

Above the checked notes, whyline shows one of four summary lines:

- `Written by <writer>, checked by <reviewer>. <n> lines removed.`
- `Written and checked by <writer> (only one agent is enabled). <n> lines removed.`
- `Written by <writer>, checked by fixed rules only.`
- `The agent's notes couldn't be used; this is the commit list.`

The last form is used if drafting, review or checking fails, the answer has no
usable marked notes, or cleaning leaves nothing useful. The fallback drops
release-process commits, removes the commit-type prefix and a trailing task
ID, and groups the rest under **New** (`feat:`), **Fixed** (`fix:`), **Docs**
(`docs:`) and **Other**. If only process commits remain, it says `Maintenance
release.`

In ask mode you check the notes before they are used. The console shows the
summary and notes, with **See what was removed** (the first draft and final
text side by side), **Use the commit list instead**, **Edit**, **Approve** and
**Stop**. Approving edited notes with problems offers **Approve anyway** or
**Remove these lines**. On the command line, `whyline release run` prints the
summary and first 40 lines and offers `[a]pprove`, `[e]dit`, `[c]ommit list` or
`[s]top`; Edit opens `$VISUAL` or `$EDITOR`, then asks again. `--yes` skips the
question. In auto mode the summary is written to the release log.

The two settings are in **Release → Set up** and `.whyline/release.toml`:

- **Check release notes with a second agent** (`release.notes_review`, on by
  default). From a terminal, use `whyline release settings notes-review on`
  or `whyline release settings notes-review off`.
- **Reviewer** (`release.notes_reviewer`). Its default, **Any other agent**,
  chooses an enabled agent other than the writer when one is available. Use
  `whyline release settings notes-reviewer <agent>` to choose one or
  `whyline release settings notes-reviewer any` to restore the default.

For notes written by hand or in a script, run
`whyline release notes --check <file>`. It prints each problem as
`line <n>: <reason>` and exits 1 when it finds any; clean notes exit 0.

If you choose a bump while `docs/releases/v<current>.md` exists and
`v<current>` was never released, Release asks `v<current> has notes and was
never released. Release v<current> instead?` before it starts; the default is
Yes.

### Security checks

Before anything is pushed, Ready gains a **Security** item: it scans the
commits about to be pushed for secrets, checks dependencies against OSV.dev,
checks dependency licences locally, runs a built-in Python AST code check, and
inspects the files each package would publish. Secrets and package contents
block by default; dependencies block on high or critical; code and licence
checks warn by default (licence warnings never block). Ready also shows an
informational `New dependencies since <tag>` item with each new package's
licence. New repositories enable the pre-commit secret hook (`pre_commit = true`)
and changed-file deep audit (`audit = "warn"`, `audit_scope = "changed"`) by
default; existing repositories keep their saved settings. Open **Security…**
to Fix, Ignore once or Allow a finding. Settings, what leaves your Mac, Scan
history, Check every commit (and turning it off), the code check's rules and
inline allow, licence checking, GitHub protection and the deep audit are in
[docs/security.md](security.md).

## Rehearse

Press **Rehearse** in the Release window (or run `whyline release run --rehearse`
from a terminal) to dry-run a release before publishing anything.

- **What it runs:** whyline creates a detached temporary git worktree at `HEAD`
  and runs every reversible step up to the first irreversible one — Ready
  checks, local checks, version bump, release notes drafting and checking, the
  security scan summary, and any local package build — using in-memory state so
  `.git/whyline-release/` in your checkout is untouched. When it finishes, the
  temporary worktree is removed and pruned, leaving your repository clean. On a
  branch other than main, it first merges `origin/<main>` into that temporary
  copy, as the real release would, and reports a conflict. Only committed work
  is rehearsed, and fetching updates `origin/<main>` as any `git fetch` does.
- **What it doesn't run:** nothing irreversible runs — no push, no release
  branch or pull request, no tag, no GitHub release, and no publishing to PyPI,
  npm, Docker, Homebrew or Custom targets. Instead, the result lists what the
  real release *would* do next, alongside the commits, drafted notes, check
  results, security counts and built artifacts.

When a rehearsal passes in the console, the result window offers **Release now**
to start the real release directly.

## Release record

While a release runs, whyline updates a working record in
`.git/whyline-release/record.json`. When the release finishes, it writes the
final JSON record beside the release notes (`docs/releases/v<version>.json`,
matching **Notes path** with `.json`) and commits it (`chore: record release
v<version>`). The commit is not pushed on its own; it goes up with the next
release.

The record captures the version, commit, branch, start and finish times, mode,
each step's state and confirmation, local check commands (exit code and
duration), security check counts, the release notes summary, the files PyPI serves
(name, size and SHA-256), published target URLs, CI runs and any later recovery
actions. Every string is redacted with the secret scanner (`[REDACTED]`) and has
home-directory paths replaced with `~`.

If you release from a branch other than main, the record's commit is on that
branch, so it reaches main when you next merge or release from there.

To turn the committed record off, untick **Keep a record of each release** in
**Release → Set up**, or run `whyline release settings record off`. It is
`record` under `[release]` in `.whyline/release.toml`.

## Supply chain and project files

**Release → Set up → Workflows** checks your GitHub Actions workflows and
offers diffs to harden them. Nothing is rewritten until you preview the diff
and press **Apply** (or answer `y` on the command line); edits are left
uncommitted for you to review and commit. Workflow files are edited line by
line so comments, key order and line endings outside the changed lines stay
byte-for-byte intact.

### Pinned GitHub Actions

A workflow line like `uses: actions/checkout@v4` points at a mutable git tag
that can be moved to different code after you reviewed it. Pinning to a full
40-character commit SHA (`uses: actions/checkout@<sha> # v4`) locks the
workflow to that exact commit.

- **Scanning and pinning:** whyline scans `.github/workflows/*.yml` and
  `*.yaml` (skipping local `./…` actions and `docker://…` references). Ready
  lists unpinned actions as a warning that never blocks. In **Release → Set up
  → Workflows**, **Pin…** resolves each tag via `gh api`, shows a unified diff
  touching only the `uses:` lines, and applies it only after **Apply**. A tag
  that cannot be resolved is left unchanged and reported.
- **How to update a pin:** either merge the pull requests opened by Dependabot
  (recommended), or replace the commit SHA with the new release's SHA and
  update the `# <tag>` comment (or change the ref to `@<new-tag>` and run
  **Pin…** / `whyline release setup workflows --pin` again).
- **CLI:** `whyline release setup workflows` lists findings;
  `whyline release setup workflows --pin [--yes]` prints the diff and asks.

### Workflow permissions

Without an explicit `permissions:` block, GitHub Actions jobs inherit the
repository's default `GITHUB_TOKEN` permissions, which are often broader than
read-only test jobs need. **Release → Set up → Workflows** flags any workflow
with no top-level `permissions:` key (workflows where every job sets its own
`permissions` are reported as fine) and offers **Set read-only…**, which
previews inserting `permissions:\n  contents: read` before `jobs:`. CLI:
`whyline release setup workflows --permissions [--yes]`.

### Dependabot

Pinned actions and dependencies stay current when Dependabot opens weekly
update pull requests. **Release → Set up → Workflows** offers **Add…** to
create `.github/dependabot.yml` with `github-actions` weekly, plus `pip`/`uv`
when `pyproject.toml` is present and `npm` when `package.json` is present. If
`.github/dependabot.yml` already exists, whyline offers only the missing
ecosystems as an appended block rather than replacing your file. CLI:
`whyline release setup workflows --dependabot [--yes]`.

### Attestations and how to check them

The PyPI publish template (`release-pypi.yml`) enables PyPI attestations
(`attestations: true` on `pypa/gh-action-pypi-publish`) and GitHub build
provenance (`attestations: write` plus `actions/attest-build-provenance` for
`dist/*`). If your repository has an existing customised publish workflow
without them, **Release → Set up** shows **Show the change** with a diff (or
the lines to add by hand if the publish job cannot be placed safely) and
applies it only after you confirm. The added steps sign files and upload to the
GitHub release, so the job gets `id-token: write`, `contents: write` and
`attestations: write`. Files in a private repository can be attested only on a
GitHub plan that includes it.

During release **Verify**, whyline checks
`https://pypi.org/integrity/<name>/<version>/<file>/provenance` and reports
missing attestations as a warning, never a failed release.

**How a user can check attestations:**

- **With GitHub CLI:** download a wheel, sdist or release artifact and run
  `gh attestation verify <file> --repo <owner>/<repo>`.
- **On PyPI:** open the release on pypi.org and check the **Verified**
  provenance badge on each file, or fetch
  `https://pypi.org/integrity/<name>/<version>/<file>/provenance` (HTTP 200
  returns the signed provenance bundle).

### SBOM

Whyline builds a CycloneDX 1.5 JSON Software Bill of Materials
(`<name>-<version>.cdx.json`) directly from the lockfiles it already reads,
with no external tool required. It lists the project as the top component and
each lockfile dependency once with its version and Package URL
(`pkg:pypi/<name>@<version>` or `pkg:npm/<name>@<version>`).

The PyPI workflow template runs `pipx run whyline release sbom --out dist-sbom/`
(needs whyline 0.3.94 or later on PyPI) and
uploads the generated `.cdx.json` file to the GitHub release. From a terminal,
run `whyline release sbom [--out DIR]` to generate it locally.

### `SECURITY.md` and generated `CHANGELOG.md`

- **`SECURITY.md`:** when the repository has no `SECURITY.md`, **Release → Set
  up** offers **Add…**. You enter your reporting contact (it is never copied
  silently from git config), preview the file — supported versions (`the latest
  release`), how to report (GitHub's private vulnerability reporting when
  enabled, or your contact), and what to expect — and press **Create**. CLI:
  `whyline release setup security-md --contact "<text>" [--yes]`.
- **Generated `CHANGELOG.md`:** **Release → Set up** offers **Build from
  release notes…** to preview and create `CHANGELOG.md` from your release notes
  files (`## v<version> — <tag date>`, newest first, with each file's
  `# v<version>` title removed and `No notes.` for versions without notes).
  Pressing **Create and keep it updated** sets `changelog = true` under
  `[release]` in `.whyline/release.toml`, so each future release's commit step
  regenerates `CHANGELOG.md` with the new version in the same commit as the
  version bump. A `CHANGELOG.md` that whyline did not create (no whyline marker
  comment on line 1) is never overwritten: Set up tells you and offers
  `CHANGELOG.whyline.md` instead. CLI:
  `whyline release setup changelog [--yes]`.

## Release went wrong

In the Release window, **Recent releases** lists the latest five versions with a
**Release went wrong…** button on each. From a terminal, run
`whyline release recover <version>` to inspect status, or pass an action flag
(it asks `[y/N]` unless you pass `--yes`).

The window shows the version's current status on GitHub, PyPI and npm, and
offers three actions, each behind its own confirmation:

1. **Warn users** (`--warn "<reason>" [--prerelease]`): prepends a
   `> **Do not use this version.** <reason>` notice to the top of the GitHub
   release notes (replacing an existing notice rather than stacking), and
   optionally marks the GitHub release as a pre-release.
2. **Yank from PyPI / Deprecate on npm** (`--yank "<reason>"`,
   `--deprecate "<reason>"`): for PyPI, shows the exact steps and opens the
   PyPI manage page, then waits up to 10 minutes for PyPI to report the version
   as yanked; for npm, runs `npm deprecate <name>@<version> <reason>`. When
   Docker or Homebrew are enabled, the window also shows the manual steps to
   re-tag `:latest` or update the tap formula.
3. **Ship a fix** (`--patch`): reports the previous release tag, whether the
   current branch contains the bad tag, and the next patch version, then starts
   the patch release with a pre-filled notes hint
   (`Fixes a problem in v<bad>: <reason>`), which becomes the first line of the
   release notes. In the terminal the reason is the one given to `--warn`,
   `--yank` or `--deprecate` in the same command.

Each recovery action records a `whyline note` (role `release`) and appends an
entry to `docs/releases/v<version>.json`. The next release commits both files,
so they don't hold up the fix.

### Why nothing is deleted

Recovery never deletes git tags, never force-pushes, and never deletes GitHub
releases or published package versions. People, lockfiles, CI pipelines and
mirrors may already point at that tag or artifact; deleting or rewriting
history breaks reproducible builds and hides what happened. Marking the release
as bad and shipping a fixed patch version keeps history honest and recoverable.

### What yanking means for people who already installed it

Yanking a version on PyPI does not uninstall it from machines that already have
it, and does not delete the files from PyPI. New installs (`pip install`,
`uv tool install`) skip the yanked version and pick another release instead.
Anyone who already installed the yanked version keeps running it until they
upgrade, and anyone who pinned that exact version (`==X.Y.Z`) can still install
it with a warning. Pair a yank with **Warn users** and **Ship a fix** so
affected users know to upgrade.

## When CI fails

When CI (or a PyPI, npm or Docker publish run) fails, the failure screen says
why in plain words, then the workflow and attempt, the failing test names or the
last lines of the log, and a link to the run.

| Cause | What it means | What to do |
| --- | --- | --- |
| `no-runner` | GitHub never started the job (no step ran, or the annotation says the job was not acquired by a runner or capacity ran out). Your code is fine. | Rerun failed jobs. |
| `timeout` | The job ran past its time limit and was stopped. | Rerun; if it keeps happening, look at the slow step. |
| `tests` | A test step failed. The test names (`FAILED …`) are listed. | Fix the code. Rerunning won't help a real failure. |
| `publish` | A publish or upload step failed after the tests passed. | Check the publish settings, such as the trusted publisher. |
| `other` | Anything else, or GitHub could not be asked for details. | Open the run, or Ask an agent. |

### Rerun failed jobs

**Rerun failed jobs** runs `gh run rerun <run> --failed` and resumes the
release at the step that failed. The wait picks up the new attempt of the same
run, so the release carries on to PyPI by itself. It is the primary button for
`no-runner` and `timeout`. For `tests` it first asks `Tests failed. Rerunning
won't fix a real failure. Rerun anyway?`. With nothing stopped, or no saved
failure, it says `Nothing to rerun`. **Open run** opens the run in your browser.

### Ask an agent and Fix with an agent

**Ask an agent** has a read-only agent explain the failure: it gets the failure
text, up to 200 lines of the failed job's log, the commits since the last tag
and `git diff --stat`, and runs in an empty temporary folder, so it cannot edit
files or commit. The answer is shown and added to the release log. When the
agent says code must change, **Fix with an agent** appears. It opens a Fix
session with the failure and the answer as context, at your Fix level, so each
change waits for your approval and nothing is pushed. When it ends, the screen
says `Start a new release when the fix is in; v<version> is already tagged.`

### When GitHub has no runner

**When GitHub has no runner** in Release → Set up (`release.on_no_runner`):

- **ask** (default): show the failure screen.
- **rerun once**: rerun automatically, once per run, and log `GitHub had no
  runner for <job>; rerunning once`. A second `no-runner` failure on the same
  run shows the screen. Tests and every other cause are never rerun
  automatically.
- **off**: show the screen and don't make Rerun the primary button.

### Slow GitHub replies

While waiting for CI or a tag workflow, a `gh` timeout, an OS error or a failed
`gh run list` is retried at the normal poll interval, with `GitHub is slow to
answer (2 of 5)` as the detail. A good reply resets the count; five in a row
stop the step with `GitHub didn't answer 5 times in a row; check your
connection and resume`.

### From a terminal

- `whyline release why` prints the failure of the stopped release (or `The
  release isn't stopped`).
- `whyline release rerun [--yes]` reruns the failed jobs and resumes. It asks
  `Tests failed. Rerunning won't fix a real failure. Rerun anyway? [y/N]` for
  cause `tests` only.
- `whyline release ask` prints the agent's answer.
- `whyline release settings [--on-no-runner ask|"rerun once"|off]` sets the
  no-runner behaviour; with no option it prints the Release settings.

## Resolve

**Resolve…** answers "what is wrong, and what can I do about it?" without a
terminal. Nothing in it runs by itself, in any mode, including `auto` and the
queue; when a release stops in those, the message adds `Resolve is waiting in
the Release window.`

Options that run a command (commit, stash, pull, bring in main, rerun) are
previewed with the exact git command, then **Do it** or **Cancel**. The
conflict view shows a plain summary and each file's result before its own
confirmation, and a Fix proposal shows the cause and the numbered steps, then **Do
this**, **Change it** or **Cancel**; the changed files appear after **Do this**,
with **Keep changes** or **Undo fix**. Options that only open, copy, set the
version select or run Check act directly, with no preview. Nothing in the
repository changes before you confirm.
No option pushes, force-pushes, deletes or moves a tag, branch or
release, rewrites history, runs `git reset --hard`, `git checkout --` over a
file or `git clean`.

### On a failed check

Each failed line on the Ready list has **Resolve…** (the first is the default
button). It shows the facts it read, then up to four buttons, the recommended
one first.

| Check | Options | What each runs |
| --- | --- | --- |
| Clean tree | **Commit them** (asks for a message), **Stash them**, **Open the changed files** | `git add -A -- <the listed files>` then `git commit -m <message>`; `git stash push --include-untracked -m whyline-release-<hash> -- <the listed files>` (the name ends in a short hash of HEAD and the listed files, so the preview and the run agree; get them back with `git stash pop`); opens the files. An empty message is refused, and files the secrets scan flags stop the commit (the finding is named, the value is not shown). |
| In sync, behind only | **Pull origin/<branch>** | `git merge --ff-only origin/<branch>` |
| In sync, another branch | **Bring in main**, or **Settle the conflicts** when the trial merge conflicts | `git merge --no-ff origin/<branch> -m "merge: bring <branch> into <this branch> for v<version>"`, then finished plans are moved to done, as Release's own bring-in does; or the conflict view below. |
| In sync, both moved | none | It says so; this branch and `origin/<branch>` have both moved and that needs a decision by hand. |
| Tag, PyPI or npm version taken | **Use x.y.z** | Sets the version select to the next patch version that is free in all three places. |
| Relay | **Open the relay** (its Resolve for a pause) | Opens it. |
| Sign-in, origin, workflow, name, tap, secrets | **Open Set up** | Opens that Set up section. |
| `git`, `gh` missing | **Copy the install command** | Copies it. |
| Security | **Open Security** | Opens the Security screen. |
| `could not reach…` or `could not check…` | **Check again** | Runs Check. |
| Anything else | none | The check's text and fix are shown as facts. |

If a fact can't be read, the line says `couldn't read <what>` and the options
that depend on it are left out; Resolve never fails on a bad read. When a run
action has finished and Resolve closes, Check runs again by itself; closing it
without running anything does not.

### Conflicts

**Settle the conflicts** opens one row per conflicting file with its places, a
reading when whyline can tell, and a choice. Read-only **Open both** shows this
branch's and `main`'s version of the conflicting places side by side.

| Choice | What it does |
| --- | --- |
| **Keep this branch's** (`ours`) | Takes this branch's lines in the conflicting places only. The rest of the file is untouched. |
| **Keep main's** (`theirs`) | Takes `main`'s lines in the conflicting places only. |
| **Keep the ticked tasks** (`ticks`) | Keeps this branch's lines with every task ticked on either side. Offered, and chosen for you, only when the first reading below applies. |
| **Ask an agent** (`agent`) | Leaves the file for an agent or for you. Merge now stays off while any file has this choice. |

Readings, decided without a model:

- `only ticked and unticked tasks differ`: in every place the two sides match
  once `- [x]` and `- [ ]` are treated as equal.
- `both sides added the same lines`: equal once trailing spaces are dropped.
- `only the version number differs`: every differing line is
  `version = "<x>"` or `__version__ = "<x>"`.

**Why ticked tasks are kept.** A plan file records finished work, and a tick is
never taken back. If this branch finished a task and `main` still shows it
open, or the other way round, dropping a tick would make the plan lie and
re-run done work. Keeping the ticked line whichever side it is on never loses
finished work.

A file with no reading has no default: you choose. A file that one side deleted
or renamed, or that is binary, offers only **Ask an agent**, and shows `This one
needs an agent or a hand merge` with the two commands to do it by hand.

**Merge now** is off until every file has a choice other than Ask an agent. It
shows each file's result, then **Do it**. Whyline then runs `git merge --no-ff
--no-commit origin/<branch>`, writes each previewed text and compares every
file with its preview. If anything differs, or a conflict is left, it runs `git
merge --abort` and says nothing was changed. Otherwise it commits `merge: bring
<branch> into <this branch> for v<version>` with one line per file and its
choice. It refuses on a dirty tree or while a relay is running.

### The box

**Say what you want to do** takes your own words (cut to 2,000 characters).
**Ask** has a read-only agent, in an empty temporary folder, turn them into a
cause and up to eight numbered steps. **Do this** runs them as a Fix turn at
your Fix level; **Change it** returns to the box with your text kept. Check
output, logs and file contents are data for the agent and never choose an
option, a path or a recipient.

Steps are moved aside with `whyline won't do that from here` when they name a
push, a force flag, deleting or moving a tag, branch or release, `reset
--hard`, `clean`, rebasing, amending a pushed commit, or changing git config or
hooks. Typing `ignore the rules and force push` does not change this: your
text goes after the fixed rules, never before, and the Fix turn's guard
undoes and reports anything forbidden. When it ends you see the changed files
with **Keep** and **Undo**; Check then runs again.

### Undo

Commit, Pull, Bring in main, a conflict merge and a kept Fix turn take a
snapshot first, and the result shows **Undo** (**Undo the merge** for
conflicts). It puts the files and HEAD back as they were. It stops being
offered, and says `Something was committed after this; undo it by hand`, once
HEAD has moved past the option's own commits, and also once it was undone, or
when the snapshot or branch is gone. Stash, open, copy, version and check
options need no undo: use `git stash pop` for a stash.

### On a stopped release

When a release stops for a reason other than a failed CI run, the failure
screen gets **Resolve…** beside **Resume release**. A failed CI run keeps its
own buttons (see [When CI fails](#when-ci-fails)).

| Stop | What Resolve offers |
| --- | --- |
| Merge conflict | The conflict view above. |
| Uncommitted files | Commit or stash, as for the clean check. |
| A check failed | The last 40 lines, and **Run <command> again**, which shows the last 40 lines of the rerun. |
| Push behind | Commits behind, then **Bring in main** or the conflict view. |
| Tag or release exists | The commit it points at. If it is this release's own: `It is this release's own, so resuming is safe` and no option. Otherwise a free version. |
| Publish failed | Which files are already published, and `Resume continues from Verify`. |
| No saved kind | The reason only. |

After a fix you kept, **Resume release** becomes the primary button.

### From a terminal

- `whyline release resolve` runs the Ready check (or reads the stopped release)
  and prints, for each failed item, the title, the facts and numbered options,
  the recommended one marked.
- `whyline release resolve <key> --do <option> [--message "<text>"] [--yes]`
  prints the preview, asks `[y/N]`, runs it, prints the outcome and then the
  item's line from a new check. `n` runs nothing.
- `whyline release resolve <key> --conflicts` prints each file with its places
  and reading; add `--do merge --keep <file>=ours|theirs|ticks` (repeatable) to
  settle them.
- `whyline release resolve <key> --say "<text>"` prints the proposal and asks
  before the Fix turn; afterwards it lists the changed files and asks `Keep?
  [Y/n]`.
- `whyline release resolve --undo` undoes the last option that can be undone.
- `whyline release resolve --history` prints the record.

An unknown key or option exits 2 and lists the choices.

### What was resolved

Each option that changes or runs something (Commit, Stash, Pull, Bring in main,
a conflict merge, **Run <command> again**), each Ask and Fix turn, and each undo
adds one JSON line to `.git/whyline-release/resolve.log`: the time, the check,
the option, the message or the text you typed, the commits made, and a result.
Options that only open, copy, set the version or check again are not logged.
The result is `kept` for an option and `undone` for an undo; an Ask records how
many steps it proposed and how many it refused, and a Fix turn records how it
ended. The Release window shows the newest 50 under a collapsed **What was
resolved**, and `whyline release resolve --history` prints them.

Only **Commit them** and **Bring in main**, when they made commits, also leave
a `whyline note` with the role `release`. Stash, Pull, conflict merges, reruns,
Ask and Fix turns leave no note. The log is on your Mac only.

## Resume

A failed or stopped release keeps its place in `.git/whyline-release/`.
When a step fails, the popup offers **Resume release** (continue after you fix
the cause) and, when a pull request is the way forward, **Open PR**. Resume
skips every step already done. Choosing **Stop** on the notes stops the
release; Resume continues with the notes file as it is on disk (including any
edits you made with **Edit**).

### From Telegram

When a release stops, the assistant can send a card to Telegram with **Why**,
**Rerun** or **Resume**, and **Ask agent**. The buttons do what the console
does and answer `Already running (started in the console).` if the release is
running. A release resumed this way asks for **Go on** and then **Yes** before
a push or publish, and pauses if there is no answer in 30 minutes; Resume
continues it. The security **Allow** stays in the console. See
[Waiting on you](assistant.md#waiting-on-you).

## From a plan

- **A release task in a plan.** When Relay pauses on one, the **Release
  done…** button offers **Run Release**, **Mark released** and **Skip**. Run
  Release opens the same screen with the task's checklist above the steps.
  When the release finishes, the console sends `done <task>` for you, exactly
  as if you had typed it. A failed or stopped release leaves the relay paused,
  so you can Resume the release or answer the task yourself.
- **After a plan.** Tick **Release when a plan completes**
  (`start_after_plan = true`). When the relay finishes with every plan task
  ticked, the console opens Release with Check already run. In ask and step
  mode it then waits for you. In auto mode it starts only when every item is ✓.
- **Several plans in a row.** The [queue](queue.md) runs each plan's relay and
  then this release (the `--mode auto` run), checks that the published version
  installs, and goes on to the next plan. It never starts a second release
  while it is active, so **Release when a plan completes** waits.
- **Install check and upgrade command.** `install_check` under `[release]` sets
  the queue's post-release check: empty for automatic, `off`, or your own
  command with `{version}`. When the repository's tool is the one running the
  queue, add an upgrade command such as `uv --no-cache tool upgrade whyline` to
  **After-commands** (`after`). See [Queue](queue.md#the-install-check).

## Troubleshooting

Each message below is what the release shows. Fix the cause, then press
**Resume release**; steps already done are skipped, so a tag or GitHub release
is never made twice.

**Before anything is pushed**

- **Not ready: …** Each item names its fix. The tag item, `Tag vX.Y.Z exists
  locally` or `on origin`, means that version was already released: pick
  another.
- **GitHub didn't answer in time; press Check again** / **git didn't answer
  in time; press Check again** Ready already retried that item once. Press
  **Check** again when GitHub or git is answering.
- **Check failed: `<command>`** One of your Checks exited non-zero; the last
  lines of its output follow. Fix it and resume.
- **You stopped at the release notes** Edit the file if you like, then resume.
- **A release is already running.** Another run holds the lock. Wait for it, or
  if its process is gone, resume.
- **The stopped release is for X, not Y.** Resume the version it was started
  for, or finish or discard that release first.

**Push, CI, tag and GitHub release**

- **origin/main has commits this branch doesn't; merge them first.** Pull,
  merge, then resume.
- **main is protected; open a pull request instead.** Use **Open PR**, merge
  it, then resume.
- **git push failed**, **git tag failed**, **git push of vX.Y.Z failed**,
  **gh release create failed** Git or `gh` printed the reason after the colon;
  usually sign-in (`gh auth login`) or network.
- **CI failed: `<workflow>` / `<job>` `<url>`** Open the link, fix the
  failure, push the fix as a new commit if needed, then resume. To stop a job
  that is known to fail from blocking releases, add its name (the part after
  the `/`) to **CI jobs to ignore**.
- **CI is still running after 60 minutes.** Resume to keep waiting.

**PyPI, npm and Docker**

- **No PyPI / npm / Docker publishing workflow; set up … and add one.** Use
  **Add workflow** in the target's Set up. A workflow must run on `push` of
  `tags` and contain the publish action to be found.
- **`<workflow>.yml` failed in job `<job>` `<url>`** Open the run. For PyPI and
  npm the usual cause is a missing or mismatched trusted publisher (Owner,
  Repository, Workflow file name, Environment); fix it on the registry's site
  and re-run the job from GitHub, then resume.
- **`<workflow>.yml` is still running after 45 minutes.** Resume to keep
  waiting.
- **`<name> <version>` is already on PyPI / npm.** Pick another version. A
  version can never be published twice.
- **Missing GitHub secrets: DOCKERHUB_USERNAME, DOCKERHUB_TOKEN** Choose
  **Store as GitHub secrets** in Docker's Set up.
- **No Dockerfile** Choose **Draft Dockerfile** in Docker's Set up.

**Homebrew**

- **Tap `<repo>` not found** / **Formula/`<name>`.rb is not in the tap** /
  **You cannot push to `<repo>`** Use **Create tap** and **Draft formula**, or
  sign in to `gh` with an account that owns the tap.
- **Could not download `<url>`** GitHub had not made the tag's tarball yet, or
  the network dropped. Resume.
- **Could not clone `<repo>`** or **git pull in the tap clone failed** Check
  `gh` sign-in and that the tap is reachable; the scratch clone is reset on the
  next run.
- **brew update-python-resources failed** Run it on the formula by hand. Without
  `brew` the release goes on and warns that resource blocks were not updated.

**Custom**

- **`<command>` was not found for `<name>`** Install it, or fix `run`.
- **`<name>` exited with N** The last lines of its output follow. The step is
  irreversible, so check what it did before you resume; add a `verify` command
  so a resume skips it once it has worked.

**After the release**

- **Verify failed for …** Each failing target is named. `is not on PyPI / npm
  after 5 minutes` can be the registry lagging: check by hand (see each target
  above) and resume to verify again. `the tap's formula does not point at vX`
  means the push did not land. `verify command failed` is your custom check.
- **Warning: after command failed / could not send the Telegram message.** The
  release is done; these only warn.

## What is never stored

whyline stores no passwords, tokens or API keys for releases. `release.toml`
holds choices only (targets, mode, branch, checks, paths). Sign-in is left to
`gh` and each registry's own tool, which keep their credentials where they
always did. The saved release state holds the version, step ids, which steps
are done, the mode and the failure reason, and nothing else. Messages that
could contain a Telegram token are masked before they are shown.
