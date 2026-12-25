"""Export the RAAID log as Markdown and Word."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from whyline.agents import convert
from whyline.raaid import store as raaid_store
from whyline.raaid.store import Item, Kind

_KIND_HEADINGS: dict[Kind, str] = {
    Kind.RISK: "Risks",
    Kind.ASSUMPTION: "Assumptions",
    Kind.ACTION: "Actions",
    Kind.ISSUE: "Issues",
    Kind.DEPENDENCY: "Dependencies",
}


@dataclass
class ExportResult:
    files: list[Path] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def default_out_dir() -> Path:
    return Path.home() / "Downloads"


def _cell(value: str) -> str:
    return " ".join(value.splitlines()).replace("|", "\\|").strip() or "-"


def _raised(item: Item) -> str:
    date = item.raised_at[:10] if item.raised_at else ""
    by = item.raised_by.strip() if item.raised_by else ""
    if date and by:
        return f"{date} ({by})"
    return date or by or "-"


def _status(item: Item) -> str:
    if item.status != "closed":
        return raaid_store.display_status(item)
    outcome = (item.outcome or "").strip()
    reason = (item.reason or "").strip()
    if outcome and reason:
        return f"{outcome}: {reason}"
    if outcome:
        return outcome
    if reason:
        return f"Closed: {reason}"
    return "Closed"


def to_markdown(items: Iterable[Item], *, title: str = "RAAID log") -> str:
    """Render RAAID items as Markdown: one section per kind, open items first then closed."""
    by_kind: dict[Kind, list[Item]] = {kind: [] for kind in Kind}
    for item in items:
        by_kind[item.kind].append(item)

    parts: list[str] = [f"# {title}"]
    for kind in Kind:
        heading = _KIND_HEADINGS[kind]
        group = by_kind[kind]
        parts.append(f"## {heading}")
        if not group:
            parts.append("None.")
            continue
        ordered = [it for it in group if it.status != "closed"] + [
            it for it in group if it.status == "closed"
        ]
        lines = [
            "| Id | Severity | Title | Source | Raised | Status |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for item in ordered:
            lines.append(
                "| "
                + " | ".join(
                    (
                        _cell(item.id),
                        _cell(item.severity or "-"),
                        _cell(item.title),
                        _cell(raaid_store.source_label(item.source)),
                        _cell(_raised(item)),
                        _cell(_status(item)),
                    )
                )
                + " |"
            )
        parts.append("\n".join(lines))
    return "\n\n".join(parts) + "\n"


def export(root: Path | str, out_dir: Path | None = None) -> ExportResult:
    """Write `raaid-log.md` and `raaid-log.docx` into `out_dir` (default ~/Downloads)."""
    root_path = Path(root)
    out = Path(out_dir) if out_dir is not None else default_out_dir()
    out.mkdir(parents=True, exist_ok=True)
    result = ExportResult()
    items = raaid_store.load(root_path)
    markdown = to_markdown(items, title="RAAID log")
    md_path = out / "raaid-log.md"
    md_path.write_text(markdown, encoding="utf-8")
    result.files.append(md_path)
    word = convert.to_docx(md_path, out / "raaid-log.docx")
    if word is not None and word.is_file() and word.stat().st_size > 0:
        result.files.append(word)
    else:
        result.notes.append("Word could not be written.")
    return result
