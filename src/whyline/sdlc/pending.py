"""Commit the files the backlog and the Accept step leave behind, before a relay or release starts."""
from __future__ import annotations

import subprocess
from pathlib import Path

from whyline.sdlc import backlog, docset as docset_mod, product
from whyline.sdlc.docset import Status


def _paths(root: Path) -> list[str]:
    rels = [f"{product.PRODUCT_DIR}/{backlog.BACKLOG_FILE}", f"{product.PRODUCT_DIR}/{product.META_FILE}"]
    found = [rel for rel in rels if (root / rel).is_file()]
    for made in docset_mod.all_sets(root):
        folder = root / docset_mod.SDLC_DIR / made.slug
        built = made.document("build-record")
        # A set still being written is committed by its own approvals; only evidence is ours.
        whole = built is not None and built["status"] == Status.APPROVED.value
        start = folder if whole else folder / "evidence"
        found += [p.relative_to(root).as_posix() for p in sorted(start.rglob("*")) if p.is_file()]
        if whole:
            for kind in ("plan", "tests"):
                rel = f"{docset_mod.PLANS_DIR}/{made.slug}.{kind}.md"
                if (root / rel).is_file():
                    found.append(rel)
    return found


def commit(root: Path | str) -> bool:
    """Commit those files, and nothing else, when they have changes.

    A relay and a release refuse a tree with changes, and these are whyline's own. Any
    failure returns False: the caller's own clean-tree check then reports the files.
    """
    root = Path(root)

    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=60)

    try:
        rels = _paths(root)
        if not rels:
            return False
        listed = git("status", "--porcelain", "-z", "--untracked-files=all", "--", *rels)
        if listed.returncode != 0:
            return False
        changed = [entry[3:] for entry in listed.stdout.split("\0") if len(entry) > 3]
        changed = [rel for rel in changed if rel in rels]
        if not changed or git("add", "--", *changed).returncode != 0:
            return False
        return git("commit", "-m", "docs: record the backlog and acceptance", "--", *changed).returncode == 0
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return False
