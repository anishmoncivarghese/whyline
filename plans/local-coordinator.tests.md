# Local coordinator acceptance scenarios

Companion to `local-coordinator.plan.md`. All scenarios are automatic with
isolated test homes, synthetic metadata, fake adapters and local test servers.
They prove implementation behavior, not real-model quality or subscription savings.

- [ ] LOC-T1: Default compatibility and transactional controls
  covers: LOC-1
  kind: auto
  steps:
    - Load an existing installation with no coordinator settings and inspect status.
    - Save/cancel modes and malformed settings through console and CLI service paths.
  expected:
    - Existing explicit teams/launch behavior remain unchanged with no inference or collection.
    - Save is atomic, Cancel preserves settings and invalid requests launch no work.

- [ ] LOC-T2: Private idempotent outcome memory and deletion
  covers: LOC-2
  kind: auto
  steps:
    - Ingest concurrent duplicate and out-of-order events across worktrees and projects.
    - Enforce age/count caps, clear records during an in-flight sample and turn collection off.
  expected:
    - Stable identities deduplicate observations and scope retrieval to the canonical project.
    - Bounded metadata excludes transcripts/secrets; clear prevents old records returning and rebuilds aggregates.

- [ ] LOC-T3: Eligibility is factual and authoritative
  covers: LOC-3
  kind: auto
  steps:
    - Vary enabled, missing, auth-required, unknown, busy and usage-limited provider states.
    - Rank candidates with sparse outcomes, explicit roles and reviewer constraints.
  expected:
    - Disabled providers are neither checked nor selected and unknown readiness remains honest.
    - Hard constraints beat rankings; empty candidate sets launch nothing and failure classes stay distinct.

- [ ] LOC-T4: Optional local runtime is bounded and isolated
  covers: LOC-4
  kind: auto
  steps:
    - Exercise a fake loopback endpoint with valid, slow, malformed, huge and interrupted replies.
    - Try remote URLs, redirects, proxy routing and unsupported protocol/model responses.
  expected:
    - Check is cancellable and settings stay responsive; requests contain bounded allowed metadata only.
    - Nonlocal destinations are refused and runtime failures use rules without downloads or paid-provider calls.

- [ ] LOC-T5: Shadow evaluation never becomes execution
  covers: LOC-5
  kind: auto
  steps:
    - Compare frozen rules and fake model recommendations on versioned held-out fixtures.
    - Inject commands, scope changes, disabled choices and misleading self-reported scores.
  expected:
    - Advice changes no assignment and invalid proposals are rejected without recursive retries.
    - Reports distinguish observable metrics from counterfactual claims and identify all configuration versions.

- [ ] LOC-T6: Opt-in routing preserves engine authority and resume identity
  covers: LOC-6
  kind: auto
  steps:
    - Activate against an accepted matching report and prepare a workflow with explicit and Auto roles.
    - Change enablement/model/settings, resume, disable routing and attempt unauthorized publication.
  expected:
    - Only eligible Auto roles are filled; stale activation cannot route and explicit selections remain fixed.
    - Resume preserves scope/team and normal gates; the model cannot expand permissions or authorize release.

- [ ] LOC-T7: Durable evidence across launch surfaces and failures
  covers: LOC-7
  kind: auto
  steps:
    - Launch fake workflows through console, existing Telegram and installed connector entry points.
    - Replay worker crashes, retry/resume, rejected reviews, unknown usage and unavailable outcome storage.
  expected:
    - Shared observations count attempts/tasks correctly without double-counting parent and relay success.
    - Evidence loss is visible but does not corrupt execution; no model prose is treated as verified completion.

- [ ] LOC-T8: Cross-mode regression and small-terminal behavior
  covers: LOC-8
  kind: auto
  steps:
    - Run all scenarios plus failover/release-guard integration and full pytest regressions.
    - At 80x24 and 120x40 inspect settings, memory, reports, activation and disable controls under slow checks.
  expected:
    - No new regression or authority bypass occurs; all controls are reachable and workers cancel safely.
    - Evidence lists actual test results with no live provider, model download or real user-setting effects.

- [ ] LOC-T9: Clean package and truthful documentation
  covers: LOC-9
  kind: auto
  steps:
    - Build/inspect distributions and install local artifacts in an isolated environment without a runtime.
    - Compare documented settings/actions, defaults and limitations with the verified implementation.
  expected:
    - Normal Whyline works without a local model and distributions contain no private outcomes or weights.
    - Docs distinguish factual memory from training and no production activation or publication is performed.
