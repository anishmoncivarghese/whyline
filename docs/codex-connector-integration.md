# Codex connector — verified local integration handoff

Branch: `codex/connector-hardening-20270101`.
Base: `9dd7b61958c1c4ea39e31a77b9368a2b9391a92f`.
Worktree: `/private/tmp/whyline-connector-Yqy7GS/worktree`.
Status: implemented and verified locally; no production release performed.

The user explicitly reserved publication for Claude's other relay. This work did
not bump version 0.3.95, tag, push, publish, change the live Codex registration,
select a live plan or alter the active assistant-extras worktree/handoff.

## Implementation

- Keep Claude's default five read-only question tools; lifecycle tools require
  explicit server enablement. Delegated children cannot start/control workflows.
- Use Codex's supported MCP CLI, preserve unrelated settings and the original
  backup, distinguish disabled/unreadable entries and serialize setup changes.
- Count all active jobs, not a capped history display. OS-owned leases distinguish
  live workers from reused PIDs; one queued job is claimed once. Expired workers
  cannot execute after their startup slot is reused.
- Freeze canonical project, resolved team, execution worktree and selected plan.
  Refuse project remaps, changed teams/plans and disabled providers. Respect the
  existing delivery/worktree policy rather than forcing in-place execution.
- Reuse existing Auto, relay and release engines. Preserve planning questions,
  stage-aware resume, cancellation and original exact release identity/version.
- Verify release-engine completion independently of command exit, and persist
  publication separately from plan bookkeeping. Retry finalization without
  republishing after a crash, archived plan or removed source worktree.
- Refuse unfinished work, open mandatory checks (including all-ticked plans),
  empty/missing plans and unsupported cross-repository delegation. One workflow
  owns one named project; use a separate workflow for another registered project.
- Run workflow UI operations in workers; use enabled/installed agent choices,
  console project/provider setup and responsive small-terminal controls.
- Repair the adjacent Inbox dialog's `_closed` collision with Textual internals,
  exposed by nested project setup. Escape/Cancel now returns to the parent safely.

Named project selection and path containment are not a filesystem security jail.
Actual delegated filesystem permissions still come from the configured agent CLI
and the existing engine. No new arbitrary shell tool or sandbox bypass was added.

## Verification evidence

- Initial targeted baseline: 971 passed, two subprocess checks failed because
  `python` was absent from PATH. Both passed with the project environment on PATH.
- Expanded targeted checkpoint: 988 passed.
- Final focused connector, registration, workflow, Inbox, console and relay-process
  set, including cross-repository and final manual-check regressions: 266 passed.
- Full non-console suite: 5,364 passed, 5 skipped, 13 environment-sensitive failures.
  All 13 passed on rerun with localhost/AppKit permissions and a neutral temporary
  path. One assertion matched the word `whyline` in the temporary folder name;
  no unrelated product code was changed to hide it.
- Full console suite: 2,331 passed, 15 existing warnings, two successful reruns,
  with normal process-inspection permissions. A previous restricted run was
  interrupted and is not claimed as a successful full gate.
- Plan and companion-scenario validation plus `git diff --check`: passed.
- Built wheel and sdist locally. Clean installed MCP STDIO exposes exactly five
  default tools and ten tools with workflows enabled; private developer settings
  are excluded and runtime modules are present.
- Actual Codex CLI Add/Remove smoke used temporary CODEX_HOME only: unrelated
  model/server settings and the original backup were preserved. Real registration
  and the laptop's installed Whyline were not changed.

Tests use fake agents and publishers, plus small real local child processes and
protocol exchanges. The combined fake idea-to-reviewed-code-to-release scenario
verifies wiring, not live subscriptions or a production registry upload. No live
Claude/Grok/Antigravity coding or independent provider review is claimed. This
was Codex implementation, testing and self-review on macOS; the later release
relay must perform its normal integration review/CI and live release checks.

Registration follows [official Codex MCP documentation](https://developers.openai.com/codex/mcp).

## Integration and remaining release work

In a clean integration/release checkout, merge this branch after preserving the
other relay's work. Do not switch, reset, stash or overwrite its active dirty
worktree. Preserve both sides of decision-history appends if they conflict.
Rerun the combined release gate after merging; choose the unused release version
there, then run normal Ready/Rehearse/publish/verification in the release relay.
No published tag/version should be force-replaced.

The memory baseline is separate: `codex/memory-first-baseline-20270101`, commit
`194f3b6`. See its `docs/local-coordinator-integration.md`. It is an initial
metadata/UI slice, not a completed local-model coordinator or training feature.
Integrate it independently if desired, retaining the explicit experimental scope.

The live Codex registration still points at the pre-existing development install.
Use the console's Update action after the release checkout/installed executable
actually contains the integrated changes; do not register a disposable test venv.
