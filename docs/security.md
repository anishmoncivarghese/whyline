# Security

Whyline checks a release for leaked secrets, vulnerable dependencies,
dependency licences, risky Python code patterns and unwanted files before
anything is pushed. **Nothing needs installing**: the scanners are built in.
Everything here is also in `whyline console` (**Release → Security…** and
**Release → Set up → Security**); the CLI is for scripts.

## What each check looks at

| Check | Looks at | Setting |
| --- | --- | --- |
| **Secrets** | The lines added by the commits about to be pushed (`origin/<branch>..HEAD`): API keys, tokens, private keys. Also `.env`-style files. | `secrets` |
| **Dependencies** | Pinned versions in `uv.lock`, `poetry.lock`, `requirements*.txt`, `package-lock.json`, `pnpm-lock.yaml` and `yarn.lock`, checked against known vulnerabilities. Unpinned requirements are listed as "not checked". | `dependencies` |
| **Licences** | Dependency licences read and normalised from local metadata and lockfiles, flagging licences matching `flag_licences` (default `GPL`, `AGPL`, `LGPL`, `SSPL`, `unknown`). Always low-severity warnings; never blocks. | `licences`, `flag_licences` |
| **Code** | Built-in AST check on Python files for 10 common security issues (see [Code check](#code-check)). | `code` |
| **Package contents** | The files each package would really publish: the wheel and sdist from `uv build`, `npm pack --dry-run`, and the Docker build context (a missing `.dockerignore` is a warning). Secrets inside them and files such as `.env`, `*.pem`, `*.key`, `id_rsa`, `.npmrc` with a token and `credentials.toml` are flagged. | `contents` |

The release scan covers only the unpushed commits plus the package contents,
so it stays quick. A secret found anywhere is shown masked as
`first2****last2` (just `****` when the value is 8 characters or fewer); the full value is never printed, logged, stored,
copied or sent to an agent. Allowlist entries hold a fingerprint (a truncated
hash), not the secret.

## What leaves your Mac

Only the dependency check uses the network. It sends **public package names,
versions and ecosystem** (for example `requests 2.31.0 PyPI`) to
[OSV.dev](https://osv.dev) (`api.osv.dev`), and nothing else: no code, no
paths, no secrets. A package that does not come from the public registry
(local path, git, workspace, private index) is never sent and is listed as
"NAME: private package, not checked". Answers are cached for 24 hours in
the repository, under `.git/whyline-release/osv-cache/`. If OSV.dev cannot be
reached, the result depends on the dependencies setting: with `block` or
`block-high` (the default) the scan fails and Ready shows
"✗ security scan failed: could not reach OSV.dev"; with `warn` it is a note
("could not reach OSV.dev"). It never passes silently.

The secret, code, licence and contents checks run entirely on your machine.

## Settings and defaults

In **Release → Set up → Security**, or the `[security]` table of
`.whyline/release.toml`:

| Setting | Values | Default |
| --- | --- | --- |
| `secrets` | `block`, `warn`, `off` | `block` |
| `dependencies` | `block`, `block-high`, `warn`, `off` | `block-high` (blocks high and critical, warns on the rest) |
| `licences` | `warn`, `off` | `warn` (always warns, never blocks) |
| `flag_licences` | list of licence prefixes | `["GPL", "AGPL", "LGPL", "SSPL", "unknown"]` |
| `code` | `block-high`, `warn`, `off` | `warn` (`block-high` blocks high severity, warns on the rest) |
| `contents` | `block`, `warn`, `off` | `block` |
| `pre_commit` | `true`, `false` | `true` (Check every commit) |
| `audit` | `off`, `warn`, `block-confirmed` | `warn` |
| `audit_scope` | `changed`, `full` | `changed` |
| `skip_paths` | list of glob patterns | `["tests/**/fixtures/**"]` |
| `history_scanned` | date, set by Scan history | empty |

**Existing repositories keep their settings.** These defaults apply when a
repository saves its first `[security]` configuration in `.whyline/release.toml`.
Repositories that already have a `.whyline/release.toml` keep their existing
values (including `pre_commit = false` or `audit = "off"` if previously saved);
whyline never overwrites them or installs a hook behind your back.

`skip_paths` applies to the dependency, licence, code and changed-file audit
scans: matching paths are skipped, so a deliberately vulnerable fixture does not
block a release. The secrets and package-contents scans ignore it, so a real
secret in a test file still blocks. Edit it in Security settings.

The Release **Ready** check gains a Security item: ✓ with "no findings" or
"N warnings", or ✗ with the number of blocking findings by kind. When new
dependencies were added since the latest tag, Ready also shows an informational
`New dependencies since <tag>` item with each dependency's licence.

## Allow versus Ignore once

Each finding offers **Fix**, **Ignore once** and **Allow…**.

- **Fix** opens the file at the line. For a secret it also tells you to rotate
  the key.
- **Ignore once** applies to the current release run only (kept under
  `.git/whyline-release/`). The next release flags it again.
- **Allow…** asks for a reason (required) and saves the finding's fingerprint
  in `.whyline/security-allow.toml`, which you commit. It is skipped from then
  on, for everyone. Use it for test fixtures and known false positives, not to
  silence a real key. CLI: `whyline security allow <fingerprint> --reason TEXT`.
  The file is added to the release commit, so the clean-tree check passes right
  after an Allow.

### Fake secrets in tests

A secret found under `tests/` (or under `<name>-<version>/tests/` inside a built
package) says: "This is in a test. If it is a fake value, Allow it with the
reason "Fake value in a test"." **Allow…** opens with that reason filled in; it
stays editable and required. It is still a block until you allow it.

A finding inside a built package is fingerprinted by its path without the
version folder (`<package>:tests/x.py`), so an Allow made for one version still
applies to the next. The shown path keeps the full name. Older entries with a
versioned path still match that exact version.

## Scan history

**Scan history** (`whyline security scan --history`) reads every commit ever
made, including secrets that were later deleted. Run it once on an existing
repository before making it public. It shows progress (`commits n of m`) and
has **Stop**; the date of a completed run is saved as `history_scanned`. Before
a repository's first push, the Ready check suggests it.

**A key found in history, or already pushed, must be rotated.** Deleting it in
a new commit does not remove it: it stays in every earlier commit and every
clone, and anyone who fetched it keeps a copy. Revoke the key at its provider
and create a new one first; rewriting history is optional and only tidies up.

## Check every commit

On by default for new repositories (`pre_commit = true`). When a repository
saves its first `[security]` table in `.whyline/release.toml`, whyline installs
a `pre-commit` hook that scans the staged changes for blocking secrets, so a
key is stopped before it reaches even a local commit, the relay's included.
It skips dependencies, code and contents so it stays fast, and prints only
masked values. A hook that is not whyline's is never overwritten: whyline shows
the line to add yourself, with **Copy**. Existing repositories that already
have a `[security]` table keep their saved setting; if the hook is off and no
other hook is installed, **Release → Set up → Security** offers **Turn on**.

**Turning it off:** untick **Check every commit** in **Release → Set up →
Security** and press **Save**, set `pre_commit = false` in
`.whyline/release.toml`, or run `whyline security hook uninstall` (which
removes only whyline's own hook). A `secrets` setting of `off` also makes the
hook exit at once.

**When the hook stops a relay:** the relay pauses with the task kept and the
hook's masked output in the pause message (the secret value is never shown).
Opening **Resolve** in the console shows the file, line and rule, and offers:

- **Allow…** — asks for a required reason, saves the finding's fingerprint to
  `.whyline/security-allow.toml`, and resumes the relay. Denied files such as
  `.env` or private key files cannot be allowed and must be removed instead.
- **Open file** — opens the file at the finding's line in the Files pane.
- **Ask an agent to remove it** — asks an agent to help remove the secret.

## Code check

Built-in AST check for Python files (`code = "warn"` by default; set to
`block-high` to block high-severity findings or `off` to disable). Files larger
than 1 MB and paths matching `skip_paths` are skipped.

| Rule | Severity | Flags |
| --- | --- | --- |
| `shell-true` | high | `subprocess` with `shell=True` or dynamic command string |
| `eval-exec` | high | Dynamic `eval` or `exec` call |
| `unsafe-load` | high | Unsafe deserialisation (`pickle`, `yaml.load` without `SafeLoader`, etc.) |
| `no-verify` | high | TLS certificate verification disabled (`verify=False`) |
| `sql-format` | medium | SQL query built with string formatting or concatenation |
| `weak-hash` | medium | MD5 or SHA1 used for sensitive data (passwords, tokens, secrets, signing) |
| `mktemp` | medium | Insecure `tempfile.mktemp` usage |
| `bind-all` | low | Service bound to all interfaces (`0.0.0.0`) |
| `assert-auth` | low | Security check implemented with `assert` (stripped under `-O`) |
| `unparsed` | low | Python file with a syntax error that could not be parsed |

**Inline allow:** add `# whyline: allow <rule-id> <reason>` on the flagged line
(or the closing line of a multi-line call). A reason is required; without one,
the comment is ignored.

```python
subprocess.run(cmd, shell=True)  # whyline: allow shell-true user-configured shell command
```

## Licence check

Reads and normalises dependency licences from local package metadata and
lockfiles (`licences = "warn"` by default; set to `off` to disable). Any
normalised licence matching a prefix in `flag_licences` (default `GPL`,
`AGPL`, `LGPL`, `SSPL`, `unknown`) is reported as a low-severity warning under
Dependencies. Licence warnings **never block** a release, even when
`dependencies = "block"`.

When dependencies have been added since the latest git tag, the Release
**Ready** check also shows an informational `New dependencies since <tag>` item
listing each new package and its licence. From a terminal, run
`whyline security licences` to list flagged licences, or
`whyline security licences --all` to list every dependency.

## GitHub protection

In **Release → Set up → GitHub**, whyline shows whether GitHub's own **secret
scanning**, **push protection** and **Dependabot alerts** are on, and offers
**Turn on** for each. Some are unavailable for private repositories without
the right plan; you then see "not available for this repository" and nothing
breaks. GitHub's push protection is a second net, not a replacement for the
local scan, which runs before anything is pushed.

## Supply chain and workflow checks

In **Release → Set up → Workflows** (CLI: `whyline release setup workflows`),
whyline also checks your GitHub Actions workflows and project security files,
always showing a diff and waiting for confirmation before writing anything:

- **Pinned actions (`--pin`):** flags `uses: owner/repo@tag` lines in
  `.github/workflows/*.yml` and `*.yaml` (also shown as a non-blocking warning
  in Release Ready) and pins them to full 40-character commit SHAs with a
  `# <tag>` comment. Update pins via Dependabot pull requests or by re-running
  **Pin…**.
- **Read-only permissions (`--permissions`):** flags workflows with no
  top-level `permissions:` block (unless every job sets its own) and offers to
  insert `permissions: { contents: read }`.
- **Dependabot (`--dependabot`):** offers `.github/dependabot.yml` (or appends
  missing ecosystems) for `github-actions` and your package manager.
- **Attestations and SBOM:** the PyPI publish template enables PyPI
  attestations and GitHub build provenance (verifiable with
  `gh attestation verify <file> --repo <owner>/<repo>` or on PyPI) and attaches
  a CycloneDX 1.5 SBOM (`whyline release sbom`) to the GitHub release.
- **`SECURITY.md`:** `whyline release setup security-md --contact "<text>"` (or
  **Release → Set up → Add…**) creates a `SECURITY.md` with your chosen
  contact.

See [Supply chain and project files](release.md#supply-chain-and-project-files)
for full details.

## Deep audit

On demand via **Security… → Audit → Run deep audit**, or
`whyline security audit [--agent NAME] [--full]`. Your **main agent** reads the
repository using a multi-phase method (reconnaissance, hunting, validation,
reporting) with playbooks for AI and agent tooling, supply chain, web and
auth, resource exhaustion, data isolation and desktop IPC.

- **Scope (`audit_scope`).** Defaults to `changed`: audits only files changed
  since the base ref, ordered by diff and capped at 60 files (skipping deleted
  and binary files, symlinks outside the repository, and `skip_paths`; falls
  back to `full` when there is no base ref). Set `audit_scope = "full"` in
  **Security… → Audit** or via `whyline security settings audit-scope full` to
  audit the whole repository, or pass `--full` for a single CLI run.
- **Cost.** It can take a long time and **many tokens** from your plan, and
  has no timeout beyond your own setting. It falls back to your backup agents
  only on a limit or sign-in failure.
- **Limits.** One run finds only part of what repeated runs would. The agent is
  told not to run the project's code or change the repository, and there is no
  sandbox, so leads it cannot verify stay `needs_validation`. Treat results as
  leads to review, not a clean bill of health.
- **Output.** Reports go to `~/.whyline/security/audits/<repo-name>/run-<N>/`
  (`findings.json`, `REPORT.md`), never into the repository. Output that does
  not match the schema is kept, and the report shows the first errors.
- **Gate.** Defaults to `audit = "warn"` for new configs (existing configs keep
  their saved value): confirmed findings from the latest run show as warnings.
  With `block-confirmed`, confirmed high or critical findings block; with no
  run yet it asks you to run one first. `needs_validation` never blocks, and
  rejected findings are only counted.

## Optional tools

If `gitleaks`, `betterleaks` or `osv-scanner` is on your PATH, whyline also
runs it, with redacted output, for wider coverage, and merges duplicates with
the built-in results. A tool that crashes or takes over 60 seconds becomes a
warning and the built-in results stand. Setup suggests
`brew install gitleaks osv-scanner` but never requires it.

## Command reference

```text
whyline security scan [--staged | --history | --all] [--json]
whyline security allow <fingerprint> --reason TEXT
whyline security status
whyline security hook install | uninstall | status
whyline security audit [--agent NAME] [--full]
whyline security settings audit-scope changed | full
whyline security settings code block-high | warn | off
whyline security settings licences warn | off
whyline security licences [--all]
```

`scan` exits 1 when anything blocks.

## Credits

- **Secret rules**: [gitleaks](https://github.com/gitleaks/gitleaks) default
  rules (`config/gitleaks.toml`), MIT licence, bundled at **v8.30.1**
  (2026-03-21). The licence text ships in
  `src/whyline/security/rules/LICENSE-gitleaks`.
- **Deep audit method**: Cloudflare's
  [security-audit-skill](https://github.com/cloudflare/security-audit-skill),
  MIT licence, bundled at commit **c1c8a8c** (`main`, 2026-09-14; the
  repository has no tags or releases). The licence ships in
  `src/whyline/security/audit_method/LICENSE-cloudflare`.
- **Vulnerability data**: [OSV.dev](https://osv.dev).
