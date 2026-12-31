<!-- whyline-plan v1 | source: hand | drafted-by: codex | spec: docs/superpowers/specs/2027-01-01-local-coordinator-design.md | created: 2027-01-01T00:00:00+05:30 -->
# Local coordinator: bounded memory, measured advice, guarded routing

Design: `docs/superpowers/specs/2027-01-01-local-coordinator-design.md`.
Scenarios: `plans/local-coordinator.tests.md`.
Read both before each task. All tasks start unchecked. This plan does not train
weights, start a live model, download models, run production trials or publish.

## Execution boundaries

- Planning does not alter the current TRG-1/assistant-extras run or select this
  plan. Implement in a clean, separately scoped checkout containing its approved
  prerequisites. Do not sweep unrelated dirty work into relay commits.
- Inspect current architecture before editing; reuse existing engines and APIs.
  The Codex connector is not a mandatory prerequisite and must not be duplicated.
- No edits to installed site-packages or another repository. Audit relay support
  first; use existing preparation/configuration interfaces. If an essential
  external API is missing, report the precise boundary rather than patching the
  dependency in place or inventing a second scheduler.
- Console first: each introduced setting/action has console and CLI paths using
  the same service in that task. Keep modes disabled until their gates exist;
  unfinished controls must not pretend to work.
- File lists are focus areas, not a ban on evidence-backed adjacent fixture or
  test repairs. Record necessary deviations; never weaken a required regression.
- Tests use isolated homes, temporary repositories, fake clocks/adapters/local
  servers and synthetic metadata. No real subscription calls, real user settings,
  model downloads or publication. Focused checks per task; full suite at the end.

- [ ] LOC-1: Establish contracts, baseline and console-first service skeleton
  Focus: new `src/whyline/coordinator/`, its tests, CLI registration and console Settings.
  Audit provider enablement, Auto preparation, relay setup/failover and connector
  boundaries. Capture a reproducible baseline and map concrete supported hooks.
  Define typed requests/proposals, mode/settings schemas and one shared service.
  Add status/configure/disable console and CLI paths with Rules only default,
  atomic Save/Cancel and capability-gated unfinished options. Create no runtime
  or telemetry side effects on import/status. Acceptance: existing workflows and
  explicit teams behave unchanged with no coordinator settings; scope and schema
  errors fail before any operation. Verify new contract tests and existing
  account, Auto and Settings regressions identified by the audit.

- [ ] LOC-2: Store opt-in factual outcomes with bounded private retention
  Focus: coordinator outcomes/paths/service, console memory controls and tests.
  Implement the separate versioned metadata database, opt-in per-project scope,
  canonical identity, idempotent attempt/event ingestion, 30-day/10,000-record
  caps and transactions. Add inspect/clear/collection controls in console and CLI.
  Use structured verifier/run evidence; never import prompts or model answers.
  Handle pending/cancelled/unknown records, counter units and failure categories.
  Acceptance: concurrent duplicate observations count once; clearing invalidates
  old in-flight inserts and recomputes aggregates; disabled collection stays off;
  worktree identity is correct and another project cannot retrieve the records.

- [ ] LOC-3: Build honest eligibility snapshots and deterministic memory advice
  Focus: coordinator availability/policy/service, account integration and tests.
  Reuse enabled-provider checks, capability and role constraints, observed limits
  and freshness rules. Preserve unknown login/quota states, explicit choices,
  backup constraints and reviewer independence. Separate hard filters from
  outcome-informed ranking; retain current rules when evidence is insufficient.
  Add recommend and reason/status inspection to console and CLI without dispatch.
  Acceptance: disabled providers are never probed/selected; auth or infrastructure
  failures are not task-quality scores; busy/all-unavailable states launch no
  extra work; no claimed quota balance or statistically unsupported superiority.

- [ ] LOC-4: Add a bounded optional local runtime and responsive setup
  Focus: coordinator runtime/settings/service and console orchestration screen.
  Support one documented protocol for a user-managed loopback text-generation
  endpoint and selected installed model, without a required model/runtime package.
  Add endpoint/model/context/timeout controls and cancellable Check in console
  and CLI. Validate locality, redirects/proxies, request shape and response limits.
  Give the model no tools, commands, credentials or source/chat transcripts.
  Acceptance: missing/slow/crashed/malformed runtimes produce useful status and
  deterministic fallback; remote/redirected destinations are refused; no automatic
  installation/cloud fallback; opening Settings makes no blocking network call.

- [ ] LOC-5: Implement shadow recommendations and evidence-backed evaluation
  Focus: coordinator recommendation/evaluation/service, reports and their UI/tests.
  Construct bounded metadata-only prompts and validate proposals against fresh
  eligibility. Add Local advice, replay/evaluate and inspectable local reports.
  Separate measured integration reliability from actual task outcomes and
  unobservable counterfactuals. Version report/model/policy/settings identities;
  use frozen criteria and held-out cases rather than self-assigned model scores.
  Acceptance: shadow mode changes no workflow assignments; invalid or injected
  proposals never execute; timeouts trigger one fallback with no retry loop;
  synthetic fixtures do not claim real model quality or subscription savings.

- [ ] LOC-6: Gate opt-in routing through existing workflow preparation
  Focus: coordinator service and audited Auto/relay preparation interfaces/tests.
  Implement explicit project activation referencing an accepted matching report,
  with console and CLI controls. Fill Auto roles only; preserve explicit teams,
  permissions and configured eligible candidate constraints. Freeze validated
  selection before normal preflight/launch. Recheck enablement at launch and on
  resume; retain original run/team identity. Existing relay owns failover/retries,
  commits and releases. Surface unsupported entry points truthfully, not by
  silently changing behavior. Acceptance: changed model/policy/scope invalidates
  activation; no model action grants permissions, launches unrequested work or
  publishes; disabling affects future recommendations without killing a relay.

- [ ] LOC-7: Capture real engine outcomes consistently across entry points
  Focus: coordinator event bridges, existing Auto/relay run evidence and tests.
  Connect opted-in observations to supported durable engine events, not agent
  prose or brittle unbounded-log scraping. Console, existing Telegram and any
  installed connector paths must converge on the shared service and avoid
  counting a workflow and its relay as separate completed tasks. Keep collection
  failure non-blocking for execution while making lost evidence inspectable.
  Acceptance: crash/restart/resume preserves deduplication, gates still distinguish
  rejected/pending/passed work, unknown counters stay unknown, old traces remain
  excluded after clear and no active stage/config is rewritten for telemetry.

- [ ] LOC-8: Verify policy boundaries, UI accessibility and complete regressions
  Focus: coordinator integration/console tests and evidence-backed related defects.
  Run all companion scenarios with local fake servers and temporary repositories.
  Exercise Rules only, advice and routing through preparation, failover, rejected
  reviews, stop/resume and release guards. Check concurrency, storage failures,
  markup/injection, stale evidence and model-change activation invalidation.
  At 80x24 and 120x40 verify every control, worker cancellation and useful errors.
  Run `uv run pytest -q` and `git diff --check`; compare with LOC-1 baseline.
  Acceptance: no new regressions, no changed commit/release authority or real
  provider/model/settings side effects. Record exact evidence, not old test totals.

- [ ] LOC-9: Document actual capability and prepare the release handoff
  Focus: README, new `docs/local-coordinator.md`, packaging tests and design status.
  Explain optional local runtime setup, no paid provider API key requirement,
  mode defaults, Auto roles, factual memory versus training, retention/clear,
  unknown availability, evaluation limits and deterministic permission boundaries.
  Document any unsupported integration explicitly. Build/inspect wheel and sdist,
  smoke-install offline-built artifacts in an isolated environment, verify optional
  runtime absence is harmless and no metadata/model/settings files ship.
  Acceptance: docs match tested behavior, package smoke passes, and unmeasured
  local-model quality/hardware remains labelled unmeasured. Produce a release
  handoff only; do not bump, tag, push, publish, activate or start production trials.
