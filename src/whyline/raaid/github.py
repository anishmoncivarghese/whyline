"""Import a repository's open GitHub issues into the RAAID log."""
from __future__ import annotations

import importlib
import json
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from whyline.ideas import guard
from whyline.raaid import settings

LIMIT = 200
TITLE_MAX = 120
BODY_MAX = 4000
FIELDS = "number,title,body,author,labels,url,createdAt,updatedAt"
CLOSED_LINE = "Closed on GitHub on"


@dataclass
class ImportResult:
    added: int = 0
    seen: int = 0
    problems: list[str] = field(default_factory=list)


class _Failed(Exception):
    pass


def _store():
    return importlib.import_module("whyline.raaid.store")


def _gh(run, root: Path, args: list[str]) -> str:
    try:
        done = run(["gh", *args], cwd=str(root), capture_output=True, text=True, timeout=60)
    except FileNotFoundError:
        raise _Failed("gh is not installed") from None
    except (OSError, subprocess.SubprocessError) as exc:
        raise _Failed(f"gh could not run: {exc}") from exc
    if done.returncode != 0:
        why = (done.stderr or done.stdout or "").strip().splitlines()
        raise _Failed(f"gh {args[0]} {args[1]} failed: {why[0] if why else 'exit ' + str(done.returncode)}")
    return done.stdout or ""


def _json(text: str, what: str):
    try:
        return json.loads(text)
    except ValueError as exc:
        raise _Failed(f"gh {what} gave output that is not JSON: {exc}") from exc


def _labels(issue: dict) -> set[str]:
    return {l.get("name", "") for l in issue.get("labels") or [] if isinstance(l, dict)}


def _body(text: str, url: str) -> str:
    cleaned, _flagged = guard.clean(text or "")
    if len(cleaned) > BODY_MAX:
        cleaned = cleaned[:BODY_MAX] + f"… (cut; full text at {url})"
    return cleaned


def _fetch(root: Path, run, wanted: tuple[str, ...]) -> tuple[str, list[dict]]:
    repo = _json(_gh(run, root, ["repo", "view", "--json", "nameWithOwner"]), "repo view")
    slug = repo.get("nameWithOwner") if isinstance(repo, dict) else None
    if not isinstance(slug, str) or not slug:
        raise _Failed("gh repo view did not name the repository")
    args = ["issue", "list", "--state", "open", "--limit", str(LIMIT), "--json", FIELDS]
    for label in wanted:
        args += ["--label", label]
    issues = _json(_gh(run, root, args), "issue list")
    if not isinstance(issues, list):
        raise _Failed("gh issue list did not give a list")
    issues = [i for i in issues if isinstance(i, dict) and isinstance(i.get("number"), int)]
    if wanted:
        issues = [i for i in issues if _labels(i) & set(wanted)]
    return slug, issues


def import_issues(root, *, run=subprocess.run, now=datetime.now) -> ImportResult:
    root = Path(root)
    result = ImportResult()
    try:
        wanted = settings.load(root).github.labels
    except settings.SettingsError as exc:
        result.problems.append(str(exc))
        return result
    try:
        slug, issues = _fetch(root, run, wanted)
        store = _store()
        known = {i.key: i for i in store.load(root) if getattr(i, "key", None)}
        result.seen = len(issues)
        listed = set()
        for issue in issues:
            number = issue["number"]
            key = f"gh:{slug}#{number}"
            listed.add(key)
            if key in known:
                continue
            url = str(issue.get("url") or "")
            author = issue.get("author") or {}
            by = (author.get("login") if isinstance(author, dict) else None) or "github"
            store.add(root, "issue", str(issue.get("title") or "")[:TITLE_MAX],
                      detail=_body(str(issue.get("body") or ""), url), severity="major",
                      source={"type": "github", "url": url, "ref": f"#{number}"}, key=key, by=by)
            result.added += 1
        if len(issues) < LIMIT:
            today = now().strftime("%Y-%m-%d")
            prefix = f"gh:{slug}#"
            for key, item in known.items():
                if not key.startswith(prefix) or key in listed or item.status != "open":
                    continue
                if CLOSED_LINE in (item.detail or ""):
                    continue
                detail = (item.detail or "").rstrip()
                line = f"{CLOSED_LINE} {today}."
                store.edit(root, item.id, detail=f"{detail}\n{line}" if detail else line, by="whyline")
    except _Failed as exc:
        result.problems.append(str(exc))
        result.added = 0
    except Exception as exc:  # the heartbeat must never be stopped by an import
        result.problems.append(f"GitHub import failed: {exc}")
    return result


__all__ = ["ImportResult", "import_issues"]
