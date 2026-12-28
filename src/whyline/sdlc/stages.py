"""The stages a document set runs through, and the Stages line that shows them."""

from __future__ import annotations

from dataclasses import dataclass

from whyline.sdlc.docset import DocSet, PrdMode, Size, Status

STARTS = ("research", "description", "brainstorm", "prd", "spec")

_LABELS = {
    "research": "Research",
    "brainstorm": "Brainstorm",
    "home": "Project home",
    "prd": "PRD",
    "spec": "Spec",
    "design": "Design",
    "design-review": "Design review",
    "plan": "Plan + test plan",
    "implement": "Implement",
    "test": "Test",
    "review": "Review",
    "release": "Release",
    "build-record": "Build record",
    "accept": "Accept",
    "done": "Done",
}
_BUILD = ("implement", "test", "review", "release")
# The stages that come before the one a start point supplies.
_BEFORE = {
    "research": (),
    "description": (),
    "brainstorm": ("research", "brainstorm"),
    "prd": ("research", "brainstorm"),
    "spec": ("research", "brainstorm", "prd"),
}
_START_REASON = {
    "brainstorm": "starting from a brainstorm",
    "prd": "starting from a PRD",
    "spec": "starting from a spec",
}
_DRAFTED = ("brainstorm", "prd", "spec", "design", "plan")
_HAS_DOCUMENT = ("research", *_DRAFTED, "build-record")
_REVIEWED = ("prd", "spec", "design", "plan")
_EXECUTION_ROLE = {
    "implement": "implementer",
    "test": "tester",
    "review": "code_reviewer",
    "release": "release",
}


@dataclass(frozen=True)
class Stage:
    kind: str
    label: str
    skipped: bool = False
    reason: str = ""


def plan_stages(
    size: Size | str,
    start: str,
    *,
    brainstorm_first: bool,
    build: bool,
    prd_mode: PrdMode | str = PrdMode.NEW,
    research_depth: str = "",
) -> list[Stage]:
    """Every stage for a size and start point, skipped ones included with their reason."""
    size = Size(size)
    prd = PrdMode(prd_mode)
    if start not in STARTS:
        raise ValueError(f"Unknown start {start!r}: expected one of {', '.join(STARTS)}.")
    before = _BEFORE[start]

    kinds: list[str] = []
    if start == "research" or research_depth:
        kinds.append("research")
    if size is Size.LARGE or brainstorm_first or start == "brainstorm":
        kinds.append("brainstorm")
    kinds.append("home")
    kinds.append("prd")
    kinds.append("design" if size is Size.LARGE else "spec")
    if size is Size.LARGE:
        kinds.append("design-review")
    kinds.append("plan")
    if build:
        kinds += [*_BUILD, "build-record", "done"]

    stages: list[Stage] = []
    for kind in kinds:
        label = _LABELS[kind]
        reason = ""
        if kind == "home" and prd is not PrdMode.NEW:
            reason = "existing project"
        if kind == "prd":
            if prd is PrdMode.UPDATE:
                label = "PRD update"
            if size is Size.SMALL:
                reason = "Small has no PRD"
            elif prd is PrdMode.NONE:
                reason = "no PRD change"
        if not reason and kind in before:
            reason = _START_REASON[start]
        stages.append(Stage(kind, label, bool(reason), reason))
    return stages


def _approved(docset: DocSet, kind: str) -> bool:
    if kind == "home":
        # Not a document: choose_home records the user's choice on the set.
        return "home" in (getattr(docset, "skipped", None) or {})
    if kind == "design-review":
        # A separate architect review of the approved design, with its own marker.
        return bool(getattr(docset, "design_reviewed", False))
    if kind in _BUILD:
        built = docset.document("build-record")
        return bool(docset.build_base) or (
            built is not None and built["status"] == Status.APPROVED.value
        )
    if kind == "done":
        return getattr(docset, "state", None) in ("released", "built")
    doc = docset.document(kind)
    return doc is not None and doc["status"] == Status.APPROVED.value


def next_stage(docset: DocSet, docs=None) -> Stage | None:
    """The first stage that isn't skipped and isn't approved."""
    from whyline.sdlc import accept

    stages = plan_stages(
        docset.size,
        "description",
        brainstorm_first=docset.document("brainstorm") is not None,
        build=docset.build,
        prd_mode=docset.prd_mode,
        research_depth=str(docset.roles.get("research_depth") or ""),
    )
    for stage in stages:
        document_kind = "design" if stage.kind == "design-review" else stage.kind
        has_document = document_kind in _HAS_DOCUMENT
        if stage.skipped or (has_document and docset.document(document_kind) is None):
            continue
        if stage.kind == "done" and docs is not None and _approved(docset, "build-record"):
            if accept.has_criteria(docs, docset) and not docset.accepted_at:
                return Stage("accept", _LABELS["accept"])
        if not _approved(docset, stage.kind):
            return stage
    return None


def _agents(stage: Stage, roles: dict) -> str:
    kind = stage.kind
    parts: list[str] = []
    if kind == "home":
        parts.append("you choose")
    elif kind == "design-review":
        parts.append(str(roles.get("architect_reviewer") or ""))
    elif kind in _DRAFTED:
        parts.append(str(roles.get("writer") or ""))
        if kind in _REVIEWED:
            reviewer = roles.get(f"{kind}_reviewer") or roles.get("reviewer")
            if reviewer:
                parts.append(f"reviewed by {reviewer}")
        if kind == "plan" and roles.get("test_planner"):
            parts.append(f"tests by {roles['test_planner']}")
    elif kind in _EXECUTION_ROLE:
        parts.append(str(roles.get(_EXECUTION_ROLE[kind]) or ""))
    return ", ".join(part for part in parts if part)


def build_label(counts: tuple[int, int, int, int]) -> str:
    """`Build (4 tasks: 1 S, 2 M, 1 L)` from (tasks, S, M, L)."""
    total, small, medium, large = counts
    return f"Build ({total} tasks: {small} S, {medium} M, {large} L)"


def _role_display(name: str, agent: str) -> str:
    if name == "Accept" and "you decide" not in agent:
        return f"{name} ({agent}, you decide)"
    return f"{name} ({agent})"


def stages_line(
    stages: list[Stage],
    roles: dict,
    build_counts: tuple[int, int, int, int] | None = None,
    size: Size | str | None = None,
) -> str:
    """`PRD (claude, reviewed by codex) → Spec (claude) → …`; skipped stages read `Label — (reason)`.

    With `build_counts` (once the plan is approved), Implement reads `Build (<n> tasks: …)`.
    With `size`, a second `Roles: Product owner (…) → Writer (…) → … → Accept (…, you decide)` line follows.
    """
    text = _stages_text(stages, roles, build_counts)
    if size is not None and (named := ordered_roles(size, roles)):
        text += "\nRoles: " + " → ".join(_role_display(name, agent) for name, agent in named)
    return text


def _stages_text(
    stages: list[Stage], roles: dict, build_counts: tuple[int, int, int, int] | None
) -> str:
    pieces: list[str] = []
    for stage in stages:
        if build_counts is not None and stage.kind == "implement" and not stage.skipped:
            pieces.append(build_label(build_counts))
            continue
        if stage.skipped:
            pieces.append(f"{stage.label} — ({stage.reason})" if stage.reason else f"{stage.label} —")
            continue
        agents = _agents(stage, roles)
        pieces.append(f"{stage.label} ({agents})" if agents else stage.label)
    return " → ".join(pieces)


# The roles in the order a set meets them: (role key, name shown, only when Large).
ROLE_ORDER = (
    ("product_owner", "Product owner", False),
    ("writer", "Writer", False),
    ("reviewer", "Reviewer", False),
    ("architect_reviewer", "Architect", True),
    ("test_planner", "Test planner", False),
    ("implementer", "Implementer", False),
    ("tester", "Tester", False),
    ("code_reviewer", "Code reviewer", False),
    ("release", "Release", False),
    ("accept", "Accept", False),
)
_DOCUMENT_REVIEWERS = ("reviewer", "prd_reviewer", "spec_reviewer", "design_reviewer",
                       "plan_reviewer", "architect_reviewer")


def _role_agent(key: str, roles: dict) -> str:
    if key == "product_owner":
        return str(roles.get("product_owner") or roles.get("writer") or "")
    if key == "accept":
        return str(roles.get("accept") or roles.get("product_owner") or roles.get("writer") or "")
    return str(roles.get(key) or "")


def ordered_roles(size: Size | str, roles: dict) -> list[tuple[str, str]]:
    """`[(role name, agent), …]` for the roles that apply, in `ROLE_ORDER`."""
    large = Size(size) is Size.LARGE
    found: list[tuple[str, str]] = []
    for key, name, only_large in ROLE_ORDER:
        if only_large and not large:
            continue
        agent = _role_agent(key, roles)
        if agent:
            found.append((name, agent))
    return found


def role_conflicts(roles: dict) -> list[str]:
    """Warnings when one agent checks its own work; never a reason to refuse a start."""
    keys = {key for key, _, _ in ROLE_ORDER} | set(_DOCUMENT_REVIEWERS)
    agents = {str(roles[key]) for key in keys if roles.get(key) and key != "accept"}
    if len(agents) == 1:
        (only,) = agents
        return [f"Only {only} is enabled, so it reviews its own work"]
    found: list[str] = []
    writer = roles.get("writer")
    if writer and any(roles.get(key) == writer for key in _DOCUMENT_REVIEWERS):
        found.append(f"{writer} both writes and reviews the documents")
    implementer = roles.get("implementer")
    if implementer and roles.get("code_reviewer") == implementer:
        found.append(f"{implementer} both implements and reviews the code")
    return found


def build_counts(docset: DocSet, plan_text: str | None) -> tuple[int, int, int, int] | None:
    """(tasks, S, M, L) once the plan is approved, else None; pass to `stages_line`."""
    from whyline.sdlc import effort

    if not plan_text or not _approved(docset, "plan"):
        return None
    try:
        return effort.counts(plan_text)
    except Exception:
        return None
