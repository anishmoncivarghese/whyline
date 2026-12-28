"""The Relay-mode popups: Plan (make and approve plan.md) and Set up
(roles, checks, start). Every relay call goes through relay_ops, run in a
worker thread; results come back through call_from_thread and are dropped
if the user cancelled in the meantime (the same token pattern the console
uses for chat replies)."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace as dc_replace
from pathlib import Path

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.widgets import (
    Button, Checkbox, Input, Label, RadioButton, RadioSet, RichLog, Select, Static, TextArea,
)

from whyline import delivery, gitflow
from whyline.console import fixmode, relay_ops
from whyline.console.attachments_ui import AttachmentsField
from whyline.console.chain_editor import OrderedChain, _ChainCheck
from whyline.console.plan_job import PlanRequest
from whyline.console.repl import NO_SUBSCRIPTIONS, provider_enabled
from whyline.console.tui import ConfirmScreen
from whyline.console.session import SessionEvent
from whyline.ideas import brainstorm as idea_brainstorm
from whyline.research import jobs as research_jobs
from whyline.sdlc.docset import PrdMode

_SOURCES = [
    ("New plan", "new"),
    ("I have a plan already", "paste"),
]
_RESUME_AUTO = ("Resume the earlier Auto run", "auto")
_STARTS = [
    ("A description", "description"),
    ("A brainstorm", "brainstorm"),
    ("A document (PRD or spec)", "document"),
]
_SIZES = [("Small", "small"), ("Feature", "feature"), ("Large", "large")]
_SIZE_HINTS = {
    "small": "A small change: spec, plan and build record, no PRD.",
    "feature": "A feature: PRD, spec and plan, with a brainstorm if you want one.",
    "large": "A large piece of work: brainstorm, PRD, design and plan.",
}
_MODES = [("Human in the loop", "human"), ("Auto", "auto")]
_DOCUMENT_KINDS = [("PRD", "prd"), ("Spec", "spec")]
_PICKED_FILE_PENDING = "Starting from a chosen file comes with Start."
NO_AGENTS_SETUP = (
    "No agent is installed here, so the relay has nobody to run. "
    "Install one of claude, codex, antigravity or grok, log in, then press Set up again."
)
CHECKING_MODELS = "Checking models…"
MODEL_REFRESH_FAILED = "Could not refresh models; using the saved/default value."
STALE_CHECK_HINT = "Open Settings or choose an enabled provider."
NO_AGENTS_PLAN = (
    "No agent is installed here, so the relay has nobody to run. "
    "Install one of claude, codex, antigravity or grok, log in, then press Plan again."
)
# Fields that belong to the unsaved Auto request. A change drops the check.
_AUTO_SELECTS = frozenset({
    "bs-final",
    "bs-test-planner",
    "bs-timeout",
    "rp-drafter",
    "rp-test-planner",
    "rp-reviewer",
    "rp-implementer",
    "rp-tester",
    "rp-exec-reviewer",
    "rp-release",
    "rp-auto-research-depth",
})
_AUTO_INPUTS = frozenset({"rp-name", "bs-topic", "bs-passes"})
_AUTO_BOXES = frozenset({"rp-replace", "rp-continue-paths", "rp-auto-research"})
_TEST_PLAN_NOTE = (
    "The test plan lists test cases for each task: automatic ones the tester runs, "
    "and manual checks the relay pauses for."
)
_TEST_PLANNER_TIP = "Tip: a different agent from the Writer catches more."


class _PlannerStr(str):
    """Carries `_test_planner` on `drafter` so 3-arg `save_planner` callers
    preserve the selected test planner."""

    _test_planner: str = ""


def _attach_test_planner(request, test_planner: str):
    if getattr(request, "drafter", ""):
        drafter = _PlannerStr(request.drafter)
        drafter._test_planner = test_planner
        object.__setattr__(request, "drafter", drafter)
    object.__setattr__(request, "test_planner", test_planner)
    object.__setattr__(request, "test", test_planner)
    return request


_CHECK_HEADINGS = (
    "Repository",
    "Agents and logins",
    "Inputs",
    "Planning",
    "Execution",
    "Concurrency",
    "Will write",
)


def _format_check_lines(checks: list) -> str:
    """Set up's status line, under the candidate_checks headings.

    Known headings stay in that order. A heading with no lines is omitted.
    A non-ok line keeps its hint, including a warning.
    """
    grouped: dict[str, list] = {}
    order: list[str] = []
    for check in checks:
        group = getattr(check, "group", "") or ""
        if group not in grouped:
            grouped[group] = []
            order.append(group)
        grouped[group].append(check)
    known = [heading for heading in _CHECK_HEADINGS if heading in grouped]
    rest = [group for group in order if group not in _CHECK_HEADINGS]
    lines: list[str] = []
    for group in known + rest:
        if group:
            lines.append(group)
        for check in grouped[group]:
            line = f"{check.status:<4}  {check.message}"
            if check.status != "ok" and check.hint:
                line += f"\n      fix: {check.hint}"
            lines.append(line)
    return "\n".join(lines)


class _PlanChain(OrderedChain):
    """Auto's shared chain. Up, Down, Automatic, and None stop on the chain,
    so the plan screen hears about the new order from here."""

    def on_checkbox_changed(self, event: "Checkbox.Changed") -> None:
        before = self.order()
        super().on_checkbox_changed(event)
        self._notify(before)

    def on_button_pressed(self, event: "Button.Pressed") -> None:
        before = self.order()
        super().on_button_pressed(event)
        self._notify(before)

    def _notify(self, before: list[str]) -> None:
        screen = self.screen
        if not isinstance(screen, RelayPlanScreen):
            return
        screen._refresh_auto_summary()
        # Up at the end of the chain stops here and does not change order.
        if self.order() != before:
            screen._drop_stored_check()


class _AntigravityTrustScreen(ConfirmScreen):
    """Check's trust question. Escape dismisses None, which is not Not now."""

    BINDINGS = [("escape", "dismiss(None)", "Dismiss")]


def _first_line(text: str) -> str:
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return first.lstrip("#").strip()[:60] or "Untitled"


@dataclass(frozen=True)
class DocsStart:
    """A document set the form created; the console runs it and opens Docs."""

    slug: str
    name: str
    attachments: tuple[Path, ...] = ()


class RelayPlanScreen(ModalScreen):
    """Collects what to plan, then dismisses with a PlanRequest; the main
    window runs it, shows progress and the draft, and asks the questions.
    Pasting is instant, so a pasted plan is still saved here."""

    DEFAULT_CSS = """
    RelayPlanScreen { align: center middle; }
    RelayPlanScreen > Vertical {
        width: 96; max-width: 100%; height: auto; max-height: 100%; padding: 0 2;
        border: thick $accent; background: $surface;
    }
    RelayPlanScreen #rp-form { height: auto; max-height: 45vh; }  /* 1fr has no effect in an auto-height popup */
    RelayPlanScreen Vertical, RelayPlanScreen Horizontal { height: auto; }
    RelayPlanScreen .field-label { width: 18; padding: 1 1 0 0; }
    RelayPlanScreen TextArea { height: 8; }
    RelayPlanScreen #rp-source, RelayPlanScreen #rp-drafter, RelayPlanScreen #rp-test-planner,
    RelayPlanScreen #rp-reviewer, RelayPlanScreen #rp-implementer, RelayPlanScreen #rp-tester,
    RelayPlanScreen #rp-exec-reviewer, RelayPlanScreen #rp-release,
    RelayPlanScreen #bs-test-planner, RelayPlanScreen #rp-architect, RelayPlanScreen #rp-start,
    RelayPlanScreen #rp-size, RelayPlanScreen #rp-prd, RelayPlanScreen #rp-mode,
    RelayPlanScreen #rp-from, RelayPlanScreen #rp-document-kind { width: 40; }
    RelayPlanScreen #rp-size-hint, RelayPlanScreen #rp-prd-current, RelayPlanScreen #rp-no-prd,
    RelayPlanScreen #rp-brainstorm-file, RelayPlanScreen #rp-document-file {
        color: $text-muted; height: auto;
    }
    RelayPlanScreen #rp-prd-current { padding: 1 1 0 1; width: auto; }
    RelayPlanScreen #rp-options, RelayPlanScreen #rp-prd-group, RelayPlanScreen #rp-start-row,
    RelayPlanScreen #rp-document-group, RelayPlanScreen #rp-exec-roles,
    RelayPlanScreen #rp-legacy-rest { height: auto; }
    RelayPlanScreen #rp-test-planner-tip,
    RelayPlanScreen #bs-test-planner-tip { color: $text-muted; height: auto; display: none; }
    RelayPlanScreen #rp-name { width: 1fr; }
    RelayPlanScreen Checkbox { border: none; height: 1; padding: 0 1; margin: 0; }
    RelayPlanScreen Checkbox:focus { border: none; }
    RelayPlanScreen #rp-replace, RelayPlanScreen #rp-continue-paths { height: auto; }
    RelayPlanScreen #rp-committer, RelayPlanScreen #rp-auto-summary { height: auto; }
    RelayPlanScreen #rp-error { color: $error; height: auto; }
    RelayPlanScreen #rp-error.-empty { display: none; }
    RelayPlanScreen #rp-checks { height: auto; max-height: 25vh; overflow-y: auto; }
    RelayPlanScreen #rp-checks.-empty { display: none; }
    RelayPlanScreen #rp-buttons { margin-top: 1; }
    RelayPlanScreen #rp-buttons Button { margin-right: 1; }
    """

    def __init__(
        self,
        root: Path,
        status: dict,
        active: str,
        source: str = "new",
        *,
        pick_files_fn=None,
        legacy_auto: bool | None = None,
        sdlc: bool = False,
        prefill: object | None = None,
    ) -> None:
        super().__init__()
        self._sdlc = sdlc
        self._prefill = prefill
        self._pick_files_fn = pick_files_fn
        self._picked: dict[str, Path | None] = {"brainstorm": None, "document": None}
        # The old sources fold into New plan, each with its own Start from.
        self._initial_start = {"brainstorm": "brainstorm", "draft": "description"}.get(
            source, "description"
        )
        if source in ("brainstorm", "draft"):
            source = "new"
        self._legacy_auto = (
            self._auto_checkpoint_saved(root) if legacy_auto is None else legacy_auto
        ) or source == "auto"
        self._root = root
        self._status = status
        self._active = active
        self._agents = relay_ops.relay_agents(root)
        raw_planner = relay_ops.planner_agents(root)
        self._planner = (
            (raw_planner[0], raw_planner[1], raw_planner[2])
            if len(raw_planner) >= 3
            else (raw_planner[0], raw_planner[1], "")
        )
        self._final_writer: str | None = None
        self._token: object | None = None
        self._check_fingerprint: str | None = None
        self._initial_source = source
        self._checkpoint_loaded = False
        self._filling = False
        self._load_execution_defaults()
        from whyline.sdlc import product

        found = product.current(root)
        self._product_version = found.version if found else ""

    @staticmethod
    def _auto_checkpoint_saved(root: Path) -> bool:
        """An Auto run from before this release that can still be resumed."""
        from whyline.console import auto_run
        from whyline.state import load_object

        path = auto_run.checkpoint_path(root)
        if not path.is_file():
            return False
        try:
            saved = load_object(path)
        except Exception:
            return False
        return (
            isinstance(saved, dict)
            and saved.get("schema") == auto_run.SCHEMA
            and (saved.get("phase") in ("paused", "stopped") or "pause" in saved)
            and isinstance(saved.get("request"), dict)
        )

    def _brainstorm_choices(self) -> list[str]:
        """docs/brainstorm/ names, newest first."""
        folder = self._root / "docs" / "brainstorm"

        def modified(name: str) -> float:
            try:
                return (folder / f"{name}.md").stat().st_mtime
            except OSError:
                return 0.0

        return sorted(relay_ops.brainstorm_docs(self._root), key=lambda n: (modified(n), n), reverse=True)

    def _agent_select(self, wanted: str, select_id: str) -> Select | Label:
        if not self._agents:
            return Label(NO_AGENTS_PLAN, id=select_id)
        value = wanted if wanted in self._agents else self._agents[0]
        return Select([(a, a) for a in self._agents], value=value, allow_blank=False, id=select_id)

    def _test_planner_select(
        self, wanted: str, select_id: str = "rp-test-planner"
    ) -> Select | Label:
        if not self._agents:
            return Label(NO_AGENTS_PLAN, id=select_id)
        usable = [
            a for a in self._agents if self._status.get(a, {}).get("available")
        ] or list(self._agents)
        options: list[tuple[str, str]] = [("None", ""), *((a, a) for a in usable)]
        if wanted and wanted in self._agents and wanted not in usable:
            options.append((wanted, wanted))
        value = wanted if any(v == wanted for _, v in options) else ""
        return Select(options, value=value, allow_blank=False, id=select_id)

    def compose(self) -> ComposeResult:
        drafter, reviewer, test_planner = self._planner
        if self._agents:
            roles_row = Vertical(
                Horizontal(
                    Label("Writer:", classes="field-label"),
                    self._agent_select(drafter, "rp-drafter"),
                    id="rp-drafter-row",
                ),
                Horizontal(
                    Label("Test planner:", classes="field-label"),
                    self._test_planner_select(test_planner, "rp-test-planner"),
                    id="rp-test-planner-row",
                ),
                Static(
                    _TEST_PLANNER_TIP,
                    id="rp-test-planner-tip",
                    markup=False,
                ),
                Horizontal(
                    Label("Reviewer:", classes="field-label"),
                    self._agent_select(reviewer, "rp-reviewer"),
                    id="rp-reviewer-row",
                ),
                Horizontal(
                    Label("Architect reviewer:", classes="field-label"),
                    self._agent_select(reviewer, "rp-architect"),
                    id="rp-architect-row",
                ),
                id="rp-roles-row",
            )
        else:
            roles_row = Vertical(
                Label(NO_AGENTS_PLAN),
                id="rp-roles-row",
            )
        form = VerticalScroll(
            Label("Plan: make a plan the relay works through, saved under plans/."),
            Horizontal(
                Label("Name:", classes="field-label"),
                Input(placeholder="leave empty to name it from the description", id="rp-name"),
            ),
            Horizontal(
                Label("Source:", classes="field-label"),
                Select(
                    [*_SOURCES, *([_RESUME_AUTO] if self._legacy_auto else [])],
                    value=self._initial_source,
                    allow_blank=False,
                    id="rp-source",
                ),
            ),
            Vertical(
                Label("Paste the plan (each task as `- [ ] ID: title`):"),
                TextArea(id="rp-paste"),
                id="rp-paste-group",
            ),
            Horizontal(
                Label("Start from:", classes="field-label"),
                Select(_STARTS, value=self._initial_start, allow_blank=False, id="rp-start"),
                id="rp-start-row",
            ),
            Vertical(
                Label("What should the plan build?"),
                TextArea(id="rp-description"),
                AttachmentsField(self._root, self.app._attach_session, id="rp-attachments"),
                Checkbox("Write a spec first", value=True, id="rp-spec-first"),
                id="rp-draft-group",
            ),
            Vertical(*self._brainstorm_widgets(), id="rp-brainstorm-group"),
            Vertical(
                Horizontal(
                    Label("Kind:", classes="field-label"),
                    Select(_DOCUMENT_KINDS, value="prd", allow_blank=False, id="rp-document-kind"),
                    Button("Choose file…", id="rp-pick-document"),
                ),
                Static("No file chosen.", id="rp-document-file", markup=False),
                id="rp-document-group",
            ),
            # brainstorm_field_widgets hard-codes #bs-* ids; the earlier Auto run
            # keeps this one mount so its checkpoint can still fill them.
            Vertical(*self._research_widgets(), id="rp-new-group"),
            self._options_group(),
            roles_row,
            Static("", id="rp-stages", markup=False),
            Static(_TEST_PLAN_NOTE, id="rp-test-plan-note", markup=False),
            self._auto_group(),
            id="rp-form",
        )
        check = Button("Check", id="rp-check", variant="primary", disabled=not self._agents)
        check.display = False
        run_btn = Button("Run", id="rp-run", variant="success", disabled=True)
        run_btn.display = False
        yield Vertical(
            form,
            Static("", id="rp-error", classes="-empty", markup=False),
            Static("", id="rp-checks", classes="-empty", markup=False),
            Horizontal(
                check,
                run_btn,
                Button("Make the plan", id="rp-go", variant="success", disabled=not self._agents),
                Button("Resume draft", id="rp-resume-draft", variant="primary"),
                Button("Discard it", id="rp-discard-draft", variant="warning"),
                Button("Cancel", id="rp-cancel"),
                id="rp-buttons",
            ),
        )

    def _research_default(self) -> str:
        from whyline.console.repl import BRAINSTORM_AGENTS

        usable = [a for a in BRAINSTORM_AGENTS if self._status.get(a, {}).get("available")]
        return self._active if self._active in usable else (usable or ["claude"])[0]

    def _brainstorm_widgets(self) -> list:
        docs = self._brainstorm_choices()
        default = self._research_default()
        from whyline.console.repl import BRAINSTORM_AGENTS

        usable = [a for a in BRAINSTORM_AGENTS if self._status.get(a, {}).get("available")]
        return [
            Horizontal(
                Label("Brainstorm:", classes="field-label"),
                Select(
                    [(doc, doc) for doc in docs],
                    value=docs[0] if docs else Select.BLANK,
                    allow_blank=not docs,
                    prompt="No brainstorms in docs/brainstorm/",
                    id="rp-from",
                ),
                Button("Choose file…", id="rp-pick-brainstorm"),
            ),
            Static("", id="rp-brainstorm-file", markup=False),
            Horizontal(
                Label("Plan writer:", classes="field-label"),
                Select(
                    [(a, a) for a in (usable or ["claude"])],
                    value=default,
                    allow_blank=False,
                    id="rp-writer",
                ),
                id="rp-writer-row",
            ),
        ]

    def _options_group(self) -> Vertical:
        """Size, Brainstorm first, PRD, Mode and Build for a new plan."""
        has_product = bool(self._product_version)
        major = self._next_major()
        return Vertical(
            Horizontal(
                Label("Size:", classes="field-label"),
                Select(_SIZES, value="feature", allow_blank=False, id="rp-size"),
            ),
            Static(_SIZE_HINTS["feature"], id="rp-size-hint", markup=False),
            Checkbox("Brainstorm first", value=False, id="rp-brainstorm-first"),
            Checkbox("Research first", value=False, id="rp-research-first"),
            Horizontal(
                Label("Depth:", classes="field-label"),
                Select(
                    [(depth.capitalize(), depth) for depth in research_jobs.DEPTHS],
                    value="standard",
                    allow_blank=False,
                    id="rp-research-depth",
                ),
                id="rp-research-depth-row",
            ),
            Vertical(
                Horizontal(
                    Label("PRD:", classes="field-label"),
                    Select(
                        [(mode.label, mode.value) for mode in PrdMode],
                        value=(PrdMode.UPDATE if has_product else PrdMode.NEW).value,
                        allow_blank=False,
                        id="rp-prd",
                    ),
                    Static(
                        f"current v{self._product_version}" if has_product else "",
                        id="rp-prd-current",
                        markup=False,
                    ),
                ),
                Checkbox(f"Major version (v{major})", value=False, id="rp-prd-major"),
                id="rp-prd-group",
            ),
            Static("Small has no PRD.", id="rp-no-prd", markup=False),
            Horizontal(
                Label("Mode:", classes="field-label"),
                Select(_MODES, value="human", allow_blank=False, id="rp-mode"),
            ),
            Checkbox("Build when the plan is approved", value=True, id="rp-build"),
            id="rp-options",
        )

    def _next_major(self) -> str:
        from whyline.sdlc import product

        try:
            return product.next_version(self._product_version or None, major=True)
        except ValueError:
            return "2.0"

    def _research_widgets(self) -> list:
        from whyline.console.tui import brainstorm_field_widgets

        default = self._research_default()
        self._final_writer = default
        return brainstorm_field_widgets(
            self._status, default, self.app.session.root, self.app._attach_session,
            with_test_planner=True,
        )

    def _load_execution_defaults(self) -> None:
        """Roles from the saved form, or a recommendation. The chain is only read_backup."""
        if relay_ops.roles_configured(self._root):
            roles = relay_ops.current_roles(self._root)
            self._release = relay_ops.release_role(self._root)
        else:
            roles = relay_ops.recommend_roles(
                relay_ops.usable_agents(self._root, self._status)
            )
            self._release = "human"
        self._role_values = {
            "implementer": roles.get("implementer", ""),
            "tester": roles.get("tester", ""),
            "reviewer": roles.get("reviewer", ""),
        }
        self._chain = list(relay_ops.read_backup(self._root))

    def _role_value(self, wanted: str) -> str:
        if wanted in self._agents:
            return wanted
        return self._agents[0] if self._agents else ""

    def _auto_group(self) -> Vertical:
        group = Vertical(*self._auto_widgets(), id="rp-auto-group")
        group.display = False
        return group

    def _auto_widgets(self) -> list:
        if not self._agents:
            return [Label(NO_AGENTS_PLAN)]
        rows = [
            Horizontal(
                Label(label, classes="field-label"),
                Select(
                    [(agent, agent) for agent in self._agents],
                    value=self._role_value(self._role_values[key]),
                    allow_blank=False,
                    id=widget_id,
                ),
            )
            for key, label, widget_id in (
                ("implementer", "Implementer:", "rp-implementer"),
                ("tester", "Tester:", "rp-tester"),
                ("reviewer", "Reviewer:", "rp-exec-reviewer"),
            )
        ]
        release_options = [("you", "human"), *[(agent, agent) for agent in self._agents]]
        release_values = [value for _label, value in release_options]
        release = self._release if self._release in release_values else "human"
        chain = _PlanChain(self._agents, self._fill_backup, id="rp-chain")
        # The three roles show for a new plan that builds; the rest is only for
        # resuming an Auto run saved before this release.
        return [
            Vertical(*rows, id="rp-exec-roles"),
            Vertical(
                Horizontal(
                    Label("Release:", classes="field-label"),
                    Select(release_options, value=release, allow_blank=False, id="rp-release"),
                ),
                Static("Committer: whyline (automatic)", id="rp-committer", markup=False),
                Label("Backup, used when an agent fails:"),
                chain,
                Checkbox("Research first", value=False, id="rp-auto-research"),
                Horizontal(
                    Label("Depth:", classes="field-label"),
                    Select(
                        [(depth.capitalize(), depth) for depth in research_jobs.DEPTHS],
                        value="standard",
                        allow_blank=False,
                        id="rp-auto-research-depth",
                    ),
                    id="rp-auto-research-depth-row",
                ),
                Checkbox(
                    "Replace an existing brainstorm, spec, or plan",
                    value=False,
                    id="rp-replace",
                ),
                Checkbox(
                    "Continue anyway: some agents get images as file paths only",
                    value=False,
                    id="rp-continue-paths",
                ),
                Static("", id="rp-auto-summary", markup=False),
                id="rp-legacy-rest",
            ),
        ]

    def _fill_backup(self) -> list[str]:
        """Names for an empty Auto chain. Automatic is not a stored value."""
        from whyline import account, model

        primary, _chosen_model = model.resolve(self._root)
        usable = relay_ops.usable_agents(self._root, account.agent_status(self._root))
        return relay_ops.staged_backup(primary, usable)

    def on_mount(self) -> None:
        self._show_source(self._initial_source)
        pending = relay_ops.pending_draft(self._root)
        spec = relay_ops.pending_spec(self._root)
        resume = bool(pending or spec)
        self.query_one("#rp-resume-draft").display = resume
        self.query_one("#rp-discard-draft").display = resume
        if pending:
            self._error(f'A plan draft for "{pending}" was left unfinished.')
        # The chain's own on_mount sync returns while is_mounted is still false.
        # Nothing saved yet: open on Automatic rather than on no backup.
        if self.query("#rp-chain"):
            self.query_one("#rp-chain", OrderedChain).load(self._chain or self._fill_backup())
        self._sync_test_planner_tip()
        self._sync_planner_agents()
        self._sync_brainstorm_agents()
        self._refresh_auto_summary()
        self._watch_auto_attachments()
        if not self._agents:
            self.query_one("#rp-check", Button).disabled = True
            self.query_one("#rp-run", Button).disabled = True
            self.query_one("#rp-go", Button).disabled = True
        if self._prefill is not None:
            self._apply_prefill(self._prefill)

    def _apply_prefill(self, prefill: object) -> None:
        name = str(getattr(prefill, "title", "") or getattr(prefill, "name", "") or "").strip()
        desc = str(getattr(prefill, "outcome", "") or getattr(prefill, "description", "") or name).strip()
        size = str(getattr(prefill, "size", "") or "").strip().lower()
        if name:
            self.query_one("#rp-name", Input).value = name
        if desc:
            self.query_one("#rp-description", TextArea).load_text(desc)
        if size in {val for _, val in _SIZES}:
            self.query_one("#rp-size", Select).value = size

    def _selected_test_planner(self) -> str:
        rp_val = None
        bs_val = None
        try:
            val = self.query_one("#rp-test-planner", Select).value
            if isinstance(val, str):
                rp_val = val
        except Exception:
            pass
        try:
            val = self.query_one("#bs-test-planner", Select).value
            if isinstance(val, str):
                bs_val = val
        except Exception:
            pass
        initial = self._planner[2]
        if rp_val is not None and bs_val is not None and rp_val != bs_val:
            if bs_val != initial and rp_val == initial:
                return bs_val
            return rp_val
        if rp_val is not None:
            return rp_val
        if bs_val is not None:
            return bs_val
        return initial

    def _sync_test_planner_tip(self) -> None:
        if not self._agents:
            return
        try:
            drafter = str(self.query_one("#rp-drafter", Select).value)
        except Exception:
            drafter = self._planner[0]
        test_planner = self._selected_test_planner()
        roles_shown = self._source() != "paste"
        show_tip = roles_shown and bool(test_planner) and test_planner == drafter
        for tip_id in ("#rp-test-planner-tip", "#bs-test-planner-tip"):
            try:
                self.query_one(tip_id, Static).display = show_tip
            except Exception:
                pass

    def _sync_planner_agents(self) -> None:
        try:
            drafter = self.query_one("#rp-drafter", Select).value
            reviewer = self.query_one("#rp-reviewer", Select).value
            field = self.query_one("#rp-attachments", AttachmentsField)
        except Exception:
            return
        test_planner = self._selected_test_planner()
        agents = [a for a in (drafter, test_planner, reviewer) if a]
        field.set_agents(agents)

    def _sync_brainstorm_agents(self) -> None:
        from whyline.console.repl import BRAINSTORM_AGENTS

        try:
            field = self.query_one("#bs-attachments", AttachmentsField)
        except Exception:
            return
        agents = [a for a in BRAINSTORM_AGENTS if self.query_one(f"#bs-{a}", Checkbox).value]
        field.set_agents(agents)

    def _source(self) -> str:
        return self.query_one("#rp-source", Select).value

    def _value(self, selector: str, default: str = "") -> str:
        try:
            value = self.query_one(selector, Select).value
        except Exception:  # missing, or a Label when no agent is installed
            return default
        return value if isinstance(value, str) else default

    def _checked(self, selector: str) -> bool:
        try:
            return bool(self.query_one(selector, Checkbox).value)
        except Exception:
            return False

    def _show(self, selector: str, shown: bool) -> None:
        for widget in self.query(selector):
            widget.display = shown

    def _building(self) -> bool:
        return self._value("#rp-mode", "human") == "auto" or self._checked("#rp-build")

    def _apply_layout(self) -> None:
        """Show the fields that apply to the source, start, size, mode and build."""
        source = self._source()
        new = source == "new"
        auto = source == "auto"
        start = self._value("#rp-start", "description")
        size = self._value("#rp-size", "feature")
        prd = self._value("#rp-prd", "new")
        if self._value("#rp-mode", "human") == "auto":
            build = self.query_one("#rp-build", Checkbox)
            if not build.value:
                build.value = True
            build.disabled = True
        else:
            self.query_one("#rp-build", Checkbox).disabled = False
        building = self._building()
        self._show("#rp-paste-group", source == "paste")
        self._show("#rp-start-row", new)
        self._show("#rp-draft-group", new and start == "description")
        self._show("#rp-brainstorm-group", new and start == "brainstorm")
        self._show("#rp-document-group", new and start == "document")
        self._show("#rp-new-group", auto)
        self._show("#rp-options", new)
        self._show("#rp-brainstorm-first", size == "feature")
        self._show("#rp-research-first", size == "feature")
        self._show(
            "#rp-research-depth-row",
            size == "feature" and self._checked("#rp-research-first"),
        )
        self._show("#rp-prd-group", size != "small")
        self._show("#rp-prd-major", size != "small" and prd == "update")
        self._show("#rp-no-prd", size == "small")
        self.query_one("#rp-size-hint", Static).update(_SIZE_HINTS.get(size, ""))
        roles_shown = source != "paste"
        self._show("#rp-roles-row", roles_shown)
        if self._agents:
            for name in ("drafter", "test-planner", "reviewer"):
                self._show(f"#rp-{name}-row", roles_shown)
                self._show(f"#rp-{name}", roles_shown)
            self._show("#rp-architect-row", new and size == "large")
            self._show("#rp-architect", new and size == "large")
        self._show("#rp-auto-group", auto or (new and building))
        self._show("#rp-legacy-rest", auto)
        self._sync_test_planner_tip()
        self._sync_stages()
        go = self.query_one("#rp-go", Button)
        go.display = not auto
        if not self._agents:
            go.disabled = True
        elif not auto:
            go.label = (
                "Save" if source == "paste" else "Start" if self._sdlc and new else "Make the plan"
            )
        self.query_one("#rp-check", Button).display = auto
        self.query_one("#rp-run", Button).display = auto

    def _sync_stages(self) -> None:
        """Redraw the Stages line from the start, size, brainstorm, build, mode and roles."""
        from whyline.sdlc import stages

        start = self._value("#rp-start", "description")
        if start == "document":
            kind = self._value("#rp-document-kind", "prd")
            start = kind if kind in ("prd", "spec") else "description"
        size = self._value("#rp-size", "feature")
        prd = "none" if size == "small" else self._value("#rp-prd", "new")
        building = self._building()
        roles = {
            "writer": self._value("#rp-drafter"),
            "reviewer": self._value("#rp-reviewer"),
            "test_planner": self._selected_test_planner(),
            "architect_reviewer": self._value("#rp-architect"),
        }
        if building:
            roles.update(
                implementer=self._value("#rp-implementer"),
                tester=self._value("#rp-tester"),
                code_reviewer=self._value("#rp-exec-reviewer"),
                release=self._value("#rp-release"),
            )
        try:
            plan = stages.plan_stages(
                size,
                start,
                brainstorm_first=size == "feature" and self._checked("#rp-brainstorm-first"),
                build=building,
                prd_mode=prd,
            )
            text = stages.stages_line(plan, roles, self._build_counts(), size)
            warnings = stages.role_conflicts(roles)
            if warnings:
                text += "\n" + "\n".join(f"⚠ {warning}" for warning in warnings)
        except ValueError:
            text = ""
        try:
            self.query_one("#rp-stages", Static).update(text)
        except NoMatches:
            pass

    def _build_counts(self) -> tuple[int, int, int, int] | None:
        """(tasks, S, M, L) when the named document set's plan is approved, else None."""
        from whyline.sdlc import docset, stages, workspace
        from whyline.worktrees import WorktreeError

        name = self.query_one("#rp-name", Input).value.strip()
        if not name:
            return None
        try:
            docs = workspace.docs_root(self._root)
            found = docset.load(docs, relay_ops.plan_slug(name))
            path = docset.plan_file(docs, found.slug)
            text = path.read_text(encoding="utf-8") if path else None
        except (docset.DocSetError, OSError, WorktreeError):
            return None
        return stages.build_counts(found, text)

    def _show_source(self, source: str) -> None:
        self._apply_layout()
        self._drop_stored_check()
        if source == "auto":
            self._load_auto_checkpoint()

    def _pick_file(self, target: str) -> None:
        """Choose file…: the picker blocks, so it runs in a thread worker."""
        from whyline.console import mac_input

        pick = self._pick_files_fn or mac_input.pick_files

        def in_thread() -> None:
            try:
                files = list(pick())
            except Exception as error:
                self.app.call_from_thread(self._picked_file, target, [], str(error))
                return
            self.app.call_from_thread(self._picked_file, target, files, "")

        self.run_worker(in_thread, thread=True)

    def _picked_file(self, target: str, files: list, problem: str) -> None:
        if not self.is_attached:
            return
        if problem:
            self._error(problem)
            return
        if not files:
            return
        path = Path(files[0])
        self._picked[target] = path
        self._error("")
        shown = self.query_one(f"#rp-{target}-file", Static)
        shown.update(path.name)

    def new_plan_options(self) -> dict:
        """What the New plan form holds now, for Start to read."""
        start = self._value("#rp-start", "description")
        size = self._value("#rp-size", "feature")
        mode = self._value("#rp-mode", "human")
        prd = "none" if size == "small" else self._value("#rp-prd", "new")
        options = {
            "start": start,
            "name": self.query_one("#rp-name", Input).value.strip(),
            "size": size,
            "brainstorm_first": size == "feature" and self._checked("#rp-brainstorm-first"),
            "research_first": size == "feature" and self._checked("#rp-research-first"),
            "research_depth": self._value("#rp-research-depth", "standard"),
            "prd_mode": prd,
            "prd_major": prd == "update" and self._checked("#rp-prd-major"),
            "mode": mode,
            "build": self._building(),
            "roles": {
                "writer": self._value("#rp-drafter"),
                "reviewer": self._value("#rp-reviewer"),
                "test_planner": self._selected_test_planner(),
            },
            "file": self._picked.get(start) if start != "description" else None,
            "document_kind": self._value("#rp-document-kind", "prd"),
        }
        if start == "brainstorm":
            options["brainstorm"] = self._value("#rp-from")
        if size == "large":
            options["roles"]["architect"] = self._value("#rp-architect")
        if options["build"]:
            options["roles"].update(
                implementer=self._value("#rp-implementer"),
                tester=self._value("#rp-tester"),
                exec_reviewer=self._value("#rp-exec-reviewer"),
            )
        return options

    def on_select_changed(self, event: "Select.Changed") -> None:
        if getattr(self, "_filling", False):
            return
        select_id = event.select.id
        if select_id == "rp-source":
            self._show_source(event.value)
        elif select_id in ("rp-start", "rp-size", "rp-mode", "rp-prd"):
            self._apply_layout()
        elif select_id == "bs-final":
            self._follow_drafter(event.value)
            self._refresh_auto_summary()
        elif select_id in ("rp-drafter", "rp-reviewer"):
            self._sync_test_planner_tip()
            self._sync_planner_agents()
            self._refresh_auto_summary()
        elif select_id in ("rp-test-planner", "bs-test-planner"):
            other_id = "#bs-test-planner" if select_id == "rp-test-planner" else "#rp-test-planner"
            try:
                other = self.query_one(other_id, Select)
                if isinstance(event.value, str) and other.value != event.value:
                    self._filling = True
                    try:
                        other.value = event.value
                    finally:
                        self._filling = False
            except Exception:
                pass
            self._sync_test_planner_tip()
            self._sync_planner_agents()
            self._refresh_auto_summary()
        elif select_id in ("rp-implementer", "rp-tester", "rp-exec-reviewer", "rp-release"):
            self._refresh_auto_summary()
        if select_id in _AUTO_SELECTS:
            self._drop_stored_check()
        self._sync_stages()

    def on_input_changed(self, event: "Input.Changed") -> None:
        if getattr(self, "_filling", False):
            return
        if event.input.id in _AUTO_INPUTS:
            self._drop_stored_check()
        if event.input.id == "rp-name":
            self._sync_stages()

    def _follow_drafter(self, current: str) -> None:
        """On Auto, move the drafter from A to B only while it is still A.

        Brainstorm uses this same final-writer select. Following there would
        change a plan request the other sources already build.
        """
        previous = self._final_writer
        self._final_writer = current
        if (
            self._source() != "auto"
            or not previous
            or previous == current
            or current not in self._agents
        ):
            return
        drafter = self.query_one("#rp-drafter", Select)
        if drafter.value == previous:
            drafter.value = current
            self._sync_test_planner_tip()

    def on_checkbox_changed(self, event: "Checkbox.Changed") -> None:
        if getattr(self, "_filling", False):
            return
        box_id = event.checkbox.id or ""
        if box_id in ("rp-build", "rp-research-first"):
            self._apply_layout()
        elif box_id.startswith("bs-"):
            self._sync_brainstorm_agents()
            self._refresh_auto_summary()
            self._drop_stored_check()
        elif box_id in _AUTO_BOXES:
            self._drop_stored_check()
        self._sync_stages()

    def _error(self, text: str) -> None:
        error = self.query_one("#rp-error", Static)
        error.update(text)
        error.set_class(not text, "-empty")

    def _plan_name(self, fallback: str) -> str:
        return self.query_one("#rp-name", Input).value.strip() or fallback.strip() or "plan"

    def _confirm_replace(self, path: Path, retry) -> None:
        from whyline.console.tui import ConfirmScreen

        shown = (path.relative_to(self._root) if path.is_relative_to(self._root) else path).as_posix()

        def answered(confirmed: bool) -> None:
            if confirmed:
                retry()

        self.app.push_screen(
            ConfirmScreen(f"{shown} already exists. Replace it?", "Replace"),
            answered,
        )

    def _save_form_planner(self, request: PlanRequest) -> None:
        if not request.drafter or not request.reviewer:
            return
        test_planner = getattr(
            request,
            "test_planner",
            getattr(request.drafter, "_test_planner", self._selected_test_planner()),
        )
        try:
            relay_ops.save_planner(
                self._root, str(request.drafter), str(request.reviewer), str(test_planner)
            )
        except TypeError:
            try:
                relay_ops.save_planner(self._root, request.drafter, request.reviewer)
            except Exception:
                pass
        except Exception:
            pass

    def _submit(self, request: PlanRequest) -> None:
        if self._source() == "new" and self._value("#rp-start", "description") == "description":
            field = self.query_one("#rp-attachments", AttachmentsField)
            risky = field.needs_confirmation()
        else:
            risky = []

        if risky and not getattr(self, "_attachments_confirmed", False):
            from whyline.console.tui import ConfirmScreen

            def answered(confirmed: bool) -> None:
                if confirmed:
                    self._attachments_confirmed = True
                    self._submit(request)

            self.app.push_screen(
                ConfirmScreen(
                    f"{', '.join(risky)} get images as file paths only and may not see them.",
                    "Continue",
                ),
                answered,
            )
            return

        path = relay_ops.plan_path(self._root, request.name)
        if path.exists() and not request.replace:
            def replace_and_dismiss() -> None:
                replaced = _attach_test_planner(
                    dc_replace(request, replace=True),
                    getattr(request, "test_planner", self._selected_test_planner()),
                )
                self._save_form_planner(replaced)
                self.dismiss(replaced)

            self._confirm_replace(path, replace_and_dismiss)
            return
        self._save_form_planner(request)
        self.dismiss(request)

    def _save_paste(self, replace: bool = False) -> None:
        text = self.query_one("#rp-paste", TextArea).text
        heading = next(
            (line.lstrip("#").strip() for line in text.splitlines() if line.startswith("#")), ""
        )
        name = self._plan_name(heading)
        try:
            path = relay_ops.save_pasted_plan(self._root, text, name, replace=replace)
        except relay_ops.plan_exists_error():
            self._confirm_replace(
                relay_ops.plan_path(self._root, name),
                lambda: self._save_paste(replace=True),
            )
            return
        except ValueError as error:
            self._error(str(error))
            return
        self.dismiss(path)

    def on_button_pressed(self, event: "Button.Pressed") -> None:
        event.stop()
        handler = getattr(self, f"_on_{event.button.id.replace('-', '_')}", None)
        if handler is not None:
            handler()

    def _on_rp_cancel(self) -> None:
        self._token = object()
        self.dismiss(None)

    def _on_rp_check(self) -> None:
        """Ask first when a named agent is Antigravity and this repo is `ask`.

        The worker starts only after that dialog returns. Tests spy on
        `_start_check_worker`.
        """
        if not self._agents:
            return
        from whyline.console.auto_run import named_agents

        named = "antigravity" in named_agents(self._auto_view())
        if named and relay_ops.antigravity_state(self._root) == "ask":
            self._ask_antigravity_trust()
            return
        self._start_check_worker()

    def _on_rp_run(self) -> None:
        if not self._agents:
            return
        from whyline.console import auto_run

        try:
            request = self._auto_request()
        except (TypeError, ValueError) as error:
            self._show_check_failure(error)
            return

        try:
            fresh_doc = auto_run.document(self._root, request)
            fresh_fp = auto_run._digest(fresh_doc)
        except Exception:
            fresh_doc = None
            fresh_fp = None

        saved = None
        checkpoint_file = auto_run.checkpoint_path(self._root)
        if checkpoint_file.is_file():
            from whyline.state import load_object
            try:
                saved = load_object(checkpoint_file)
            except Exception:
                saved = None
        is_checkpoint = isinstance(saved, dict) and (saved.get("phase") in ("paused", "stopped") or "pause" in saved)

        matches = False
        if self._check_fingerprint and fresh_fp is not None:
            if fresh_fp == self._check_fingerprint:
                matches = True
            elif is_checkpoint:
                form_matches = (saved.get("request") == auto_run._form_view(fresh_doc))
                clean_tree = (fresh_doc.get("porcelain") == "") and not auto_run._repository_failures(self._root)
                if form_matches and clean_tree and self._check_fingerprint in (saved.get("fingerprint"), saved.get("last_check")):
                    matches = True

        if not matches:
            self._drop_stored_check()
            if hasattr(self.app, "render_event"):
                from whyline.console.session import SessionEvent
                self.app.render_event(
                    SessionEvent(kind="error", text="This check is out of date. Check again.")
                )
            return

        self.dismiss((request, self._check_fingerprint))

    def _ask_antigravity_trust(self) -> None:
        """Same wording as `_with_antigravity`. That helper is unchanged."""
        from whyline_relay import antigravity

        message = (
            "Antigravity can only read and edit files in folders listed in "
            f"{antigravity.settings_path()}, a setting for the whole machine. Add "
            f"{self._root} to it, and allow Antigravity's file and command tools?"
        )

        def answered(trusted: bool | None) -> None:
            # True trusts, False declines. None (Escape) and any other dismiss
            # write nothing: Not now is the only decline.
            if trusted is True:
                writer = relay_ops.trust_antigravity
            elif trusted is False:
                writer = relay_ops.decline_antigravity
            else:
                return
            try:
                writer(self._root)
            except Exception as error:
                self._show_check_failure(error)
                return
            self._start_check_worker()

        self.app.push_screen(
            _AntigravityTrustScreen(message, "Trust it", "Not now"),
            answered,
        )

    def _show_check_failure(self, error: Exception) -> None:
        """One FAIL line. No fingerprint, and the worker does not start."""
        self._check_fingerprint = None
        try:
            self.query_one("#rp-run", Button).disabled = True
        except NoMatches:
            pass
        checks = self.query_one("#rp-checks", Static)
        checks.update(f"FAIL  {error}")
        checks.remove_class("-empty")

    def _drop_stored_check(self) -> None:
        """Forget the last check."""
        if self._source() == "auto":
            from whyline.console import auto_run
            from whyline.state import load_object

            path = auto_run.checkpoint_path(self._root)
            saved = None
            if path.is_file():
                try:
                    saved = load_object(path)
                except Exception:
                    saved = None
            if isinstance(saved, dict) and (
                saved.get("phase") in ("paused", "stopped") or "pause" in saved
            ):
                saved_req = saved.get("request")
                try:
                    current_request = self._auto_request()
                    fresh_doc = auto_run.document(self._root, current_request)
                    form_matches = saved_req == auto_run._form_view(fresh_doc)
                    clean_tree = (fresh_doc.get("porcelain") == "") and not auto_run._repository_failures(self._root)
                    if form_matches and clean_tree:
                        self._check_fingerprint = saved.get("fingerprint") or saved.get("last_check")
                        try:
                            self.query_one("#rp-run", Button).disabled = False
                        except NoMatches:
                            pass
                        return
                except Exception:
                    pass

        self._token = object()
        self._check_fingerprint = None
        try:
            checks = self.query_one("#rp-checks", Static)
        except NoMatches:
            return
        checks.update("")
        checks.add_class("-empty")
        try:
            self.query_one("#rp-run", Button).disabled = True
        except NoMatches:
            pass

    def _load_auto_checkpoint(self) -> None:
        from whyline.console import auto_run
        from whyline.state import load_object

        path = auto_run.checkpoint_path(self._root)
        if not path.is_file():
            return
        try:
            saved = load_object(path)
        except Exception:
            return
        if not isinstance(saved, dict) or saved.get("schema") != auto_run.SCHEMA:
            return
        is_paused_or_stopped = (saved.get("phase") in ("paused", "stopped") or "pause" in saved)
        if not is_paused_or_stopped:
            return
        saved_req = saved.get("request")
        if not isinstance(saved_req, dict):
            return

        run_btn = self.query_one("#rp-run", Button)
        run_btn.label = "Resume"

        self._filling = True
        try:
            self._populate_auto_form(saved_req)
        finally:
            self._filling = False

        self._sync_test_planner_tip()
        self._refresh_auto_summary()
        self._sync_planner_agents()
        self._sync_brainstorm_agents()

        try:
            current_request = self._auto_request()
            fresh_doc = auto_run.document(self._root, current_request)
            form_matches = (saved_req == auto_run._form_view(fresh_doc))
            clean_tree = (fresh_doc.get("porcelain") == "") and not auto_run._repository_failures(self._root)
            if form_matches and clean_tree:
                self._check_fingerprint = saved.get("fingerprint") or saved.get("last_check")
                run_btn.disabled = False
            else:
                self._check_fingerprint = None
                run_btn.disabled = True
        except Exception:
            self._check_fingerprint = None
            run_btn.disabled = True

    def _populate_auto_form(self, saved_req: dict) -> None:
        if "name" in saved_req:
            self.query_one("#rp-name", Input).value = str(saved_req["name"])
        if "topic" in saved_req:
            self.query_one("#bs-topic", Input).value = str(saved_req["topic"])
        if "replace" in saved_req:
            self.query_one("#rp-replace", Checkbox).value = bool(saved_req["replace"])
        if "continue_paths" in saved_req:
            self.query_one("#rp-continue-paths", Checkbox).value = bool(saved_req["continue_paths"])
        depth = saved_req.get("research_depth") or ""
        self.query_one("#rp-auto-research", Checkbox).value = bool(depth)
        if depth in research_jobs.DEPTHS:
            self.query_one("#rp-auto-research-depth", Select).value = depth
        from whyline.console.repl import BRAINSTORM_AGENTS
        req_agents = set(saved_req.get("agents") or ())
        for a in BRAINSTORM_AGENTS:
            try:
                self.query_one(f"#bs-{a}", Checkbox).value = (a in req_agents)
            except NoMatches:
                pass
        if "passes" in saved_req:
            self.query_one("#bs-passes", Input).value = str(saved_req["passes"])
        if "final_agent" in saved_req and saved_req["final_agent"]:
            try:
                self.query_one("#bs-final", Select).value = saved_req["final_agent"]
                self._final_writer = saved_req["final_agent"]
            except Exception:
                pass
        if "timeout_minutes" in saved_req:
            try:
                minutes = saved_req["timeout_minutes"]
                self.query_one("#bs-timeout", Select).value = (
                    "none" if minutes == 0 else minutes
                )
            except Exception:
                pass
        if "drafter" in saved_req and saved_req["drafter"]:
            try:
                self.query_one("#rp-drafter", Select).value = saved_req["drafter"]
            except Exception:
                pass
        if "test_planner" in saved_req or "test" in saved_req:
            test_val = str(saved_req.get("test_planner") or saved_req.get("test") or "")
            for sel_id in ("#rp-test-planner", "#bs-test-planner"):
                try:
                    self.query_one(sel_id, Select).value = test_val
                except Exception:
                    pass
        if "reviewer" in saved_req and saved_req["reviewer"]:
            try:
                self.query_one("#rp-reviewer", Select).value = saved_req["reviewer"]
            except Exception:
                pass
        if "implementer" in saved_req and saved_req["implementer"]:
            try:
                self.query_one("#rp-implementer", Select).value = saved_req["implementer"]
            except Exception:
                pass
        if "tester" in saved_req and saved_req["tester"]:
            try:
                self.query_one("#rp-tester", Select).value = saved_req["tester"]
            except Exception:
                pass
        if "reviewer_role" in saved_req and saved_req["reviewer_role"]:
            try:
                self.query_one("#rp-exec-reviewer", Select).value = saved_req["reviewer_role"]
            except Exception:
                pass
        if "release" in saved_req and saved_req["release"]:
            try:
                self.query_one("#rp-release", Select).value = saved_req["release"]
            except Exception:
                pass
        if "chain" in saved_req:
            try:
                self.query_one("#rp-chain", OrderedChain).load(list(saved_req["chain"]))
            except Exception:
                pass
        try:
            att_field = self.query_one("#bs-attachments", AttachmentsField)
            att_field.pending.clear()
            from whyline.console import attachments as att
            for item in saved_req.get("attachments") or ():
                p_str = item.get("path") if isinstance(item, dict) else str(item)
                p = Path(p_str)
                if p.is_file():
                    import secrets
                    att_item = att.Attachment(
                        id=secrets.token_hex(4),
                        name=p.name,
                        path=p,
                        kind=att._kind(p),
                        size=p.stat().st_size,
                        source="picker",
                    )
                    att_field.pending.add(att_item)
            att_field.refresh_view()
        except Exception:
            pass

    def _watch_auto_attachments(self) -> None:
        """The attachment tray does not post a message this screen can hear."""
        try:
            pending = self.query_one("#bs-attachments", AttachmentsField).pending
        except NoMatches:
            return
        add, remove, clear = pending.add, pending.remove, pending.clear

        def added(attachment) -> None:
            add(attachment)
            if not getattr(self, "_filling", False):
                self._drop_stored_check()

        def removed(attachment_id: str) -> None:
            remove(attachment_id)
            if not getattr(self, "_filling", False):
                self._drop_stored_check()

        def cleared() -> None:
            clear()
            if not getattr(self, "_filling", False):
                self._drop_stored_check()

        pending.add = added
        pending.remove = removed
        pending.clear = cleared

    def _auto_request(self):
        """The unsaved Auto form. An empty name stays empty so path fallback
        belongs to candidate_checks, matching `_plan_name` there.
        """
        from whyline.console.plan_job import AutoRunRequest
        from whyline.console.repl import BRAINSTORM_AGENTS

        raw_passes = self.query_one("#bs-passes", Input).value.strip() or "0"
        if not raw_passes.isdigit():
            raise ValueError("Review passes must be a whole number (0 or more).")
        timeout = self.query_one("#bs-timeout", Select).value
        req = AutoRunRequest(
            name=self.query_one("#rp-name", Input).value.strip(),
            topic=self.query_one("#bs-topic", Input).value.strip(),
            replace=bool(self.query_one("#rp-replace", Checkbox).value),
            continue_paths=bool(self.query_one("#rp-continue-paths", Checkbox).value),
            agents=tuple(
                agent
                for agent in BRAINSTORM_AGENTS
                if self.query_one(f"#bs-{agent}", Checkbox).value
            ),
            passes=int(raw_passes),
            final_agent=str(self.query_one("#bs-final", Select).value),
            timeout_minutes=0 if timeout == "none" else timeout,
            attachments=tuple(
                self.query_one("#bs-attachments", AttachmentsField).pending.paths()
            ),
            drafter=str(self.query_one("#rp-drafter", Select).value),
            reviewer=str(self.query_one("#rp-reviewer", Select).value),
            implementer=str(self.query_one("#rp-implementer", Select).value),
            tester=str(self.query_one("#rp-tester", Select).value),
            reviewer_role=str(self.query_one("#rp-exec-reviewer", Select).value),
            release=str(self.query_one("#rp-release", Select).value),
            chain=tuple(self.query_one("#rp-chain", OrderedChain).order()),
            research_depth=(
                str(self.query_one("#rp-auto-research-depth", Select).value)
                if self.query_one("#rp-auto-research", Checkbox).value
                else ""
            ),
        )
        return _attach_test_planner(req, self._selected_test_planner())

    def _start_check_worker(self) -> None:
        """Same token as Set up. Reads the form, writes nothing, stores a
        fingerprint only when the report has no FAIL.
        """
        try:
            request = self._auto_request()
        except (TypeError, ValueError) as error:
            self._show_check_failure(error)
            return
        token = object()
        self._token = token
        self._check_fingerprint = None
        try:
            self.query_one("#rp-run", Button).disabled = True
        except NoMatches:
            pass
        self._error("")
        widget = self.query_one("#rp-checks", Static)
        widget.update("Checking…")
        widget.remove_class("-empty")
        root = self._root

        def in_thread() -> None:
            from whyline.console import auto_run

            try:
                checks = relay_ops.candidate_checks(root, request)
                # Called after the trust dialog, including when a line failed.
                # A git error must not hide those FAIL lines. A clean check
                # has nothing else to show, so that error is the result.
                try:
                    digest = auto_run.fingerprint(root, request)
                except Exception:
                    if any(check.status == "FAIL" for check in checks):
                        digest = None
                    else:
                        raise
            except Exception as error:
                self.app.call_from_thread(self._check_worker_failed, error, token)
                return
            if any(check.status == "FAIL" for check in checks):
                digest = None
            self.app.call_from_thread(self._show_auto_checks, checks, digest, token)

        self.run_worker(in_thread, thread=True)

    def _check_worker_failed(self, error: Exception, token: object) -> None:
        if token is not self._token or not self.is_attached:
            return
        try:
            self._show_check_failure(error)
        except NoMatches:
            return

    def _show_auto_checks(self, checks: list, digest: str | None, token: object) -> None:
        if token is not self._token or not self.is_attached:
            return
        failures = sum(check.status == "FAIL" for check in checks)
        try:
            widget = self.query_one("#rp-checks", Static)
            text = _format_check_lines(checks)
            widget.update(text)
            widget.set_class(not text, "-empty")
            self._check_fingerprint = digest if failures == 0 else None
            self.query_one("#rp-run", Button).disabled = self._check_fingerprint is None
        except NoMatches:
            return

    def _on_rp_go(self) -> None:
        if not self._agents:
            return
        source = self._source()
        if source == "paste":
            self._save_paste()
            return
        if source != "new":
            return
        if self._sdlc:
            self._start_set()
            return
        start = self._value("#rp-start", "description")
        if start == "document":
            self._error(_PICKED_FILE_PENDING)
            return
        request = self._draft_request() if start == "description" else self._brainstorm_request()
        if request is None:
            return
        options = self.new_plan_options()
        if options["research_first"] and request.description:
            def submit_with(report: Path) -> None:
                self._submit(dc_replace(request, attachments=(*request.attachments, report)))

            self._research_then(request.description, options["research_depth"], submit_with)
            return
        self._submit(request)

    def _research_then(self, topic: str, depth: str, then) -> None:
        """Run research on ``topic`` in a worker, then call ``then(report_path)``.

        Progress lines go to the console log. A failed or cancelled research
        shows its reason here and leaves the form as it is.
        """
        if getattr(self, "_researching", False):
            return
        self._researching = True
        self._error("")
        app = self.app

        def say(text: str) -> None:
            app.call_from_thread(app.render_event, SessionEvent(kind="output", text=text))

        def work() -> None:
            try:
                report = idea_brainstorm.run_research(
                    topic, depth, progress=lambda line: say(f"· {line}"))
            except Exception as error:
                app.call_from_thread(self._research_failed, str(error) or type(error).__name__)
                return
            app.call_from_thread(self._research_done, report, then)

        app.render_event(SessionEvent(kind="output", text=f'Researching "{topic[:80]}" first.'))
        self.run_worker(work, thread=True)

    def _research_failed(self, reason: str) -> None:
        self._researching = False
        self._error(f"Research stopped: {reason}")

    def _research_done(self, report: Path, then) -> None:
        self._researching = False
        then(report)

    def _start_set(self) -> None:
        """Start: refuse while a relay runs in the docs checkout, create the set, close."""
        from whyline.sdlc import docset, guard, importer, workspace

        refusal = guard.check(self._root)
        if refusal:
            self._error(refusal)
            return
        options = self.new_plan_options()
        start, size = options["start"], options["size"]
        description, source, kind = "", None, ""
        if start == "description":
            description = self.query_one("#rp-description", TextArea).text.strip()
            if not description:
                self._error("Describe what the plan should build.")
                return
        elif start == "brainstorm":
            kind = "brainstorm"
            source = options["file"]
            if source is None and options.get("brainstorm"):
                source = self._root / "docs" / "brainstorm" / f"{options['brainstorm']}.md"
            if source is None:
                self._error("Choose a brainstorm to start from.")
                return
        else:
            kind = options["document_kind"]
            source = options["file"]
            if source is None:
                self._error("Choose a file to start from.")
                return
        brainstorm_first = options["brainstorm_first"] or kind == "brainstorm"
        if kind and kind not in docset.documents_for(size, brainstorm_first, options["prd_mode"]):
            self._error(f"A {size} plan has no {kind} to start from.")
            return
        roles = {key: value for key, value in options["roles"].items() if value}
        roles["code_reviewer"] = roles.pop("exec_reviewer", "")
        if "architect" in roles:
            roles["architect_reviewer"] = roles.pop("architect")
        if options["build"] and self._value("#rp-release"):
            roles["release"] = self._value("#rp-release")
        roles = {key: value for key, value in roles.items() if value}

        def create(report: Path | None = None) -> None:
            self._create_set(
                options, description, source, kind, brainstorm_first, roles, report)

        if options["research_first"] and description:
            self._research_then(description, options["research_depth"], create)
            return
        create()

    def _create_set(self, options, description, source, kind, brainstorm_first, roles,
                    report: Path | None) -> None:
        from whyline.sdlc import docset, importer, workspace

        size = options["size"]
        try:
            docs = workspace.docs_root(self._root)
            created = docset.create(
                docs,
                options["name"] or _first_line(description or Path(source).stem),
                size,
                options["mode"],
                brainstorm_first=brainstorm_first,
                prd_mode=options["prd_mode"],
                prd_major=options["prd_major"],
                build=options["build"],
                roles=roles,
            )
            if report is not None:
                description = f"{description}\n\nResearch report: {report}"
            if description:
                created.description = description
                docset.save(docs, created)
            if source is not None:
                importer.import_as(docs, created, kind, source, actor="user")
        except Exception as error:
            self._error(str(error) or error.__class__.__name__)
            return
        self.dismiss(DocsStart(
            created.slug, created.name, (report,) if report is not None else ()))

    def _draft_request(self) -> PlanRequest | None:
        description = self.query_one("#rp-description", TextArea).text.strip()
        if not description:
            self._error("Describe what the plan should build.")
            return None
        field = self.query_one("#rp-attachments", AttachmentsField)
        spec_first = self.query_one("#rp-spec-first", Checkbox).value
        req = PlanRequest(
            "draft",
            self._plan_name(description),
            description=description,
            attachments=tuple(field.pending.paths()),
            drafter=self.query_one("#rp-drafter", Select).value,
            reviewer=self.query_one("#rp-reviewer", Select).value,
            spec_first=spec_first,
        )
        return _attach_test_planner(req, self._selected_test_planner())

    def _brainstorm_request(self) -> PlanRequest | None:
        chosen = self._value("#rp-from")
        if self._picked["brainstorm"]:
            self._error(_PICKED_FILE_PENDING)
            return None
        if not chosen:
            self._error("Choose a brainstorm to start from.")
            return None
        req = PlanRequest(
            "existing",
            self._plan_name(chosen),
            topic=chosen,
            writer=self.query_one("#rp-writer", Select).value,
            drafter=self.query_one("#rp-drafter", Select).value,
            reviewer=self.query_one("#rp-reviewer", Select).value,
        )
        return _attach_test_planner(req, self._selected_test_planner())

    def _on_rp_pick_brainstorm(self) -> None:
        self._pick_file("brainstorm")

    def _on_rp_pick_document(self) -> None:
        self._pick_file("document")

    def _on_rp_resume_draft(self) -> None:
        pending = relay_ops.pending_draft(self._root) or "plan"
        self._submit(PlanRequest("resume", self._plan_name(pending)))

    def _on_rp_discard_draft(self) -> None:
        relay_ops.discard_draft(self._root, None)
        self._error("")
        self.query_one("#rp-resume-draft").display = False
        self.query_one("#rp-discard-draft").display = False

    def _auto_view(self):
        from types import SimpleNamespace

        from whyline.console.repl import BRAINSTORM_AGENTS

        agents = tuple(
            agent for agent in BRAINSTORM_AGENTS if self.query_one(f"#bs-{agent}", Checkbox).value
        )
        test_planner = self._selected_test_planner()
        return SimpleNamespace(
            root=self._root,
            agents=agents,
            final_agent=self.query_one("#bs-final", Select).value,
            drafter=self.query_one("#rp-drafter", Select).value,
            test_planner=test_planner,
            test=test_planner,
            reviewer=self.query_one("#rp-reviewer", Select).value,
            implementer=self.query_one("#rp-implementer", Select).value,
            tester=self.query_one("#rp-tester", Select).value,
            reviewer_role=self.query_one("#rp-exec-reviewer", Select).value,
            release=self.query_one("#rp-release", Select).value,
            chain=tuple(self.query_one("#rp-chain", OrderedChain).order()),
        )

    def _refresh_auto_summary(self) -> None:
        if not self._agents:
            if self.query("#rp-auto-summary"):
                self.query_one("#rp-auto-summary", Static).update("")
            if self.query("#rp-check"):
                self.query_one("#rp-check", Button).disabled = True
            if self.query("#rp-run"):
                self.query_one("#rp-run", Button).disabled = True
            return
        try:
            text = relay_ops.auto_summary(self._auto_view())
        except NoMatches:
            return
        self.query_one("#rp-auto-summary", Static).update(text)


class PlanDraftScreen(ModalScreen):
    """The full draft, read-only."""

    DEFAULT_CSS = """
    PlanDraftScreen { align: center middle; }
    PlanDraftScreen > Vertical {
        width: 110; max-width: 100%; height: 90%; padding: 0 2;
        border: thick $accent; background: $surface;
    }
    PlanDraftScreen VerticalScroll { height: 1fr; }
    PlanDraftScreen Horizontal { height: auto; margin-top: 1; }
    """

    def __init__(self, text: str) -> None:
        super().__init__()
        self._text = text

    def compose(self) -> ComposeResult:
        yield Vertical(
            VerticalScroll(Static(self._text, markup=False)),
            Horizontal(Button("Close", id="pd-close", variant="primary")),
        )

    def on_button_pressed(self, event: "Button.Pressed") -> None:
        event.stop()
        self.dismiss(None)


class RunChoiceScreen(ModalScreen):
    """Run, step 1: a new plan or a saved one."""

    DEFAULT_CSS = """
    RunChoiceScreen { align: center middle; }
    RunChoiceScreen > Vertical {
        width: 70; height: auto; padding: 1 2;
        border: thick $accent; background: $surface;
    }
    RunChoiceScreen Horizontal { height: auto; margin-top: 1; }
    RunChoiceScreen Button { margin-right: 2; }
    """

    def compose(self) -> ComposeResult:
        yield Vertical(
            Label("Run the relay. Which plan should it work through?"),
            Horizontal(
                Button("Make a new plan", id="run-new", variant="primary"),
                Button("Use an existing plan", id="run-existing", variant="success"),
                Button("Cancel", id="run-cancel"),
            ),
        )

    def on_button_pressed(self, event: "Button.Pressed") -> None:
        event.stop()
        self.dismiss({"run-new": "new", "run-existing": "existing"}.get(event.button.id))


class _SetupChain(OrderedChain):
    """The Set up chain. Up, Down, Automatic, and None stop their own presses.

    Those edits never reach ``RelaySetupScreen``, and Check has already
    written the previous order by the time Start runs. Tell the screen when
    the order actually changes so Start cannot launch an unchecked chain.
    None also clears a hidden disabled saved member so it can be removed
    without enabling it in Settings or showing it as a choice.
    """

    labels: dict[str, str] = {}

    def _sync(self) -> None:
        super()._sync()
        if self.labels and self.is_mounted:
            self.call_after_refresh(self._relabel)

    def _relabel(self) -> None:
        """Show why an agent cannot run beside its name. The value stays the name."""
        from rich.text import Text

        for box in self.query(_ChainCheck):
            text = self.labels.get(box.agent_name)
            if text:
                box.label = Text(text)

    def parked(self) -> list[str]:
        """Saved names that are not enabled choices."""
        return list(self._unknown)

    def _clear(self) -> None:
        self._unknown = []
        super()._clear()

    def on_button_pressed(self, event: "Button.Pressed") -> None:
        before = self.order()
        before_parked = self.parked()
        super().on_button_pressed(event)
        event.prevent_default()
        screen = self.screen
        if isinstance(screen, RelaySetupScreen) and event.button.id == "chain-none":
            screen._backup_stale = []
            screen._invalidate()
            screen._update_models()
            return
        if self.order() == before and self.parked() == before_parked:
            return
        if isinstance(screen, RelaySetupScreen):
            if event.button.id == "chain-automatic":
                screen._backup_stale = []
            screen._invalidate()
            screen._update_models()

    def on_checkbox_changed(self, event: "Checkbox.Changed") -> None:
        before = self.order()
        super().on_checkbox_changed(event)
        if self.order() == before:
            return
        screen = self.screen
        if isinstance(screen, RelaySetupScreen):
            screen._invalidate()
            screen._update_models()


class RelaySetupScreen(ModalScreen):
    """Who implements, tests and reviews; a check (doctor); then Start.
    Start is only enabled by a check with no FAIL, and any edit after a
    check clears it, so nothing starts on settings nobody checked."""

    DEFAULT_CSS = """
    RelaySetupScreen { align: center middle; }
    RelaySetupScreen > Vertical {
        width: 90; max-width: 100%; height: auto; max-height: 100%; padding: 0 2;
        border: thick $accent; background: $surface;
    }
    RelaySetupScreen Horizontal { height: auto; }
    RelaySetupScreen .field-label { width: 20; padding: 1 1 0 0; }
    RelaySetupScreen Select { width: 30; }
    RelaySetupScreen .model-input { width: 24; margin-left: 1; }
    RelaySetupScreen .model-input.-empty { display: none; }
    RelaySetupScreen #rs-other { width: 50; margin-left: 21; }
    RelaySetupScreen #rs-other.-empty { display: none; }
    RelaySetupScreen #rs-model-tools { height: auto; }
    RelaySetupScreen .model-out { padding: 0 0 0 2; color: $warning; height: auto; }
    RelaySetupScreen .model-out.-empty { display: none; }
    RelaySetupScreen .model-status { padding: 0 0 0 2; color: $text-muted; height: auto; }
    RelaySetupScreen .model-status.-empty { display: none; }
    RelaySetupScreen .model-row { height: auto; }
    RelaySetupScreen .model-row.-empty { display: none; }
    RelaySetupScreen .model-row Horizontal { height: auto; }
    RelaySetupScreen #rs-models { height: auto; }
    RelaySetupScreen #rs-stale { color: $warning; height: auto; }
    RelaySetupScreen #rs-stale.-empty { display: none; }
    RelaySetupScreen #rs-empty { height: auto; }
    RelaySetupScreen #rs-plan { width: 70; }
    RelaySetupScreen #rs-no-plan { color: $warning; padding: 1 0 0 0; }
    RelaySetupScreen Checkbox { border: none; height: 1; padding: 0 1; margin: 0; }
    RelaySetupScreen Checkbox:focus { border: none; }
    RelaySetupScreen #rs-roles { height: auto; }
    RelaySetupScreen .role-override { color: $accent; padding: 0 0 0 20; height: auto; }
    RelaySetupScreen .role-override.-empty { display: none; }
    RelaySetupScreen #rs-committer { padding: 1 1 0 0; }
    RelaySetupScreen #rs-summary { width: 1fr; padding: 1 1 0 0; }
    RelaySetupScreen #rs-summary-row Button { margin-left: 1; }
    RelaySetupScreen #rs-meaning { color: $text-muted; padding: 1 0; }
    RelaySetupScreen .deliver-hint { color: $text-muted; padding: 0 0 0 21; height: auto; }
    RelaySetupScreen #rs-deliver-as { height: auto; }
    RelaySetupScreen #rs-fields { height: auto; max-height: 45vh; }
    RelaySetupScreen #rs-results { height: auto; max-height: 25vh; }
    RelaySetupScreen #rs-error { color: $error; height: auto; }
    RelaySetupScreen #rs-error.-empty { display: none; }
    RelaySetupScreen #rs-buttons { margin-top: 1; }
    RelaySetupScreen #rs-buttons Button { margin-right: 2; }
    RelaySetupScreen #rs-open-settings { display: none; }
    """

    ROLES = (("implementer", "Implementer:"), ("tester", "Tester:"), ("reviewer", "Reviewer:"))

    def __init__(
        self,
        root: Path,
        *,
        guided: bool = False,
        plan: Path | None = None,
        paused: bool | None = None,
        focus_agent: str | None = None,
        out_until: dict[str, str] | None = None,
        owned_dirty_fn=None,
    ) -> None:
        super().__init__()
        self._root = root
        self._guided = guided
        self._owned_dirty_fn = owned_dirty_fn
        self._resume_owned = False
        self._focus_agent = focus_agent
        if out_until is not None:
            self._out_until = dict(out_until)
        else:
            try:
                from whyline.console import recovery

                self._out_until = recovery.find_out_until_models(root)
            except Exception:
                self._out_until = {}
        if paused is not None:
            self._paused = paused
        else:
            try:
                self._paused = bool(relay_ops.paused_run(root))
            except Exception:
                self._paused = False
        try:
            from whyline_relay import failover

            self._overrides = failover.read_overrides(root)
        except Exception:
            self._overrides = {}
        self._cleared_info: dict[str, str] = {}
        try:
            status = relay_ops.cached_agent_status(root)
        except Exception:
            status = {}
        self._status = status
        self._enabled_providers = {
            name for name, row in status.items() if provider_enabled(row)
        }
        self._agents = relay_ops.setup_choice_agents(root, status)
        self._saved_models = {a: relay_ops.read_agent_model(root, a) for a in self._agents}
        self._roles = relay_ops.current_roles(root)
        self._configured_roles = dict(self._roles)
        self._configured = relay_ops.roles_configured(root)
        self._plans = relay_ops.list_plans(root)
        current = relay_ops.configured_plan(root)
        listed = [str(getattr(info, "path", info)) for info in self._plans]
        if plan is not None and str(plan) in listed:
            self._plan_default = str(plan)
        elif current is not None and str(current) in listed:
            self._plan_default = str(current)
        else:
            self._plan_default = listed[0] if listed else None

        if self._guided:
            self._usable = relay_ops.usable_agents(root, status)
            self._recommended = relay_ops.recommend_roles(self._usable)
            in_use = [self._roles[r] for r in ("implementer", "tester", "reviewer")]
            self._unusable = [a for a in dict.fromkeys(in_use) if a not in self._usable]
            if not self._configured:
                self._roles = {**self._recommended}
            elif self._unusable:
                # Keep disabled saved roles so stale_setup_names and blank
                # dropdowns still show them; only substitute enabled agents
                # that are not logged in.
                self._roles = {
                    **self._roles,
                    **{
                        r: self._recommended[r]
                        for r in ("implementer", "tester", "reviewer")
                        if self._roles[r] in self._unusable
                        and self._roles[r] in self._enabled_providers
                    },
                }
        else:
            self._usable = self._agents
            self._recommended = {}
            self._unusable = []

        self._not_ready = self._read_not_ready(root)
        self._release = relay_ops.release_role(root)
        self._release_saved = self._release
        # current_roles() fills unsaved defaults; those are not a saved
        # configuration, so first-run must not treat them as stale.
        if self._configured:
            self._stale = relay_ops.stale_setup_names(
                self._configured_roles, self._release, self._enabled_providers
            )
            self._backup_stale = [
                agent
                for agent in (self._configured_roles.get("backup") or [])
                if agent and agent not in self._enabled_providers
            ]
        else:
            self._stale = []
            self._backup_stale = []
        self._summary = self._guided and self._configured and bool(self._agents)
        self._backup = list(self._roles.get("backup") or [])
        self._timeout = relay_ops.relay_timeout(root)
        self._rounds = relay_ops.setup_max_rounds(root)
        self._rounds_saved = relay_ops.saved_max_rounds(root) is not None
        try:
            self._running_now = relay_ops.live_run(root)
        except Exception:
            self._running_now = None
        self._resolve_mode = relay_ops.resolve_mode(root)
        self._github_reason = gitflow.on_github(root)
        self._deliver_as = delivery.deliver_as(root)
        self._run_who_merges = delivery.run_who_merges(root)
        self._test_command, self._test_detected = relay_ops.relay_test_command(root)
        self._token: object | None = None
        self._model_token: object | None = None
        self._picked: dict[str, str] = {}
        self._other_for = ""
        self._filling = True  # ignore change events while the form is built
        self._fail_lines: list[str] = []

    @staticmethod
    def _read_not_ready(root: Path) -> dict[str, str]:
        """Agent -> why it cannot run right now. Empty when readiness is unknown."""
        try:
            rows = relay_ops.agent_readiness(root)
        except Exception:
            return {}
        return {row.agent: (row.why or "not ready") for row in rows if not row.ready}

    def _roles_line(self) -> str:
        r = self._configured_roles
        backup = " → ".join(r.get("backup", [])) or "none"
        rel_label = "you" if self._release in ("human", "you") else self._release
        line = (
            f"Implementer: {r['implementer']} · Tester: {r['tester']} · "
            f"Reviewer: {r['reviewer']} · Backup: {backup} · Release: {rel_label}"
        )
        if self._unusable:
            line += "   ⚠ " + ", ".join(f"{a} isn't logged in" for a in self._unusable)
        return line

    @staticmethod
    def _stale_warning_text(names: list[str]) -> str:
        if not names:
            return ""
        listed = ", ".join(names)
        verb = "is" if len(names) == 1 else "are"
        return (
            f"Saved configuration uses {listed}, which {verb} off in Settings. "
            "Check cannot pass until you choose enabled providers."
        )

    def _agent_label(self, agent: str) -> str:
        why = self._not_ready.get(agent)
        return f"{agent} — {why}" if why else agent

    def _role_options(self, wanted: str) -> list[tuple[str, str]]:
        return [(self._agent_label(a), a) for a in self._agents]

    def _role_value(self, wanted: str) -> str | None:
        if wanted and wanted in self._agents:
            return wanted
        if wanted:
            return None
        return self._agents[0] if self._agents else None

    @staticmethod
    def _is_blank(value: object) -> bool:
        return value is Select.BLANK or value is None or value == ""

    @staticmethod
    def _plan_label(info: "relay_ops.PlanInfo" | str) -> str:
        if isinstance(info, str):
            return info
        parts = [info.name, f"{info.done}/{info.total} done", info.source, info.created[:10]]
        return " · ".join(part for part in parts if part)

    def compose(self) -> ComposeResult:
        stale_text = self._stale_warning_text(self._stale)
        stale_widget = Static(
            stale_text,
            id="rs-stale",
            markup=False,
            classes="" if stale_text else "-empty",
        )
        if self._agents:
            rows = []
            for role, label in self.ROLES:
                wanted = self._roles.get(role) or ""
                value = self._role_value(wanted)
                rows.append(
                    Horizontal(
                        Label(label, classes="field-label"),
                        Select(
                            self._role_options(wanted),
                            value=value if value is not None else Select.BLANK,
                            allow_blank=value is None,
                            id=f"rs-{role}",
                        ),
                    )
                )
                override = self._overrides.get(role)
                override_text = (
                    f"now on backup {override.agent} ({override.backup_for} hit a limit)"
                    if override is not None
                    else ""
                )
                rows.append(
                    Static(
                        override_text,
                        id=f"rs-{role}-override",
                        classes="role-override" + ("" if override_text else " -empty"),
                    )
                )
            chain = _SetupChain(self._agents, self._fill_backup, id="rs-backup")
            chain.labels = {a: self._agent_label(a) for a in self._agents if a in self._not_ready}
            chain.load([agent for agent in self._backup if agent in self._agents])
            model_rows = []
            initial_active = set(self._initial_model_agents())
            for agent in self._agents:
                current_model = self._saved_models.get(agent, "")
                model_opts = relay_ops.cached_model_options(agent)
                agy_status = (
                    relay_ops.antigravity_models_status() if agent == "antigravity" else "ok"
                )
                checking = agent == "antigravity" and agy_status == "untried"
                failed = agent == "antigravity" and agy_status == "failed"
                picker = Horizontal(
                    *self._model_picker_controls(agent, model_opts, current_model),
                    id=f"rs-model-picker-{agent}",
                )
                status_text = (
                    CHECKING_MODELS if checking else (MODEL_REFRESH_FAILED if failed else "")
                )
                out_line = self._out_until.get(agent, "")
                model_rows.append(
                    Vertical(
                        Horizontal(
                            Label(f"Model ({agent}):", classes="field-label"),
                            picker,
                        ),
                        Static(
                            status_text,
                            id=f"rs-model-status-{agent}",
                            markup=False,
                            classes="model-status" + ("" if status_text else " -empty"),
                        ),
                        Static(
                            out_line,
                            id=f"rs-model-out-{agent}",
                            markup=False,
                            classes="model-out" + ("" if out_line else " -empty"),
                        ),
                        id=f"rs-model-row-{agent}",
                        classes="model-row" + ("" if agent in initial_active else " -empty"),
                    )
                )
            release_options = [("you", "human")] + [(a, a) for a in self._agents]
            release_values = [value for _label, value in release_options]
            release_blank = bool(
                self._release
                and self._release not in ("human", "you")
                and self._release not in self._agents
            )
            if release_blank:
                release = Select.BLANK
            elif self._release in release_values:
                release = self._release
            else:
                release = "human"
            roles_body = [
                Static("Recommended for the agents you have.", id="rs-recommended"),
                stale_widget,
                *rows,
                Horizontal(
                    Static("Committer: whyline (automatic)", id="rs-committer"),
                ),
                Horizontal(
                    Label("Release:", classes="field-label"),
                    Select(
                        release_options,
                        value=release,
                        allow_blank=release_blank,
                        id="rs-release",
                    ),
                ),
                Horizontal(
                    Label("Timeout:", classes="field-label"),
                    Select(
                        self._timeout_options(),
                        value=self._timeout,
                        allow_blank=False,
                        id="rs-timeout",
                    ).with_tooltip("How long one agent may run before the relay stops it"),
                ),
                Horizontal(
                    Label("Round cap:", classes="field-label"),
                    Input(
                        value=str(self._rounds),
                        restrict=r"[0-9]*",
                        max_length=2,
                        disabled=bool(self._running_now),
                        id="rs-rounds",
                    ),
                    Static(self._rounds_note(), id="rs-rounds-note"),
                ),
                Static(
                    "Rounds per task before the relay pauses. "
                    "Each review or test send-back uses one.",
                    id="rs-rounds-hint",
                ),
                Horizontal(
                    Label("Test command:", classes="field-label"),
                    Input(
                        value=self._test_command,
                        placeholder="command that runs the tests",
                        id="rs-test-command",
                    ).with_tooltip("Empty removes the setting and the relay detects it"),
                    Static("(detected)" if self._test_detected else "", id="rs-test-detected"),
                ),
                Horizontal(
                    Label("Resolve:", classes="field-label"),
                    Select(
                        [
                            ("Review: show the fix, wait for my click", "review"),
                            ("Auto: apply the recommended fix and continue", "auto"),
                        ],
                        value=self._resolve_mode,
                        allow_blank=False,
                        id="rs-resolve-mode",
                    ),
                ),
                Horizontal(
                    Label("Fix level:", classes="field-label"),
                    Select(
                        [(fixmode.FIX_LEVEL_LABELS[lv], lv) for lv in fixmode.FIX_LEVELS],
                        value=fixmode.fix_level(self._root),
                        allow_blank=False,
                        id="rs-fix-level",
                    ),
                ),
                Horizontal(
                    Label("Deliver as:", classes="field-label"),
                    RadioSet(
                        RadioButton(
                            "Pull request",
                            value=(self._deliver_as == "pr"),
                            disabled=bool(self._github_reason),
                            id="rs-deliver-pr",
                        ),
                        RadioButton(
                            "Straight to main",
                            value=(self._deliver_as == "direct"),
                            id="rs-deliver-direct",
                        ),
                        id="rs-deliver-as",
                    ),
                ),
                Static(
                    f"Pull request: {self._github_reason}"
                    if self._github_reason
                    else "Pull request: opens a pull request on GitHub for review and merge.",
                    id="rs-deliver-pr-hint",
                    markup=False,
                    classes="deliver-hint",
                ),
                Static(
                    "Straight to main: commits and releases directly on the default branch.",
                    id="rs-deliver-direct-hint",
                    markup=False,
                    classes="deliver-hint",
                ),
                Horizontal(
                    Label("Who merges:", classes="field-label"),
                    Select(
                        [("You", "you"), ("Automatic", "auto")],
                        value=self._run_who_merges,
                        allow_blank=False,
                        id="rs-who-merges",
                    ),
                ),
                Label("Backup, used when an agent fails:"),
                chain,
                Static("", id="rs-meaning"),
                Vertical(
                    *model_rows,
                    Input(
                        "",
                        id="rs-other",
                        placeholder="type a model id, Enter to add",
                        classes="-empty",
                    ),
                    Horizontal(
                        Button("Refresh models", id="rs-refresh-models"),
                        id="rs-model-tools",
                    ),
                    id="rs-models",
                ),
            ]
        else:
            roles_body = [
                Static(NO_SUBSCRIPTIONS, id="rs-empty", markup=False),
                stale_widget,
            ]

        title = (
            "Run: check who does what, then start."
            if self._guided
            else "Set up: who does what, then check everything is ready."
        )
        # The fields scroll; the check results, error line and buttons stay
        # pinned below, so Check and Start are reachable on an 80x24 terminal.
        yield Vertical(VerticalScroll(
            Label(title),
            (
                Horizontal(
                    Label("Plan:", classes="field-label"),
                    Select(
                        [(self._plan_label(p), str(getattr(p, "path", p))) for p in self._plans],
                        value=self._plan_default,
                        allow_blank=False,
                        id="rs-plan",
                    ),
                )
                if self._plans
                else Static("No plan yet. Make one first.", id="rs-no-plan")
            ),
            *(
                [
                    Horizontal(
                        Static(self._roles_line(), id="rs-summary"),
                        Button("Looks good", id="rs-looks-good", variant="success"),
                        Button("Change", id="rs-change"),
                        id="rs-summary-row",
                    )
                ]
                if self._summary
                else []
            ),
            Vertical(
                *roles_body,
                id="rs-roles",
            ),
            id="rs-fields"),
            VerticalScroll(Static("", id="rs-checks", markup=False), id="rs-results"),
            Static("", id="rs-error", classes="-empty", markup=False),
            Horizontal(
                Button("Open Settings", id="rs-open-settings", variant="primary"),
                Button("Make a plan", id="rs-make-plan", variant="primary", disabled=not self._agents),
                Button("Check", id="rs-check", variant="primary", disabled=(not self._plans or not self._agents)),
                Button("Resolve", id="rs-resolve", variant="warning", disabled=True),
                Button("Resume" if self._paused else "Start", id="rs-start", variant="success", disabled=True),
                Button("Cancel", id="rs-cancel"),
                id="rs-buttons",
            ),
            id="rs-box",
        )

    def _rounds_note(self) -> str:
        if self._running_now:
            return "Takes effect on the next run or resume."
        if not self._rounds_saved:
            return "(not saved yet; the relay's own default is 3)"
        return ""

    def _timeout_options(self) -> list[tuple[str, int]]:
        """30, 45, 60 minutes, then none (0). A saved value outside those stays
        selectable, so opening Set up never rewrites a timeout nobody touched."""
        minutes = sorted({*relay_ops.RELAY_TIMEOUT_OPTIONS, self._timeout} - {0})
        return [(f"{m} minutes", m) for m in minutes] + [("none (no limit)", 0)]

    def on_mount(self) -> None:
        # Composed children (and Select's inner label) can land a refresh
        # after the screen's Mount event; wait for them instead of crashing.
        tries = getattr(self, "_mount_tries", 0)
        try:
            self._setup_children()
        except NoMatches:
            if tries >= 20:
                raise
            self._mount_tries = tries + 1
            self.call_after_refresh(self.on_mount)

    def _setup_children(self) -> None:
        has_choices = bool(self._agents)
        self.query_one("#rs-open-settings").display = not has_choices
        self.query_one("#rs-make-plan").display = has_choices and not self._plans
        if not has_choices:
            self.query_one("#rs-check", Button).display = False
            self.query_one("#rs-check", Button).disabled = True
            self.query_one("#rs-start", Button).display = False
            self.query_one("#rs-start", Button).disabled = True
            self.query_one("#rs-resolve", Button).display = False
            self.query_one("#rs-make-plan", Button).disabled = True
            if self.query("#rs-summary-row"):
                self.query_one("#rs-summary-row").display = False
            self.query_one("#rs-roles").display = True
            self.call_after_refresh(self._ready)
            return

        if self._configured or not self._guided:
            self.query_one("#rs-recommended").display = False
        if self._summary:
            if self._unusable:
                self.query_one("#rs-roles").display = True
                self.query_one("#rs-summary-row").display = True
            else:
                self.query_one("#rs-roles").display = False
                self.query_one("#rs-check").display = False
        # compose() loads before the chain is mounted, and the chain's own
        # on_mount sync returns while is_mounted is still false.
        # Nothing saved yet: open on Automatic rather than on no backup.
        # Disabled saved members stay out of the editor; they remain a
        # separate stale blocker until None or Automatic replaces them.
        chain = self.query_one("#rs-backup", OrderedChain)
        if self._backup:
            chain.load([agent for agent in self._backup if agent in self._agents])
        else:
            chain.load(self._fill_backup())
        self._update_meaning()
        self._update_models()
        self._fit_width()
        if getattr(self, "_focus_agent", None):
            target_id = f"rs-model-{self._focus_agent}"
            if self.query(f"#{target_id}"):
                widget = self.query_one(f"#{target_id}")
                self.call_after_refresh(widget.focus)
                row = self.query_one(f"#rs-model-row-{self._focus_agent}")
                self.call_after_refresh(row.scroll_visible)
        self.call_after_refresh(self._ready)

    def _initial_model_agents(self) -> list[str]:
        in_use = [
            self._roles.get("implementer"),
            self._roles.get("tester"),
            self._roles.get("reviewer"),
            self._release,
            *self._backup,
        ]
        if getattr(self, "_focus_agent", None):
            in_use.append(self._focus_agent)
        if hasattr(self, "_out_until"):
            in_use.extend(self._out_until.keys())
        res = []
        for a in in_use:
            if a and a in self._agents and a not in res:
                res.append(a)
        return res

    def _chosen_release(self) -> str:
        try:
            if self.query("#rs-release"):
                value = self.query_one("#rs-release", Select).value
                return "" if self._is_blank(value) else value
        except Exception:
            pass
        value = getattr(self, "_release", "human")
        return "" if self._is_blank(value) else value

    def _model_agents(self) -> list[str]:
        if not self._agents:
            return []
        implementer, tester, reviewer, backup = self._chosen()
        release = self._chosen_release()
        res = []
        for a in (implementer, tester, reviewer, release, *backup):
            if a and a in self._agents and a not in res:
                res.append(a)
        if getattr(self, "_focus_agent", None):
            if self._focus_agent in self._agents and self._focus_agent not in res:
                res.append(self._focus_agent)
        if hasattr(self, "_out_until"):
            for a in self._out_until:
                if a in self._agents and a not in res:
                    res.append(a)
        return res

    def _update_models(self) -> None:
        if not self._agents:
            return
        active = set(self._model_agents())
        for agent in self._agents:
            if self.query(f"#rs-model-row-{agent}"):
                row = self.query_one(f"#rs-model-row-{agent}")
                row.set_class(agent not in active, "-empty")

    def _chosen_model(self, agent: str) -> str:
        if self.query(f"#rs-model-{agent}"):
            widget = self.query_one(f"#rs-model-{agent}")
            if isinstance(widget, Input):
                return widget.value.strip()
            if isinstance(widget, Select):
                val = widget.value
                if val == "other":
                    # Other… waits for a typed id; until then the pick stands.
                    return self._picked.get(agent, self._saved_models.get(agent, ""))
                return val if val != Select.BLANK else ""
        return ""

    def _fill_backup(self) -> list[str]:
        """Names for an empty editor. Automatic is not a value Check stores."""
        from whyline import model

        primary, _chosen_model = model.resolve(self._root)
        usable = relay_ops.usable_agents(self._root, self._status)
        return relay_ops.staged_backup(primary, usable)

    def _update_meaning(self) -> None:
        if not self._agents:
            if self.query("#rs-meaning"):
                self.query_one("#rs-meaning", Static).update("")
            return
        i, t, r, _ = self._chosen()
        rel = self._chosen_release()
        if any(self._is_blank(value) for value in (i, t, r, rel)):
            self.query_one("#rs-meaning", Static).update("")
            return
        self.query_one("#rs-meaning", Static).update(relay_ops.role_meaning(i, t, r, rel))

    def _ready(self) -> None:
        self._filling = False
        self._start_model_discovery()

    MODEL_LABEL_ROOM = 21  # the "Model (agent):" label column plus its gap

    @staticmethod
    def _model_width(opts: list[tuple[str, str]]) -> int:
        """Cells a model dropdown needs: its longest label plus arrow and padding."""
        return max(30, max((len(label) for label, _v in opts), default=0) + 6)

    def _fit_width(self) -> None:
        """110 columns when a model dropdown would not fit beside its label in
        90; at 80x24 the box is capped by the terminal and the fields scroll."""
        if not self.query("#rs-box"):
            return
        widest = 0
        for select in self.query("Select.-model"):
            width = select.styles.width
            if width is not None:
                widest = max(widest, int(width.value))
        box = self.query_one("#rs-box")
        box.styles.width = 110 if self.MODEL_LABEL_ROOM + widest > 49 else 90

    def _model_picker_controls(
        self, agent: str, model_opts: list[tuple[str, str]] | None, current_model: str
    ) -> list:
        if model_opts is not None:
            opts = [("Default", "")]
            for lbl, val in model_opts:
                if val:
                    opts.append((lbl, val))
            # A saved model that is not on the list stays selectable.
            if current_model and current_model not in {v for _, v in opts}:
                opts.append((current_model, current_model))
            opts.append(("Other…", "other"))
            select = Select(
                opts,
                value=current_model,
                allow_blank=False,
                id=f"rs-model-{agent}",
                classes="-model",
            )
            select.styles.width = self._model_width(opts)
            return [select]
        return [
            Input(
                value=current_model,
                placeholder="CLI default",
                classes="model-input",
                id=f"rs-model-{agent}",
            )
        ]

    def _set_model_status(self, agent: str, text: str) -> None:
        if not self.query(f"#rs-model-status-{agent}"):
            return
        widget = self.query_one(f"#rs-model-status-{agent}", Static)
        widget.update(text)
        widget.set_class(not text, "-empty")

    def _rebuild_model_picker(
        self,
        agent: str,
        model_opts: list[tuple[str, str]] | None,
        *,
        checking: bool = False,
        failed: bool = False,
    ) -> None:
        if not self.query(f"#rs-model-picker-{agent}"):
            return
        picker = self.query_one(f"#rs-model-picker-{agent}")
        if self.query(f"#rs-model-{agent}"):
            current = self._chosen_model(agent)
        else:
            current = self._saved_models.get(agent, "")
        self._filling = True
        try:
            picker.remove_children()
            for child in list(picker.children):
                picker._nodes._remove(child)
            for widget in self._model_picker_controls(agent, model_opts, current):
                picker.mount(widget)
            if checking:
                status = CHECKING_MODELS
            elif failed:
                status = MODEL_REFRESH_FAILED
            else:
                status = ""
            self._set_model_status(agent, status)
        finally:
            self._filling = False

    def _start_model_discovery(self) -> None:
        """After paint: one worker for an enabled Antigravity row with no cache."""
        if "antigravity" not in self._agents:
            return
        if relay_ops.antigravity_models_status() != "untried":
            return
        if not self.query("#rs-model-row-antigravity"):
            return
        token = object()
        self._model_token = token

        def work() -> None:
            try:
                models = relay_ops.antigravity_models()
            except Exception:
                models = None
            try:
                self.app.call_from_thread(self._on_antigravity_models, models, token)
            except Exception:
                return

        self.run_worker(work, thread=True, group="agy-models")

    def _on_antigravity_models(
        self, models: list[tuple[str, str]] | None, token: object
    ) -> None:
        if token is not self._model_token or not self.is_attached:
            return
        try:
            self._rebuild_model_picker(
                "antigravity", models, checking=False, failed=not models
            )
        except NoMatches:
            return

    def _error(self, text: str) -> None:
        error = self.query_one("#rs-error", Static)
        error.update(text)
        error.set_class(not text, "-empty")

    def _refresh_stale_warning(self) -> None:
        if not self.query("#rs-stale"):
            return
        text = self._stale_warning_text(self._disabled_selected())
        widget = self.query_one("#rs-stale", Static)
        widget.update(text)
        widget.set_class(not text, "-empty")

    def _invalidate(self) -> None:
        if self._filling:
            return
        self._token = object()
        self.query_one("#rs-checks", Static).update("")
        self.query_one("#rs-start", Button).disabled = True
        self.query_one("#rs-resolve", Button).disabled = True
        self._fail_lines = []
        self._cleared_info = None
        self._refresh_stale_warning()

    def on_select_changed(self, event: "Select.Changed") -> None:
        try:
            if self.query("#rs-release"):
                value = self.query_one("#rs-release", Select).value
                if not self._is_blank(value):
                    self._release = value
        except Exception:
            pass
        if event.select.id and event.select.id.startswith("rs-model-"):
            agent = event.select.id.removeprefix("rs-model-")
            if event.value == "other":
                self._other_for = agent
                box = self.query_one("#rs-other", Input)
                box.value = ""
                box.remove_class("-empty")
                box.focus()
            elif isinstance(event.value, str):
                self._picked[agent] = event.value
                if self._other_for == agent:
                    self._other_for = ""
                    self.query_one("#rs-other", Input).add_class("-empty")
        self._invalidate()
        self._update_meaning()
        self._update_models()

    def on_checkbox_changed(self, event: "Checkbox.Changed") -> None:
        self._invalidate()
        self._update_models()

    def on_input_changed(self, event: "Input.Changed") -> None:
        if event.input.id and (
            event.input.id.startswith("rs-model-")
            or event.input.id in ("rs-test-command", "rs-rounds")
        ):
            self._invalidate()

    def on_input_submitted(self, event: "Input.Submitted") -> None:
        if event.input.id != "rs-other":
            return
        event.stop()
        agent, model = self._other_for, event.value.strip()
        if not agent or not model:
            return
        try:
            _add_model(agent, model)
        except Exception as exc:
            self._error(str(exc) or exc.__class__.__name__)
            return
        self._error("")
        self._picked[agent] = model
        self._other_for = ""
        event.input.add_class("-empty")
        self._rebuild_model_picker(agent, relay_ops.cached_model_options(agent))
        self._fit_width()
        self._invalidate()

    def _refresh_models(self) -> None:
        """Re-list every shown agent's models, keeping each pick."""
        agents = [a for a in self._agents if self.query(f"#rs-model-{a}")]
        if not agents:
            return
        self.query_one("#rs-refresh-models", Button).disabled = True

        def in_thread() -> None:
            for agent in agents:
                try:
                    _refresh_model_list(agent)
                except Exception:
                    pass
            try:
                self.app.call_from_thread(self._models_refreshed, agents)
            except Exception:
                return

        self.run_worker(in_thread, thread=True, group="refresh-models")

    def _models_refreshed(self, agents: list[str]) -> None:
        if not self.is_attached:
            return
        try:
            self.query_one("#rs-refresh-models", Button).disabled = False
            for agent in agents:
                options = relay_ops.cached_model_options(agent)
                if options is not None:
                    self._rebuild_model_picker(agent, options)
            self._fit_width()
        except NoMatches:
            return

    def _chosen(self) -> tuple[str, str, str, list[str]]:
        if not self._agents:
            return ("", "", "", [])
        implementer, tester, reviewer = (
            self.query_one(f"#rs-{role}", Select).value for role, _ in self.ROLES
        )
        backup = self.query_one("#rs-backup", OrderedChain).order()
        return (
            "" if self._is_blank(implementer) else implementer,
            "" if self._is_blank(tester) else tester,
            "" if self._is_blank(reviewer) else reviewer,
            backup,
        )

    def on_button_pressed(self, event: "Button.Pressed") -> None:
        event.stop()
        if event.button.id == "rs-cancel":
            self._token = object()
            self._model_token = object()
            self.dismiss(None)
        elif event.button.id == "rs-open-settings":
            self._token = object()
            self._model_token = object()
            self.dismiss("open-settings")
        elif event.button.id == "rs-refresh-models":
            self._refresh_models()
        elif event.button.id == "rs-start":
            if not self._agents:
                return
            if self._paused:
                cleared_lines = []
                implementer, tester, reviewer, backup = self._chosen()
                picked = {"implementer": implementer, "tester": tester, "reviewer": reviewer}
                cleared = getattr(self, "_cleared_info", None)
                if cleared is None:
                    try:
                        cleared = relay_ops.save_roles(self._root, implementer, tester, reviewer, backup) or {}
                    except Exception:
                        cleared = {}
                for role, old_backup in (cleared or {}).items():
                    now_agent = picked.get(role, "")
                    cleared_lines.append(f"{role} was on backup {old_backup}; it now uses {now_agent}")
                if self._resume_owned:
                    self.dismiss(("resume", cleared_lines, "allow-dirty"))
                else:
                    self.dismiss(("resume", cleared_lines))
            else:
                self.dismiss("start")
        elif event.button.id == "rs-resolve":
            self.dismiss(("resolve", list(self._fail_lines)))
        elif event.button.id == "rs-check":
            self._check()
        elif event.button.id == "rs-looks-good":
            self._check()
        elif event.button.id == "rs-change":
            self.query_one("#rs-summary-row").display = False
            self.query_one("#rs-roles").display = True
            self.query_one("#rs-check").display = True
        elif event.button.id == "rs-make-plan":
            if not self._agents:
                return
            self.dismiss("plan")


    def _disabled_selected(self) -> list[str]:
        """Role, release, or backup-chain values that are still off in Settings."""
        if not self.query("#rs-implementer"):
            return list(self._stale)
        implementer, tester, reviewer, backup = self._chosen()
        release = self._chosen_release()
        found: list[str] = []
        for role, value in (
            ("implementer", implementer),
            ("tester", tester),
            ("reviewer", reviewer),
        ):
            if self._is_blank(value):
                if self._configured:
                    saved = self._configured_roles.get(role) or ""
                    if saved and saved not in self._enabled_providers:
                        found.append(saved)
                continue
            if value not in ("human", "you") and value not in self._enabled_providers:
                found.append(value)
        if self._is_blank(release):
            saved_release = self._release_saved
            if (
                self._configured
                and saved_release
                and saved_release not in ("human", "you")
                and saved_release not in self._enabled_providers
            ):
                found.append(saved_release)
        elif release not in ("human", "you") and release not in self._enabled_providers:
            found.append(release)
        for agent in backup:
            if agent and agent not in self._enabled_providers:
                found.append(agent)
        found.extend(self._backup_stale)
        return list(dict.fromkeys(name for name in found if name))

    def _check(self) -> None:
        if not self._agents:
            return
        stale = self._disabled_selected()
        if stale:
            listed = ", ".join(stale)
            self._token = object()
            self._error("")
            self.query_one("#rs-start", Button).disabled = True
            self.query_one("#rs-resolve", Button).disabled = True
            self._fail_lines = []
            self.query_one("#rs-checks", Static).update(
                f"FAIL  Saved configuration uses {listed}, which is off in Settings.\n"
                f"      fix: {STALE_CHECK_HINT}"
            )
            return
        token = object()
        self._token = token
        self._error("")
        self.query_one("#rs-start", Button).disabled = True
        self.query_one("#rs-resolve", Button).disabled = True
        self._fail_lines = []
        self.query_one("#rs-checks", Static).update("Checking…")
        root, chosen = self._root, self._chosen()
        release = self.query_one("#rs-release", Select).value
        timeout = self.query_one("#rs-timeout", Select).value
        rounds = None
        if not self._running_now:
            try:
                rounds = relay_ops.parse_max_rounds(self.query_one("#rs-rounds", Input).value)
            except ValueError as error:
                self._error(str(error))
                self.query_one("#rs-checks", Static).update("")
                return
        resolve_mode = self.query_one("#rs-resolve-mode", Select).value
        fix_level = self.query_one("#rs-fix-level", Select).value
        deliver_choice = (
            "pr" if self.query_one("#rs-deliver-pr", RadioButton).value else "direct"
        )
        who_merges_choice = str(self.query_one("#rs-who-merges", Select).value)
        test_command = self.query_one("#rs-test-command", Input).value.strip()
        shown_test_command = self._test_command
        plan = Path(self.query_one("#rs-plan", Select).value) if self._plans else None
        models_to_save = {a: self._chosen_model(a) for a in self._model_agents()}

        def in_thread() -> None:
            try:
                if "antigravity" in (chosen[0], chosen[1], chosen[2], release, *chosen[3]):
                    relay_ops.forget_antigravity_decline(root)
                cleared = relay_ops.save_roles(root, *chosen) or {}
                relay_ops.save_release(root, release)
                # Only on a change: each write is its own config commit.
                if timeout != relay_ops.relay_timeout(root):
                    relay_ops.save_timeout(root, timeout)
                # Also when none is saved yet, so 24 is written, not the relay's 3.
                if rounds is not None and rounds != relay_ops.saved_max_rounds(root):
                    relay_ops.save_max_rounds(root, rounds)
                    self._rounds_saved = True
                if test_command != shown_test_command:
                    relay_ops.save_test_command(root, test_command)
                    self._test_command = test_command
                if resolve_mode != relay_ops.resolve_mode(root):
                    relay_ops.save_resolve_mode(root, resolve_mode)
                if fix_level != fixmode.fix_level(root):
                    fixmode.save_fix_level(root, fix_level)
                if deliver_choice != delivery.deliver_as(root):
                    delivery.save_deliver_as(root, deliver_choice)
                if who_merges_choice != delivery.run_who_merges(root):
                    delivery.save_run_who_merges(root, who_merges_choice)
                for a, picked_model in models_to_save.items():
                    current_model = relay_ops.read_agent_model(root, a)
                    if picked_model != current_model:
                        relay_ops.save_agent_model(root, a, picked_model)
                agents_to_prepare = [chosen[0], chosen[1], chosen[2], *chosen[3]]
                if release != "human":
                    agents_to_prepare.append(release)
                relay_ops.prepare_agents(root, agents_to_prepare)
                if plan is not None:
                    relay_ops.select_plan(root, plan)
                checks = list(relay_ops.run_checks(root, plan))
                checks += relay_ops.round_cap_checks(relay_ops.setup_max_rounds(root))
                not_ready = self._read_not_ready(root)
                for role, agent in zip(("implementer", "tester", "reviewer"), chosen[:3]):
                    if agent in not_ready:
                        checks.append(
                            relay_ops.CheckLine(
                                "warn", f"{role} is {agent}, which is {not_ready[agent]}"
                            )
                        )
                running = relay_ops.live_run(root)
                checks, owned = self._keep_owned_changes(root, checks)
            except Exception as error:
                self.app.call_from_thread(self._check_failed, error, token)
                return
            self.app.call_from_thread(self._show_checks, checks, running, cleared, token, owned)

        self.run_worker(in_thread, thread=True)

    def _keep_owned_changes(self, root: Path, checks: list) -> tuple[list, bool]:
        """On a paused task, swap the dirty-tree FAIL for an ok line when every
        dirty path is the task's own. Returns the checks and whether it applied."""
        if not self._paused:
            return checks, False
        marker = "working tree has uncommitted changes"
        index = next(
            (i for i, c in enumerate(checks) if c.status == "FAIL" and c.message.startswith(marker)),
            None,
        )
        if index is None:
            return checks, False
        try:
            from whyline_relay import state as relay_state

            saved = relay_state.load(root)
            task_id = saved.task_id if saved and saved.task_id else ""
            if not task_id:
                return checks, False
            find = self._owned_dirty_fn
            if find is None:
                from whyline.console import recovery

                find = recovery.task_owned_dirty
            owned, unrelated = find(root, task_id)
        except Exception:
            return checks, False
        if not owned or unrelated:
            return checks, False
        count = len(owned)
        noun = "1 file" if count == 1 else f"{count} files"
        verb = "is" if count == 1 else "are"
        checks = list(checks)
        checks[index] = relay_ops.CheckLine(
            "ok", f"{noun} from paused {task_id} {verb} kept when you resume"
        )
        return checks, True

    def _check_failed(self, error: Exception, token: object) -> None:
        if token is not self._token or not self.is_attached:
            return  # cancelled, re-checked, or the popup has closed
        try:
            self.query_one("#rs-checks", Static).update("")
            self.query_one("#rs-resolve", Button).disabled = True
            self._fail_lines = []
            self._error(str(error) or error.__class__.__name__)
        except NoMatches:
            return  # the popup's children were removed during teardown

    def _show_checks(
        self,
        checks: list,
        running: str | None,
        cleared: dict[str, str],
        token: object,
        owned: bool = False,
    ) -> None:
        if token is not self._token or not self.is_attached:
            return  # cancelled, re-checked, or the popup has closed
        self._resume_owned = owned
        self._cleared_info = cleared or {}
        try:
            from whyline_relay import failover

            self._overrides = failover.read_overrides(self._root)
        except Exception:
            self._overrides = {}
        for role, _ in self.ROLES:
            try:
                widget = self.query_one(f"#rs-{role}-override", Static)
                override = self._overrides.get(role)
                if override is not None:
                    widget.update(
                        f"now on backup {override.agent} ({override.backup_for} hit a limit)"
                    )
                    widget.remove_class("-empty")
                else:
                    widget.update("")
                    widget.add_class("-empty")
            except NoMatches:
                pass
        lines = []
        fail_lines = []
        for check in checks:
            line = f"{check.status:<4}  {check.message}"
            if check.status != "ok" and check.hint:
                line += f"\n      fix: {check.hint}"
            lines.append(line)
            if check.status == "FAIL":
                fail_lines.append(f"{check.status:<4}  {check.message}")
        failures = sum(check.status == "FAIL" for check in checks)
        lines.append("All checks passed." if failures == 0 else f"{failures} problem(s) found.")
        self._fail_lines = fail_lines
        try:
            self.query_one("#rs-checks", Static).update("\n".join(lines))
            self.query_one("#rs-rounds-note", Static).update(self._rounds_note())
            if running:
                self._error(f"A relay is already running here ({running}).")
            self.query_one("#rs-start", Button).disabled = failures > 0 or bool(running)
            self.query_one("#rs-resolve", Button).disabled = failures == 0
        except NoMatches:
            return  # the popup's children were removed during teardown


def _add_model(agent: str, model_id: str) -> None:
    from whyline import models

    models.add(agent, model_id)


def _refresh_model_list(agent: str):
    from whyline import models

    return models.options(agent, refresh=True)


class RunAgentsScreen(ModalScreen):
    """Set up while a relay runs: change which agent a role uses from its next
    turn. The running turn is never touched; plan and settings are read-only."""

    DEFAULT_CSS = """
    RunAgentsScreen { align: center middle; }
    RunAgentsScreen > VerticalScroll {
        width: 110; max-width: 100%; height: auto; max-height: 100%; padding: 0 2;
        border: thick $accent; background: $surface;
    }
    RunAgentsScreen Horizontal { height: auto; }
    RunAgentsScreen Vertical { height: auto; }
    RunAgentsScreen .ra-heading { text-style: bold; padding: 1 0 0 0; }
    RunAgentsScreen .ra-note { color: $text-muted; padding: 0 0 0 1; width: auto; }
    RunAgentsScreen Input { width: 12; height: 1; border: none; padding: 0 1; }
    RunAgentsScreen #ra-other { width: 50; }
    RunAgentsScreen #ra-other.-empty { display: none; }
    RunAgentsScreen .ra-brow.-off { display: none; }
    RunAgentsScreen #ra-changes { color: $accent; height: auto; padding: 1 0 0 0; }
    RunAgentsScreen .field-label { width: 16; padding: 0 1 0 0; }
    RunAgentsScreen Select { width: 22; height: 1; }
    RunAgentsScreen Select > SelectCurrent { border: none; height: 1; padding: 0 1; }
    RunAgentsScreen Select.-model { width: 26; margin-left: 1; }
    RunAgentsScreen Checkbox { border: none; height: 1; padding: 0; }
    RunAgentsScreen Checkbox:focus { border: none; }
    RunAgentsScreen Button { border: none; height: 1; min-width: 8; }
    RunAgentsScreen .ra-reason { padding: 0 0 0 16; color: $text-muted; height: auto; width: 1fr; }
    RunAgentsScreen .ra-reason.-empty { display: none; }
    RunAgentsScreen .ra-back { margin-left: 1; }
    RunAgentsScreen #ra-summary { color: $text-muted; padding: 1 0 0 0; height: auto; }
    RunAgentsScreen #ra-error { color: $error; height: auto; }
    RunAgentsScreen #ra-result { height: auto; }
    RunAgentsScreen #ra-status { color: $warning; height: auto; }
    """

    ROLES = (
        ("implementer", "Implementer"),
        ("tester", "Tester"),
        ("reviewer", "Reviewer"),
    )
    REFRESH_SECONDS = 2.0
    STOPPED = "The relay has stopped. Use Set up to change everything."
    READ_ONLY = "The plan stays as it is while the relay runs."
    OTHER = "__other__"

    def __init__(
        self,
        root: Path,
        task: str = "",
        *,
        run_roles_fn=None,
        switch_fn=None,
        choices_fn=None,
        running_fn=None,
        summary_fn=None,
        models_fn=None,
        cached_options_fn=None,
        options_fn=None,
        switch_model_fn=None,
        settings_fn=None,
        timeout_fn=None,
        rounds_fn=None,
        backup_fn=None,
        add_model_fn=None,
        refresh_models_fn=None,
    ) -> None:
        super().__init__()
        self._root = root
        self._run_task = task
        self._settings_fn = settings_fn or (lambda: relay_ops.run_settings(root))
        self._timeout_fn = timeout_fn or (
            lambda minutes, *, keep: relay_ops.set_run_timeout(root, minutes, keep=keep)
        )
        self._rounds_fn = rounds_fn or (
            lambda rounds, *, keep: relay_ops.set_run_rounds(root, rounds, keep=keep)
        )
        self._backup_fn = backup_fn or (
            lambda chain, *, keep: relay_ops.set_run_backup(root, chain, keep=keep)
        )
        self._add_model_fn = add_model_fn or _add_model
        self._refresh_models_fn = refresh_models_fn or _refresh_model_list
        self._settings: dict[str, object] = {}
        self._choices: list[str] = []
        self._other_for = ""
        self._chain_sig: tuple = ()
        self._run_roles_fn = run_roles_fn or (lambda: relay_ops.run_roles(root))
        self._switch_fn = switch_fn or (
            lambda role, agent, *, keep: relay_ops.switch_live(root, role, agent, keep=keep)
        )
        self._choices_fn = choices_fn or (lambda: relay_ops.run_agent_choices(root))
        self._running_fn = running_fn or (lambda: relay_ops.live_run(root))
        self._summary_fn = summary_fn or self._read_summary
        self._models_fn = models_fn or (lambda: relay_ops.run_models(root))
        self._cached_options_fn = cached_options_fn or (
            lambda agent: relay_ops.cached_model_options(agent)
        )
        self._options_fn = options_fn or (
            lambda agent: relay_ops.model_options_for_agent(agent)
        )
        self._switch_model_fn = switch_model_fn or (
            lambda agent, model, *, keep: relay_ops.switch_model_live(
                root, agent, model, keep=keep
            )
        )
        self._models: dict[str, object] = {}
        self._picked: dict[str, str] = {}
        self._options: dict[str, list[tuple[str, str]]] = {}
        self._fetching: set[str] = set()
        self._rows: dict[str, object] = {}
        self._stopped = False
        self._busy = False
        self._refreshing = False

    def _read_summary(self) -> str:
        root = self._root
        lines = []
        try:
            plan = relay_ops.configured_plan(root)
            lines.append(f"Plan: {plan.name if plan else 'not set'}")
            counts = relay_ops._counts(plan.read_text(encoding="utf-8")) if plan else None
            if counts:
                lines.append(f"Steps: {counts[0]} of {counts[1]} done")
        except Exception:
            pass
        try:
            from whyline_relay import config

            lines.append(f"Rounds: up to {config.load(root).max_rounds} per task")
        except Exception:
            pass
        try:
            lines.append(f"Timeout: {relay_ops.relay_timeout(root)} min per turn")
            roles = relay_ops.current_roles(root)
            models = []
            try:
                run_models = self._models_fn()
            except Exception:
                run_models = {}
            for agent in sorted({roles[r] for r, _ in self.ROLES}):
                state = run_models.get(agent)
                if state is not None and state.current != state.configured:
                    was = state.configured or "default"
                    models.append(f"{agent} {state.current or 'default'} (was {was})")
                    continue
                model = relay_ops.read_agent_model(root, agent)
                models.append(f"{agent} {model}" if model else agent)
            lines.append("Models: " + ", ".join(models))
            lines.append("Backup chain: " + (" → ".join(roles["backup"]) or "none"))
        except Exception:
            pass
        return "\n".join(lines)

    def compose(self) -> ComposeResult:
        try:
            roles = list(self._run_roles_fn())
        except Exception:
            roles = []
        try:
            choices = list(self._choices_fn())
        except Exception:
            choices = []
        self._choices = choices
        self._rows = {item.role: item for item in roles}
        self._load_models()
        self._load_settings()
        children: list = [Label(f"Agents for this run · {self._run_task}")]
        for item in roles:
            options = sorted({*choices, item.current, item.configured})
            children.append(
                Horizontal(
                    Label(dict(self.ROLES).get(item.role, item.role), classes="field-label"),
                    Select(
                        [(name, name) for name in options],
                        value=item.current,
                        allow_blank=False,
                        id=f"ra-{item.role}",
                    ),
                    Select(
                        self._model_choices(item.current),
                        value=self._picked_for(item.current),
                        allow_blank=False,
                        id=f"ra-model-{item.role}",
                        classes="-model",
                    ),
                )
            )
            children.append(
                Horizontal(
                    Static("", id=f"ra-reason-{item.role}", classes="ra-reason"),
                    Button(
                        f"Back to {item.configured}",
                        id=f"ra-back-{item.role}",
                        classes="ra-back",
                    ),
                )
            )
        children.append(
            Input("", id="ra-other", placeholder="type a model id, Enter to add", classes="-empty")
        )
        backup = self._settings.get("backup")
        if backup is not None:
            chain = OrderedChain(choices, id="ra-chain")
            chain.load(list(backup.current))
            children += [Label("Backups", classes="ra-heading"), chain]
            for agent in choices:
                if agent not in self._models:
                    continue
                children.append(
                    Horizontal(
                        Label(agent, classes="field-label"),
                        Select(
                            self._model_choices(agent),
                            value=self._picked_for(agent),
                            allow_blank=False,
                            id=f"ra-bmodel-{agent}",
                            classes="-model",
                        ),
                        Static("", id=f"ra-bnote-{agent}", classes="ra-note"),
                        id=f"ra-brow-{agent}",
                        classes="ra-brow -off",
                    )
                )
        timeout = self._settings.get("timeout")
        rounds = self._settings.get("rounds")
        if timeout is not None:
            children.append(
                Horizontal(
                    Label("Timeout (min)", classes="field-label"),
                    Input(str(timeout.current), id="ra-timeout"),
                    Static("", id="ra-timeout-was", classes="ra-note"),
                    Static("0 for no limit", classes="ra-note"),
                )
            )
        if rounds is not None:
            children.append(
                Horizontal(
                    Label("Round cap", classes="field-label"),
                    Input(str(rounds.current), id="ra-rounds"),
                    Static("", id="ra-rounds-was", classes="ra-note"),
                    Static("1 to 99", classes="ra-note"),
                )
            )
        children += [
            Horizontal(
                Checkbox("Keep for future runs", True, id="ra-keep"),
                Button("Refresh models", id="ra-refresh-models", classes="ra-back"),
            ),
            Static("", id="ra-summary"),
            Static("", id="ra-changes"),
            Static(self.READ_ONLY),
            Static("", id="ra-status"),
            Static("", id="ra-result"),
            Static("", id="ra-error"),
            Horizontal(
                Button("Save", id="ra-save", variant="primary"),
                Button("Close", id="ra-close"),
            ),
        ]
        yield VerticalScroll(*children)

    def _load_models(self) -> None:
        try:
            self._models = dict(self._models_fn())
        except Exception:
            self._models = {}
        for agent, state in self._models.items():
            self._picked.setdefault(agent, state.current)

    def _load_settings(self) -> None:
        try:
            self._settings = dict(self._settings_fn())
        except Exception:
            self._settings = {}

    def _picked_for(self, agent: str) -> str:
        return self._picked.get(agent, "")

    def _model_choices(self, agent: str) -> list[tuple[str, str]]:
        if agent not in self._options:
            try:
                found = self._cached_options_fn(agent)
            except Exception:
                found = None
            if found:
                self._options[agent] = list(found)
        found = [(label, m) for label, m in self._options.get(agent, []) if m]
        picked = self._picked_for(agent)
        if picked and all(m != picked for _label, m in found):
            found.append((picked, picked))
        return [("Default", "")] + found + [("Other…", self.OTHER)]

    def _agent_of(self, role: str) -> str:
        value = self.query_one(f"#ra-{role}", Select).value
        return value if isinstance(value, str) else ""

    def _role_agents(self) -> set[str]:
        return {self._agent_of(role) for role, _ in self.ROLES if role in self._rows}

    def _set_select(self, select: Select, agent: str) -> None:
        with select.prevent(Select.Changed):
            select.set_options(self._model_choices(agent))
            select.value = self._picked_for(agent)

    def _fill_backup(self, agent: str) -> None:
        try:
            select = self.query_one(f"#ra-bmodel-{agent}", Select)
        except NoMatches:
            return
        self._set_select(select, agent)

    def _refill_agent(self, agent: str) -> None:
        for role, _label in self.ROLES:
            if role in self._rows and self._agent_of(role) == agent:
                self._set_select(self.query_one(f"#ra-model-{role}", Select), agent)
        self._fill_backup(agent)

    def _fill_model(self, role: str, agent: str) -> None:
        """Refill a row's model dropdown for `agent`; with no options known yet,
        fetch them in a worker and refill when they arrive."""
        self._set_select(self.query_one(f"#ra-model-{role}", Select), agent)
        self._fill_backup(agent)
        if agent in self._options or agent in self._fetching:
            return
        self._fetching.add(agent)

        def in_thread() -> None:
            try:
                found = self._options_fn(agent)
            except Exception:
                found = None
            self.app.call_from_thread(self._options_ready, agent, found)

        self.run_worker(in_thread, thread=True)

    def _options_ready(self, agent: str, found) -> None:
        self._fetching.discard(agent)
        if not self.is_attached or not found:
            return
        self._options[agent] = list(found)
        try:
            self._refill_agent(agent)
        except NoMatches:
            return

    def on_select_changed(self, event: "Select.Changed") -> None:
        select_id = event.select.id or ""
        if not select_id.startswith("ra-") or not isinstance(event.value, str):
            return
        event.stop()
        if select_id.startswith(("ra-model-", "ra-bmodel-")):
            if select_id.startswith("ra-model-"):
                agent = self._agent_of(select_id[len("ra-model-"):])
            else:
                agent = select_id[len("ra-bmodel-"):]
            if not agent:
                return
            if event.value == self.OTHER:
                self._ask_other(agent)
                return
            self._picked[agent] = event.value
            self._refill_agent(agent)
        else:
            role = select_id[len("ra-"):]
            if role in self._rows:
                self._fill_model(role, event.value)
                self._sync_backup_rows()
        self._update_changes()

    def _ask_other(self, agent: str) -> None:
        self._other_for = agent
        box = self.query_one("#ra-other", Input)
        box.value = ""
        box.remove_class("-empty")
        box.focus()

    def on_input_submitted(self, event: "Input.Submitted") -> None:
        if event.input.id != "ra-other":
            return
        event.stop()
        agent, model = self._other_for, event.value.strip()
        error = self.query_one("#ra-error", Static)
        if not agent or not model:
            return
        try:
            self._add_model_fn(agent, model)
        except Exception as exc:
            error.update(str(exc) or exc.__class__.__name__)
            return
        error.update("")
        self._model_choices(agent)
        listed = self._options.setdefault(agent, [])
        if all(m != model for _label, m in listed):
            listed.append((model, model))
        self._picked[agent] = model
        self._other_for = ""
        event.input.add_class("-empty")
        self._refill_agent(agent)
        self._update_changes()

    def on_input_changed(self, event: "Input.Changed") -> None:
        if event.input.id in ("ra-timeout", "ra-rounds"):
            self._show_was()
            self._update_changes()

    def on_checkbox_changed(self, event: "Checkbox.Changed") -> None:
        if (event.checkbox.id or "") != "ra-keep":
            self.call_after_refresh(self._sync_backup_rows)

    def _chain_order(self) -> list[str]:
        try:
            return self.query_one("#ra-chain", OrderedChain).order()
        except NoMatches:
            return []

    def _sync_backup_rows(self) -> None:
        """Show a model row for each ticked backup. One that also holds a role
        shows that role's model, not editable."""
        if not self.is_attached:
            return
        try:
            order = self._chain_order()
            held = self._role_agents()
            self._chain_sig = (tuple(order), tuple(sorted(held)))
            for agent in self._choices:
                try:
                    row = self.query_one(f"#ra-brow-{agent}", Horizontal)
                except NoMatches:
                    continue
                row.set_class(agent not in order, "-off")
                self.query_one(f"#ra-bmodel-{agent}", Select).disabled = agent in held
                self.query_one(f"#ra-bnote-{agent}", Static).update(
                    "same as its role" if agent in held else ""
                )
        except NoMatches:
            return
        self._update_changes()

    def _poll_chain(self) -> None:
        try:
            sig = (tuple(self._chain_order()), tuple(sorted(self._role_agents())))
        except NoMatches:
            return
        if sig != self._chain_sig:
            self._sync_backup_rows()

    def _typed_int(self, widget_id: str) -> int | None:
        try:
            text = self.query_one(widget_id, Input).value.strip()
        except NoMatches:
            return None
        return int(text) if text.isdigit() else None

    def _show_was(self) -> None:
        for name in ("timeout", "rounds"):
            state = self._settings.get(name)
            if state is None:
                continue
            typed = self._typed_int(f"#ra-{name}")
            changed = typed is not None and typed != state.configured
            self.query_one(f"#ra-{name}-was", Static).update(
                f"was {state.configured}" if changed else ""
            )

    def _plan_changes(self) -> dict:
        """What Save would apply, from the screen as it stands."""
        plan: dict = {
            "roles": [], "models": [], "backup": None, "timeout": None, "rounds": None,
            "errors": [],
        }
        for role, _label in self.ROLES:
            item = self._rows.get(role)
            if item is None:
                continue
            value = self._agent_of(role)
            if value and value != item.current:
                plan["roles"].append((role, value))
        agents = [self._agent_of(r) for r, _ in self.ROLES if r in self._rows]
        agents += [a for a in self._chain_order() if a not in agents]
        seen: set[str] = set()
        for agent in agents:
            if agent in seen or agent not in self._models:
                continue
            seen.add(agent)
            picked = self._picked_for(agent)
            if picked != self._models[agent].current:
                plan["models"].append((agent, picked))
        backup = self._settings.get("backup")
        if backup is not None:
            order = self._chain_order()
            if order != list(backup.current):
                plan["backup"] = order
        for name, label, low, high, rule in (
            ("timeout", "Timeout", 0, None, "a whole number of minutes, 0 or more"),
            ("rounds", "Round cap", 1, 99, "a whole number from 1 to 99"),
        ):
            state = self._settings.get(name)
            if state is None:
                continue
            typed = self._typed_int(f"#ra-{name}")
            if typed is None or typed < low or (high is not None and typed > high):
                plan["errors"].append(f"{label} must be {rule}.")
            elif typed != state.current:
                plan[name] = typed
        return plan

    def _update_changes(self) -> None:
        try:
            plan = self._plan_changes()
            parts = []
            for role, agent in plan["roles"]:
                parts.append(f"{dict(self.ROLES).get(role, role)} {agent} from its next turn")
            for agent, model in plan["models"]:
                parts.append(f"{agent} model {model or 'default'} from its next turn")
            if plan["timeout"] is not None:
                shown = "no limit" if plan["timeout"] == 0 else f"{plan['timeout']}m"
                parts.append(f"Timeout {shown} from the next turn")
            if plan["rounds"] is not None:
                parts.append(f"Round cap {plan['rounds']} from the next check")
            if plan["backup"] is not None:
                names = ", ".join(plan["backup"]) or "none"
                parts.append(f"Backups {names} from the next time one is needed")
            self.query_one("#ra-changes", Static).update(" · ".join(parts))
        except NoMatches:
            return

    def on_mount(self) -> None:
        for item in self._rows.values():
            self._show_row(item)
            if item.current not in self._options:
                self._fill_model(item.role, item.current)
        try:
            summary = self._summary_fn()
        except Exception:
            summary = ""
        self.query_one("#ra-summary", Static).update(summary)
        self._show_was()
        self._sync_backup_rows()
        self.set_interval(self.REFRESH_SECONDS, self._refresh)
        self.set_interval(0.3, self._poll_chain)

    def _show_row(self, item) -> None:
        reason = self.query_one(f"#ra-reason-{item.role}", Static)
        state = self._models.get(item.current)
        model_text = ""
        if state is not None and state.pending:
            model_text = f"model now {state.current or 'default'} · applies from its next turn"
        if item.reason or model_text:
            parts = []
            if item.reason:
                since = f", since {item.since}" if item.since else ""
                text = f"now {item.current} ({item.reason}{since})"
                if item.pending:
                    text += " · applies from its next turn"
                parts.append(text)
            if model_text:
                parts.append(model_text)
            reason.update("; ".join(parts))
            reason.remove_class("-empty")
        else:
            reason.update("")
            reason.add_class("-empty")
        back = self.query_one(f"#ra-back-{item.role}", Button)
        back.label = f"Back to {item.configured}"
        back.display = item.current != item.configured

    def _refresh(self) -> None:
        if self._refreshing or self._stopped:
            return
        self._refreshing = True

        def in_thread() -> None:
            try:
                running = self._running_fn()
                roles = list(self._run_roles_fn()) if running else []
                models = dict(self._models_fn()) if running else None
            except Exception:
                running, roles, models = True, None, None  # a failed read keeps what is shown
            try:
                settings = dict(self._settings_fn()) if running else None
            except Exception:
                settings = None
            self.app.call_from_thread(self._refreshed, running, roles, models, settings)

        self.run_worker(in_thread, thread=True)

    def _refreshed(self, running, roles, models=None, settings=None) -> None:
        self._refreshing = False
        if not self.is_attached:
            return
        if settings:
            self._settings = settings
        try:
            self._show_was()
            self._update_changes()
        except NoMatches:
            return
        try:
            if not running:
                self._stopped = True
                self.query_one("#ra-status", Static).update(self.STOPPED)
                self.query_one("#ra-save", Button).disabled = True
                for item in self._rows.values():
                    self.query_one(f"#ra-back-{item.role}", Button).disabled = True
                return
            if models is not None:
                changed = {a for a, m in models.items() if self._models.get(a) != m}
                self._models = models
                for agent in changed:
                    self._picked[agent] = models[agent].current
                    for role, _label in self.ROLES:
                        if role in self._rows and (
                            self.query_one(f"#ra-{role}", Select).value == agent
                        ):
                            self._fill_model(role, agent)
            for item in roles or []:
                old = self._rows.get(item.role)
                if old is None:
                    continue
                if old == item:
                    if models is not None:
                        self._show_row(item)
                    continue
                self._rows[item.role] = item
                select = self.query_one(f"#ra-{item.role}", Select)
                if old.current != item.current:
                    try:
                        select.value = item.current
                    except Exception:  # not one of the options built at open
                        pass
                self._show_row(item)
        except NoMatches:
            return  # the popup's children were removed during teardown

    def _refresh_models(self) -> None:
        """Refresh the model lists of every agent shown, keeping each pick."""
        agents = sorted(self._role_agents() | {a for a in self._choices if a in self._models})
        if not agents:
            return
        self.query_one("#ra-refresh-models", Button).disabled = True

        def in_thread() -> None:
            found: dict[str, list] = {}
            for agent in agents:
                try:
                    options = self._refresh_models_fn(agent)
                except Exception:
                    options = None
                if options:
                    found[agent] = list(options)
            self.app.call_from_thread(self._models_refreshed, found)

        self.run_worker(in_thread, thread=True)

    def _models_refreshed(self, found: dict) -> None:
        if not self.is_attached:
            return
        try:
            self.query_one("#ra-refresh-models", Button).disabled = False
            for agent, options in found.items():
                self._options[agent] = options
                self._refill_agent(agent)
            self._update_changes()
        except NoMatches:
            return

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.query_one("#ra-save", Button).disabled = busy or self._stopped
        for item in self._rows.values():
            self.query_one(f"#ra-back-{item.role}", Button).disabled = busy or self._stopped

    def _apply(
        self,
        calls: list[tuple[str, str]],
        keep: bool,
        model_calls: list[tuple[str, str]] | None = None,
        extra_calls: list | None = None,
        problems: list[str] | None = None,
    ) -> None:
        """Apply role switches, then model switches, then each of `extra_calls`
        (backup order, timeout, round cap) in order. One that fails reports its
        message and the rest still apply."""
        model_calls = model_calls or []
        extra_calls = extra_calls or []
        problems = problems or []
        if self._busy or self._stopped:
            return
        if not calls and not model_calls and not extra_calls:
            self.query_one("#ra-result", Static).update("Nothing changed.")
            self.query_one("#ra-error", Static).update("\n".join(problems))
            return
        self._set_busy(True)
        self.query_one("#ra-error", Static).update("")
        self.query_one("#ra-result", Static).update("")

        def in_thread() -> None:
            lines: list[str] = []
            errors: list[str] = list(problems)

            def attempt(call) -> None:
                try:
                    lines.append(str(call()))
                except Exception as exc:
                    errors.append(str(exc) or exc.__class__.__name__)

            for role, agent in calls:
                attempt(lambda role=role, agent=agent: self._switch_fn(role, agent, keep=keep))
            for agent, model in model_calls:
                attempt(
                    lambda agent=agent, model=model: self._switch_model_fn(agent, model, keep=keep)
                )
            for call in extra_calls:
                attempt(lambda call=call: call(keep))
            try:
                settings = dict(self._settings_fn())
            except Exception:
                settings = None
            try:
                models = dict(self._models_fn())
            except Exception:
                models = None
            self.app.call_from_thread(self._applied, lines, "\n".join(errors), settings, models)

        self.run_worker(in_thread, thread=True)

    def _applied(self, lines: list[str], error: str, settings=None, models=None) -> None:
        if not self.is_attached:
            return
        if settings:
            self._settings = settings
        if models:
            self._models = models
        try:
            self._set_busy(False)
            self.query_one("#ra-result", Static).update("\n".join(lines))
            self.query_one("#ra-error", Static).update(error)
            self._show_was()
            self._update_changes()
        except NoMatches:
            return
        if lines and hasattr(self.app, "render_event"):
            from whyline.console.session import SessionEvent

            for line in lines:
                self.app.render_event(SessionEvent(kind="output", text=line))

    def on_button_pressed(self, event: "Button.Pressed") -> None:
        event.stop()
        button_id = event.button.id or ""
        if button_id == "ra-close":
            self.dismiss(None)
        elif button_id == "ra-save":
            plan = self._plan_changes()
            extra: list = []
            if plan["backup"] is not None:
                chain = plan["backup"]
                extra.append(lambda keep: self._backup_fn(chain, keep=keep))
            if plan["timeout"] is not None:
                minutes = plan["timeout"]
                extra.append(lambda keep: self._timeout_fn(minutes, keep=keep))
            if plan["rounds"] is not None:
                rounds = plan["rounds"]
                extra.append(lambda keep: self._rounds_fn(rounds, keep=keep))
            self._apply(
                plan["roles"],
                self.query_one("#ra-keep", Checkbox).value,
                plan["models"],
                extra,
                plan["errors"],
            )
        elif button_id == "ra-refresh-models":
            self._refresh_models()
        elif button_id.startswith("ra-back-"):
            item = self._rows.get(button_id[len("ra-back-"):])
            if item is not None:
                self._apply([(item.role, item.configured)], True)


class ResolveProposalScreen(ModalScreen):
    """The Resolve proposal screen showing the diagnosis and numbered steps."""

    DEFAULT_CSS = """
    ResolveProposalScreen {
        align: center middle;
    }
    #rps-dialog {
        width: 80;
        height: auto;
        max-height: 85%;
        border: thick $accent;
        background: $surface;
        padding: 1 2;
    }
    #rps-title {
        text-style: bold;
        margin-bottom: 1;
    }
    #rps-diagnosis {
        margin-bottom: 1;
    }
    #rps-notes {
        color: $warning;
        margin-bottom: 1;
    }
    #rps-notes.-empty, #rps-result.-empty {
        display: none;
    }
    #rps-result {
        margin-bottom: 1;
    }
    #rps-steps {
        margin-bottom: 1;
    }
    #rps-buttons {
        height: auto;
        align: right middle;
    }
    #rps-buttons Button {
        margin-left: 1;
    }
    """

    def __init__(
        self,
        root: Path | str,
        diagnosis: str = "",
        steps: list[dict] | None = None,
        notes: list[str] | None = None,
        *,
        launch: object = None,
        proposal: object = None,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(name=name, id=id, classes=classes)
        self._root = Path(root).resolve()
        if proposal is not None:
            self._diagnosis = str(getattr(proposal, "diagnosis", diagnosis) or diagnosis)
            self._steps = list(getattr(proposal, "steps", steps or []) or [])
            self._notes = list(getattr(proposal, "notes", notes or []) or [])
        else:
            self._diagnosis = diagnosis
            self._steps = list(steps or [])
            self._notes = list(notes or [])
        self._launch = launch
        self._applying = False
        self._result: object = None

    def compose(self) -> ComposeResult:
        from whyline.console import recovery

        with Vertical(id="rps-dialog"):
            yield Label("Agent Diagnosis & Proposed Steps", id="rps-title")
            yield Static(f"Diagnosis:\n{self._diagnosis}", id="rps-diagnosis")
            notes_text = "\n".join(f"- {n}" for n in self._notes) if self._notes else ""
            notes_classes = "" if notes_text else "-empty"
            yield Static(f"Notes:\n{notes_text}", id="rps-notes", classes=notes_classes)
            step_lines = [
                f"{i}. {recovery.format_step_label(step)}"
                for i, step in enumerate(self._steps, 1)
            ]
            steps_content = "\n".join(step_lines) if step_lines else "No steps proposed."
            yield Static(f"Proposed Steps:\n{steps_content}", id="rps-steps")
            yield Static("", id="rps-result", classes="-empty")
            with Horizontal(id="rps-buttons"):
                yield Button(
                    "Apply all", id="apply-all", variant="primary", disabled=not self._steps
                )
                yield Button("Apply step 1 only", id="apply-step-1", disabled=not self._steps)
                yield Button("Cancel", id="cancel")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id or ""
        if button_id == "apply-all":
            self._start_apply(all_steps=True)
        elif button_id == "apply-step-1":
            self._start_apply(all_steps=False)
        elif button_id == "cancel":
            self.dismiss(self._result if self._result is not None else "cancel")

    def _start_apply(self, all_steps: bool) -> None:
        """Run the steps off the UI thread: the console's launcher reaches the
        app through call_from_thread, which refuses the app's own thread."""
        from whyline.console import recovery

        if self._applying or self._result is not None:
            return
        self._applying = True
        for bid in ("apply-all", "apply-step-1", "cancel"):
            self.query_one(f"#{bid}", Button).disabled = True
        steps_to_run = self._steps if all_steps else self._steps[:1]

        def in_thread() -> None:
            try:
                res = recovery.apply_steps(self._root, steps_to_run, launch=self._launch)
            except Exception as exc:
                res = recovery.StepApplyResult(success=False, message=f"Resolve error: {exc}")
            self.app.call_from_thread(self._apply_finished, res)

        self.run_worker(in_thread, thread=True)

    def _apply_finished(self, res: object) -> None:
        self._applying = False
        self._result = res
        try:
            result = self.query_one("#rps-result", Static)
            result.update(str(getattr(res, "message", res) or ""))
            result.remove_class("-empty")
            close = self.query_one("#cancel", Button)
            close.label = "Close"
            close.disabled = False
        except NoMatches:
            return  # the popup's children were removed during teardown

    def _apply(self, all_steps: bool = True) -> None:
        from whyline.console import recovery

        steps_to_run = self._steps if all_steps else self._steps[:1]
        res = recovery.apply_steps(self._root, steps_to_run, launch=self._launch)
        try:
            self.dismiss(res)
        except Exception:
            pass

    def apply_all(self) -> None:
        self._apply(all_steps=True)

    def apply_step_1(self) -> None:
        self._apply(all_steps=False)


def fix_changes_text(changes, counts) -> str:
    """One line per changed file: its kind and +added/−removed line counts."""
    if not changes:
        return "No files changed."
    lines = []
    for change in changes:
        plus, minus = counts.get(change.path, (0, 0))
        lines.append(f"  {change.path}  +{plus} −{minus} ({change.kind})")
    return "\n".join(lines)


class FixResultScreen(ModalScreen):
    """What a Fix turn did. Dismisses with "approve", "undo", "ask" or "stop".

    A guard violation shows what was undone and offers only Ask again or Stop.
    """

    DEFAULT_CSS = """
    FixResultScreen { align: center middle; }
    #frs-dialog {
        width: 90; height: auto; max-height: 90%;
        border: thick $accent; background: $surface; padding: 1 2;
    }
    #frs-title { text-style: bold; margin-bottom: 1; }
    #frs-dialog Static { margin-bottom: 1; }
    #frs-buttons { height: auto; align: right middle; }
    #frs-buttons Button { margin-left: 1; }
    """

    def __init__(self, result, *, view_diff=None) -> None:
        super().__init__()
        self._result = result
        self._view_diff = view_diff
        self._next_file = 0

    def compose(self) -> ComposeResult:
        from whyline.console import recovery

        res = self._result
        violated = res.status == "violation"
        with Vertical(id="frs-dialog"):
            if violated:
                yield Label(f"{res.agent} broke the Fix rules. Its changes were undone.", id="frs-title")
                yield Static(
                    "What was undone:\n" + "\n".join(f"- {v.message}" for v in res.violations),
                    id="frs-violations",
                )
            else:
                yield Label(f"{res.agent} made a fix", id="frs-title")
                yield Static(f"Diagnosis:\n{res.diagnosis}", id="frs-diagnosis")
                yield Static(
                    "Changed files:\n" + fix_changes_text(res.changes, res.counts),
                    id="frs-files",
                )
                steps = "\n".join(
                    f"{i}. {recovery.format_step_label(s)}" for i, s in enumerate(res.steps, 1)
                )
                yield Static(f"Proposed steps:\n{steps or 'No steps proposed.'}", id="frs-steps")
                if res.notes:
                    yield Static("Notes:\n" + "\n".join(f"- {n}" for n in res.notes), id="frs-notes")
            with Horizontal(id="frs-buttons"):
                if not violated:
                    yield Button("View diff", id="frs-diff", disabled=not res.changes)
                    yield Button(
                        "Approve and continue", id="frs-approve", variant="primary",
                        disabled=not res.steps,
                    )
                    yield Button("Undo fix", id="frs-undo")
                yield Button("Ask again", id="frs-ask")
                yield Button("Stop", id="frs-stop")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        button = event.button.id or ""
        if button == "frs-diff":
            paths = [c.path for c in self._result.changes]
            if paths and self._view_diff is not None:
                self._view_diff(paths[self._next_file % len(paths)])
                self._next_file += 1
            return
        answers = {
            "frs-approve": "approve",
            "frs-undo": "undo",
            "frs-ask": "ask",
            "frs-stop": "stop",
        }
        if button in answers:
            self.dismiss(answers[button])


def issues_text(rounds) -> str:
    """One block per outcome: a header, the numbered issues, then the tests."""
    blocks = []
    for number, item in enumerate(rounds, 1):
        verdict = "✗ sent back" if item.sent_back else "✓ passed"
        label = ""
        if getattr(item, "derived", False):
            label = (
                " (from the tests)" if getattr(item, "source", "") == "tests"
                else " (from the summary)"
            )
        lines = [
            f"Round {number} · {item.from_actor} → {item.to_actor} · {verdict}"
            f" · {len(item.issues)} issues{label}"
        ]
        lines += [f"  {n}. {issue}" for n, issue in enumerate(item.issues, 1)]
        if item.sent_back:
            from whyline.console.relay_ops import first_sentence

            why = first_sentence(item.summary)
            if why:
                lines.append(f"  Why: {why}")
        lines += [f"  Test: {command}: {result}" for command, result in item.tests]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


class CheckReportScreen(ModalScreen):
    """Check's answer as a short report. Read-only; dismisses with
    "apply", "ask" or "again", or None."""

    DEFAULT_CSS = """
    CheckReportScreen { align: center middle; }
    CheckReportScreen > Vertical {
        width: 90%; height: 90%; padding: 1 2; border: thick $primary; background: $surface;
    }
    CheckReportScreen VerticalScroll { height: 1fr; }
    CheckReportScreen Static { margin-bottom: 1; }
    CheckReportScreen Horizontal { height: auto; margin-top: 1; }
    CheckReportScreen Button { margin-right: 2; }
    """

    BINDINGS = [("escape", "close", "Close")]

    def __init__(self, root: Path, result, seconds: int | None = None,
                 can_apply: bool = True) -> None:
        super().__init__()
        self._root = Path(root)
        self._result = result
        self._seconds = seconds
        self._can_apply = can_apply and bool(result.steps)

    def compose(self) -> ComposeResult:
        from rich.text import Text

        from whyline.console.relay_chat_tab import link_paths

        res = self._result
        findings = RichLog(id="check-findings", wrap=True, markup=False)
        findings.styles.height = max(1, min(len(res.findings) * 2, 10))
        findings.styles.margin = (0, 0, 1, 0)
        for item in res.findings:
            findings.write(Text("• ").append_text(link_paths(self._root, item)))
        steps = "\n".join(f"• {fixmode.plain_step(s)}" for s in res.steps) or "Nothing to change"
        yield Vertical(
            Label("Check report"),
            VerticalScroll(
                Static(Text(fixmode.check_health_line(res, self._seconds), style="bold"),
                       id="check-health"),
                Static(Text(res.headline or "(no headline)"), id="check-headline"),
                findings,
                Static(Text("Suggested for the next pause", style="bold"), id="check-steps-title"),
                Static(Text(steps), id="check-steps"),
            ),
            Horizontal(
                Button("Apply when paused", id="check-apply", variant="primary"),
                Button("Ask about this", id="check-ask"),
                Button("Check again", id="check-again"),
                Button("Close", id="check-close"),
            ),
        )

    def on_mount(self) -> None:
        self.query_one("#check-apply", Button).display = self._can_apply
        self.query_one("#check-findings").display = bool(self._result.findings)

    def action_close(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: "Button.Pressed") -> None:
        event.stop()
        self.dismiss({
            "check-apply": "apply", "check-ask": "ask", "check-again": "again",
        }.get(event.button.id or ""))
