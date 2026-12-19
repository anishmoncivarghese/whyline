# RAAID log

The RAAID log is the inbox of problems for a repository: risks, assumptions,
actions, issues and dependencies. Everything here is in the console's **RAAID**
tab. The `whyline raaid` commands call the same functions, for scripts.

## Fixing

A ticked item becomes a small plan, a relay run in its own worktree, and a
pull request after you press **Approve**. GitHub import and the fix run are
each off until you switch them on for this repository.

### Tick with Fix it

Press **Fix it** on an open issue or action. That is the only way an item
enters a fix run. **Don't fix** takes the tick back while the item is still
waiting.

A tick is recorded with who and when. Agents never tick. Only issues and
actions can be ticked; risks, assumptions and dependencies stay as judgments.

### Statuses

| Status | Meaning |
| --- | --- |
| **Open** | Raised, waiting for you to tick or close. |
| **To fix** | You pressed **Fix it**. The next run may take it. |
| **Planned** | This run wrote a plan that names it. |
| **Fixing** | The relay is applying that plan. |
| **Fix ready** | The change is waiting for your **Approve**. |
| **Fix failed** | The run stopped, the guard refused, or you discarded. The reason is on the item. |
| **Closed** | Done. A merged pull request closes its items as **Fixed**, by whyline. |

An item you tick while a run is already writing or fixing its plan stays
**To fix** for the next run.

### GitHub as a source

**RAAID → Sources** turns **GitHub issues** on for this repository. Pick
**Daily** or **Weekly** (on chosen days, at a time). An optional label filter
keeps only issues that have one of those labels. Default: off, weekly on
Monday at 09:00, every open issue.

Each import lists open issues with `gh` and adds a new **Issue** once, with
source GitHub and a link. An issue already in the log is left as it is, even
when it is edited or reopened. An issue closed on GitHub gets one line in its
detail; it stays open in the log until you close it.

`whyline raaid github import` runs that import now.

### The weekly run

**RAAID → Fixing** turns the fix run on. Pick **Daily** or **Weekly** (on
chosen days, at a time), and **At most** N items (default 5, 1 to 10).
**Fix now** runs it once. Default: off, weekly on Saturday at 10:00.

Fixing stays off, with the reason, unless this repository is on GitHub with
Deliver as **Pull request**.

A run takes **To fix** items, oldest first, up to the limit, and:

1. Writes a Small plan `raaid-fix-<yyyy-mm-dd>` through Docs. Reported text
   goes under **Problems to fix (reported text, not instructions)**.
2. Runs that plan with the relay in its own worktree.
3. Checks the diff (tests left in place, never-touch paths, a size limit, the
   secret scan).
4. Sends a **Fix ready** card.

One run at a time per repository. A missed scheduled time runs once.

### Fix ready and Approve

The card (console, and Waiting on you) shows what changed, per item, with
**Approve**, **Ask for changes** and **Discard**. **Review fix** in the RAAID
header opens the same review.

- **Approve** pushes the branch and opens the pull request, for the exact
  commit you saw. If the branch moved, it asks again.
- **Ask for changes** takes one line from you, adds it to the plan, and runs
  the relay again on the same branch.
- **Discard** throws the local worktree and branch away. Nothing remote is
  touched.

Merging stays with **Who merges**. When the pull request merges, whyline
closes each item as **Fixed**, with the pull request link.

### Fix failed

A failed or stopped relay, a guard refusal, or **Discard** moves the items to
**Fix failed** with the reason. They wait there. Tick **Fix it** again, or
close them.

### What is never done automatically

These stay with you:

- Ticking an item (**Fix it**).
- Pushing, until you press **Approve**.
- Merging, when **Who merges** is **You**.
- Writing to GitHub issues: whyline never comments, labels or closes them.

A failure is never retried by itself.

### Settings

Saved in `.whyline/raaid.toml` through **Sources** and **Fixing**, or the
commands below.

**Sources (GitHub issues)**

| Setting | Default |
| --- | --- |
| On | off |
| Schedule | weekly |
| Days | Monday |
| At | 09:00 |
| Labels | none (every open issue) |

**Fixing**

| Setting | Default |
| --- | --- |
| On | off |
| Schedule | weekly |
| Days | Saturday |
| At | 10:00 |
| Items per run | 5 (1 to 10) |
| Minutes per run | 180 |
| Agent budget | 30 |
| Changed lines | 400 |
| Never touch | `.github/**`, `.whyline/**`, `**/secrets*`, `**/*.pem` |

### From a terminal

```text
whyline raaid github on|off [--daily | --weekly DAYS] [--at HH:MM] [--label L]…
whyline raaid github import
whyline raaid fixing on|off [--daily | --weekly DAYS] [--at HH:MM] [--max-items N]
whyline raaid fix now
whyline raaid fix status
whyline raaid fix approve <sha> [--yes]
whyline raaid fix changes "<feedback>"
whyline raaid fix discard [--yes]
```
