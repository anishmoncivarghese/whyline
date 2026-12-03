# Queue

The queue runs several plans one after another. For each plan it brings in
`main`, runs the relay, and then either releases or carries on to the next
plan. A failure holds the queue where it is and says why. It never skips ahead.

Everything here is in the console's **Queue** screen. The `whyline queue`
commands call the same functions and are for scripts.

## Setting up a queue

Open **Queue** from the Relay screen's buttons, or type `/queue`.

1. **Publishing** is at the top: **Ask me before publishing** (the default) or
   **Publish by itself**.
2. Plans with tasks left are listed in a suggested order: the order of
   `plans/RUN-ORDER.md` when it exists, then each plan's `Runs after` line,
   then by name. Tick the plans to run and use **Up** and **Down** to reorder.
3. For each ticked plan choose **After** (**Release** or **Carry on**),
   **Version** (`patch` or `minor`, shown for Release) and the **Ask me** box.
4. Warnings appear under the rows, then `<n> plans, <m> releases`. Warnings
   never block a start.
5. Press **Start**.

From a terminal:

```text
whyline queue list
whyline queue add plans/quick-fixes.plan.md --after carry-on
whyline queue add plans/release-1.plan.md --bump minor --ask
whyline queue publish ask
whyline queue start
```

A plan is named by its file name or stem. Only plans in `plans/` that still
have tasks left can be queued.

**Start is refused** with the reason when a relay, a release or another queue
is running, when the checkout has uncommitted changes, or when the Ready check
fails for `gh` sign-in or the `origin` remote.

## Release and Carry on

- **Release**: after the plan's relay finishes, the queue runs the release.
- **Carry on**: the plan is done as soon as its relay finishes, and the next
  plan starts without a release. The commits ride along in the next release.

The last plan in the queue always releases. If you pick **Carry on** there,
the screen shows `The last plan always releases` and sets it back.

## Publishing

There are two settings and they combine:

| Queue setting | **Ask me** box on the plan | Before that plan's release |
|---------------|----------------------------|----------------------------|
| Ask me before publishing | any | waits for your go-ahead |
| Publish by itself | ticked | waits for your go-ahead |
| Publish by itself | not ticked | publishes without asking |

Under **Ask me before publishing** the per-plan box is ticked and disabled.

With **Publish by itself**, Start first says `This queue will publish <m>
releases without asking. Each one can't be undone.` with **Start** and **Ask
me before each instead**. On the command line it asks `Start? [y/N]` unless you
pass `--yes`.

**A go-ahead is for one commit.** The queue runs the release's Ready check and
shows `<repo>: <plan> is ready to release as v<version>. <n> tasks, <m>
commits. Checks passed.` Your **Publish** (then **Yes, publish**) is recorded
for that version and that commit only. If HEAD moves before the release runs,
the go-ahead is not used and a new one is asked for.

## What the queue does for each plan

1. **bring-in**: fetches and merges `main` into the branch with
   `merge: bring <branch> in before <plan>`. A plan with no task left after
   that is marked done and the queue goes on.
2. **relay**: runs the same checks the Relay screen's Start runs, then starts
   the relay on the plan and watches it until it ends.
3. **go-ahead**: only when the queue or the plan asks. See above.
4. **release**: the release that `whyline release run --mode auto` runs, with
   every step and check, in the same order. It is never started twice for one
   plan, and `Release when a plan completes` does not start a second one while
   a queue is active.
5. **install-check**: see the next section.

The queue never forces, never deletes a tag or branch and never edits a plan or
code. It removes questions, not checks.

## The install check

After a release the queue installs the published version somewhere clean and
runs it, in an empty temporary folder:

| Target | Command |
|--------|---------|
| PyPI (needs `uv` and `[project.scripts]`) | `uvx --no-cache --from <name>==<version> <first script> --version` |
| npm (needs a `bin` in `package.json`) | `npx --yes <package>@<version> --version` |
| anything else | skipped: `No install check for this target` |

A failure is tried again every 30 seconds for up to 5 minutes, because a
registry's index lags the upload. Each try has a 5-minute limit.

**The setting** is `install_check` under `[release]` in `release.toml`:

```toml
install_check = ""                          # automatic (default)
install_check = "off"                       # no check
install_check = "mytool check --version {version}"   # your command
```

Your command is split into words and run without a shell. `{version}` is
replaced by the version just released.

## When it holds

A hold keeps the queue's place. No later plan starts. The Queue screen shows
the reason, with **Resume queue**, **Skip this plan**, **Stop queue** and
**Open**, which goes to the screen that fixes it (Resolve for a relay hold, the
Release screen for a release hold).

| Stage | Reason | What to do |
|-------|--------|------------|
| bring-in | `Commit or stash these first: <files>` | Commit or stash, then resume. |
| bring-in | `Merge main into <branch> yourself…` (a conflict; the merge is aborted) | Merge by hand, then resume. |
| bring-in | `<plan> is missing after bringing in <branch>`, or a plan that no longer parses | Restore the plan file, then resume. |
| relay | a failed preflight check | Fix what it names, then resume. |
| relay | the relay's own pause line, or `The relay stopped at <task> with <n> tasks left` | Fix it in Resolve and resume the relay, then resume the queue. |
| go-ahead | the Ready check's first failing item | Fix it, then resume to be asked again. |
| go-ahead | `You held the release of v<version>` | Resume to be asked again. |
| release | the failing step's message | Fix it, **Resume release**, then resume the queue. |
| release | `The release of v<version> is stopped; resume it, then resume the queue` | Resume the release first. |
| install-check | `v<version> was published but doesn't install or start: <last 3 lines>` | The release is out. Check the package by hand, then resume. |
| any | `You asked to hold` or `You asked to hold after <plan>` | Resume when ready. |
| any | one line from an unexpected error in the runner, or `The <stage> stage stopped unexpectedly (exit <n>)` | Read `.git/whyline-queue/queue.log`, then resume. |

**Resume** is refused while the cause is still there: `The queue is still
running; hold it first.`, `A merge is in progress. Finish or abort it, then
resume.`, the relay's pause or stop reason, or the release-is-stopped line. A
release you finished by hand is not run again: the queue sees the tag on
`origin` and goes on to the install check.

A hold ends the runner process. **Resume queue** puts the plan back at its
stage; then press **Start it again** (`whyline queue resume`, then `whyline
queue start`) to run on. **Resume** on a Telegram card does both.

## Skip

**Skip this plan** marks the held plan skipped and moves to the next one.

It is **refused after a commit**. Once the plan's relay has made a commit,
later plans may build on it, so the queue says `<plan> has commits; later plans
may build on them. Stop the queue or fix and resume.` Skip works only while
nothing was committed since the relay started, or when the relay never started.

**Stop queue** ends the queue and leaves the checkout and any running relay
alone. It is refused while a release stage is running, because stopping then
could leave the release half done; hold the queue to stop after it.

**Hold** has two forms: **Hold after this plan** waits for the plan to finish,
and **Hold** (`whyline queue hold`) holds when the running stage ends. Neither
interrupts a relay turn or a release.

## Telegram cards

The assistant sends a card for each of these. They follow the Waiting on you
settings in [the assistant doc](assistant.md#waiting-on-you): there is no
separate setting.

| Card | Sent when | Buttons | Setting |
|------|-----------|---------|---------|
| Queue holding | the queue is held. A stopped relay or release sends its own card first. | **Resume** | Relay stopped |
| Go-ahead | the queue waits for your go-ahead; sent again with `Still waiting:` after 6 hours | **Publish**, **Hold** | Release stopped |
| Queue finished | every plan is done: `Queue finished: <n> plans, <m> releases (<versions>), <duration>.` | none | Relay finished |

**Publish takes two taps.** It brings `Release v<version> to <targets>? This
can't be undone.` with **Yes, publish** and **Hold**. Only **Yes** gives the
go-ahead, and the version and commit come from the card, never from message
text. A tap on a card the queue has moved past answers `That card is out of
date.` and does nothing. A message naming a plan never selects one.

## With the console closed

**Start** runs the queue as a separate process, detached from the console, so
closing the console does not stop it. It keeps its state in
`.git/whyline-queue/` (`queue.json`, `runner.lock` and `queue.log`). The Mac
must stay awake: turn on **Awake** for long queues.

If the Mac restarts, the queue is still active but nothing runs it. Open the
Queue screen: it says `The queue isn't running` with **Start it again**.
`whyline queue start` does the same from a terminal.

## The `whyline queue` commands

| Command | What it does |
|---------|--------------|
| `list` | Plans with tasks left, in suggested order |
| `add <plan> [--after release\|carry-on] [--bump patch\|minor] [--ask]` | Add a plan |
| `remove <plan>` | Take a waiting plan out |
| `move <plan> <position>` | Move a waiting plan (positions start at 1) |
| `set <plan> [--after …] [--bump …] [--ask\|--no-ask]` | Change a waiting plan |
| `publish auto\|ask` | The queue's publishing setting |
| `start [--publish auto\|ask] [--yes]` | Check, warn, and start it detached |
| `status` | One line per plan, plus the hold reason or go-ahead text |
| `hold [--after-current]` | Hold the queue |
| `resume` | Go on after a hold |
| `skip` | Skip the held plan (see above) |
| `stop` | End the queue |
| `go-ahead [--yes]` | Show the go-ahead and answer it |

Only a waiting plan can be removed, moved or changed. A refusal prints its
sentence on stderr and exits 1.

## Upgrading the tool the queue runs on

When the repository's own tool is the one running the queue (whyline releasing
whyline), each later plan would still run on the old installed version. The
Queue screen warns `Nothing upgrades the installed tool after a release.` when
the project is `whyline` and the release has no after-commands.

Add an upgrade command to the release's **After-commands** (Release, **Set up**)
or to `after` in `release.toml`:

```toml
[release]
after = ["uv --no-cache tool upgrade whyline"]
```

`uv tool upgrade` sometimes keeps the old version; if so, use
`uv --no-cache tool install --force whyline==<version>`. A console that was
already open shows `restart to use it` after the upgrade; the queue's own
stages start fresh processes and use the new version.
