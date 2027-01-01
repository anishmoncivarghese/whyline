# Run order for the plans in this folder

Set on 2026-11-15. Run one plan at a time, top to bottom. Press **Release** at the end of each group. Each plan's own `Runs after` line says the same thing; when you change the order, change both.

Finished plans are in `plans/done/`.

`quick-fixes.plan.md` joins four small plans (console-restart, release-notes-review, relay-live-models, assistant-scheduled-access) so they run in one relay and ship in one release. Their task ids are unchanged. It also carries RDF-1..5: three fixes from releasing 0.3.74, new agents personal by default, and inline agent settings with whyline-relay 0.2.44 as the minimum. `telegram-daily-use.plan.md` does the same for waiting-on-you, plan-queue, assistant-feedback and assistant-router.

`watch-agents.plan.md` was started on 2026-11-17 ahead of agent-setup and check-ins. Check-ins (CKN-1..5) were moved into it so it could carry on, agent-setup ran after it and is done.

On 2026-12-25 seventeen small plans were merged into eight, so there are fewer relay starts and releases. Task ids are unchanged. Older documents may still use the old names:

- `sdlc-product-owner` and `sdlc-evidence` are now `sdlc-owner-evidence`
- `security-earlier`, `release-safety` and `release-supply-chain` are now `release-hardening`
- `agent-profile`, `agent-draft` and `agent-calls` are now `agent-builder`
- `assistant-memory` and `assistant-triggers` are now `assistant-extras`
- `job-search-5a` and `5b` are now `job-search-5-setup`; `5c` and `5d` are now `job-search-6-results-apply`
- `self-improvement-1-checks` and `2-fix` are now `self-improvement-1-find`, and `3-report-console` is now `self-improvement-2-report-console`. The steps that raaid-fix already does were removed from them.

| # | Group | Plan | Tasks | Needs |
|---|---|---|---|---|
| 0 | Done | `done/agent-tools.plan.md` | TLS-1..16 | released as whyline 0.3.74 on 2026-11-15 |
| 1 | Done | `done/quick-fixes.plan.md` | CRS-1..4, NOTE-1..6, LMD-1..2, ASST-24..27, RDF-1..5 (21) | released as whyline 0.3.75 on 2026-11-17 |
| 1b | Done | `done/watch-agents.plan.md` | WCH-1..11, CKN-1..5 (16) | released as whyline 0.3.76. Check-ins (CKN-1..5) ran inside it |
| 1c | Done | `done/agent-setup.plan.md` | PKR-1..4, AMD-1..4, FLD-1..3, SKC-1..6, CON-1..4, MKT-1..3, RSK-1..3, LRV-1..3, DOC-1 (31) | released as whyline 0.3.77 on 2026-11-22 |
| 1d | Done | `done/release-resolve.plan.md` | RSO-1..10 | released |
| 1e | Done | `done/research.plan.md` | RSR-1..12 | released |
| 2 | Done | `done/telegram-daily-use.plan.md` | WAIT-1..7, QUE-1..11, FB-1..7, RT-1..8 (33) | released |
| 3 | Done | `done/raaid-fix.plan.md` | RFX-1..16 | released as whyline 0.3.88, ahead of raaid-log, which it needs before it can be used |
| 3 | Done | `done/sdlc-done.plan.md` | DONE-1..6 | released as whyline 0.3.90 on 2026-12-25, ahead of the plans it reads from; its RAAID, Criteria and Accepted lines start working once those are built |
| 3 | Done | `done/raaid-log.plan.md` | RAAID-1..14 | released as whyline 0.3.91 on 2026-12-26 |
| 3 | Done | `done/sdlc-git-flow.plan.md` | GIT-1..16 | released as whyline 0.3.92 on 2026-12-27 |
| 3 | Done | `done/sdlc-owner-evidence.plan.md` | PO-1..6, EVD-1..5 (11) | released as whyline 0.3.93 on 2026-12-28 |
| 3b | Done | `done/release-hardening.plan.md` | SEA-1..6, SAF-1..6, SUP-1..6 (18) | released as whyline 0.3.94 on 2026-12-29 |
| 4 | Done | `done/agent-builder.plan.md` | PRF-1..5, DRF-1..6, CAL-1..5 (16) | released as whyline 0.3.95 on 2026-12-31 |
| 5 | Done | `done/assistant-extras.plan.md` | MEM-1..6, TRG-1..5 (11) | released as whyline 0.3.96 with the Codex connector |
| 5b | GitHub comments | `github-comments.plan.md` | GHC-1..13 | assistant-extras |
| 6 | Architecture | `architecture.plan.md` | ARC-1..15 | |
| 7 | Workflows | `workflows-2-to-4.plan.md` | WF-15..27, WF-29..34 (19) | |
| 8 | Job search | `job-search-5-setup.plan.md` | CMP-1..2, CVT-1..7, SRCH-1..6, CHK-1..3 (18) | |
| 8 | | `job-search-6-results-apply.plan.md` | JRUN-1..5, PACK-1..2, ASF-1, JSD-1, JAA-1..10 (19) | job-search-5-setup |
| 9 | Self-improvement | `self-improvement-1-find.plan.md` | IMP-2..12, IMP-18, IMP-19, IMP-38..43 (19) | raaid-log (findings go to the log) |
| 9 | | `self-improvement-2-report-console.plan.md` | IMP-24..26, IMP-28..37, IMP-44..46 (16) | part 1 (the backlog it needs shipped in 0.3.93) |
| 10 | Trading desk | `trading-desk.plan.md` | TRD-1..15 | |
| Any time | Done | `done/claude-connector.plan.md` | CNX-1..9 | released as whyline 0.3.89 on 2026-12-22 |
| Any time | Done | `done/windows-release-gate.plan.md` | WIN-1 | done 2026-11-23: three green CI runs on 30c6fa8 with Windows gating; release.yml tests Windows; released as whyline 0.3.82 |

## Rules

- **One relay at a time.** Several plans add the next database version to `src/whyline/ideas/store.py`. Two running side by side would collide.
- **Don't commit to a running relay's branch.** New plans and plan changes go on `main`. The release's Bring in main step carries them over.
- **Groups 6 to 10 don't depend on each other.** They can be reordered. Groups 1 to 5 are in dependency order.
- **Task ids are unique across this folder.** The check-in tasks (in `watch-agents.plan.md`) use CKN, because the job search plans use CHK.
