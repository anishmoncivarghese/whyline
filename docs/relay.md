# Running a relay and the git flow

**Relay** runs a Markdown plan task by task with the agents you choose. On a
GitHub repository it uses a pull-request git flow by default so `main` stays
clean while work is in progress.

## Starting from the latest `main` and the stale dialog

Before starting a relay, whyline fetches `origin/main` and checks whether your
local `main` is up to date.

If local `main` is behind `origin/main` or has unpushed commits, a **stale
dialog** explains the difference before the run starts so you can pull the
latest `main` (fast-forward) or proceed consciously instead of branching from
stale code.

## Deliver as

In **Relay → Set up** (saved per repository in `.whyline/delivery.toml`),
choose **Deliver as**:

- **Pull request** (`pr`, default on GitHub repositories): each plan runs in
  its own worktree and opens a pull request when it finishes.
- **Straight to main** (`direct`, default when there is no GitHub remote):
  work happens directly on your branch without a pull request.

## The plan worktree and Back

With **Deliver as: Pull request**, starting a plan creates a dedicated git
worktree (`relay/<plan-name>`) branched from `main`. Your main checkout stays
untouched while the relay builds, tests, and reviews.

While working in a plan worktree, press **Back** in the console to return to
your main checkout at any time.

## The pull request panel and Merge

When the relay finishes every task in a plan under **Deliver as: Pull request**,
whyline opens the plan's pull request on GitHub and shows the **pull request
panel** in Relay with the PR link, review status, and CI checks.

Press **Merge** when checks pass. Whyline merges the pull request, safely
fast-forwards your local `main` checkout when it is clean, and cleans up the
plan's worktree.

## Who merges

**Who merges** controls whether you click **Merge** or whyline merges for you
once checks pass:

- **You** (`you`, default): the pull request panel waits for you to press
  **Merge**.
- **Automatic** (`auto`): the pull request panel merges the pull request
  automatically once CI checks pass.

The global default is saved in `~/.whyline/delivery.json` and can be overridden
for a single run in Relay.

## Releasing from `main` and protecting `main`

Once your plan's pull request is merged, release directly from `main`. If
`main` is protected on GitHub, Release opens a small release pull request,
waits for checks, merges it (always waiting for you when **Who merges** is
**You**), and tags the merge commit on `main`. You can turn branch protection
on or undo it from **Release → Set up → GitHub**; see
[docs/release.md](release.md#releasing-from-main-and-protected-main) and
[Cleanup after a release](release.md#cleanup-after-a-release).

## What stays the same with Straight to main

Choosing **Deliver as: Straight to main** keeps the earlier workflow unchanged:
the relay works on its branch without creating a pull request or showing the
pull request panel, Release runs **Bring in main** and pushes directly to
`main`, and the post-release `after` step shows no cleanup line.
