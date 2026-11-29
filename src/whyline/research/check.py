"""Fetch the sources of a research job and check each quote against its page."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from whyline.agents import pagefetch
from whyline.ideas.guard import clean
from whyline.research.report import Finding, Source

_FOLD = str.maketrans({
    "‘": "'", "’": "'", "‚": "'", "‛": "'", "′": "'",
    "“": '"', "”": '"', "„": '"', "‟": '"', "″": '"',
    "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-",
    "―": "-", "−": "-", " ": " ",
})
_PUNCTUATION = re.compile(r"[_]|[^\w\s]", re.UNICODE)


@dataclass(frozen=True)
class PageResult:
    state: str  # ok, blocked, failed
    text: str = ""
    reason: str = ""


def _is_web(ref: str) -> bool:
    return ref.startswith(("http://", "https://"))


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        if os.name != "nt":  # Windows has no fchmod before 3.13 and no mode bits
            os.fchmod(handle.fileno(), 0o600)
        handle.write(text)
    os.replace(tmp, path)


def _load_index(pages_dir: Path) -> dict[str, dict]:
    try:
        data = json.loads((pages_dir / "index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _load_saved(pages_dir: Path, entry: dict, n: int) -> PageResult | None:
    state = entry.get("state")
    if state not in ("ok", "blocked", "failed"):
        return None
    text = ""
    if state == "ok":
        try:
            text = (pages_dir / f"{n}.txt").read_text(encoding="utf-8")
        except OSError:
            return None
    return PageResult(state, text, str(entry.get("reason", "")))


def _read_pack(packs_dir: Path, ref: str) -> PageResult:
    try:
        root = packs_dir.resolve()
        path = (packs_dir / ref).resolve()
        if root not in path.parents:
            return PageResult("failed", reason="that file is not in the pack")
        raw = path.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return PageResult("failed", reason="could not read that file from the pack")
    text, _flagged = clean(raw)
    return PageResult("ok", text)


def fetch_sources(
    sources: list[Source],
    job_dir: Path,
    *,
    now: datetime,
    fetch: Callable = pagefetch.fetch,
) -> dict[int, PageResult]:
    """Read every source once. Web pages already in pages/index.json are not fetched again."""
    pages_dir = job_dir / "pages"
    index = _load_index(pages_dir)
    results: dict[int, PageResult] = {}
    for source in sources:
        key = str(source.n)
        if _is_web(source.ref):
            saved = _load_saved(pages_dir, index[key], source.n) if key in index else None
            if saved is not None and index[key].get("ref") == source.ref:
                results[source.n] = saved
                continue
            page = fetch(source.ref, now=now)
            if page.state == "ok":
                text, _flagged = clean(page.text)
                result = PageResult("ok", text)
            else:
                result = PageResult(page.state, reason=page.reason)
        else:
            result = _read_pack(job_dir / "packs", source.ref)
        if result.state == "ok":
            _write_private(pages_dir / f"{source.n}.txt", result.text)
        index[key] = {"ref": source.ref, "state": result.state, "reason": result.reason}
        results[source.n] = result
    if sources:
        _write_private(pages_dir / "index.json", json.dumps(index, indent=2))
    return results


def normalise(text: str) -> str:
    folded = text.translate(_FOLD).lower()
    return " ".join(_PUNCTUATION.sub("", folded).split())


def mark(findings: list[Finding], pages: dict[int, PageResult]) -> list[Finding]:
    """Mark each finding by whether its quote is in the page it names."""
    normalised: dict[int, str] = {}
    marked: list[Finding] = []
    for finding in findings:
        if finding.mark == "not_found":
            marked.append(finding)
            continue
        page = pages.get(finding.source)
        if page is None or page.state != "ok":
            marked.append(replace(finding, mark="not_checked"))
            continue
        if finding.source not in normalised:
            normalised[finding.source] = normalise(page.text)
        quote = normalise(finding.quote)
        found = bool(quote) and quote in normalised[finding.source]
        marked.append(replace(finding, mark="checked" if found else "not_found"))
    return marked


def counts(findings: list[Finding]) -> dict[int, tuple[int, int]]:
    """Per source: findings checked, findings in all."""
    result: dict[int, tuple[int, int]] = {}
    for finding in findings:
        done, total = result.get(finding.source, (0, 0))
        result[finding.source] = (done + (finding.mark == "checked"), total + 1)
    return result
