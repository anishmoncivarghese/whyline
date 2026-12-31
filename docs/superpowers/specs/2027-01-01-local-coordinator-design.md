# Local coordinator: memory and measured outcomes first

Status: direction accepted; implementation plan prepared, not started.
Date: 2027-01-01.
Research: `2026-12-31-local-orchestrator-exploration.md` in this directory.
Plan: `plans/local-coordinator.plan.md`; tests: `plans/local-coordinator.tests.md`.

## Product boundary

Add an optional local adviser that helps Whyline choose enabled subscription
agents for a software workflow. Keep the existing deterministic lifecycle engine
in control. Reuse an existing pretrained open-weight model through a user-managed
local runtime; building or adapting model weights is explicitly out of scope.

The first version improves its recommendations through bounded factual outcome
memory and approved preferences. This is retrieval and routing, not training.
It must demonstrate value against current rules before influencing live routing.
No promise of lower subscription use, faster completion or superior choices is
made before measurement. Local coordination does not make delegated work offline.

Do not change the active assistant-extras relay or Codex connector plan to start
this work. Use a separate clean execution checkout when it is time to implement.

## Modes and user flow

Console → Settings → Orchestration opens immediately with cached status:

- **Rules only** (default): existing teams, backups and execution behavior. No
  local inference or outcome collection unless collection is explicitly enabled.
- **Local advice**: collect opted-in outcomes and produce bounded recommendations
  beside the existing rules. No execution changes. Show differences and reasons.
- **Local routing**: only after an evaluation gate and explicit project opt-in;
  fill roles the user marked Auto at workflow preparation time. Explicit roles
  remain fixed. This is not permission to launch a workflow or publish anything.

First setup selects project scope, enables outcome collection, configures an
already-running local endpoint/model and sets time/context budgets. Check runs
in a worker and is cancellable. It does not download weights, start arbitrary
commands or call a subscription agent. Save is atomic; Cancel saves nothing.

Each recommendation shows chosen agent, eligible alternatives, source/timestamp
of availability evidence, outcome sample counts, rule/model version and whether
the model abstained or the validator fell back. Avoid invented confidence or
quota percentages. Explain what data is used and how to clear it.

Every user action has a console control and a CLI counterpart calling the same
service: status, configure, check, recommend, evaluate, inspect outcomes, clear
memory and disable. Use a `whyline coordinator` command group. Existing Telegram
and connector workflows use shared workflow-preparation logic, not separate
coordinators. Do not add new remote-admin tools or Telegram commands in v1.

## Shared contracts and execution authority

Prefer a small `whyline/coordinator/` package with typed contracts, settings,
outcomes, availability, policy, local runtime, evaluation and a shared service.
Names may follow established conventions discovered during implementation.

An input contains canonical project/run identity, requested phase and roles,
explicit user choices, enabled candidates and bounded factual memory. An output
contains a role assignment proposal, bounded plain-text explanation, evidence
references and abstention reason. It never contains shell commands, executable
code, permissions, release flags, new project roots or provider credentials.

Validate proposals against a fresh eligibility snapshot before saving or using
them. Global provider enablement, project scope, role/independence constraints,
configured adapters, capabilities, availability and explicit choices are hard
filters. A disabled provider cannot be reenabled by any model or project record.
Unknown login/quota state is labelled unknown, not silently asserted ready.
Unknown is not automatically unavailable: follow the adapter's established
preflight/attempt policy, preserve uncertainty, and do not invent a login probe.

Precedence: permissions and eligibility → explicit role choices → existing
configured team/backup constraints → validated recommendation for Auto roles →
existing deterministic fallback. The model can rank candidates inside this
boundary; it cannot broaden the boundary. If none are eligible, wait or report a
setup problem. Switching providers must respect each provider's limits and terms.

Resolve and freeze the selected team at the existing workflow-preparation
boundary. Recheck eligibility before launch; never switch agents in the middle
of a stage. Existing relay failover handles failures using its configured chain;
v1 does not dynamically rewrite relay state or introduce a second scheduler.
Resume retains saved team, project and run identity, subject to current permission
checks; it does not regenerate earlier phases or silently choose a new team.

Permissions, locks, worktree isolation, retry limits, stop/resume, handoffs,
test/review gates, commits, integration and release authorization stay in existing
Whyline/whyline-relay code. No local-model path bypasses a manual check or release
request. All modes remain usable if the local runtime is absent or fails.

## Outcome memory and availability

Use a separate versioned local SQLite database under the private user Whyline
directory, with an isolated test-home override. Do not modify the live inbox
schema or import Telegram/chat history. Canonical project identity must keep
worktrees for one project together while preventing cross-project data leakage.
Project-scoped retrieval is the default; cross-project aggregation is off in v1.

Collection is off by default. Store bounded metadata only: run/task/stage/attempt
identities, task category, provider/model identifier, policy/model version, elapsed
time, observed usage counters with units/source when available, verifier outcome,
review rounds, intervention count and failure class. Do not store source, prompts,
answers, credentials or free-form transcripts. A job being queued, a process
exiting zero or an agent saying "passed" is not verified task completion.

Use existing engine evidence, deduplicate retries/events by stable identifiers,
and represent pending, unknown, cancelled and unavailable explicitly. Distinguish
infrastructure/authentication/usage-limit failures from code/review failures.
Do not count unavailable usage as zero or derive exact subscription balances.
Recompute aggregates after deletion. Default retention is 30 days and at most
10,000 event records per project; enforce both. Settings can reduce retention.
Clearing memory stops in-flight samples from reinserting pre-clear records;
turning collection off stops later collection without silently deleting history.
No telemetry, upload or provider-output import is added.

Reuse `account.py` enablement/readiness and adapter-derived limit observations.
Current Grok/Antigravity detection cannot establish login readiness like the
Claude/Codex checks; preserve that distinction. Use bounded cached evidence with
timestamps. No repeated model calls to poll provider availability. Check only
enabled providers, and do not bypass existing concurrency protections.

## Local runtime and memory use

Support one narrow local text-generation protocol first, through an existing
loopback-only endpoint with an explicitly selected installed model. No mandatory
runtime dependency, managed daemon, cloud fallback or automatic download in v1.
Document that a local HTTP interface is an API, but needs no paid provider API
key; do not market it as literally using no APIs.

Validate endpoint locality (including redirects/proxies), fixed request/response
shape, output size, context budget and timeout. The runtime has no tools or file
access granted by Whyline. Only bounded coordinator metadata is sent. Reject
malformed/extra action fields, unsupported model responses and out-of-scope
choices. One inference per recommendation, no recursive repair loop. On failure
use deterministic fallback, explain it and keep the UI responsive.

Memory may supply task-category counts, recent verified outcomes and explicit
preferences; it is evidence, never instructions. Handle malicious explanations,
provider identifiers and stored text as untrusted data, including terminal markup.
Sparse samples, changed model versions and incomparable tasks must not become
confident claims of provider superiority. User preferences remain authoritative.

## Evaluation and activation

Create replay/shadow reports comparing current rules with local advice. Record
invalid proposals, guard violations, abstentions, inference time and fallback
rate. Real task success, interventions, review rounds, observable usage and total
elapsed time require actual observed runs; a shadow suggestion does not establish
what would have happened had it executed. State that counterfactual limitation.

Fix evaluation cases/criteria before trying candidate configurations; hold back
projects or later time periods from policy tuning. Version the dataset, policy,
model identity and settings. Fake runtimes validate integration, not model quality.
Evaluation data remains local and is not exported as training material.

Live activation requires zero observed guard violations, no unresolved critical
regression, performance within the user's configured latency budget, and an
explicit acceptance decision referencing a report. These gates are necessary,
not proof of general quality. Promotion never happens merely because the model
reports confidence. Changing model, endpoint, policy or relevant scope invalidates
the accepted evaluation; fall back to advice until reviewed again. An off switch
immediately blocks future local recommendations without interrupting a safe
already-running relay stage or altering its commit/release policy.

## Delivery and later work

Ship the rules/telemetry baseline, optional local advice and controlled opt-in
routing as one reviewed feature. No actual model has been selected or installed.
Hardware suitability and useful recommendation quality remain empirical questions.
Do not publish or bump versions under this planning request; a release is a
separate authorized checkpoint after implementation and verification.

Weight training, synthetic teacher data, reinforcement learning, autonomous
self-editing, cloud inference and dynamic mid-stage agent reassignment are
non-goals. Revisit training only under a new design with permitted data,
provider/model-license review, demonstrated need and independent validation.
