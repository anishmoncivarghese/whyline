# Projects

Whyline keeps a global list of the repositories you work on in
`~/.whyline/projects.json`. Every time you open the console or switch
repositories, Whyline records or refreshes that project's folder, GitHub
address, current branch, and latest `v*` release tag.

Open **Projects** from the repository bar in the console to see every recorded
project, switch to an active one, park a finished one, or reopen a parked one.
From a terminal, run:

```bash
whyline project list
```

## Parking a project

Parking frees disk space for a repository you are done with for now while
keeping your local gitignored `.whyline/` files safe.

In the console, press **Park…** on an active project. From a terminal, run:

```bash
whyline project park [path]
```

There is no `--yes` flag: parking always asks you to confirm before removing
anything.

### What Park checks

Before creating an archive or asking to remove the folder, Whyline checks that
nothing would be lost:

- **GitHub remote:** `origin` must point to GitHub, and Whyline must be able to
  reach it (`git fetch origin` and `gh pr list`). Offline or non-GitHub
  repositories are refused.
- **Unpushed branches:** every local branch must be pushed to a remote.
- **Stashes:** the repository must have no Git stashes.
- **Uncommitted changes:** there must be no modified or untracked files that
  Git does not ignore.
- **Relay worktrees:** no `relay/*` worktrees may still exist.
- **Active runs:** no relay may be running or paused, and no release may be
  unfinished.
- **Open relay PRs:** no open pull request from a `relay/*` branch may be
  waiting.

If any check fails, Park stops and lists every blocker.

### What Park saves and where the archive lives

Whyline collects all gitignored files under `.whyline/` (such as local logs,
caches, and state) into a compressed archive at:

```text
~/.whyline/parked/<safe-key>.tar.gz
```

Whyline verifies that every expected file is present in the archive before
showing you the summary (folder size, archive size, and local file count). If
verification fails or you cancel, nothing is removed and any newly created
archive is cleaned up.

### Moving to the Trash

- **macOS:** confirming moves the project folder to `~/.Trash`. If a folder
  with the same name already exists in Trash, Whyline adds a UTC timestamp
  suffix so nothing is overwritten.
- **Linux and Windows:** there is no Trash move; you must type the exact folder
  name to permanently delete the folder.

Once the folder is moved or deleted, the project is marked **Parked** in
`~/.whyline/projects.json`.

## Reopening a project

In the console, press **Reopen…** on a parked project. Whyline asks where to
clone it (defaulting to the old folder), shows progress, and opens the project
once it is ready.

From a terminal, run:

```bash
whyline project reopen <key> [--to <folder>]
```

Reopen performs these steps:

1. **Clone:** clones the recorded `remote` into the destination folder. If the
   destination already exists and is not empty, Reopen refuses and changes
   nothing.
2. **Restore `.whyline/`:** extracts the saved archive back into `.whyline/`.
   Any archive member with an absolute path, `..` traversal, or link is refused
   before anything is written.
3. **Sync dependencies:** if `uv.lock` exists in the cloned repository, runs
   `uv sync`. If `uv sync` fails, Whyline reports the warning and still
   finishes reopening the project.
4. **Mark active:** marks the project active in `~/.whyline/projects.json` and
   keeps the archive in `~/.whyline/parked/` until the next successful park.
