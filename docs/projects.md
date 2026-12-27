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

- **The project itself:** the folder must be the project's own top folder, not a
  folder inside it or a worktree of it. The console also refuses to park the
  project it has open.
- **GitHub remote:** `origin` must point to GitHub, and Whyline must be able to
  reach it (`git fetch --prune origin` and `gh pr list`). Offline or non-GitHub
  repositories are refused.
- **Unpushed work:** every local branch must be on `origin`, and so must
  commits only a tag or a detached checkout holds. A branch that was deleted on
  GitHub without being merged counts as unpushed.
- **Stashes:** the repository must have no Git stashes.
- **Uncommitted changes:** there must be no modified or untracked files that
  Git does not ignore.
- **Worktrees:** no other worktree of the project may still exist; it would stop
  working without the project folder.
- **Active runs:** no relay may be running or paused, and no release may be
  unfinished.
- **Open relay PRs:** no open pull request from a `relay/*` branch may be
  waiting.

If any check fails, or can't be run, Park stops and lists every blocker. It looks
again right after you confirm, in case something changed while it waited.

### What Park saves and where the archive lives

Whyline collects all gitignored files under `.whyline/` (such as local logs,
caches, and state) into a compressed archive at:

```text
~/.whyline/parked/<safe-key>-<id>.tar.gz
```

Whyline verifies that every expected file is present in the archive before
showing you the summary (folder size, archive size, and local file count). If
verification fails or you cancel, nothing is removed, the new archive is cleaned
up, and the archive from an earlier park stays as it was.

Other files Git ignores, such as `.env` or a local database, are **not** in the
archive. The summary names them so you can copy the ones you need first.
Folders that tools rebuild, such as `.venv` and `node_modules`, are left out of
that list.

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

1. **Check the archive:** a damaged or unsafe archive is refused before anything
   is cloned. If the archive is gone, Reopen carries on and says that your local
   files were not restored.
2. **Clone:** clones the recorded `remote` into the destination folder. If the
   destination already exists and is not empty, Reopen refuses and changes
   nothing.
3. **Restore `.whyline/`:** extracts the saved archive back into `.whyline/`.
   Any archive member with an absolute path, `..` traversal, or link is refused
   before anything is written.
4. **Sync dependencies:** if `uv.lock` exists in the cloned repository, runs
   `uv sync`. If `uv sync` fails, Whyline reports the warning and still
   finishes reopening the project.
5. **Mark active:** marks the project active in `~/.whyline/projects.json` and
   keeps the archive in `~/.whyline/parked/` until the next successful park.
