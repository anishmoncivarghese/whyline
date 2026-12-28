"""The Docs screen: the product PRD, document sets and earlier plans in three
columns (what, which document, its text). It reads the docs checkout; while a
relay runs in that checkout every action except History and Export is off."""

from __future__ import annotations

import difflib
import importlib
import json
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from types import SimpleNamespace
from pathlib import Path

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (
    Button, Checkbox, Input, Markdown, OptionList, RadioButton, RadioSet, Select, SelectionList,
    Static, TextArea,
)
from textual.widgets.option_list import Option

from whyline.sdlc import accept as accept_mod, backlog as backlog_mod, close as close_mod
from whyline.sdlc import demo as demo_mod, docset, done as done_mod, evidence as evidence_mod, export, github_repo, goldfish, guard, library, owner as owner_mod, stages, templates, trace, workspace
from whyline.sdlc import home as home_mod
from whyline.sdlc import record as record_mod
from whyline.sdlc import product as prd
from whyline.sdlc import retro as retro_mod
from whyline.sdlc import review as review_mod
from whyline.sdlc import runner as runner_mod

PRODUCT = "product"
BACKLOG = "backlog"
ACCEPT_KEY = "accept"
SET_PREFIX = "set:"
PLAN_PREFIX = "plan:"
PRD_DOC = "prd"
CHANGELOG_DOC = "changelog"
NOTHING = "Nothing to show yet."
_ACTIONS = ("docs-check", "docs-open")
_ALWAYS_ON = ("docs-history", "docs-export", "docs-close", "docs-rules")
_SET_ACTIONS = ("docs-close-set", "docs-pr", "docs-switch", "docs-github", "docs-done-open", "docs-retro", "docs-raaid")
_BACKLOG_ACTIONS = (
    ("docs-bl-add", "Add"),
    ("docs-bl-edit", "Edit"),
    ("docs-bl-up", "Up"),
    ("docs-bl-down", "Down"),
    ("docs-bl-now", "Now"),
    ("docs-bl-next", "Next"),
    ("docs-bl-later", "Later"),
    ("docs-bl-drop", "Drop"),
    ("docs-bl-groom", "Groom"),
    ("docs-bl-plan", "Plan this"),
    ("docs-bl-owner", "Product owner…"),
)
_ACCEPT_ACTIONS = (
    ("docs-accept-checks", "Run checks"),
    ("docs-accept-demo", "Demo"),
    ("docs-accept-read", "Read again"),
    ("docs-accept-ok", "Accept"),
    ("docs-accept-followups", "Accept with follow-ups…"),
    ("docs-accept-sendback", "Send back…"),
)
_REVIEW = (
    ("docs-approve", "Approve"),
    ("docs-changes", "Ask for changes"),
    ("docs-edit", "Edit"),
    ("docs-redo", "Redo"),
    ("docs-review-again", "Review again"),
    ("docs-answer", "Answer questions"),
    ("docs-stop", "Stop here"),
    ("docs-auto", "Run the rest on Auto"),
    ("docs-resume", "Resume"),
    ("docs-diff", "Show diff"),
    ("docs-whole", "Show whole PRD"),
    ("docs-finished", "I've finished editing"),
)
WHOLE_DOCUMENT = "Whole document"
NOT_REVIEWED = "Not reviewed yet."
_SEVERITY_ICONS = (("blocker", "🔴", "Blocker"), ("major", "🟡", "Major"), ("nit", "🟢", "Nit"))
_TICKED = ("blocker", "major")


@dataclass(frozen=True)
class Row:
    """One selectable line: its id, the text shown, and the reason under it."""

    key: str
    label: str
    reason: str = ""


def _approval(doc: dict) -> str:
    if not doc.get("approved_by"):
        return "not approved"
    text = f"approved by {doc['approved_by']}"
    if doc.get("approved_at"):
        text += f" on {str(doc['approved_at'])[:10]}"
    return text


def _latest(latest: Callable | None, docs: Path, found: object, kind: str) -> object:
    """The latest review of one document, or None when there is none or it can't be read."""
    try:
        return (latest or goldfish.latest_review)(docs, found, kind)
    except Exception:
        return None


def counts_text(review: object) -> str:
    """`🔴 1 🟡 2` for the severities that have findings; empty with none."""
    findings = getattr(review, "findings", None) or []
    parts = []
    for severity, icon, _ in _SEVERITY_ICONS:
        number = sum(1 for f in findings if f.severity == severity)
        if number:
            parts.append(f"{icon} {number}")
    return " ".join(parts)


def findings_text(review: object) -> str:
    """The Findings panel: first line, findings by severity, and any lenses that did not run."""
    if review is None:
        return NOT_REVIEWED
    path = getattr(review, "path", None)
    try:
        first = Path(path).read_text(encoding="utf-8").splitlines()[0] if path else ""
    except (OSError, IndexError, TypeError):
        first = ""
    lines = [first] if first else []
    findings = list(getattr(review, "findings", None) or [])
    for severity, icon, name in _SEVERITY_ICONS:
        for f in (x for x in findings if x.severity == severity):
            lines.append(f"{icon} {name} · {f.section} · {f.lens}: {f.problem} — {f.fix}")
    not_run = list(getattr(review, "not_run", None) or [])
    if not_run:
        lines.append("Not run: " + ", ".join(not_run))
    return "\n".join(lines) or NOT_REVIEWED


def finding_comment(finding: object) -> str:
    return f"{finding.section}: {finding.problem} — {finding.fix}"


def is_accept_stage(docs: Path, slug: str) -> bool:
    """True when the document set is waiting at the accept stage."""
    try:
        found = docset.load(docs, slug)
    except docset.DocSetError:
        return False
    upcoming = stages.next_stage(found, docs)
    return upcoming is not None and upcoming.kind == "accept"


def left_rows(docs: Path) -> list[Row]:
    rows: list[Row] = []
    product = library.product(docs)
    if product is not None:
        rows.append(Row(PRODUCT, f"Product PRD v{product.version}"))
    rows.append(Row(BACKLOG, "Backlog"))
    sets = library.sets(docs)
    if sets:
        rows.append(Row("", "Document sets"))
        rows += [Row(SET_PREFIX + s.slug, s.summary) for s in sets]
    plans = library.earlier_plans(docs)
    if plans:
        rows.append(Row("", "Earlier plans"))
        rows += [Row(PLAN_PREFIX + p.slug, p.slug) for p in plans]
    return rows


def middle_rows(docs: Path, entry: str, latest: Callable | None = None) -> list[Row]:
    if entry == PRODUCT:
        product = library.product(docs)
        if product is None:
            return []
        approval = product.approval and f"approved by {product.approval}" or "not approved"
        return [
            Row(PRD_DOC, f"Product PRD · v{product.version} · {approval}"),
            Row(CHANGELOG_DOC, "Changelog"),
        ]
    if entry == BACKLOG:
        items = backlog_mod.rows(docs)
        rows: list[Row] = []
        seen_priorities: set[str] = set()
        for priority in backlog_mod.PRIORITIES:
            group = [r for r in items if r.priority == priority]
            if group:
                seen_priorities.add(priority)
                rows.append(Row("", priority))
                for r in group:
                    rows.append(Row(r.id, f"{r.id} · {r.title} · {r.size} · {r.status}", r.outcome))
        extras = [r for r in items if r.priority not in seen_priorities]
        if extras:
            rows.append(Row("", "Other"))
            for r in extras:
                rows.append(Row(r.id, f"{r.id} · {r.title} · {r.size} · {r.status}", r.outcome))
        return rows
    if entry.startswith(SET_PREFIX):
        try:
            found = docset.load(docs, entry[len(SET_PREFIX):])
        except docset.DocSetError:
            return []
        rows = []
        for doc in found.documents:
            status = docset.Status(doc["status"])
            title = doc["kind"].replace("-", " ").capitalize()
            counts = counts_text(_latest(latest, docs, found, doc["kind"]))
            label = (
                f"{title} · {docset.version_label(found, doc, docs)} · "
                f"{status.label} · {counts + ' · ' if counts else ''}{_approval(doc)}"
            )
            reason = ""
            if status is docset.Status.OUT_OF_DATE:
                reason = doc.get("out_of_date_reason") or "An earlier document changed."
            if _prd_update(docs, found, doc["kind"]):
                holder = prd.claim_holder(docs)
                if holder and holder != found.slug:
                    reason = f"Waiting: {holder} is updating the PRD"
            if doc["kind"] == "plan":
                line = coverage_line(docs, found)
                reason = f"{reason} · {line}" if reason and line else reason or line
            rows.append(Row(doc["kind"], label, reason))
        upcoming = stages.next_stage(found, docs)
        if upcoming is not None and upcoming.kind == "accept":
            rows.append(Row(ACCEPT_KEY, "Accept · waiting for decision"))
        return rows
    if entry.startswith(PLAN_PREFIX):
        slug = entry[len(PLAN_PREFIX):]
        for plan in library.earlier_plans(docs):
            if plan.slug == slug:
                rows = [Row("plan", "Plan")]
                if plan.test_plan is not None:
                    rows.append(Row("tests", "Test plan"))
                if plan.source is not None:
                    rows.append(Row("source", plan.source_kind.capitalize() or "Source"))
                return rows
    return []


def coverage_line(docs: Path, found: object) -> str:
    """`Covers 3 of 4 requirements · ...` for the plan row; empty when it can't be worked out."""
    try:
        return trace.coverage(docs, found).line()
    except Exception:
        return ""


JUMP_LABELS = {
    "documents": "Open the document",
    "criteria": "Run checks",
    "findings": "Show the finding",
    "raaid": "Open the RAAID item",
    "accepted": "Accept",
    "record": "Build record",
}


def done_line_text(lines: list | None) -> str:
    """The one-line `Done` summary shown under the status; empty when nothing was worked out."""
    return "" if lines is None else f"Done: {done_mod.summary(lines)}"


def jump_target(line: object, found: object) -> str | None:
    """Where a not-done line is fixed: a document kind for `documents` and `findings`, else the line key.

    None when the line is done, not applicable, or has no fix in Docs (CI).
    """
    if getattr(line, "state", "") != done_mod.NOT_DONE or line.key not in JUMP_LABELS:
        return None
    if line.key == "documents":
        for doc in found.documents:
            if doc["kind"] == "build-record" or doc["status"] == docset.Status.SUPERSEDED.value:
                continue
            if doc["status"] != docset.Status.APPROVED.value:
                return doc["kind"]
        return None
    if line.key == "findings":
        kinds = [k.strip(" .") for k in line.detail.partition(":")[2].split(",")]
        return next((k for k in kinds if found.document(k) is not None), None)
    return line.key


def _optional(name: str) -> object | None:
    """A module that may not be installed yet, or None."""
    try:
        return importlib.import_module(name)
    except ImportError:
        return None


def _github_recorded(docs: Path, slug: str) -> bool:
    """True when a GitHub repository was already created for the set."""
    try:
        data = json.loads((docset._folder(docs, slug) / docset.MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool(isinstance(data, dict) and data.get("github"))


def set_actions(docs: Path, slug: str) -> set[str]:
    """Close on a set whose build record is approved; Open pull request on a closed set with no PR."""
    try:
        found = docset.load(docs, slug)
    except docset.DocSetError:
        return set()
    shown: set[str] = set()
    if found.state == "moved":
        return {"docs-switch"} if library._moved_to(docs, slug) else shown
    shown.add("docs-done-open")
    shown.add("docs-raaid")
    if getattr(found, "accepted", None) or found.state in ("released", "built"):
        shown.add("docs-retro")  # accepted, or closed before Accept existed
    if not _github_recorded(docs, slug):
        shown.add("docs-github")
    built = found.document("build-record")
    closed = found.state in ("released", "built")
    if built is not None and built["status"] == docset.Status.APPROVED.value and not closed:
        shown.add("docs-close-set")
    if closed and not found.pr_url:
        shown.add("docs-pr")
    return shown


def _prd_update(docs: Path, found: object, kind: str) -> bool:
    return kind == "prd" and found.prd_mode == docset.PrdMode.UPDATE.value


def prd_moved_line(docs: Path, found: object) -> str:
    """`The PRD is now v<new>. Redo this update first.` when the product PRD moved on, else empty."""
    now = prd.current(docs)
    if now is None or not prd.moved(docs, found):
        return ""
    return f"The PRD is now v{now.version}. Redo this update first."


def prd_update_text(docs: Path, found: object, view: str = "summary") -> str:
    """The right pane of a PRD update: changed sections, then the diff or the whole PRD."""
    doc = found.document("prd")
    mine = (docset._current_text(docs, found, doc) or "") if doc else ""
    now = prd.current(docs)
    base = prd.body(now.text) if now is not None else ""
    if view == "whole":
        return mine or NOTHING
    changed = ", ".join(prd.changed_sections(base, mine)) or "none"
    lines = [f"Changed sections: {changed}", ""]
    moved = prd_moved_line(docs, found)
    if moved:
        lines += [moved, ""]
    if view == "diff":
        diff = "\n".join(difflib.unified_diff(
            base.splitlines(), mine.splitlines(), "product PRD", "this update", lineterm=""))
        lines += ["```diff", diff or "No differences.", "```"]
    return "\n".join(lines)


def _read(path: Path | None) -> str:
    if path is None:
        return NOTHING
    try:
        return docset.strip_header(path.read_text(encoding="utf-8")) or NOTHING
    except (OSError, UnicodeDecodeError):
        return NOTHING


def document_text(docs: Path, entry: str, key: str) -> str:
    """The Markdown of one document."""
    if entry == PRODUCT:
        if key == CHANGELOG_DOC:
            return _read(docs / prd.PRODUCT_DIR / prd.CHANGELOG)
        now = prd.current(docs)
        return prd.body(now.text) if now is not None else NOTHING
    if entry == BACKLOG:
        items = backlog_mod.rows(docs)
        row = next((r for r in items if r.id == key), None)
        if row is None:
            return "No backlog items yet. Use Add to create one."
        parts = [
            f"# {row.id}: {row.title}",
            "",
            f"**Priority:** {row.priority} · **Size:** {row.size} · **Status:** {row.status} · **Source:** {row.source}",
        ]
        if row.outcome:
            parts += ["", row.outcome]
        return "\n".join(parts)
    if entry.startswith(SET_PREFIX):
        try:
            found = docset.load(docs, entry[len(SET_PREFIX):])
        except docset.DocSetError as error:
            return str(error)
        if key == ACCEPT_KEY:
            lines = accept_mod.table(docs, docs, found)
            return "# Accept\n\n" + accept_mod.format_table(lines)
        doc = found.document(key)
        if doc is not None and _prd_update(docs, found, key):
            return prd_update_text(docs, found)
        return (docset._current_text(docs, found, doc) or NOTHING) if doc else NOTHING
    if entry.startswith(PLAN_PREFIX):
        slug = entry[len(PLAN_PREFIX):]
        for plan in library.earlier_plans(docs):
            if plan.slug == slug:
                path = {"plan": plan.plan, "tests": plan.test_plan, "source": plan.source}.get(key)
                return _read(path)
    return NOTHING


def _version_order(label: str) -> tuple[int, ...]:
    return tuple(int(part) for part in label.split("."))


def history_versions(docs: Path, entry: str, key: str) -> list[tuple[str, Path]]:
    """(label, file) of each stored version of the selected document, oldest first."""
    if entry == PRODUCT:
        folder, stem = docs / prd.PRODUCT_DIR / prd.HISTORY_DIR, "prd"
    elif entry.startswith(SET_PREFIX):
        folder = docs / docset.SDLC_DIR / entry[len(SET_PREFIX):] / docset.HISTORY_DIR
        stem = key
    else:
        return []
    found = []
    for path in folder.glob(f"{stem}-v*.md") if folder.is_dir() and stem else []:
        number = path.name[len(stem) + 2:-3]
        if re.fullmatch(r"\d+(\.\d+)*", number):
            found.append((number, path))
    return sorted(found, key=lambda item: _version_order(item[0]))


def review_log_entries(docs: Path, entry: str) -> list[str]:
    """The entries of the set's review-log.md, each starting at its ### line."""
    if not entry.startswith(SET_PREFIX):
        return []
    path = docs / docset.SDLC_DIR / entry[len(SET_PREFIX):] / docset.REVIEW_LOG
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    entries: list[str] = []
    for line in text.splitlines():
        if line.startswith("### "):
            entries.append(line)
        elif entries:
            entries[-1] += "\n" + line
    return [e.strip() for e in entries]


def history_text(docs: Path, entry: str, key: str, picks: tuple[str, ...] = ()) -> str:
    """Versions and review-log entries of the selected document, as Markdown.

    One pick shows that version's text; two picks show a unified diff.
    """
    if not entry == PRODUCT and not entry.startswith(SET_PREFIX):
        return "Earlier plans keep no version history."
    versions = dict(history_versions(docs, entry, key))
    chosen = [n for n in picks if n in versions][:2]
    if len(chosen) == 1:
        return f"# Version {chosen[0]}\n\n{_read(versions[chosen[0]])}\n"
    if len(chosen) == 2:
        old, new = sorted(chosen, key=_version_order)
        diff = "\n".join(difflib.unified_diff(
            _read(versions[old]).splitlines(), _read(versions[new]).splitlines(),
            f"v{old}", f"v{new}", lineterm=""))
        return f"# Version {old} → {new}\n\n```diff\n{diff or 'No differences.'}\n```\n"
    logged = review_log_entries(docs, entry)
    if not versions and not logged:
        return "No earlier versions are stored."
    lines = ["# History", ""]
    if versions:
        lines += ["## Versions", ""] + [f"- v{n} · `{p.name}`" for n, p in sorted(versions.items(), key=lambda item: _version_order(item[0]))]
        lines += ["", "Pick one version to read it, or two to compare them.", ""]
    if logged:
        lines += ["## Review log", ""] + [e + "\n" for e in logged]
    return "\n".join(lines) + "\n"


def section_choices(docs: Path, slug: str, kind: str) -> list[tuple[str, str]]:
    """(label, value) pairs for the section select; "Whole document" (value "") first."""
    try:
        found = docset.load(docs, slug)
        names = templates.sections(templates.template_for(docs, kind, found.size))
    except Exception:
        names = []
    return [(WHOLE_DOCUMENT, "")] + [(name, name) for name in names]


def available_actions(docs: Path, slug: str, kind: str, editing: bool = False) -> set[str]:
    """The ids of the review buttons that apply to one document of a set."""
    try:
        found = docset.load(docs, slug)
    except docset.DocSetError:
        return set()
    doc = found.document(kind)
    if doc is None:
        return set()
    if editing:
        return {"docs-finished"}
    shown: set[str] = set()
    in_review = doc["status"] == docset.Status.IN_REVIEW.value
    upcoming = stages.next_stage(found, docs)
    out_of_date = doc["status"] == docset.Status.OUT_OF_DATE.value
    if in_review:
        shown |= {"docs-approve", "docs-changes", "docs-edit", "docs-review-again"}
    updating = _prd_update(docs, found, kind)
    if (in_review or out_of_date) and (found.documents[0]["kind"] != kind or updating):
        shown.add("docs-redo")
    if updating:
        shown |= {"docs-diff", "docs-whole"}
    if found.pending_questions.get(kind):
        shown.add("docs-answer")
    if found.stage:
        shown.add("docs-stop")
    elif upcoming is not None and not in_review and not out_of_date:
        shown.add("docs-resume")
    if found.mode == docset.Mode.HUMAN.value and upcoming is not None and not out_of_date:
        shown.add("docs-auto")
    return shown


def _outcome_text(result: object) -> str:
    state = getattr(result, "state", "")
    if not state:
        return ""
    return str(getattr(result, "message", "") or f"Run: {state}")


class DoneScreen(ModalScreen):
    """The full Done checklist; each not-done line has a button to where it is fixed.

    Dismisses with the line key of the pressed button, or None.
    """

    BINDINGS = [("escape", "close", "Close")]
    DEFAULT_CSS = """
    DoneScreen { align: center middle; }
    #done-box { width: 90; height: auto; max-height: 90%; border: round $accent;
        background: $surface; padding: 1 2; }
    .done-row { height: auto; }
    .done-row Static { width: 1fr; }
    """

    def __init__(self, lines: list, jumps: dict[str, str]) -> None:
        super().__init__()
        self._lines = lines
        self._jumps = jumps

    def compose(self) -> ComposeResult:
        marks = {done_mod.DONE: "✓", done_mod.NOT_DONE: "✗", done_mod.NOT_APPLICABLE: "–"}
        rows = [Static(done_mod.summary(self._lines), id="done-summary")]
        for line in self._lines:
            text = f"{marks[line.state]} {line.label}" + (f": {line.detail}" if line.detail else "")
            row = [Static(text, markup=False, id=f"done-line-{line.key}")]
            if line.key in self._jumps:
                row.append(Button(JUMP_LABELS[line.key], id=f"done-jump-{line.key}"))
            rows.append(Horizontal(*row, classes="done-row"))
        rows.append(Horizontal(Button("Close", id="done-close")))
        yield Vertical(*rows, id="done-box")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        button_id = event.button.id or ""
        self.dismiss(button_id.removeprefix("done-jump-") if button_id.startswith("done-jump-") else None)

    def action_close(self) -> None:
        self.dismiss(None)


def raaid_items(root: Path, ids: list[str], slug: str = "") -> list[tuple[str, str]]:
    """(id, one-line description) for each RAAID item the Done line names, read from the log."""
    store = _optional("whyline.raaid.store")
    if store is None:
        return [(item_id, "Named by the Done line; fix it with a fix run.") for item_id in ids]
    found: dict[str, object] = {}
    try:
        for item in store.load(root):
            found[str(item.id)] = item
    except (AttributeError, OSError):
        found = {}
    rows = []
    for item_id in ids:
        item = found.get(item_id)
        if item is None:
            rows.append((item_id, "Not found in this repository's RAAID log."))
            continue
        parts = [str(getattr(getattr(item, a, ""), "value", getattr(item, a, "")) or "")
                 for a in ("kind", "severity", "status")]
        title = str(getattr(item, "title", "") or getattr(item, "text", "") or "")
        rows.append((item_id, " · ".join(p for p in parts if p) + (f": {title}" if title else "")))
    return rows


class RaaidItemScreen(ModalScreen):
    """The RAAID items a Done line names, with the actions that fix them: Fix now, Fixing settings, Review fix."""

    BINDINGS = [("escape", "close", "Close")]
    DEFAULT_CSS = """
    RaaidItemScreen { align: center middle; }
    #raaid-box { width: 90; height: auto; max-height: 90%; border: round $accent;
        background: $surface; padding: 1 2; }
    #raaid-buttons Button { margin-right: 1; }
    """

    def __init__(self, items: list[tuple[str, str]], root: Path | str | None = None, *,
                 available: tuple[bool, str] | None = None, start=None) -> None:
        super().__init__()
        self.items = items
        self._root = Path(root) if root is not None else None
        self._available = available
        self._start = start

    def compose(self) -> ComposeResult:
        from whyline.raaid import settings as raaid_settings

        if self._root is None:
            ok, reason = False, "No repository to fix in."
        elif self._available is not None:
            ok, reason = self._available
        else:
            try:
                ok, reason = raaid_settings.fix_available(self._root)
            except Exception as exc:  # noqa: BLE001 - shown as the reason
                ok, reason = False, str(exc)
        rows = [Static("RAAID items to fix", id="raaid-title")]
        for item_id, text in self.items:
            rows.append(Static(f"{item_id}  {text}", markup=False, id=f"raaid-item-{item_id}"))
        rows.append(Static("" if ok else reason, markup=False, id="raaid-message"))
        rows.append(Horizontal(
            Button("Fix now", id="raaid-fix-now", variant="primary", disabled=not ok),
            Button("Fixing settings", id="raaid-fixing", disabled=self._root is None),
            Button("Review fix", id="raaid-review", disabled=self._root is None),
            Button("Close", id="raaid-close"), id="raaid-buttons"))
        yield Vertical(*rows, id="raaid-box")

    def _say(self, text: str) -> None:
        self.query_one("#raaid-message", Static).update(text)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        button = event.button.id
        if button == "raaid-fix-now":
            start = self._start
            if start is None:
                from whyline.raaid import cli as raaid_cli

                start = raaid_cli.start_fix
            try:
                log = start(self._root)
            except Exception as exc:  # noqa: BLE001 - shown in the modal
                self._say(f"Could not start: {exc}")
                return
            self._say(f"Fix run started. Its log is {log}")
            event.button.disabled = True
        elif button == "raaid-fixing":
            from whyline.console.raaid_tab import FixingScreen

            self.app.push_screen(FixingScreen(self._root))
        elif button == "raaid-review":
            opener = getattr(self.app, "open_fix_review", None)
            self.dismiss(None)
            if opener is not None:
                opener(self._root)
        else:
            self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)


class RetroScreen(ModalScreen):
    """A set's retrospective: write it, then Add each proposed rule to the plan rules, make it a RAAID action, or Skip.

    Only the Add and RAAID buttons write anything. Dismisses with None.
    """

    BINDINGS = [("escape", "close", "Close")]
    DEFAULT_CSS = """
    RetroScreen { align: center middle; }
    #retro-box { width: 100; height: auto; max-height: 90%; border: round $accent;
        background: $surface; padding: 1 2; }
    .retro-row { height: auto; }
    .retro-row Static { width: 1fr; }
    .retro-row Button { margin-left: 1; }
    """

    def __init__(self, root: Path, docs: Path, slug: str, *,
                 writer: Callable[..., object] = retro_mod.write) -> None:
        super().__init__()
        self._root = Path(root)
        self._docs = Path(docs)
        self._slug = slug
        self._writer = writer
        self._result = retro_mod.load(self._docs, slug)
        self._skipped: set[int] = set()
        self._busy = False
        self._round = 0
        self.message = ""

    def compose(self) -> ComposeResult:
        yield VerticalScroll(id="retro-box")

    def on_mount(self) -> None:
        self._draw()

    def _draw(self) -> None:
        box = self.query_one("#retro-box", VerticalScroll)
        box.remove_children()
        self._round += 1
        tag = self._round
        rows: list = []
        if self._result is None:
            rows.append(Static("No retrospective has been written for this set yet."))
        else:
            for title, items in ((retro_mod.WENT_WELL, self._result.went_well),
                                 (retro_mod.COST_ROUNDS, self._result.cost_rounds)):
                rows.append(Static(title, classes="retro-title"))
                rows += [Static(f"- {item}", markup=False) for item in items] or [Static("None.")]
            rows.append(Static(retro_mod.PROPOSED, classes="retro-title"))
            shown = False
            for index, rule in enumerate(self._result.rules):
                if index in self._skipped:
                    continue
                shown = True
                buttons = [Button("Add to the plan rules", id=f"retro-add-{tag}-{index}")]
                if retro_mod.raaid_installed():
                    buttons.append(Button("Make it a RAAID action", id=f"retro-raaid-{tag}-{index}"))
                buttons.append(Button("Skip", id=f"retro-skip-{tag}-{index}"))
                rows.append(Horizontal(Static(rule, markup=False), *buttons, classes="retro-row"))
            if not shown:
                rows.append(Static("No rules to decide."))
        rows.append(Static(self.message, id=f"retro-message-{tag}", classes="retro-message", markup=False))
        label = "Write again" if self._result is not None else "Write retrospective"
        rows.append(Horizontal(Button(label, id=f"retro-write-{tag}", classes="retro-write", disabled=self._busy),
                               Button("Close", id=f"retro-close-{tag}")))
        box.mount(*rows)

    def _say(self, text: str) -> None:
        self.message = text
        try:
            self.query_one(".retro-message", Static).update(text)
        except Exception:  # the screen is being redrawn
            pass

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        button_id = event.button.id or ""
        if button_id.startswith("retro-close"):
            self.dismiss(None)
        elif button_id.startswith("retro-write"):
            self._write()
        elif button_id.startswith("retro-"):
            _, action, _, index = button_id.split("-")
            self._decide(action, int(index))

    def _decide(self, action: str, index: int) -> None:
        if self._result is None or index >= len(self._result.rules):
            return
        rule = self._result.rules[index]
        if action == "skip":
            self._skipped.add(index)
            self.message = "Skipped."
        elif action == "add":
            added = retro_mod.add_rule(self._docs, rule, from_slug=self._slug)
            self._skipped.add(index)
            self.message = "Added to the plan rules." if added else "That rule is already in the plan rules."
        elif action == "raaid":
            try:
                item = retro_mod.make_action(self._root, rule, self._slug)
            except Exception as error:
                self.message = f"Could not make a RAAID action: {error}"
            else:
                self._skipped.add(index)
                self.message = f"RAAID action {item} raised."
        self._draw()

    def _write(self) -> None:
        if self._busy:
            return
        self._busy = True
        self._say("Writing the retrospective…")
        self.query_one(".retro-write", Button).disabled = True
        root, docs, slug = self._root, self._docs, self._slug

        def work() -> tuple[object, str]:
            try:
                found = docset.load(docs, slug)
                agent = retro_mod.agent_for(found)
                return self._writer(root, docs, found, agent=agent), ""
            except Exception as error:
                return None, f"The retrospective failed: {error}"

        def finish(outcome: tuple[object, str]) -> None:
            result, error = outcome
            self._busy = False
            if result is not None:
                self._result = result
                self._skipped = set()
                self.message = "Retrospective written."
            else:
                self.message = error
            self._draw()

        def run() -> None:
            outcome = work()
            try:
                self.app.call_from_thread(finish, outcome)
            except Exception:  # the screen closed while this ran
                return

        self.run_worker(run, thread=True, group="docs-retro")

    def action_close(self) -> None:
        self.dismiss(None)


class RulesScreen(ModalScreen):
    """The plan rules every new plan and spec is written with, each with Remove. Dismisses with None."""

    BINDINGS = [("escape", "close", "Close")]
    DEFAULT_CSS = """
    RulesScreen { align: center middle; }
    #rules-box { width: 100; height: auto; max-height: 90%; border: round $accent;
        background: $surface; padding: 1 2; }
    .rules-row { height: auto; }
    .rules-row Static { width: 1fr; }
    """

    def __init__(self, docs: Path) -> None:
        super().__init__()
        self._docs = Path(docs)
        self._round = 0

    def compose(self) -> ComposeResult:
        yield VerticalScroll(id="rules-box")

    def on_mount(self) -> None:
        self._draw()

    def _draw(self) -> None:
        box = self.query_one("#rules-box", VerticalScroll)
        box.remove_children()
        self._round += 1
        found = retro_mod.rules(self._docs)
        rows: list = [Static("Plan rules")]
        if not found:
            rows.append(Static("No plan rules yet. A retrospective proposes them; nothing is added until you choose Add."))
        for number, rule in enumerate(found, 1):
            rows.append(Horizontal(
                Static(f"{number}. {rule}", markup=False),
                Button("Remove", id=f"rules-remove-{self._round}-{number}"),
                classes="rules-row"))
        rows.append(Horizontal(Button("Close", id=f"rules-close-{self._round}")))
        box.mount(*rows)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        button_id = event.button.id or ""
        if button_id.startswith("rules-close"):
            self.dismiss(None)
        elif button_id.startswith("rules-remove-"):
            try:
                retro_mod.remove_rule(self._docs, int(button_id.rsplit("-", 1)[1]))
            except docset.DocSetError:
                pass
            self._draw()

    def action_close(self) -> None:
        self.dismiss(None)


class ConfirmForm(ModalScreen):
    """A question with Yes and No. Dismisses with True or False."""

    BINDINGS = [("escape", "no", "No")]
    DEFAULT_CSS = """
    ConfirmForm { align: center middle; }
    #confirm-box { width: 70; height: auto; border: round $accent; background: $surface; padding: 1 2; }
    """

    def __init__(self, question: str) -> None:
        super().__init__()
        self._question = question

    def compose(self) -> ComposeResult:
        yield Vertical(
            Static(self._question, id="confirm-question", markup=False),
            Horizontal(Button("Yes", id="confirm-yes"), Button("No", id="confirm-no")),
            id="confirm-box",
        )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(event.button.id == "confirm-yes")

    def action_no(self) -> None:
        self.dismiss(False)


class ReviewForm(ModalScreen):
    """A comments box and, when `sections` is given, a section select. Dismisses with
    (comments, section), or None on Cancel."""

    BINDINGS = [("escape", "cancel", "Cancel")]
    DEFAULT_CSS = """
    ReviewForm { align: center middle; }
    #form-box { width: 70; height: auto; border: round $accent; background: $surface; padding: 1 2; }
    #form-comments { height: 8; }
    #form-findings { height: 8; }
    """

    def __init__(
        self,
        title: str,
        sections: list[tuple[str, str]] | None = None,
        findings: list | None = None,
    ) -> None:
        super().__init__()
        self._title = title
        self.section_options = sections
        self.findings = list(findings or [])

    def compose(self) -> ComposeResult:
        children: list = [Static(self._title), TextArea(id="form-comments")]
        if self.findings:
            children.append(Static("Findings to include"))
            children.append(SelectionList[int](
                *[
                    (f"{finding_comment(f)} ({f.severity})", index, f.severity in _TICKED)
                    for index, f in enumerate(self.findings)
                ],
                id="form-findings",
            ))
        if self.section_options is not None:
            children.append(Select(self.section_options, allow_blank=False, id="form-section"))
        children.append(
            Horizontal(Button("Send", id="form-send"), Button("Cancel", id="form-cancel"))
        )
        yield Vertical(*children, id="form-box")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "form-cancel":
            self.dismiss(None)
            return
        comments = self.query_one("#form-comments", TextArea).text.strip()
        if self.findings:
            ticked = self.query_one("#form-findings", SelectionList).selected
            lines = [finding_comment(f) for i, f in enumerate(self.findings) if i in ticked]
            comments = "\n".join(([comments] if comments else []) + lines)
        if not comments:
            return
        section = ""
        if self.section_options is not None:
            value = self.query_one("#form-section", Select).value
            section = value if isinstance(value, str) else ""
        self.dismiss((comments, section))

    def action_cancel(self) -> None:
        self.dismiss(None)


@dataclass(frozen=True)
class PlanBacklogResult:
    """Docs closes with this when Plan this is pressed on a backlog row."""

    row_id: str
    title: str
    outcome: str
    size: str
    docs: Path


class BacklogItemForm(ModalScreen):
    """Add or edit a backlog row. Dismisses with (title, outcome, priority, size) or None."""

    BINDINGS = [("escape", "cancel", "Cancel")]
    DEFAULT_CSS = """
    BacklogItemForm { align: center middle; }
    #bl-form { width: 80; height: auto; border: round $accent; background: $surface; padding: 1 2; }
    #bl-outcome { height: 6; }
    #bl-error { height: auto; color: $error; }
    """

    def __init__(
        self,
        *,
        heading: str = "Add backlog item",
        title: str = "",
        outcome: str = "",
        priority: str = "Later",
        size: str = "Feature",
    ) -> None:
        super().__init__()
        self._heading = heading
        self._title = title
        self._outcome = outcome
        self._priority = priority if priority in backlog_mod.PRIORITIES else "Later"
        self._item_size = size if size in backlog_mod.SIZES else "Feature"

    def compose(self) -> ComposeResult:
        yield Vertical(
            Static(self._heading),
            Input(value=self._title, placeholder="Title", id="bl-title"),
            TextArea(self._outcome, id="bl-outcome"),
            Select([(p, p) for p in backlog_mod.PRIORITIES], value=self._priority, allow_blank=False, id="bl-priority"),
            Select([(s, s) for s in backlog_mod.SIZES], value=self._item_size, allow_blank=False, id="bl-size"),
            Static("", id="bl-error"),
            Horizontal(
                Button("Save", id="bl-save", variant="primary"),
                Button("Cancel", id="bl-cancel"),
            ),
            id="bl-form",
        )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "bl-cancel":
            self.dismiss(None)
            return
        if event.button.id == "bl-save":
            title = self.query_one("#bl-title", Input).value.strip()
            if not title:
                self.query_one("#bl-error", Static).update("Title cannot be empty.")
                return
            outcome = self.query_one("#bl-outcome", TextArea).text.strip()
            priority = str(self.query_one("#bl-priority", Select).value)
            size = str(self.query_one("#bl-size", Select).value)
            self.dismiss((title, outcome, priority, size))

    def action_cancel(self) -> None:
        self.dismiss(None)


class BacklogDropForm(ModalScreen):
    """Ask for a reason to drop a backlog row. Dismisses with reason or None."""

    BINDINGS = [("escape", "cancel", "Cancel")]
    DEFAULT_CSS = """
    BacklogDropForm { align: center middle; }
    #bl-drop-box { width: 70; height: auto; border: round $accent; background: $surface; padding: 1 2; }
    #bl-drop-error { height: auto; color: $error; }
    """

    def __init__(self, row_id: str, title: str) -> None:
        super().__init__()
        self._row_id = row_id
        self._title = title

    def compose(self) -> ComposeResult:
        yield Vertical(
            Static(f"Drop {self._row_id}: {self._title}", markup=False),
            Input(placeholder="Reason for dropping", id="bl-drop-reason"),
            Static("", id="bl-drop-error"),
            Horizontal(
                Button("Drop", id="bl-drop-ok", variant="warning"),
                Button("Cancel", id="bl-drop-cancel"),
            ),
            id="bl-drop-box",
        )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "bl-drop-cancel":
            self.dismiss(None)
            return
        if event.button.id == "bl-drop-ok":
            reason = self.query_one("#bl-drop-reason", Input).value.strip()
            if not reason:
                self.query_one("#bl-drop-error", Static).update("Reason cannot be empty.")
                return
            self.dismiss(reason)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ProductOwnerForm(ModalScreen):
    """Choose this repository's product owner. Dismisses with an agent, "" for the writer, or None."""

    BINDINGS = [("escape", "cancel", "Cancel")]
    DEFAULT_CSS = """
    ProductOwnerForm { align: center middle; }
    #po-box { width: 70; height: auto; border: round $accent; background: $surface; padding: 1 2; }
    #po-box Horizontal { height: auto; }
    """

    def __init__(self, agents: list[str], current: str) -> None:
        super().__init__()
        self._agents = agents if not current or current in agents else [*agents, current]
        self._current = current

    def compose(self) -> ComposeResult:
        yield Vertical(
            Static("Product owner: orders the backlog and reads the evidence at Accept"),
            Select([("Same as the writer", ""), *((name, name) for name in self._agents)],
                   value=self._current, allow_blank=False, id="po-agent"),
            Horizontal(
                Button("Save", id="po-save", variant="primary"),
                Button("Cancel", id="po-cancel"),
            ),
            id="po-box",
        )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(str(self.query_one("#po-agent", Select).value) if event.button.id == "po-save" else None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class GroomProposalScreen(ModalScreen):
    """Show the product owner's proposed backlog order with reasons. Dismisses with True or False."""

    BINDINGS = [("escape", "keep", "Keep mine")]
    DEFAULT_CSS = """
    GroomProposalScreen { align: center middle; }
    #groom-box { width: 88; height: auto; max-height: 85%; border: round $accent; background: $surface; padding: 1 2; }
    #groom-list { height: auto; max-height: 24; }
    """

    def __init__(self, proposal: owner_mod.Proposal, titles: dict[str, str]) -> None:
        super().__init__()
        self._proposal = proposal
        self._titles = titles

    def compose(self) -> ComposeResult:
        lines = []
        for idx, item in enumerate(self._proposal.items, 1):
            title = self._titles.get(item.id, "")
            head = f"{idx}. {item.id}" + (f" · {title}" if title else "")
            if item.reason:
                head += f" — {item.reason}"
            lines.append(head)
        yield Vertical(
            Static("Proposed backlog order"),
            VerticalScroll(Static("\n".join(lines) or "No items.", markup=False), id="groom-list"),
            Horizontal(
                Button("Use this order", id="groom-apply", variant="primary"),
                Button("Keep mine", id="groom-keep"),
            ),
            id="groom-box",
        )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(event.button.id == "groom-apply")

    def action_keep(self) -> None:
        self.dismiss(False)


class DemoApproveForm(ModalScreen[bool]):
    """Confirm and approve a declared demo command before running it."""

    BINDINGS = [("escape", "cancel", "Cancel")]
    DEFAULT_CSS = """
    DemoApproveForm { align: center middle; }
    #demo-approve-dialog { width: 80; height: auto; border: round $accent; background: $surface; padding: 1 2; }
    #demo-approve-buttons { height: auto; }
    """

    def __init__(self, command: str) -> None:
        super().__init__()
        self._command = command

    def compose(self) -> ComposeResult:
        with Vertical(id="demo-approve-dialog"):
            yield Static("Approve demo command", id="demo-approve-title")
            yield Static(f"Demo command: {self._command}", id="demo-approve-cmd", markup=False)
            with Horizontal(id="demo-approve-buttons"):
                yield Button("Approve and run", id="demo-approve-ok", variant="primary")
                yield Button("Cancel", id="demo-approve-cancel")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(event.button.id == "demo-approve-ok")

    def action_cancel(self) -> None:
        self.dismiss(False)


class FollowUpsForm(ModalScreen):
    """One follow-up per line. Dismisses with list[str] or None."""

    BINDINGS = [("escape", "cancel", "Cancel")]
    DEFAULT_CSS = """
    FollowUpsForm { align: center middle; }
    #fu-box { width: 80; height: auto; border: round $accent; background: $surface; padding: 1 2; }
    #fu-text { height: 8; }
    #fu-error { height: auto; color: $error; }
    """

    def compose(self) -> ComposeResult:
        yield Vertical(
            Static("Accept with follow-ups (one per line)"),
            TextArea(id="fu-text"),
            Static("", id="fu-error"),
            Horizontal(
                Button("Accept with follow-ups", id="fu-ok", variant="primary"),
                Button("Cancel", id="fu-cancel"),
            ),
            id="fu-box",
        )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "fu-cancel":
            self.dismiss(None)
            return
        if event.button.id == "fu-ok":
            items = [line.strip() for line in self.query_one("#fu-text", TextArea).text.splitlines() if line.strip()]
            if not items:
                self.query_one("#fu-error", Static).update("Enter at least one follow-up.")
                return
            self.dismiss(items)

    def action_cancel(self) -> None:
        self.dismiss(None)


class SendBackForm(ModalScreen):
    """Tick criteria and type a reason. Dismisses with (criteria, reason) or None."""

    BINDINGS = [("escape", "cancel", "Cancel")]
    DEFAULT_CSS = """
    SendBackForm { align: center middle; }
    #sb-box { width: 84; height: auto; max-height: 85%; border: round $accent; background: $surface; padding: 1 2; }
    #sb-criteria { height: auto; max-height: 12; }
    #sb-reason { height: 6; }
    #sb-error { height: auto; color: $error; }
    """

    def __init__(self, lines: list) -> None:
        super().__init__()
        self._lines = list(lines)

    def compose(self) -> ComposeResult:
        options = [(Text(f"{line.criterion_id}: {line.text}"), line.criterion_id, False) for line in self._lines]
        yield Vertical(
            Static("Send back: tick the criteria and type the reason"),
            SelectionList(*options, id="sb-criteria"),
            TextArea(id="sb-reason"),
            Static("", id="sb-error"),
            Horizontal(
                Button("Send back", id="sb-ok", variant="warning"),
                Button("Cancel", id="sb-cancel"),
            ),
            id="sb-box",
        )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "sb-cancel":
            self.dismiss(None)
            return
        if event.button.id == "sb-ok":
            criteria = [str(c) for c in self.query_one("#sb-criteria", SelectionList).selected]
            reason = self.query_one("#sb-reason", TextArea).text.strip()
            if not criteria:
                self.query_one("#sb-error", Static).update("Select at least one criterion.")
                return
            if not reason:
                self.query_one("#sb-error", Static).update("Type a reason.")
                return
            self.dismiss((criteria, reason))

    def action_cancel(self) -> None:
        self.dismiss(None)


def _option(row: Row) -> Option:
    text = Text(row.label)
    if row.reason:
        text.append("\n  " + row.reason, style="dim")
    return Option(text, id=row.key or None, disabled=not row.key)


class ManualFailForm(ModalScreen):
    """Ask for a failure note for a manual check. Dismisses with the note, or None."""

    BINDINGS = [("escape", "cancel", "Cancel")]
    DEFAULT_CSS = """
    ManualFailForm { align: center middle; }
    #mf-box { width: 70; height: auto; border: round $accent; background: $surface; padding: 1 2; }
    #mf-note { width: 1fr; }
    #mf-error { color: $error; height: auto; }
    """

    def __init__(self, scenario_id: str) -> None:
        super().__init__()
        self._scenario_id = scenario_id

    def compose(self) -> ComposeResult:
        yield Vertical(
            Static(f"Mark {self._scenario_id} failed", id="mf-title", markup=False),
            Input(placeholder="Failure note (required)", id="mf-note"),
            Static("", id="mf-error"),
            Horizontal(
                Button("Mark failed", id="mf-ok", variant="primary"),
                Button("Cancel", id="mf-cancel"),
            ),
            id="mf-box",
        )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "mf-cancel":
            self.dismiss(None)
            return
        note = self.query_one("#mf-note", Input).value.strip()
        if not note:
            self.query_one("#mf-error", Static).update("A failure note is required.")
            return
        self.dismiss(note)

    def action_cancel(self) -> None:
        self.dismiss(None)


class DocsScreen(ModalScreen):
    """Closes with None. Opens on `set_slug` and `kind` when given."""

    BINDINGS = [("escape", "close", "Close")]
    DEFAULT_CSS = """
    DocsScreen { align: center middle; }
    #docs-box { width: 95%; height: 95%; border: round $accent; background: $surface; padding: 1 2; }
    #docs-columns { height: 1fr; }
    #docs-left { width: 1fr; }
    #docs-middle { width: 1fr; }
    #docs-right { width: 2fr; height: 100%; border: round $primary; }
    #docs-location { height: auto; color: $text-muted; }
    #docs-reason { height: auto; color: $warning; }
    #docs-versions { height: auto; max-height: 8; display: none; }
    #docs-findings { height: auto; padding: 1 0 0 0; }
    #docs-status { height: auto; }
    #docs-actions { height: auto; }
    #docs-review { height: auto; }
    #docs-review Button { min-width: 6; padding: 0 1; }
    #docs-backlog { height: auto; }
    #docs-backlog Button { min-width: 5; padding: 0 1; }
    #docs-accept { height: auto; }
    #docs-accept Button { min-width: 6; padding: 0 1; }
    #docs-manual-checks { height: auto; }
    .manual-row { height: auto; }
    .manual-row Static { width: 1fr; }
    .manual-row Button { min-width: 6; padding: 0 1; margin-left: 1; }
    #docs-also { height: auto; color: $text-muted; }
    """

    def __init__(
        self,
        root: Path | str,
        *,
        set_slug: str | None = None,
        kind: str | None = None,
        docs: Path | None = None,
        check: Callable[[Path], str | None] = guard.check,
        export_pack: Callable[..., object] = export.export_pack,
        opener: Callable[[Path], object] | None = None,
        revealer: Callable[[Path], object] | None = None,
        review: object = review_mod,
        runner: object = runner_mod,
        approver: str = "human",
        latest: Callable | None = None,
        closer: Callable[..., object] = close_mod.close,
        pr_opener: Callable[..., str] = close_mod.open_pr,
        checklist: Callable[..., list] = done_mod.checklist,
        retro_writer: Callable[..., object] = retro_mod.write,
        repo_creator: object = github_repo,
        open_home: bool = False,
        resume: bool = False,
        home_options: dict | None = None,
        backlog: object = backlog_mod,
        owner: object = owner_mod,
        accept: object = accept_mod,
        evidence: object = evidence_mod,
        demo: object = demo_mod,
        readings: dict[str, dict] | None = None,
    ) -> None:
        super().__init__()
        self._backlog = backlog
        self._owner = owner
        self._accept = accept
        self._evidence = evidence
        self._demo = demo
        self._demo_output: dict[str, str] = {}
        self._readings: dict[str, dict] = dict(readings or {})
        self._manual_scenarios: list = []
        self._manual_round = 0
        self._open_home_on_mount = open_home
        self._resume_on_mount = resume
        self._home_options = dict(home_options or {})
        self._closer = closer
        self._pr_opener = pr_opener
        self._checklist = checklist
        self._retro_writer = retro_writer
        self.done_lines: list | None = None
        self._done_turn = 0
        self.last_jump: tuple[str, str] | None = None
        self._repo_creator = repo_creator
        self.root = Path(root)
        self._docs = Path(docs) if docs is not None else None
        self._check = check
        self._export = export_pack
        self._opener = opener or (lambda path: subprocess.run(["open", str(path)], check=False))
        self._revealer = revealer or (lambda path: subprocess.run(["open", "-R", str(path)], check=False))
        self._exported: list[Path] = []
        self._review = review
        self._runner = runner
        self._approver = approver
        self._latest = latest
        self._editing: tuple[str, str] | None = None
        self._busy = False
        self._want_set, self._want_kind = set_slug, kind
        self.entry = ""
        self.key = ""
        self.refusal: str | None = None
        self.shown_text = ""
        self.findings_shown = ""
        self.history_picks: list[str] = []

    @property
    def docs(self) -> Path:
        if self._docs is None:
            try:
                self._docs = workspace.docs_root(self.root)
            except Exception:
                self._docs = self.root
        return self._docs

    def compose(self) -> ComposeResult:
        yield Vertical(
            Static("Docs", id="docs-title"),
            Static("", id="docs-location"),
            Static("", id="docs-reason", markup=False),
            Horizontal(
                OptionList(id="docs-left"),
                OptionList(id="docs-middle"),
                VerticalScroll(
                    OptionList(id="docs-versions"),
                    Markdown("", id="docs-text"),
                    Vertical(id="docs-manual-checks"),
                    Static("", id="docs-findings", markup=False),
                    id="docs-right",
                ),
                id="docs-columns",
            ),
            Static("", id="docs-status", markup=False),
            Static("", id="docs-also", markup=False),
            Static("", id="docs-done", markup=False),
            Horizontal(*[Button(label, id=bid) for bid, label in _REVIEW], id="docs-review"),
            Horizontal(*[Button(label, id=bid) for bid, label in _BACKLOG_ACTIONS], id="docs-backlog"),
            Horizontal(*[Button(label, id=bid) for bid, label in _ACCEPT_ACTIONS], id="docs-accept"),
            Horizontal(
                Button("Check", id="docs-check"),
                Button("Open file", id="docs-open"),
                Button("Close set", id="docs-close-set"),
                Button("Open pull request", id="docs-pr"),
                Button("Done checklist", id="docs-done-open"),
                Button("Show in RAAID", id="docs-raaid"),
                Button("Retrospective", id="docs-retro"),
                Button("Plan rules", id="docs-rules"),
                Button("Switch to it", id="docs-switch"),
                Button("Create GitHub repository", id="docs-github"),
                Button("History", id="docs-history"),
                Button("Export pack", id="docs-export"),
                Button("Reveal in Finder", id="docs-reveal"),
                Button("Close", id="docs-close"),
                id="docs-actions",
            ),
            id="docs-box",
        )

    def on_mount(self) -> None:
        self.watch(self.app, "app_focus", self._focus_changed)
        self.refresh_all()
        if self._want_set:
            self.select_entry(SET_PREFIX + self._want_set, self._want_kind)
        elif self.query_one("#docs-left", OptionList).option_count:
            first = next((r for r in left_rows(self.docs) if r.key), None)
            if first is not None:
                self.select_entry(first.key)
        if self._open_home_on_mount and self._want_set:
            self.open_home(self._want_set)
        elif self._resume_on_mount and self._want_set:
            slug, root = self._want_set, self.root
            self._work("Continuing…", lambda progress: self._runner.run(root, slug, progress=progress))

    def refresh_all(self) -> None:
        """Re-read the guard and the left column."""
        try:
            self.refusal = self._check(self.root)
        except Exception as error:  # an unreadable relay state must not hide the docs
            self.refusal = None
            self.query_one("#docs-status", Static).update(f"Could not check for a running relay: {error}")
        self.query_one("#docs-reason", Static).update(self.refusal or "")
        self.query_one("#docs-location", Static).update(library.location_line(self.docs, self.root))
        left = self.query_one("#docs-left", OptionList)
        left.clear_options()
        left.add_options([_option(r) for r in left_rows(self.docs)])
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.query_one("#docs-reveal", Button).display = bool(self._exported)
        for button_id in _ACTIONS:
            self.query_one(f"#{button_id}", Button).disabled = self.refusal is not None or not (
                self.entry and self.key
            )
        for button_id in _ALWAYS_ON:
            self.query_one(f"#{button_id}", Button).disabled = False
        if not (self.entry and self.key):
            for button_id in ("docs-history", "docs-export"):
                self.query_one(f"#{button_id}", Button).disabled = True
        shown: set[str] = set()
        if self.refusal is None and not self._busy and self.entry.startswith(SET_PREFIX) and self.key:
            shown = available_actions(
                self.docs, self._slug(), self.key, self._editing is not None
            )
        for button_id, _ in _REVIEW:
            self.query_one(f"#{button_id}", Button).display = button_id in shown
        self.query_one("#docs-approve", Button).disabled = self._prd_moved()
        wanted: set[str] = set()
        if self.refusal is None and not self._busy and self.entry.startswith(SET_PREFIX):
            wanted = set_actions(self.docs, self._slug())
        for button_id in _SET_ACTIONS:
            self.query_one(f"#{button_id}", Button).display = button_id in wanted
        show_bl = self.entry == BACKLOG and self.refusal is None and not self._busy
        for button_id, _ in _BACKLOG_ACTIONS:
            btn = self.query_one(f"#{button_id}", Button)
            btn.display = show_bl
            needs_row = button_id not in ("docs-bl-add", "docs-bl-groom", "docs-bl-owner")
            btn.disabled = (not show_bl) or (needs_row and not self.key)
        show_acc = (
            self.entry.startswith(SET_PREFIX)
            and is_accept_stage(self.docs, self._slug())
            and self.refusal is None
            and not self._busy
        )
        for button_id, _ in _ACCEPT_ACTIONS:
            btn = self.query_one(f"#{button_id}", Button)
            btn.display = show_acc
            btn.disabled = not show_acc

    def _prd_moved(self) -> bool:
        """True when the selected document is a PRD update the product PRD has moved past."""
        if not (self.entry.startswith(SET_PREFIX) and self.key == "prd"):
            return False
        try:
            found = docset.load(self.docs, self._slug())
        except docset.DocSetError:
            return False
        return _prd_update(self.docs, found, "prd") and bool(prd_moved_line(self.docs, found))

    def select_entry(self, entry: str, kind: str | None = None) -> None:
        self.entry = entry
        left = self.query_one("#docs-left", OptionList)
        for index in range(left.option_count):
            if left.get_option_at_index(index).id == entry:
                left.highlighted = index
                break
        rows = middle_rows(self.docs, entry, self._latest)
        middle = self.query_one("#docs-middle", OptionList)
        middle.clear_options()
        middle.add_options([_option(r) for r in rows])
        keys = [r.key for r in rows if r.key]
        if kind in keys:
            chosen = kind
        elif entry.startswith(SET_PREFIX) and ACCEPT_KEY in keys:
            chosen = ACCEPT_KEY
        else:
            chosen = keys[0] if keys else ""
        self.select_document(chosen)
        self._refresh_done()

    def select_document(self, key: str) -> None:
        self.key = key
        self._hide_history()
        middle = self.query_one("#docs-middle", OptionList)
        for index in range(middle.option_count):
            if middle.get_option_at_index(index).id == key:
                middle.highlighted = index
                break
        if self.entry.startswith(SET_PREFIX) and key == ACCEPT_KEY:
            slug = self._slug()
            self.show(self._accept_text(slug))
            self._show_manual_checks(slug)
            self._maybe_run_accept_checks(slug)
        else:
            self._clear_manual_checks()
            self.show(document_text(self.docs, self.entry, key) if key else NOTHING)
        self._show_findings()

    def _clear_manual_checks(self) -> None:
        self._manual_scenarios = []
        box = self.query_one("#docs-manual-checks", Vertical)
        box.remove_children()
        box.display = False

    def _show_manual_checks(self, slug: str) -> None:
        box = self.query_one("#docs-manual-checks", Vertical)
        box.remove_children()
        self._manual_scenarios = []
        try:
            found = docset.load(self.docs, slug)
        except docset.DocSetError:
            box.display = False
            return
        getter = getattr(self._accept, "manual_scenarios", accept_mod.manual_scenarios)
        scenarios = list(getter(self.root, self.docs, found))
        self._manual_scenarios = scenarios
        if not scenarios:
            box.display = False
            return
        self._manual_round += 1
        tag = self._manual_round
        rows: list = [Static("Manual checks", classes="manual-title")]
        for idx, scenario in enumerate(scenarios):
            label = f"{scenario.id}: {scenario.title} ({scenario.state})"
            rows.append(
                Horizontal(
                    Static(label, markup=False),
                    Button("Passed", id=f"docs-manual-pass-{tag}-{idx}"),
                    Button("Failed", id=f"docs-manual-fail-{tag}-{idx}"),
                    classes="manual-row",
                )
            )
        box.display = True
        box.mount(*rows)

    def _maybe_run_accept_checks(self, slug: str) -> None:
        if self.refusal is not None:
            return
        try:
            found = docset.load(self.docs, slug)
        except docset.DocSetError:
            return
        current = self._evidence.load(self.docs, slug)
        if current is not None and not self._evidence.stale(self.root, current):
            return
        root, docs = self.root, self.docs

        def work() -> None:
            try:
                self._evidence.run_checks(root, docs, found)
            except Exception:
                return
            self.app.call_from_thread(self._refresh_accept_view, slug)

        self.run_worker(work, thread=True, exclusive=True, group="docs-accept-checks")

    def _refresh_accept_view(self, slug: str) -> None:
        if self.entry == SET_PREFIX + slug and self.key == ACCEPT_KEY:
            self.show(self._accept_text(slug))
            self._show_manual_checks(slug)

    def _accept_text(self, slug: str) -> str:
        try:
            found = docset.load(self.docs, slug)
        except docset.DocSetError as error:
            return str(error)
        lines = self._accept.table(self.root, self.docs, found)
        readings = self._readings.get(slug, {})
        text = "# Accept\n\n" + self._accept.format_table(lines, readings=readings)
        demo_out = self._demo_output.get(slug, "")
        if demo_out:
            text += "\n\n## Demo\n\n" + demo_out
        return text

    def _hide_history(self) -> None:
        self.history_picks = []
        self.query_one("#docs-versions", OptionList).display = False

    def show_history(self) -> None:
        """Show versions and review log; the version list picks one or two to read or compare."""
        self.history_picks = []
        versions = self.query_one("#docs-versions", OptionList)
        versions.clear_options()
        found = history_versions(self.docs, self.entry, self.key)
        for number, _path in found:
            versions.add_option(Option(f"v{number}", id=f"v{number}"))
        versions.display = bool(found)
        self.show(history_text(self.docs, self.entry, self.key))

    def pick_version(self, number: str) -> None:
        """Toggle a version; a third pick drops the oldest pick."""
        if number in self.history_picks:
            self.history_picks.remove(number)
        else:
            self.history_picks = (self.history_picks + [number])[-2:]
        versions = self.query_one("#docs-versions", OptionList)
        for index in range(versions.option_count):
            name = versions.get_option_at_index(index).id
            mark = "● " if name[1:] in self.history_picks else ""
            versions.replace_option_prompt_at_index(index, f"{mark}{name}")
        self.show(history_text(self.docs, self.entry, self.key, tuple(self.history_picks)))

    def _show_findings(self) -> None:
        panel = self.query_one("#docs-findings", Static)
        self.findings_shown = ""
        if self.entry.startswith(SET_PREFIX) and self.key:
            try:
                found = docset.load(self.docs, self._slug())
            except docset.DocSetError:
                found = None
            if found is not None and found.document(self.key) is not None:
                self.findings_shown = "Findings\n" + findings_text(
                    _latest(self._latest, self.docs, found, self.key))
        panel.display = bool(self.findings_shown)
        panel.update(Text(self.findings_shown))

    def show(self, text: str) -> None:
        self.shown_text = text
        self.query_one("#docs-text", Markdown).update(text)
        self._sync_buttons()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        if event.option_id is None:
            return
        if event.option_list.id == "docs-left":
            self.select_entry(event.option_id)
        elif event.option_list.id == "docs-middle":
            self.select_document(event.option_id)
        elif event.option_list.id == "docs-versions":
            self.pick_version(event.option_id[1:])

    def _selected_path(self) -> Path | None:
        if self.entry == PRODUCT:
            name = prd.CHANGELOG if self.key == CHANGELOG_DOC else prd.PRD_FILE
            return self.docs / prd.PRODUCT_DIR / name
        if self.entry == BACKLOG:
            return self._backlog.path_for(self.docs)
        if self.entry.startswith(SET_PREFIX):
            try:
                found = docset.load(self.docs, self.entry[len(SET_PREFIX):])
            except docset.DocSetError:
                return None
            doc = found.document(self.key)
            if doc is None:
                return None
            if doc["kind"] == "plan":
                return docset.plan_file(self.docs, found.slug)
            return self.docs / doc["path"]
        if self.entry.startswith(PLAN_PREFIX):
            for plan in library.earlier_plans(self.docs):
                if plan.slug == self.entry[len(PLAN_PREFIX):]:
                    return {"plan": plan.plan, "tests": plan.test_plan, "source": plan.source}.get(self.key)
        return None

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        button_id = event.button.id
        if button_id == "docs-close":
            self.dismiss(None)
        elif button_id == "docs-history":
            self.show_history()
        elif button_id == "docs-export":
            self._start_export()
        elif button_id == "docs-reveal":
            if self._exported:
                self._revealer(self._exported[0])
        elif button_id == "docs-done-open":
            self._open_done()
        elif button_id == "docs-raaid":
            self._show_in_raaid()
        elif button_id == "docs-retro":
            if self.entry.startswith(SET_PREFIX):
                self.app.push_screen(RetroScreen(self.root, self.docs, self._slug(),
                                                 writer=self._retro_writer))
        elif button_id == "docs-rules":
            self.app.push_screen(RulesScreen(self.docs))
        elif button_id in _SET_ACTIONS:
            self._set_action(button_id)
        elif button_id in _ACTIONS and self.refusal is not None:
            return
        elif button_id == "docs-check":
            self._run_check()
        elif button_id == "docs-open":
            path = self._selected_path()
            if path is not None and path.is_file():
                self._opener(path)
        elif button_id in dict(_REVIEW):
            self._review_action(button_id)
        elif button_id in dict(_BACKLOG_ACTIONS):
            self._backlog_action(button_id)
        elif button_id in dict(_ACCEPT_ACTIONS):
            self._accept_action(button_id)
        elif button_id.startswith("docs-manual-pass-") or button_id.startswith("docs-manual-fail-"):
            self._manual_check_action(button_id)

    def _slug(self) -> str:
        return self.entry[len(SET_PREFIX):]

    def _review_action(self, button_id: str) -> None:
        if not self.entry.startswith(SET_PREFIX) or not self.key or self._busy:
            return
        slug, kind, root = self._slug(), self.key, self.root
        review = self._review
        if button_id == "docs-approve":
            warn_fn = getattr(review, "approve_warnings", None)
            warnings = warn_fn(root, slug, kind) if callable(warn_fn) else []
            if warnings:
                body = (
                    "Some acceptance criteria have no check in the test plan:\n\n"
                    + "\n".join(f"- {item}" for item in warnings)
                    + "\n\nApprove anyway?"
                )

                def confirmed(ok: bool | None) -> None:
                    if ok:
                        self._work(
                            "Approving…",
                            lambda progress: self._approve(root, slug, kind, progress),
                        )

                self.app.push_screen(ConfirmForm(body), confirmed)
            else:
                self._work("Approving…", lambda progress: self._approve(root, slug, kind, progress))
        elif button_id in ("docs-diff", "docs-whole"):
            found = docset.load(self.docs, slug)
            view = "diff" if button_id == "docs-diff" else "whole"
            self.show(prd_update_text(self.docs, found, view))
        elif button_id == "docs-redo":
            self._work("Redoing…", lambda progress: review.redo(root, slug, kind, progress=progress))
        elif button_id == "docs-review-again":
            self._work("Reviewing again…", lambda progress: review.review_again(
                root, slug, kind, progress=progress))
        elif button_id == "docs-stop":
            self._work("Stopping…", lambda progress: review.stop(root, slug))
        elif button_id == "docs-auto":
            self._work("Running the rest on Auto…", lambda progress: self._auto(root, slug, kind, progress))
        elif button_id == "docs-resume":
            self._work("Resuming…", lambda progress: self._runner.run(root, slug, progress=progress))
        elif button_id == "docs-changes":
            latest = _latest(self._latest, self.docs, docset.load(self.docs, slug), kind)
            form = ReviewForm(
                "What should change?",
                section_choices(self.docs, slug, kind),
                list(getattr(latest, "findings", None) or []),
            )

            def asked(result) -> None:
                if result:
                    comments, section = result
                    self._work("Asking for changes…", lambda progress: review.ask_for_changes(
                        root, slug, kind, comments, section=section, progress=progress))

            self.app.push_screen(form, asked)
        elif button_id == "docs-answer":
            def answered(result) -> None:
                if result:
                    self._work("Sending answers…", lambda progress: review.answer_questions(
                        root, slug, kind, result[0], progress=progress))

            self.app.push_screen(ReviewForm("Your answers"), answered)
        elif button_id == "docs-edit":
            path = self._selected_path()
            if path is not None and path.is_file():
                self._editing = (slug, kind)
                self._opener(path)
                self._sync_buttons()
        elif button_id == "docs-finished":
            self.finish_editing()

    def _owner_agent(self, found: object | None = None) -> str:
        return owner_mod.agent_for(self.docs, found)

    def _backlog_row(self, row_id: str) -> object | None:
        return next((r for r in self._backlog.rows(self.docs) if r.id == row_id), None)

    def _backlog_action(self, button_id: str) -> None:
        if self.entry != BACKLOG or self.refusal is not None or self._busy:
            return
        status = self.query_one("#docs-status", Static)
        if button_id == "docs-bl-add":
            def added(result) -> None:
                if not result:
                    return
                title, outcome, priority, size = result
                try:
                    created = self._backlog.add(
                        self.docs, title=title, outcome=outcome, priority=priority, size=size
                    )
                except Exception as exc:
                    status.update(str(exc))
                    return
                status.update(f"Added {created.id}.")
                self.select_entry(BACKLOG, created.id)

            self.app.push_screen(BacklogItemForm(heading="Add backlog item"), added)
            return

        if button_id == "docs-bl-owner":
            from whyline.relaychat import agent_choice

            def chosen(agent: str | None) -> None:
                if agent is None:
                    return
                docset.set_default_product_owner(self.docs, agent)
                status.update(f"Product owner: {agent or 'same as the writer'}.")

            self.app.push_screen(
                ProductOwnerForm(agent_choice.choices(self.docs), docset.default_product_owner(self.docs)),
                chosen,
            )
            return

        if button_id == "docs-bl-groom":
            docs = self.docs
            agent = self._owner_agent()
            titles = {r.id: r.title for r in self._backlog.rows(docs)}

            def show_proposal(proposal: object) -> None:
                if proposal is None:
                    status.update("Nothing to groom.")
                    return

                def decided(use_order: bool | None) -> None:
                    if not use_order:
                        status.update("Kept your order.")
                        return
                    try:
                        self._owner.apply(docs, proposal)
                    except Exception as exc:
                        status.update(str(exc))
                        return
                    status.update("Applied proposed order.")
                    self.select_entry(BACKLOG, self.key)

                self.app.push_screen(GroomProposalScreen(proposal, titles), decided)

            self._work("Grooming backlog…", lambda progress: self._owner.groom(docs, agent=agent),
                       then=show_proposal)
            return

        row = self._backlog_row(self.key) if self.key else None
        if row is None:
            return

        if button_id == "docs-bl-edit":
            def edited(result) -> None:
                if not result:
                    return
                title, outcome, priority, size = result
                try:
                    self._backlog.update(
                        self.docs, row.id, title=title, outcome=outcome, priority=priority, size=size
                    )
                except Exception as exc:
                    status.update(str(exc))
                    return
                status.update(f"Updated {row.id}.")
                self.select_entry(BACKLOG, row.id)

            self.app.push_screen(
                BacklogItemForm(
                    heading=f"Edit {row.id}",
                    title=row.title,
                    outcome=row.outcome,
                    priority=row.priority,
                    size=row.size,
                ),
                edited,
            )
            return

        if button_id in ("docs-bl-up", "docs-bl-down"):
            items = self._backlog.rows(self.docs)
            idx = next((i for i, item in enumerate(items) if item.id == row.id), None)
            if idx is None:
                return
            if button_id == "docs-bl-up":
                if idx == 0:
                    return
                before_id = items[idx - 1].id
            else:
                if idx + 1 >= len(items):
                    return
                if idx + 2 < len(items) and items[idx + 2].priority == items[idx + 1].priority:
                    before_id = items[idx + 2].id
                else:
                    before_id = None
            try:
                self._backlog.move(self.docs, row.id, before_id)
            except Exception as exc:
                status.update(str(exc))
                return
            self.select_entry(BACKLOG, row.id)
            return

        if button_id in ("docs-bl-now", "docs-bl-next", "docs-bl-later"):
            priority = {"docs-bl-now": "Now", "docs-bl-next": "Next", "docs-bl-later": "Later"}[button_id]
            try:
                self._backlog.update(self.docs, row.id, priority=priority)
            except Exception as exc:
                status.update(str(exc))
                return
            status.update(f"{row.id} → {priority}.")
            self.select_entry(BACKLOG, row.id)
            return

        if button_id == "docs-bl-drop":
            def dropped(reason: str | None) -> None:
                if not reason:
                    return
                try:
                    self._backlog.drop(self.docs, row.id, reason)
                except Exception as exc:
                    status.update(str(exc))
                    return
                status.update(f"Dropped {row.id}.")
                self.select_entry(BACKLOG, row.id)

            self.app.push_screen(BacklogDropForm(row.id, row.title), dropped)
            return

        if button_id == "docs-bl-plan":
            self.dismiss(
                PlanBacklogResult(
                    row_id=row.id,
                    title=row.title,
                    outcome=row.outcome,
                    size=row.size,
                    docs=self.docs,
                )
            )

    def _accept_action(self, button_id: str) -> None:
        if not self.entry.startswith(SET_PREFIX) or self.refusal is not None or self._busy:
            return
        slug, root, docs = self._slug(), self.root, self.docs
        try:
            found = docset.load(docs, slug)
        except docset.DocSetError as error:
            self.query_one("#docs-status", Static).update(str(error))
            return

        if button_id == "docs-accept-checks":
            def checks_call(progress) -> object:
                res = self._evidence.run_checks(root, docs, found)
                return SimpleNamespace(
                    state="checked",
                    message=f"Checked {len(res.per_criterion)} criterion(s).",
                )

            self._work("Running checks…", checks_call)
            return

        if button_id == "docs-accept-demo":
            spec = self._demo.declared_for_set(docs, slug)
            if spec is None:
                self.query_one("#docs-status", Static).update(demo_mod.NO_DEMO_MESSAGE)
                return

            def run_demo(approve_cmd: bool) -> None:
                def demo_call(progress) -> object:
                    parts: list[str] = []
                    if spec.command:
                        if approve_cmd:
                            self._demo.approve(docs, slug, spec.command)
                        path = self._demo.capture_command(root, docs, slug, spec.command)
                        parts.append(path.read_text(encoding="utf-8").rstrip())
                    if spec.screen:
                        result = self._demo.capture_screen(root, docs, slug, spec.screen)
                        if isinstance(result, Path):
                            parts.append(f"Screenshot saved: {result}")
                        else:
                            parts.append(str(result))
                    self._demo_output[slug] = "\n\n".join(parts)
                    return SimpleNamespace(state="demo", message="Demo captured.")

                self._work("Running demo…", demo_call)

            if spec.command and self._demo.approved(docs, slug) != spec.command:
                def on_approved(ok: bool | None) -> None:
                    if ok:
                        run_demo(True)

                self.app.push_screen(DemoApproveForm(spec.command), on_approved)
            else:
                run_demo(False)
            return

        if button_id == "docs-accept-read":
            agent = self._owner_agent(found)

            def read_call(progress) -> object:
                loaded = self._evidence.load(docs, slug)
                if self._owner is owner_mod:
                    readings = self._owner.read(root, docs, found, agent=agent, results=loaded)
                else:
                    readings = self._owner.read(root, docs, found, agent=agent)
                self._readings[slug] = readings
                return SimpleNamespace(state="read", message=f"Read {len(readings)} criterion(s).")

            self._work("Reading acceptance evidence…", read_call)
            return

        if button_id == "docs-accept-ok":
            readings = self._readings.get(slug)
            self._work(
                "Accepting…",
                lambda progress: self._accept.decide(
                    root, docs, found, "accept", by=self._approver, readings=readings
                ),
            )
            return

        if button_id == "docs-accept-followups":
            readings = self._readings.get(slug)

            def submitted(items: list[str] | None) -> None:
                if not items:
                    return
                self._work(
                    "Accepting with follow-ups…",
                    lambda progress: self._accept.decide(
                        root, docs, found, "follow_ups", by=self._approver,
                        follow_ups=items, readings=readings,
                    ),
                )

            self.app.push_screen(FollowUpsForm(), submitted)
            return

        if button_id == "docs-accept-sendback":
            lines = self._accept.table(root, docs, found)
            readings = self._readings.get(slug)

            def sent_back(result: tuple[list[str], str] | None) -> None:
                if not result:
                    return
                criteria, reason = result

                def send_call(progress) -> object:
                    outcome = self._accept.decide(
                        root, docs, found, "send_back", by=self._approver,
                        criteria=criteria, reason=reason, readings=readings,
                    )
                    reopened = ", ".join(getattr(outcome, "reopened_tasks", ()) or ())
                    return SimpleNamespace(state="sent back", message=(
                        f"Sent back. Reopened {reopened}." if reopened else
                        "Sent back, but no ticked task in the plan covers these criteria. "
                        "Add one, or the relay has nothing to redo."
                    ))

                self._work("Sending back…", send_call)

            self.app.push_screen(SendBackForm(lines), sent_back)

    def _manual_check_action(self, button_id: str) -> None:
        if not self.entry.startswith(SET_PREFIX) or self.key != ACCEPT_KEY or self._busy or self.refusal is not None:
            return
        parts = button_id.split("-")
        if len(parts) < 5:
            return
        action = parts[2]
        try:
            idx = int(parts[-1])
        except ValueError:
            return
        if idx < 0 or idx >= len(self._manual_scenarios):
            return
        scenario = self._manual_scenarios[idx]
        slug, root, docs = self._slug(), self.root, self.docs
        try:
            found = docset.load(docs, slug)
        except docset.DocSetError as error:
            self.query_one("#docs-status", Static).update(str(error))
            return
        marker = getattr(self._accept, "mark_manual", accept_mod.mark_manual)
        if action == "pass":
            try:
                marker(root, docs, found, scenario.id, passed=True)
            except Exception as error:
                self.query_one("#docs-status", Static).update(str(error))
                return
            self.query_one("#docs-status", Static).update(f"Marked {scenario.id} passed.")
            self._refresh_accept_view(slug)
            return

        def failed(note: str | None) -> None:
            if not note:
                return
            try:
                marker(root, docs, found, scenario.id, passed=False, note=note)
            except Exception as error:
                self.query_one("#docs-status", Static).update(str(error))
                return
            self.query_one("#docs-status", Static).update(f"Marked {scenario.id} failed.")
            self._refresh_accept_view(slug)

        self.app.push_screen(ManualFailForm(scenario.id), failed)

    def _set_action(self, button_id: str) -> None:
        if button_id == "docs-switch" and self.entry.startswith(SET_PREFIX):
            slug = self._slug()
            moved = library._moved_to(self.docs, slug)
            if moved:
                self.dismiss(HomeResult(slug, Path(moved), True))
            return
        if not self.entry.startswith(SET_PREFIX) or self._busy or self.refusal is not None:
            return
        slug, root, docs = self._slug(), self.root, self.docs
        if button_id == "docs-close-set":
            self._work("Closing…", lambda progress: self._close(root, slug))
            return
        if button_id == "docs-github":
            self._create_github(root, slug)
            return
        try:
            branch = workspace._current_branch(root)
        except Exception:
            branch = "the branch"

        def asked(yes) -> None:
            if yes:
                self._work("Opening the pull request…", lambda progress: self._open_pr(root, docs, slug))

        self.app.push_screen(ConfirmForm(f"Push {branch} to origin and open a pull request?"), asked)

    def _create_github(self, root: Path, slug: str) -> None:
        """Ask, then create the repository for this set. A refusal is shown, never raised."""
        creator = self._repo_creator
        try:
            owner = creator.default_owner(root) or ""
        except Exception:
            owner = ""
        name = root.name

        def asked(yes) -> None:
            if yes:
                self._work("Creating the GitHub repository…", lambda progress: self._make_repo(
                    root, slug, owner, name))

        self.app.push_screen(ConfirmForm(creator.describe(owner or "<owner>", name, True)), asked)

    def _make_repo(self, root: Path, slug: str, owner: str, name: str) -> object:
        url = self._repo_creator.create_repo(root, owner=owner, name=name, private=True, slug=slug)
        return SimpleNamespace(state="github", message=f"GitHub repository created: {url}")

    def _refresh_done(self) -> None:
        """Work out the Done line for the selected set off the UI thread (it may call git and gh)."""
        line = self.query_one("#docs-done", Static)
        self.done_lines = None
        line.update("")
        if not self.entry.startswith(SET_PREFIX):
            return
        slug, root, docs = self._slug(), self.root, self.docs
        self._done_turn += 1
        turn = self._done_turn

        def work() -> None:
            try:
                lines = self._checklist(root, docs, docset.load(docs, slug))
            except Exception:  # an unreadable set shows no Done line
                return
            try:
                self.app.call_from_thread(self._show_done, turn, lines)
            except Exception:  # the screen closed while this ran
                return

        self.run_worker(work, thread=True, group="docs-done")

    def _show_done(self, turn: int, lines: list) -> None:
        if turn != self._done_turn:  # a newer selection is being worked out
            return
        self.done_lines = lines
        self.query_one("#docs-done", Static).update(done_line_text(lines))

    def _jumps(self) -> dict[str, str]:
        try:
            found = docset.load(self.docs, self._slug())
        except docset.DocSetError:
            return {}
        jumps: dict[str, str] = {}
        for line in self.done_lines or []:
            target = jump_target(line, found)
            if target is not None:
                jumps[line.key] = target
        return jumps

    def _open_done(self) -> None:
        if not self.entry.startswith(SET_PREFIX) or self.done_lines is None:
            return
        self.app.push_screen(DoneScreen(self.done_lines, self._jumps()), self.jump)

    def jump(self, key: str | None) -> None:
        """Take the user to where a not-done Done line is fixed."""
        if not key or not self.entry.startswith(SET_PREFIX):
            return
        target = self._jumps().get(key)
        status = self.query_one("#docs-status", Static)
        if target is None:
            return
        slug, root = self._slug(), self.root
        self.last_jump = (key, target)
        if key in ("documents", "findings"):
            self.select_entry(self.entry, target)
        elif key == "criteria":
            evidence = _optional("whyline.sdlc.evidence")
            if evidence is None or not hasattr(evidence, "run"):
                status.update("Run checks isn't available yet.")
                return
            self._work("Running checks…", lambda progress: evidence.run(root, slug))
        elif key == "raaid":
            detail = next((l.detail for l in self.done_lines or [] if l.key == "raaid"), "")
            ids = re.findall(r"[A-Za-z]+-\d+", detail)
            status.update(f"Fix {', '.join(ids) or detail} in the RAAID log.")
            self.app.push_screen(RaaidItemScreen(raaid_items(root, ids, slug), root))
        elif key == "accepted":
            accept = _optional("whyline.sdlc.accept")
            if accept is not None and hasattr(accept, "accept"):
                self._work("Accepting…", lambda progress: accept.accept(root, slug, approver=self._approver))
                return
            self.select_entry(self.entry, ACCEPT_KEY)
        elif key == "record":
            self._work("Building the record…", lambda progress: self._build_record(root, slug, progress))

    def _build_record(self, root: Path, slug: str, progress) -> object:
        outcome = record_mod.run_build_record(root, slug, progress=progress)
        return SimpleNamespace(state=outcome, message=f"Build record {outcome}.")

    def _close(self, root: Path, slug: str) -> object:
        result = self._closer(root, slug)
        if getattr(result, "error", ""):
            raise RuntimeError(result.error)
        version = getattr(result, "version", "")
        what = f"released v{version}" if version else "built"
        return SimpleNamespace(state=getattr(result, "state", "") or "closed", message=f"Closed: {what}.")

    def _open_pr(self, root: Path, docs: Path, slug: str) -> object:
        url = self._pr_opener(root, docs, slug)
        return SimpleNamespace(state="pr", message=f"Pull request: {url}")

    def _show_in_raaid(self) -> None:
        if not self.entry.startswith(SET_PREFIX):
            return
        slug = self._slug()
        opener = getattr(self.app, "open_raaid_feature", None)
        self.dismiss(None)
        if opener is not None:
            opener(slug)

    def _trigger_raaid_collect(self, root: Path) -> None:
        trigger = getattr(self.app, "trigger_raaid_collect", None)
        if trigger is not None:
            trigger(root)
            return
        from whyline.raaid import collect as raaid_collect

        self.run_worker(lambda: raaid_collect.collect(root), thread=True, group="raaid-collect")

    def _approve(self, root: Path, slug: str, kind: str, progress) -> object:
        self._review.approve(root, slug, kind, approver=self._approver)
        try:
            self.app.call_from_thread(self._trigger_raaid_collect, root)
        except Exception:
            pass
        if docset.load(self.docs, slug).mode == docset.Mode.HUMAN.value:
            return self._runner.run(root, slug, progress=progress)
        return None

    def _auto(self, root: Path, slug: str, kind: str, progress) -> object:
        found = docset.load(self.docs, slug)
        doc = found.document(kind)
        if doc is not None and doc["status"] == docset.Status.IN_REVIEW.value:
            self._review.approve(root, slug, kind, approver=self._approver)
            try:
                self.app.call_from_thread(self._trigger_raaid_collect, root)
            except Exception:
                pass
        self._review.set_mode(root, slug, docset.Mode.AUTO.value)
        return self._runner.run(root, slug, progress=progress)

    def _focus_changed(self, focused: bool) -> None:
        if focused and self._editing is not None:
            self.finish_editing()

    def finish_editing(self) -> None:
        """Add the hand-edited file as a new version, when it changed."""
        if self._editing is None:
            return
        slug, kind = self._editing
        self._editing = None
        root = self.root
        self._work("Saving your edit…", lambda progress: self._review.edited(
            root, slug, kind, editor_name=self._approver))

    def open_home(self, slug: str) -> None:
        """Ask where the project lives, then apply the choice and carry on."""
        screen = ProjectHomeScreen(self.root, slug, docs=self.docs, **self._home_options)

        def chosen(choice: HomeChoice | None) -> None:
            if choice is None:
                self.query_one("#docs-status", Static).update(
                    "Choose where this project lives, then Resume.")
                return
            self._apply_home(slug, choice)

        self.app.push_screen(screen, chosen)

    def _apply_home(self, slug: str, choice: HomeChoice) -> None:
        root = self.root
        try:
            agents = home_agents(docset.load(self.docs, slug))
        except docset.DocSetError:
            agents = ["claude"]

        def apply(progress) -> object:
            def say(line: str) -> None:
                progress(f"home · {line}")

            say("starting")
            target = Path(self._runner.choose_home(
                root, slug, choice=choice.choice,
                parent=choice.parent, folder=choice.folder or None,
                name=choice.name or None, agents=agents, progress=say))
            changed = target.resolve() != root.resolve()
            if not changed and not choice.github:
                return self._runner.run(root, slug, progress=progress)
            return HomeResult(slug, target, changed, choice if choice.github else None)

        def then(result: object) -> None:
            if isinstance(result, HomeResult):
                self.dismiss(result)

        self._work("home · starting", apply, then=then)

    def _work(self, label: str, call: Callable[[Callable[[str], None]], object],
              then: Callable[[object], None] | None = None) -> None:
        """Run `call(progress)` in a thread worker and show its outcome."""
        status = self.query_one("#docs-status", Static)
        also = self.query_one("#docs-also", Static)
        status.update(label)
        also.update("")
        self._busy = True
        self._sync_buttons()

        def progress(text: str) -> None:
            self.app.call_from_thread(status.update, str(text))

        def done(result: object, error: str) -> None:
            self._busy = False
            keep = self.key
            self.refresh_all()
            self.select_entry(self.entry, keep)
            if error:
                status.update(error)
                return
            if isinstance(result, HomeResult):
                status.update("Project home ready.")
            else:
                status.update(_outcome_text(result) or "Done.")
            if then is not None:
                then(result)
            if getattr(result, "state", "") == "waiting_for_home" and self.entry.startswith(SET_PREFIX):
                self.open_home(self.entry[len(SET_PREFIX):])
            if isinstance(result, list) and result:
                also.update("Also changed: " + ", ".join(result))

        def run() -> None:
            result, error = None, ""
            try:
                result = call(progress)
            except Exception as exc:
                error = str(exc) or type(exc).__name__
            self.app.call_from_thread(done, result, error)

        self.run_worker(run, thread=True, exclusive=True, group="docs-review")

    def _run_check(self) -> None:
        if not self.entry.startswith(SET_PREFIX):
            self.query_one("#docs-status", Static).update("Check works on a document set.")
            return
        try:
            found = docset.load(self.docs, self.entry[len(SET_PREFIX):])
            marked = docset.refresh_out_of_date(self.docs, found)
        except docset.DocSetError as error:
            self.query_one("#docs-status", Static).update(str(error))
            return
        self.query_one("#docs-status", Static).update(
            f"{len(marked)} document(s) now out of date." if marked else "Nothing is out of date."
        )
        keep = self.key
        self.select_entry(self.entry, keep)

    def _start_export(self) -> None:
        if not self.entry.startswith(SET_PREFIX):
            self.query_one("#docs-status", Static).update("Export works on a document set.")
            return
        slug = self.entry[len(SET_PREFIX):]
        status = self.query_one("#docs-status", Static)
        status.update("Exporting…")
        self._exported = []
        self.query_one("#docs-reveal", Button).display = False

        def work() -> tuple[str, list[Path]]:
            try:
                result = self._export(self.docs, slug)
            except Exception as error:
                return f"Export failed: {error}", []
            files = [Path(f) for f in getattr(result, "files", [])]
            notes = [str(n) for n in getattr(result, "notes", [])]
            head = "Exported: " + ", ".join(str(f) for f in files) if files else "Nothing was exported."
            return "\n".join([head, *notes]), files

        def done(outcome: tuple[str, list[Path]]) -> None:
            text, files = outcome
            status.update(Text(text))
            self._exported = files
            self.query_one("#docs-reveal", Button).display = bool(files)

        def run() -> None:
            self.app.call_from_thread(done, work())

        self.run_worker(run, thread=True, exclusive=True, group="docs-export")

    def action_close(self) -> None:
        self.dismiss(None)


@dataclass(frozen=True)
class HomeChoice:
    """What the Project home screen collected."""

    choice: str  # "new" or "here"
    parent: Path | None = None
    folder: str = ""
    name: str = ""
    github: bool = False
    private: bool = True
    owner: str = ""
    repo: str = ""  # the GitHub repository name


@dataclass(frozen=True)
class HomeResult:
    """Docs closes with this when the console must switch repository or ask about GitHub."""

    slug: str
    root: Path
    changed: bool
    github: HomeChoice | None = None


def home_agents(found: object) -> list[str]:
    names: set[str] = set()
    for value in (getattr(found, "roles", None) or {}).values():
        for item in value if isinstance(value, (list, tuple)) else [value]:
            if item:
                names.add(str(item))
    return sorted(names) or ["claude"]


def _pick_folder() -> Path | None:
    from whyline.console import agents_screens, mac_input

    return agents_screens._first_folder(mac_input.pick_files())


SUGGESTING = "Suggesting names…"
OWN_NAME = "My own name"


class ProjectHomeScreen(ModalScreen):
    """Where should this project live? Dismisses with a HomeChoice, or None on Cancel."""

    BINDINGS = [("escape", "cancel", "Cancel")]
    DEFAULT_CSS = """
    ProjectHomeScreen { align: center middle; }
    #home-box { width: 80%; height: 90%; border: round $accent; background: $surface; padding: 1 2; }
    #home-names { height: auto; max-height: 8; }
    #home-path { height: auto; }
    #home-github-fix { height: auto; color: $warning; }
    #home-buttons { height: auto; }
    """

    def __init__(
        self,
        root: Path | str,
        slug: str,
        *,
        docs: Path | None = None,
        home: object = home_mod,
        github: object = github_repo,
        pick_folder_fn: Callable[[], Path | None] | None = None,
    ) -> None:
        super().__init__()
        self.root = Path(root)
        self.slug = slug
        self._docs = Path(docs) if docs is not None else self.root
        self._home = home
        self._github = github
        self._pick = pick_folder_fn or _pick_folder
        self.set_name = slug
        self.agent = "claude"
        self.choice = ""
        self.ideas: list = []
        self.suggesting = False
        self._suggested = False
        self.project = ""
        self.folder = ""
        self.save_in = Path.home()
        self.refusal: str | None = None
        self.path_shown = ""
        self.github_fix: str | None = None
        self.github_on = False
        self.private = True
        self.owner = ""

    def compose(self) -> ComposeResult:
        yield Vertical(
            Static("Project home", id="home-title"),
            Static("Where should this project live?"),
            RadioSet(
                RadioButton("Create a new folder", id="home-new"),
                RadioButton(f"Use this repository ({self.root.name})", id="home-here"),
                id="home-where",
            ),
            VerticalScroll(
                Vertical(
                    OptionList(id="home-names"),
                    Input(placeholder="Project name", id="home-own"),
                    Input(placeholder="Folder name", id="home-folder"),
                    Static("", id="home-parent"),
                    Button("Choose folder…", id="home-choose"),
                    id="home-newbox",
                ),
                Static("", id="home-path"),
                Checkbox("Create GitHub repository", False, id="home-github"),
                Static("", id="home-github-fix"),
                Vertical(
                    RadioSet(
                        RadioButton("Private", True, id="home-private"),
                        RadioButton("Public", id="home-public"),
                        id="home-visibility",
                    ),
                    Input(placeholder="Owner", id="home-owner"),
                    id="home-gh-options",
                ),
            ),
            Horizontal(
                Button("Continue", id="home-continue", variant="primary"),
                Button("Cancel", id="home-cancel"),
                id="home-buttons",
            ),
            id="home-box",
        )

    def on_mount(self) -> None:
        try:
            found = docset.load(self._docs, self.slug)
            self.set_name = found.name
            self.agent = str(found.roles.get("writer") or "claude")
        except docset.DocSetError:
            pass
        try:
            fresh = bool(self._home.is_fresh(self.root))
        except Exception:
            fresh = False
        try:
            self.save_in = Path(self._home.last_parent())
        except Exception:
            pass
        self.project = self.set_name
        self.folder = self._home.folder_name(self.project)
        self._load_github()
        self.choose_where("here" if fresh else "new")

    def _load_github(self) -> None:
        box = self.query_one("#home-github", Checkbox)
        try:
            self.github_fix = self._github.gh_ready(self.root)
        except Exception as error:
            self.github_fix = str(error) or "GitHub is not ready."
        if self.github_fix:
            box.disabled = True
            self.query_one("#home-github-fix", Static).update(self.github_fix)
            return

        def find() -> None:
            try:
                owner = self._github.default_owner(self.root) or ""
            except Exception:
                owner = ""
            self.app.call_from_thread(self._set_owner, owner)

        self.run_worker(find, thread=True, group="home-owner")

    def _set_owner(self, owner: str) -> None:
        if not self.owner:
            self.owner = owner
            self.query_one("#home-owner", Input).value = owner
        self._sync()

    def choose_where(self, choice: str) -> None:
        self.choice = choice
        for button in self.query_one("#home-where", RadioSet).query(RadioButton):
            want = button.id == ("home-new" if choice == "new" else "home-here")
            if button.value != want:
                button.value = want
        self.query_one("#home-newbox").display = choice == "new"
        if choice == "new" and not self._suggested:
            self._suggested = True
            self._start_suggesting()
        self._fill_names()
        self._sync()

    def _start_suggesting(self) -> None:
        self.suggesting = True
        root = self.root

        def work() -> None:
            try:
                found = docset.load(self._docs, self.slug)
                ideas = list(self._home.suggest_names(root, found, agent=self.agent))
            except Exception:
                ideas = []
            self.app.call_from_thread(self._suggested_names, ideas)

        self.run_worker(work, thread=True, group="home-names")

    def _suggested_names(self, ideas: list) -> None:
        self.suggesting = False
        self.ideas = ideas
        self._fill_names()
        if ideas:
            self.choose_name(0)
        else:
            self._sync()

    def _fill_names(self) -> None:
        names = self.query_one("#home-names", OptionList)
        names.clear_options()
        if self.suggesting:
            names.add_option(Option(SUGGESTING, id="wait", disabled=True))
        for index, idea in enumerate(self.ideas):
            names.add_option(Option(f"{idea.name} — {idea.reason}", id=f"idea:{index}"))
        names.add_option(Option(OWN_NAME, id="own"))

    def choose_name(self, index: int | None) -> None:
        """Pick suggestion `index`, or My own name with None."""
        own = self.query_one("#home-own", Input)
        if index is None:
            own.display = True
            self._set_name(own.value.strip())
            return
        own.display = False
        self._set_name(self.ideas[index].name, self.ideas[index].folder)

    def _set_name(self, name: str, folder: str | None = None) -> None:
        self.project = name
        self.folder = folder if folder is not None else (
            self._home.folder_name(name) if name else "")
        self.query_one("#home-folder", Input).value = self.folder
        self._sync()

    def _repo_name(self) -> str:
        return self.folder.strip() if self.choice == "new" else self.root.name

    def _sync(self) -> None:
        self.query_one("#home-parent", Static).update(f"Save in: {self.save_in}")
        refusal: str | None = None
        if self.choice == "new":
            folder = self.folder.strip()
            if not self.project:
                refusal = "Give the project a name."
            elif not folder:
                refusal = "Give the folder a name."
            else:
                try:
                    refusal = self._home.check_target(self.root, self.save_in, folder)
                except Exception as error:
                    refusal = str(error) or "That folder can't be used."
            shown = refusal or str(self.save_in / folder)
        else:
            shown = f"The project stays in {self.root}."
        self.refusal = refusal
        self.path_shown = shown
        self.query_one("#home-path", Static).update(shown)
        self.query_one("#home-gh-options").display = self.github_on
        self.query_one("#home-continue", Button).disabled = (
            refusal is not None or (self.github_on and not self.owner.strip()))

    def set_github(self, on: bool) -> None:
        self.github_on = bool(on) and not self.github_fix
        self._sync()

    def on_radio_set_changed(self, event: RadioSet.Changed) -> None:
        event.stop()
        button_id = event.pressed.id
        if button_id in ("home-new", "home-here"):
            choice = "new" if button_id == "home-new" else "here"
            if choice != self.choice:
                self.choose_where(choice)
        elif button_id in ("home-private", "home-public"):
            self.private = button_id == "home-private"

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        option_id = event.option_id or ""
        if option_id == "own":
            self.choose_name(None)
        elif option_id.startswith("idea:"):
            self.choose_name(int(option_id.split(":", 1)[1]))

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        event.stop()
        self.set_github(event.value)

    def on_input_changed(self, event: Input.Changed) -> None:
        event.stop()
        if event.input.id == "home-own":
            self._set_name(event.value.strip())
        elif event.input.id == "home-folder":
            self.folder = event.value
            self._sync()
        elif event.input.id == "home-owner":
            self.owner = event.value.strip()
            self._sync()

    def choose_parent(self, path: Path | str) -> None:
        self.save_in = Path(path).expanduser()
        self._sync()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "home-cancel":
            self.dismiss(None)
        elif event.button.id == "home-choose":
            self._choose_folder()
        elif event.button.id == "home-continue":
            self.submit()

    def _choose_folder(self) -> None:
        def work() -> None:
            try:
                picked = self._pick()
            except Exception as error:
                self.app.call_from_thread(
                    self.query_one("#home-path", Static).update, f"Could not open the picker: {error}")
                return
            if picked:
                self.app.call_from_thread(self.choose_parent, picked)

        self.run_worker(work, thread=True, group="home-pick")

    def submit(self) -> None:
        if self.query_one("#home-continue", Button).disabled:
            return
        new = self.choice == "new"
        self.dismiss(HomeChoice(
            choice=self.choice,
            parent=self.save_in if new else None,
            folder=self.folder.strip() if new else "",
            name=self.project if new else self.set_name,
            github=self.github_on,
            private=self.private,
            owner=self.owner.strip(),
            repo=self._repo_name(),
        ))

    def action_cancel(self) -> None:
        self.dismiss(None)


class DocsTab(Vertical):
    """Read-only view of the document set that owns the active plan, for the Files pane."""

    NO_SET = "This plan has no document set."
    DEFAULT_CSS = """
    DocsTab { height: 1fr; min-height: 0; }
    DocsTab OptionList { height: auto; max-height: 8; }
    DocsTab VerticalScroll { height: 1fr; min-height: 0; }
    DocsTab Button { height: 1; min-height: 1; border: none; padding: 0 1; }
    """

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self.docs: Path | None = None
        self.slug = ""
        self.key = ""
        self.shown_text = ""

    def compose(self) -> ComposeResult:
        yield Static("", id="file-docs-status", markup=False)
        yield OptionList(id="file-docs-list")
        yield VerticalScroll(Static("", id="file-docs-text", markup=False))
        yield Button("Open in Docs", id="file-docs-open")

    def show_set(self, owner: tuple[Path, str] | None, design: tuple[str, Path] | None = None) -> None:
        """Show the set at (docs checkout, slug); without one, the plan's linked
        design (shown name, file) read-only, or the no-set message."""
        options = self.query_one("#file-docs-list", OptionList)
        options.clear_options()
        self.key = ""
        opener = self.query_one("#file-docs-open", Button)
        status = self.query_one("#file-docs-status", Static)
        if owner is None:
            self.docs, self.slug = None, ""
            opener.display = False
            text = None
            if design is not None:
                try:
                    text = design[1].read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    text = None
            if text is None:
                status.update(self.NO_SET)
                self._show_text("")
            else:
                status.update(f"Design (from the plan): {design[0]}")
                self._show_text(text)
            return
        self.docs, self.slug = owner
        rows = middle_rows(self.docs, SET_PREFIX + self.slug)
        status.update(self.slug)
        opener.display = True
        options.add_options([_option(r) for r in rows])
        if rows:
            self.select_document(rows[0].key)
        else:
            self._show_text(NOTHING)

    def select_document(self, key: str) -> None:
        if self.docs is None:
            return
        self.key = key
        self._show_text(document_text(self.docs, SET_PREFIX + self.slug, key))

    def _show_text(self, text: str) -> None:
        self.shown_text = text
        self.query_one("#file-docs-text", Static).update(text)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        if event.option.id:
            self.select_document(str(event.option.id))
