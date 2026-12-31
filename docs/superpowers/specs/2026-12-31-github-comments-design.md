# GitHub issues and comments: check daily, answer, fix, and follow up until solved

Status: waiting for the user's approval. Written 2026-12-31. Size: a project (about 12 tasks, one plan).

## Why

People raise issues and leave comments on the user's GitHub projects, and it is easy to miss one or forget it halfway. The user wants an agent to look every day, work out what each one needs, and keep every item in view until it is solved, while they review from Telegram.

## Decided by the user

- An Excel sheet of every issue and comment: who raised it, when, and its status, starting as Open.
- The agent checks the project and suggests an answer: how to solve it, or what change is needed.
- It all goes to Telegram for review, with buttons to reply, or to create the plan and design and then work on it.
- An item stays open, and in every daily report, until it is solved. The report shows progress such as `Task 1 of 4 started`.
- **Auto mode fixes but never publishes.** Every reply, and every change that goes to GitHub, waits for the user.
- **Auto mode starts only on bugs the agent has confirmed in the code.** Change requests wait for a tap.
- It is built into RAAID, not beside it.

## Goals

1. No issue or comment is missed, listed twice, or dropped before it is solved.
2. The user can deal with an item from the phone in one or two taps.
3. One list: RAAID holds the item and its status.

## Not goals

- Discussions, commit comments, and other sites (GitLab, Jira).
- Merging. That stays with the existing **Who merges** setting.
- Answering in real time. It is a daily check, plus **Check now**.

## This has failed if

- anything appears on GitHub that the user did not approve, word for word
- a comment makes the agent do something the user did not ask for
- a draft reply or the agent's private notes end up in the project's repository

## Approaches

| | What it is | Trade-off |
|---|---|---|
| **1. Build into RAAID (chosen)** | One item per conversation in the RAAID log; reuses its fix run and Approve | Least new code and one list. The log is committed to the project, so private text needs its own place |
| 2. A separate inbox | Its own list and screen, handing fixes to RAAID | Keeps questions out of the log, but two lists can disagree |
| 3. A scheduled agent with GitHub access | An ordinary agent with the GitHub connector | Quickest, but tracking depends on the agent's memory and it holds write access |

## What exists today

- `raaid/github.py` imports open issues with `gh issue list`, once each, keyed `gh:<owner>/<repo>#<n>`. It reads no comments.
- `raaid/heartbeat.py` runs the import and the fix run on their schedules; a missed time runs once, later.
- `raaid/fixrun.py` turns ticked items into a plan, runs the relay in its own worktree, checks the result and stops at **Fix ready**. `raaid/changes.py` handles **Approve** (push and pull request), **Ask for changes** and **Discard**, with Telegram cards from `ideas/waiting.py`.
- Fixing needs the project on GitHub with Deliver as **Pull request**.
- `ideas/xlsx.py` writes Excel files without a new dependency.
- Two rules of the RAAID fix plan change here, on purpose:
  - *"A tick is the only door"*: auto mode may now tick a confirmed bug, recorded as ticked by `whyline (auto)`.
  - *"Whyline never writes to GitHub issues"*: it may now post an approved reply and close an issue. Both go through one function, and the existing guard test names it as the only exception.

## How it works

### 1. Setting up

RAAID → **Sources**, for each project: **Issues and comments** on or off, the time (daily), the **agent** and backup, **Auto mode** on or off (default off), and optional labels. **Check now** runs it at once. The same settings exist as `whyline raaid github …` commands.

### 2. The daily check

- It reads issues, comments on issues and pull requests, and code review comments that are new or edited since the last check. The first check takes every open issue and open pull request with a comment.
- **One conversation is one RAAID item.** A new comment updates the item; it never makes a second one.
- **Issues the user raised count too.** Their own comments are read as part of the conversation, but don't need a reply. If theirs is the last word, no reply is drafted. Bots are ignored.
- A pull request opened by whyline's own fix run belongs to the item it fixes.
- At most 10 conversations are looked into per day, newest activity first. The rest are listed as **Not checked yet** and come first the next day. One with nothing new is not looked into again.

### 3. Looking into an item

One read-only agent turn per conversation, on the up-to-date default branch. It returns:

- **type:** Question, Bug, Change request or No action needed
- **finding:** what is going on, with the files it looked at
- **confirmed:** for a bug, yes only when it can name the file and lines and explain how they cause it. whyline checks that those files and lines exist; otherwise it counts as not confirmed
- **proposal:** how to solve it, or what would change
- **reply:** a draft in the language of the comment, which never promises a date

GitHub text is given to the agent as data, cleaned and cut the way the import does today. If neither agent answers, the item stays Open with the reason, and is tried again the next day.

### 4. The report in Telegram

```
mozhima-aac · 3 open, 1 new             [Excel attached]

NEW  #14 App closes when I tap Speak
     by <GitHub name> · 30 Dec · Bug, confirmed
     Cause: no voice is installed
     Reply: "Thanks, I can reproduce this…"
     [Send reply] [Edit] [Fix it] [Skip]

#9   Add a dark theme · Task 1 of 4 started
#11  Backup question  · Waiting for your reply
```

- Up to 5 items that need the user get their own card each day. The others are one line each, with **Show next**.
- With nothing open and nothing new, no report is sent.
- The console shows the same items and buttons, so everything works without Telegram.

### 5. The buttons

- **Send reply** posts exactly the text on the card, from the user's GitHub account through `gh`.
  - If the conversation changed after the draft was made, nothing is posted and a new draft is offered.
  - A reply that looks like it contains a secret is not posted.
  - If whyline stops while posting, it looks for the reply on GitHub before it tries again, so nothing is posted twice.
- **Edit:** the user's next message becomes the reply, shown once more before it can be sent.
- **Fix it** (bugs) ticks the item and starts the fix run now.
- **Create plan** (change requests) writes the design and the plan, and sends them as a document with **Start work**, **Change it** and **Drop**. Nothing is built before **Start work**.
- **Skip** closes the item with a reason. Nothing is posted.
- **No action needed** items get one button, **OK**, which closes them.

Buttons work once and last 24 hours. The next report brings new ones.

### 6. Auto mode

For a confirmed bug, whyline ticks the item and starts the fix run without waiting. It ends at **Fix ready**, where the user chooses **Approve**, **Ask for changes** or **Discard**. All existing limits apply: time, number of agent starts, size of the change, and files it must never touch. At most 2 automatic fixes start per project per day.

One fix runs at a time per project, never beside another relay there, and a new one waits until the last **Fix ready** is answered.

### 7. Until it is solved

| Status | Means |
|---|---|
| Open | New, or not checked yet |
| Waiting for your reply | A draft is ready |
| Waiting for Create plan / Start work | A change request needs the user |
| Task n of m started | The relay is working on it |
| Fix ready | Waiting for Approve |
| Pull request open | Waiting to be merged |
| Fixed, reply waiting | Merged; the closing reply needs the user's OK |
| Fix failed | With the reason; **Try again** or **Skip** |
| Solved / Skipped | Closed |

- A question is solved when its reply is posted. A bug or change is solved when the closing reply is posted, which also closes the issue on GitHub, or when the user closes it without a reply.
- An issue closed on GitHub by anyone closes the item. A new comment from someone else opens it again.
- Every item that isn't solved is in every daily report.

### 8. Excel

One file per project, rebuilt after each check: number, link, type, raised by, date raised, last comment, suggested reply, fix needed, status, plan progress, last update, date solved. A second sheet lists every comment. Text from GitHub is written as text, never as a formula. The file is kept on the Mac, attached to the report, and opened from the console with **Open Excel**.

## Private and public

- **In the project (RAAID log):** what the log holds today: title, the reported text, link, status and plan.
- **Only on the Mac** (`~/.whyline/raaid/github/`, readable only by the user): draft replies, the agent's findings, comments and the Excel file.

## Constraints

- GitHub only through `gh`, already signed in. No new dependency. Works on Windows.
- The Mac must be awake. A missed check runs once when it wakes.
- Tests never contact GitHub or a real agent.
- Before release, one real check on `mozhima-aac`: read-only, nothing posted.

## My calls, to check

The 10 conversations, 5 cards and 2 automatic fixes a day; buttons lasting 24 hours; auto mode off by default; whyline drafting the closing reply after the **merge**, not after the release.

## Left to the builder

The storage format on the Mac, the agent's prompt, and the layout inside the RAAID tab.
