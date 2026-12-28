"""The product backlog: a Markdown table under docs/product/backlog.md."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
import re

from whyline.sdlc import product

BACKLOG_FILE = "backlog.md"

PRIORITIES: tuple[str, ...] = ("Now", "Next", "Later")
SIZES: tuple[str, ...] = ("Small", "Feature", "Large")
STATUSES: tuple[str, ...] = ("open", "done", "dropped")

TITLE_MAX = 80
OUTCOME_MAX = 200

_COLUMNS: tuple[str, ...] = (
    "ID",
    "Title",
    "Outcome",
    "Priority",
    "Size",
    "Source",
    "Status",
)
_ID_RE = re.compile(r"^B(\d+)$")
_PLANNED_RE = re.compile(r"^planned:[A-Za-z0-9][A-Za-z0-9._-]*$")
_SEP_CELL_RE = re.compile(r"^:?-{3,}:?$")

_PRIORITY_MAP = {p.lower(): p for p in PRIORITIES}
_SIZE_MAP = {s.lower(): s for s in SIZES}

_UPDATABLE_FIELDS = frozenset({"title", "outcome", "priority", "size", "source", "status"})

try:
    import whyline.raaid  # noqa: F401

    _HAS_RAAID = True
except ImportError:
    _HAS_RAAID = False


@dataclass(frozen=True)
class Row:
    id: str
    title: str
    outcome: str
    priority: str = "Later"
    size: str = "Feature"
    source: str = "typed"
    status: str = "open"


def path_for(docs: Path) -> Path:
    return Path(docs) / product.PRODUCT_DIR / BACKLOG_FILE


def _clean(text: str, *, limit: int | None = None) -> str:
    cleaned = re.sub(r"[\r\n]+", " ", str(text or ""))
    cleaned = cleaned.replace("|", "/")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if limit is not None and len(cleaned) > limit:
        cleaned = cleaned[:limit].rstrip()
    return cleaned


def _norm_priority(value: str) -> str:
    key = _clean(value).lower()
    if key not in _PRIORITY_MAP:
        raise ValueError(f"Unknown priority {value!r}; expected one of: {', '.join(PRIORITIES)}.")
    return _PRIORITY_MAP[key]


def _norm_size(value: str) -> str:
    key = _clean(value).lower()
    if key not in _SIZE_MAP:
        raise ValueError(f"Unknown size {value!r}; expected one of: {', '.join(SIZES)}.")
    return _SIZE_MAP[key]


def _norm_status(value: str) -> str:
    cleaned = _clean(value)
    low = cleaned.lower()
    if low in STATUSES:
        return low
    if _PLANNED_RE.match(cleaned):
        return cleaned
    raise ValueError(
        f"Unknown status {value!r}; expected open, planned:<slug>, done, or dropped."
    )


def _split_row(line: str) -> list[str] | None:
    stripped = line.strip()
    if not stripped.startswith("|") or not stripped.endswith("|"):
        return None
    cells = [cell.strip() for cell in stripped[1:-1].split("|")]
    return cells


def _is_header(line: str) -> bool:
    cells = _split_row(line)
    if cells is None or len(cells) != len(_COLUMNS):
        return False
    return tuple(c.lower() for c in cells) == tuple(c.lower() for c in _COLUMNS)


def _is_separator(line: str) -> bool:
    cells = _split_row(line)
    if cells is None or len(cells) != len(_COLUMNS):
        return False
    return all(_SEP_CELL_RE.match(c) for c in cells)


def _parse(text: str) -> tuple[list[str], list[Row], list[str]]:
    """Split backlog.md into (lines_before, rows, lines_after)."""
    lines = text.splitlines()
    for i in range(len(lines) - 1):
        if _is_header(lines[i]) and _is_separator(lines[i + 1]):
            before = lines[:i]
            parsed: list[Row] = []
            j = i + 2
            while j < len(lines):
                cells = _split_row(lines[j])
                if cells is None or len(cells) != len(_COLUMNS):
                    break
                parsed.append(
                    Row(
                        id=cells[0],
                        title=cells[1],
                        outcome=cells[2],
                        priority=cells[3],
                        size=cells[4],
                        source=cells[5],
                        status=cells[6],
                    )
                )
                j += 1
            after = lines[j:]
            return before, parsed, after
    return lines, [], []


def _format_table(items: list[Row]) -> list[str]:
    lines = [
        "| " + " | ".join(_COLUMNS) + " |",
        "| " + " | ".join("---" for _ in _COLUMNS) + " |",
    ]
    for item in items:
        cells = (
            item.id,
            _clean(item.title, limit=TITLE_MAX),
            _clean(item.outcome, limit=OUTCOME_MAX),
            item.priority,
            item.size,
            _clean(item.source),
            item.status,
        )
        lines.append("| " + " | ".join(cells) + " |")
    return lines


def _read(docs: Path) -> tuple[list[str], list[Row], list[str]]:
    path = path_for(docs)
    if not path.is_file():
        return ["# Product backlog", ""], [], []
    return _parse(path.read_text(encoding="utf-8"))


def _write(docs: Path, before: list[str], items: list[Row], after: list[str]) -> None:
    path = path_for(docs)
    path.parent.mkdir(parents=True, exist_ok=True)
    table = _format_table(items)
    parts: list[str] = []
    if before:
        parts.extend(before)
    parts.extend(table)
    if after:
        parts.extend(after)
    path.write_text("\n".join(parts) + "\n", encoding="utf-8")


def _next_id(items: list[Row], other: list[str] = ()) -> str:
    """The next free id. `other` is the text around the table: a row edited by hand can end up there."""
    highest = max((int(n) for line in other for n in re.findall(r"^\s*\|\s*B(\d+)\s*\|", line)), default=0)
    for item in items:
        match = _ID_RE.match(item.id)
        if match:
            highest = max(highest, int(match.group(1)))
    return f"B{highest + 1}"


def _priority_rank(priority: str) -> int:
    try:
        return PRIORITIES.index(priority)
    except ValueError:
        return len(PRIORITIES)


def _insert_at_priority_end(items: list[Row], row: Row) -> list[Row]:
    rank = _priority_rank(row.priority)
    insert_at = len(items)
    for idx, existing in enumerate(items):
        if _priority_rank(existing.priority) > rank:
            insert_at = idx
            break
    result = list(items)
    result.insert(insert_at, row)
    return result


def rows(docs: Path) -> list[Row]:
    _, items, _ = _read(docs)
    return items


def add(
    docs: Path,
    *,
    title: str,
    outcome: str,
    priority: str = "Later",
    size: str = "Feature",
    source: str = "typed",
) -> Row:
    clean_title = _clean(title, limit=TITLE_MAX)
    if not clean_title:
        raise ValueError("Title cannot be empty.")
    clean_outcome = _clean(outcome, limit=OUTCOME_MAX)
    clean_priority = _norm_priority(priority)
    clean_size = _norm_size(size)
    clean_source = _clean(source) or "typed"

    before, items, after = _read(docs)
    if clean_source != "typed":
        for existing in items:
            if clean_source.startswith("follow-up "):
                if existing.source == clean_source and existing.title == clean_title:
                    return existing
            elif existing.source == clean_source:
                return existing

    created = Row(
        id=_next_id(items, [*before, *after]),
        title=clean_title,
        outcome=clean_outcome,
        priority=clean_priority,
        size=clean_size,
        source=clean_source,
        status="open",
    )
    updated = _insert_at_priority_end(items, created)
    _write(docs, before, updated, after)
    return created


def update(docs: Path, row_id: str, **fields) -> Row:
    unknown = set(fields) - _UPDATABLE_FIELDS
    if unknown:
        raise ValueError(f"Unknown backlog field(s): {', '.join(sorted(unknown))}.")

    before, items, after = _read(docs)
    index = next((i for i, item in enumerate(items) if item.id == row_id), None)
    if index is None:
        raise ValueError(f"No backlog item {row_id!r}.")

    current = items[index]
    changes: dict[str, str] = {}
    if "title" in fields:
        clean_title = _clean(fields["title"], limit=TITLE_MAX)
        if not clean_title:
            raise ValueError("Title cannot be empty.")
        changes["title"] = clean_title
    if "outcome" in fields:
        changes["outcome"] = _clean(fields["outcome"], limit=OUTCOME_MAX)
    if "priority" in fields:
        changes["priority"] = _norm_priority(fields["priority"])
    if "size" in fields:
        changes["size"] = _norm_size(fields["size"])
    if "source" in fields:
        clean_source = _clean(fields["source"]) or "typed"
        if clean_source != "typed" and any(
            item.source == clean_source and item.id != row_id for item in items
        ):
            raise ValueError(f"Backlog already has an item with source {clean_source!r}.")
        changes["source"] = clean_source
    if "status" in fields:
        changes["status"] = _norm_status(fields["status"])

    updated_row = replace(current, **changes)
    if "priority" in changes and changes["priority"] != current.priority:
        remaining = items[:index] + items[index + 1 :]
        items = _insert_at_priority_end(remaining, updated_row)
    else:
        items[index] = updated_row
    _write(docs, before, items, after)
    return updated_row


def move(docs: Path, row_id: str, before_id: str | None) -> Row:
    before, items, after = _read(docs)
    index = next((i for i, item in enumerate(items) if item.id == row_id), None)
    if index is None:
        raise ValueError(f"No backlog item {row_id!r}.")

    moving = items[index]
    if before_id == row_id:
        return moving

    remaining = items[:index] + items[index + 1 :]
    if before_id is None:
        updated_items = _insert_at_priority_end(remaining, moving)
        _write(docs, before, updated_items, after)
        return moving

    target_index = next((i for i, item in enumerate(remaining) if item.id == before_id), None)
    if target_index is None:
        raise ValueError(f"No backlog item {before_id!r}.")

    target = remaining[target_index]
    moved = replace(moving, priority=target.priority) if moving.priority != target.priority else moving
    remaining.insert(target_index, moved)
    _write(docs, before, remaining, after)
    return moved


def drop(docs: Path, row_id: str, reason: str) -> Row:
    clean_reason = _clean(reason)
    if not clean_reason:
        raise ValueError("Reason cannot be empty.")

    before, items, after = _read(docs)
    index = next((i for i, item in enumerate(items) if item.id == row_id), None)
    if index is None:
        raise ValueError(f"No backlog item {row_id!r}.")

    current = items[index]
    if current.outcome:
        new_outcome = _clean(f"{current.outcome} (dropped: {clean_reason})", limit=OUTCOME_MAX)
    else:
        new_outcome = _clean(f"dropped: {clean_reason}", limit=OUTCOME_MAX)
    dropped = replace(current, status="dropped", outcome=new_outcome)
    items[index] = dropped
    _write(docs, before, items, after)
    return dropped


def from_idea(
    docs: Path,
    idea,
    *,
    priority: str = "Later",
    size: str = "Feature",
) -> Row:
    idea_id = idea["id"] if isinstance(idea, dict) else idea.id
    raw_title = idea.get("title", "") if isinstance(idea, dict) else getattr(idea, "title", "")
    raw_text = (
        idea.get("original_text", "")
        if isinstance(idea, dict)
        else getattr(idea, "original_text", "")
    )
    title = raw_title or raw_text or f"Idea {idea_id}"
    outcome = raw_text or raw_title
    return add(
        docs,
        title=title,
        outcome=outcome,
        priority=priority,
        size=size,
        source=f"idea {idea_id}",
    )


if _HAS_RAAID:

    def from_raaid(
        docs: Path,
        item,
        *,
        priority: str = "Later",
        size: str = "Feature",
    ) -> Row:
        item_id = item["id"] if isinstance(item, dict) else item.id
        raw_title = item.get("title", "") if isinstance(item, dict) else getattr(item, "title", "")
        raw_detail = (
            item.get("detail", "") if isinstance(item, dict) else getattr(item, "detail", "")
        )
        title = raw_title or raw_detail or f"RAAID {item_id}"
        outcome = raw_detail or raw_title
        return add(
            docs,
            title=title,
            outcome=outcome,
            priority=priority,
            size=size,
            source=f"RAAID {item_id}",
        )
else:
    globals().pop("from_raaid", None)
