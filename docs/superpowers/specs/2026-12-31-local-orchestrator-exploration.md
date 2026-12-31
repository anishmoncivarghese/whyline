# Local orchestration for Whyline — parallel research track

Status: historical exploration; memory-first direction accepted on 2027-01-01.
Implementation design: `2027-01-01-local-coordinator-design.md` in this directory.
No weight training is approved.
Date: 2026-12-31.

## Recommendation

Explore an optional, pretrained open-weight local coordinator. Do not start by
training a new foundation model or by continuously retraining on subscription
agent conversations. First establish whether local recommendations improve on
Whyline's existing rules and fallback behavior.

This is independent of the Codex connector lifecycle plan. It does not change the
active relay, select a plan, enable a provider, download weights, run a model,
schedule training or authorize publishing.

## What the user would experience

In Console → Settings → Orchestration, the user could select Rules only, Local
advice (shadow mode), or Local routing. They would select their providers,
priorities, allowed projects and resource limits. A Check button would report
model readiness without blocking the console. No terminal-only setup path.

The user gives Whyline an idea or selects an existing plan. The coordinator
recommends a team based on task type, explicit user preferences, observed past
outcomes and current provider state. Whyline validates the recommendation and
uses the existing lifecycle engines to run it. The console explains each switch.

For example: Claude becomes usage-limited during implementation. If policy and
capabilities permit, Whyline saves the handoff and offers the remaining work to
an enabled Codex or Grok adapter, preserving the task and verification gates.
Antigravity remains an eligible option when enabled and usable. These are
examples, not fixed claims that one provider is always best at a role.

## Division of responsibility

The local model recommends roles, bounded task breakdowns and recovery options.
It emits a typed proposal, not an arbitrary shell command.

Deterministic Whyline code owns provider permissions, role constraints, task
state, locks, worktree isolation, retry ceilings, cancellation, commits and
release authorization. Tests and recorded evidence determine whether work
passed. A model cannot waive a failed gate, expand its permissions, enable an
unselected provider or approve its own update.

If the local model crashes, is slow, produces invalid output or has insufficient
confidence, Whyline falls back to its existing configured rules. Users can turn
it off without losing their plans or history. Do not change an active stage's
agent merely because a later recommendation differs.

## Extend existing infrastructure

- `account.py` distinguishes user enablement and detected readiness. Codex and
  Claude have noninteractive login checks; current Grok and Antigravity status
  cannot establish the same level of readiness. Preserve unknown states.
- `ideas/router.py` already detects usage-limit responses and records cooldowns.
- The relay already owns handoffs, stages, fallbacks and recovery. The connector
  exposes lifecycle operations; it should not become another competing scheduler.
- Existing self-improvement designs cover repository findings and reviewed fixes,
  not model-weight training. Keep those concepts separate in the UI and storage.

Availability should distinguish disabled, missing, authentication required,
ready, busy, usage-limited and unknown. Use actual adapter evidence and its
timestamp. Do not invent remaining subscription percentages or reset times.
Passive status checks must not make billable model turns merely to test access.
If every enabled remote provider is unavailable, wait or ask the user; local
coordination does not create remote capacity or bypass provider limits.

## Benefits to test, not assume

Potential benefits are fewer paid/subscription model turns spent coordinating,
fewer manual recoveries, consistent handoffs, and task-sensitive provider choice.
Local processing can keep routing metadata on the computer, but delegated source
and prompts still go to the chosen provider. It is not an entirely offline system.

Costs include RAM, CPU/GPU time, power use, model downloads, maintenance and a new
failure mode. A small model may choose worse than explicit rules. Coordination
improvements will not eliminate slow test suites or repeated implementation
defects. The feature should remain optional and earn its complexity in trials.

## Improvement is not the same as training

1. **Operational learning:** keep factual outcome statistics and user-approved
   project preferences. Updating a routing table or retrieving a decision note is
   not updating model weights. Respect data retention, provenance and permissions.
2. **Reviewed product improvements:** existing agents may propose ordinary
   Whyline code or playbook changes within their applicable service terms. Route
   those through separate branches, tests and review, not live self-modification.
3. **Possible later weight adaptation:** separate research decision, requiring a
   rights-cleared dataset and compatible model license. Exclude provider outputs,
   corrections, rankings and other derived training signals unless their use is
   explicitly permitted by the applicable agreement. Do not assume that owning
   an output or having a subscription permits distillation.

No unattended weight-update loop is proposed. Any later candidate would need
versioned artifacts, independent held-out evaluation, explicit promotion policy,
rollback and a user-controlled off switch. An improved score on its own reports
is not evidence of improvement. Logs and repository text are untrusted inputs;
they must not redefine the coordinator's permissions or acceptance rules.

## Research sequence

- R0: inventory existing routing and establish a rules-only baseline; measure
  manual intervention, task completion, review rounds, provider usage where
  observable, and elapsed time. Separate model failures from adapter failures.
- R1: choose a small pretrained candidate after checking actual hardware,
  license, runtime support and tool-output reliability. An official Apache-2.0
  candidate such as Qwen3.5-4B is an example to evaluate, not a dependency choice.
- R2: shadow recommendations on approved projects with bounded local resources.
  Do not change live agent assignments. Inspect disagreement with existing rules.
- R3: if evidence supports it, create an implementation specification for opt-in
  typed routing with deterministic validation, console controls and fallback.
- R4: consider weight adaptation only if simpler changes cannot deliver the
  benefit and rights, hardware costs and independent evidence justify it.

Use different projects or time periods for evaluation than those used to tune
routing choices. Record failures and resource cost as well as success. There is
no assertion yet that a local model outperforms the existing system.

## Sources and constraints checked

- Official [Qwen3.5-4B model card](https://huggingface.co/Qwen/Qwen3.5-4B):
  an open-weight, Apache-2.0 candidate. Suitability for Whyline is unproven.
- Official [MLX-LM adaptation documentation](https://github.com/ml-explore/mlx-lm/blob/main/mlx_lm/LORA.md):
  demonstrates local adapter-training mechanisms, not compatibility or acceptable
  resource use for a particular Whyline model/hardware combination.
- [OpenAI Usage Policies](https://openai.com/policies/usage-policies/) restrict
  using models or outputs as training material/signals for substitute models,
  including later reuse of evaluation outputs, subject to applicable exceptions.
- [Anthropic Consumer Terms](https://www.anthropic.com/legal/consumer-terms)
  restrict competing product/model development and training. Check the actual
  agreement for the intended use. Grok and Antigravity permissions have not been
  assessed in this exploration; do not assume permission from the other sources.

## Next decision

The user accepted the memory-first direction on 2027-01-01. The implementation
design and `plans/local-coordinator.plan.md` now define the separate track,
including baseline and evaluation gates. Keep the Codex connector and active
relay independent. Neither live activation nor weight training has started.
