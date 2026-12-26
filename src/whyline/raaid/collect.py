"""Collect RAAID items from external sources (relay, ledger, plans, docs)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import importlib.metadata
from pathlib import Path
import re
from typing import Callable

from whyline import events, handoff, ledger, paths
from whyline.raaid import store
from whyline.raaid.store import Kind

_PASSED_STATUSES = (handoff.TERMINAL_STATUSES - {"cancelled", "canceled"}) | {"passed"}
_MAX_TITLE_LEN = 120
_BACKTICK_PLAN_RE = re.compile(r"`(plans/[^/`\s]+\.plan\.md)`")
_BEFORE_WORD_RE = re.compile(r"\bbefore\b")
_NEEDS_RE = re.compile(r"^\s*needs:\s*([A-Za-z0-9._-]+)\s*>=\s*(\S+)\s*$")
_LEADING_INT_RE = re.compile(r"^(\d+)")
_REQ_ID_RE = re.compile(r"\b(R-?\d+)\b")
_PASSED_SCENARIO_RE = re.compile(r"^-\s+([^:\s]+):.*(?:\u2014|--|-)\s*passed\s*$", re.IGNORECASE)
_REVIEW_REPORT_RE = re.compile(r"^(.+)-v(\d+)\.md$")
_DOC_RISK_ASSUMPTION_KINDS = frozenset({"prd", "spec", "design"})


@dataclass(frozen=True)
class Dep:
    waiter: str
    target: str
    kind: str
    plan_file: str
    line: int
    package: str | None = None
    min_version: str | None = None


@dataclass
class CollectResult:
    added: dict[Kind, int] = field(default_factory=lambda: {k: 0 for k in Kind})
    closed: dict[Kind, int] = field(default_factory=lambda: {k: 0 for k in Kind})
    problems: list[str] = field(default_factory=list)


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts or not isinstance(ts, str):
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _truncate_first_line(text: str, *, limit: int = _MAX_TITLE_LEN) -> str:
    first = text.splitlines()[0].strip() if text else ""
    if len(first) <= limit:
        return first
    return first[:limit].rstrip()


def _read_handoff_events(root: Path) -> list[dict]:
    skip = (events.INSTRUCTION, events.FILE_TOUCHED, events.SESSION_STARTED, events.SESSION_ENDED)
    all_events, _ = ledger.read_all(paths.ledger_path(root), skip_types=skip)
    return all_events


def _collect_relay_pauses(
    root: Path,
    result: CollectResult,
    *,
    now: datetime | None = None,
) -> None:
    del now
    from whyline_relay import state as relay_state

    existing = store.load(root)
    existing_keys = {item.key for item in existing if item.key is not None}

    saved = relay_state.load(root)
    if saved is not None:
        paused_reason = getattr(saved, "paused_reason", "") or ""
        if paused_reason.strip():
            task_id = str(getattr(saved, "task_id", "") or "")
            round_num = getattr(saved, "round", 0)
            digest = hashlib.sha1(paused_reason.encode("utf-8")).hexdigest()
            key = f"pause:{task_id}:{round_num}:{digest}"
            if key not in existing_keys:
                first_reason = paused_reason.splitlines()[0].strip()
                raw_title = f"{task_id} paused: {first_reason}" if task_id else f"paused: {first_reason}"
                title = _truncate_first_line(raw_title, limit=_MAX_TITLE_LEN)
                log_path = getattr(saved, "log_path", "") or ""
                source: dict[str, str] = {"type": "relay-pause"}
                if log_path:
                    source["path"] = str(log_path)
                plan = getattr(saved, "plan", None) or None
                store.add(
                    root,
                    Kind.ISSUE,
                    title,
                    detail=paused_reason.strip() if paused_reason.strip() != first_reason or len(raw_title) > _MAX_TITLE_LEN else "",
                    severity="major",
                    source=source,
                    source_plan=str(plan) if plan else None,
                    task=task_id or None,
                    key=key,
                    by="whyline",
                )
                existing_keys.add(key)
                result.added[Kind.ISSUE] += 1

    # Close open pause issues whose task has a later terminal handoff in the ledger.
    open_pauses = [
        item
        for item in store.load(root)
        if item.status == "open"
        and item.kind == Kind.ISSUE
        and item.source.get("type") == "relay-pause"
        and item.task
    ]
    if not open_pauses:
        return

    ledger_events = _read_handoff_events(root)
    finished = handoff.finished_tasks(ledger_events)
    if not finished:
        return

    for item in open_pauses:
        finished_ts = finished.get(item.task or "")
        if not finished_ts:
            continue
        finished_dt = _parse_iso(finished_ts)
        raised_dt = _parse_iso(item.raised_at)
        if finished_dt is not None and raised_dt is not None:
            if finished_dt <= raised_dt:
                continue
        elif finished_ts <= item.raised_at:
            continue
        store.close(
            root,
            item.id,
            outcome="Fixed",
            reason="task finished",
            by="whyline",
        )
        result.closed[Kind.ISSUE] += 1


def _collect_review_issues(
    root: Path,
    result: CollectResult,
    *,
    now: datetime | None = None,
) -> None:
    del now
    ledger_events = _read_handoff_events(root)

    last_by_task: dict[str, dict] = {}
    for ev in ledger_events:
        if ev.get("type") != events.HANDOFF:
            continue
        task = ev.get("task")
        if not isinstance(task, str) or not task.strip():
            continue
        last_by_task[task] = ev

    if not last_by_task:
        return

    existing_keys = {item.key for item in store.load(root) if item.key is not None}

    for task, last_ev in last_by_task.items():
        status = str(last_ev.get("status", "")).strip().lower()
        if status not in _PASSED_STATUSES:
            continue
        raw_issues = last_ev.get("issues")
        if not isinstance(raw_issues, list) or not raw_issues:
            continue
        handoff_ts = str(last_ev.get("ts") or "")
        actor = str(last_ev.get("from_actor") or "").strip() or "whyline"
        for n, entry in enumerate(raw_issues, start=1):
            text = str(entry).strip()
            if not text:
                continue
            key = f"review:{task}:{handoff_ts}:{n}"
            if key in existing_keys:
                continue
            store.add(
                root,
                Kind.ISSUE,
                text,
                severity="nit",
                source={"type": "review"},
                task=task,
                key=key,
                by=actor,
            )
            existing_keys.add(key)
            result.added[Kind.ISSUE] += 1


def _version_tuple(version: str) -> tuple[int, ...] | None:
    parts: list[int] = []
    for part in version.strip().split("."):
        match = _LEADING_INT_RE.match(part)
        if not match:
            return None
        parts.append(int(match.group(1)))
    return tuple(parts) if parts else None


def _package_version_at_least(package: str, required: str) -> bool:
    try:
        installed = importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return False
    inst_parts = _version_tuple(installed)
    req_parts = _version_tuple(required)
    if inst_parts is None or req_parts is None:
        return False
    width = max(len(inst_parts), len(req_parts))
    inst_padded = inst_parts + (0,) * (width - len(inst_parts))
    req_padded = req_parts + (0,) * (width - len(req_parts))
    return inst_padded >= req_padded


def plan_dependencies(root: Path | str) -> list[Dep]:
    """Read plan-to-plan and package dependencies from headers of plans/*.plan.md."""
    root_path = Path(root)
    plans_dir = root_path / "plans"
    if not plans_dir.is_dir():
        return []

    by_pair: dict[tuple[str, str], Dep] = {}
    waiter_declared: set[tuple[str, str]] = set()

    for plan_path in sorted(plans_dir.glob("*.plan.md")):
        this_plan = plan_path.relative_to(root_path).as_posix()
        try:
            text = plan_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        for lineno, line in enumerate(text.splitlines(), start=1):
            if line.startswith("## "):
                break
            stripped = line.strip()
            if stripped.startswith("Runs after"):
                parts = _BEFORE_WORD_RE.split(stripped, maxsplit=1)
                before_part = parts[0]
                after_part = parts[1] if len(parts) > 1 else ""

                for target in _BACKTICK_PLAN_RE.findall(before_part):
                    if target == this_plan:
                        continue
                    dep = Dep(
                        waiter=this_plan,
                        target=target,
                        kind="plan",
                        plan_file=this_plan,
                        line=lineno,
                    )
                    pair = (dep.waiter, dep.target)
                    by_pair[pair] = dep
                    waiter_declared.add(pair)

                for waiter in _BACKTICK_PLAN_RE.findall(after_part):
                    if waiter == this_plan:
                        continue
                    dep = Dep(
                        waiter=waiter,
                        target=this_plan,
                        kind="plan",
                        plan_file=waiter,
                        line=lineno,
                    )
                    pair = (dep.waiter, dep.target)
                    if pair not in waiter_declared:
                        by_pair[pair] = dep
                continue

            needs_match = _NEEDS_RE.match(line)
            if needs_match:
                package = needs_match.group(1)
                min_version = needs_match.group(2)
                target = f"{package} >= {min_version}"
                dep = Dep(
                    waiter=this_plan,
                    target=target,
                    kind="package",
                    plan_file=this_plan,
                    line=lineno,
                    package=package,
                    min_version=min_version,
                )
                by_pair[(dep.waiter, dep.target)] = dep

    return list(by_pair.values())


def _is_plan_header_dep_met(root: Path, target: str) -> tuple[bool, str]:
    if target.startswith("plans/") and target.endswith(".plan.md"):
        done_path = root / "plans" / "done" / Path(target).name
        if done_path.is_file():
            return True, "target plan is in plans/done/"
        return False, ""
    if ">=" in target:
        package, required = (part.strip() for part in target.split(">=", 1))
        if package and required and _package_version_at_least(package, required):
            return True, f"{package} >= {required} is installed"
    return False, ""


def _collect_plan_dependencies(
    root: Path,
    result: CollectResult,
    *,
    now: datetime | None = None,
) -> None:
    del now
    deps = plan_dependencies(root)
    existing_keys = {item.key for item in store.load(root) if item.key is not None}

    for dep in deps:
        key = f"dep:{dep.waiter}:{dep.target}"
        if key in existing_keys:
            continue
        title = f"{dep.waiter} waits for {dep.target}"
        store.add(
            root,
            Kind.DEPENDENCY,
            title,
            source={"type": "plan-header", "path": dep.plan_file, "line": dep.line},
            source_plan=dep.waiter,
            key=key,
            by="whyline",
        )
        existing_keys.add(key)
        result.added[Kind.DEPENDENCY] += 1

    open_deps = [
        item
        for item in store.load(root)
        if item.status == "open"
        and item.kind == Kind.DEPENDENCY
        and item.source.get("type") == "plan-header"
        and item.key
        and item.key.startswith("dep:")
    ]
    for item in open_deps:
        parts = (item.key or "").split(":", 2)
        if len(parts) != 3:
            continue
        target = parts[2]
        met, reason = _is_plan_header_dep_met(root, target)
        if met:
            store.close(
                root,
                item.id,
                outcome="Met",
                reason=reason,
                by="whyline",
            )
            result.closed[Kind.DEPENDENCY] += 1


def _collect_prd_waits(
    root: Path,
    result: CollectResult,
    *,
    now: datetime | None = None,
) -> None:
    del now
    from whyline.sdlc import docset, product

    holder = product.claim_holder(root)
    existing_keys = {item.key for item in store.load(root) if item.key is not None}

    if holder:
        for ds in docset.all_sets(root):
            if ds.slug == holder:
                continue
            if ds.prd_mode != docset.PrdMode.UPDATE.value:
                continue
            prd = ds.document("prd")
            if prd is None or prd.get("status") != docset.Status.DRAFT.value:
                continue
            key = f"dep:prd:{ds.slug}:{holder}"
            if key in existing_keys:
                continue
            store.add(
                root,
                Kind.DEPENDENCY,
                f"{ds.slug} waits for {holder}'s PRD update",
                source={"type": "docs"},
                set=ds.slug,
                key=key,
                by="whyline",
            )
            existing_keys.add(key)
            result.added[Kind.DEPENDENCY] += 1

    open_prd_waits = [
        item
        for item in store.load(root)
        if item.status == "open"
        and item.kind == Kind.DEPENDENCY
        and item.key
        and item.key.startswith("dep:prd:")
    ]
    for item in open_prd_waits:
        parts = (item.key or "").split(":", 3)
        if len(parts) != 4:
            continue
        wait_holder = parts[3]
        if holder != wait_holder:
            store.close(
                root,
                item.id,
                outcome="Met",
                reason="PRD update claim released",
                by="whyline",
            )
            result.closed[Kind.DEPENDENCY] += 1


def _resolve_docs_root(root: Path) -> Path:
    from whyline.sdlc import workspace

    try:
        return workspace.docs_root(root)
    except Exception:
        return root


def _section_bullets(text: str, target_sections: frozenset[str]) -> list[tuple[str, int, str]]:
    """Return (section_lower, lineno, bullet_text) for `- ` bullets in target `##` sections."""
    from whyline.sdlc import templates

    valid_sections = {name.strip().lower() for name in templates.sections(text)}
    wanted = valid_sections & target_sections
    if not wanted:
        return []

    found: list[tuple[str, int, str]] = []
    fence = ""
    current_section = ""
    for lineno, line in enumerate(text.splitlines(), start=1):
        fence_match = templates._FENCE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if not fence:
                fence = marker
            elif marker == fence:
                fence = ""
            continue
        if fence:
            continue
        heading_match = templates._HEADING.match(line)
        if heading_match:
            name = heading_match.group(1).strip().lower()
            current_section = name if name in wanted else ""
            continue
        if not current_section:
            continue
        if line.startswith("- "):
            bullet = line[2:].strip()
            if bullet:
                found.append((current_section, lineno, bullet))
    return found


def _latest_review_in_docs(docs: Path, ds, kind: str):
    """Read the latest fresh-eyes review for `kind` from `docs` without requiring git."""
    from whyline.sdlc import goldfish, lenses

    folder = goldfish._reviews_dir(docs, ds.slug)
    best: tuple[int, Path] | None = None
    if folder.is_dir():
        for path in folder.iterdir():
            match = _REVIEW_REPORT_RE.match(path.name)
            if match and match.group(1) == kind and path.is_file():
                number = int(match.group(2))
                if best is None or number > best[0]:
                    best = (number, path)
    if best is None:
        return None
    version, report_path = best
    try:
        lines = report_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    head = goldfish._FIRST.match(lines[0]) if lines else None
    if head is None:
        return None
    not_run = [] if head.group(4) == "none" else [n.strip() for n in head.group(4).split(",")]
    titles = {title: name for name, title in goldfish._SEVERITIES}
    findings: list[lenses.Finding] = []
    severity = ""
    for line in lines[1:]:
        if line.startswith("## "):
            severity = titles.get(line[3:].strip(), "")
            continue
        if not severity:
            continue
        suffix = goldfish._LENSES_SUFFIX.search(line)
        item = goldfish._ITEM.match(goldfish._LENSES_SUFFIX.sub("", line))
        if suffix and item:
            findings.append(
                lenses.Finding(
                    suffix.group(1), severity, item.group(1), item.group(2), item.group(3)
                )
            )
    return version, goldfish.Review(report_path, findings, not_run, head.group(5))


def _passed_manual_cases(docs: Path, slug: str) -> set[str]:
    from whyline.sdlc import docset, record

    inputs_path = docs / docset.SDLC_DIR / slug / record.INPUTS
    if not inputs_path.is_file():
        return set()
    try:
        text = inputs_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()
    passed: set[str] = set()
    for _, _, bullet in _section_bullets(text, frozenset({"test scenarios"})):
        match = _PASSED_SCENARIO_RE.match(f"- {bullet}")
        if match:
            passed.add(match.group(1))
    return passed


def _collect_docsets(
    root: Path,
    result: CollectResult,
    *,
    now: datetime | None = None,
) -> None:
    del now
    from whyline.sdlc import docset, library
    from whyline_relay import testplan

    docs = _resolve_docs_root(root)
    summaries = library.sets(docs)
    sets_by_slug: dict[str, docset.DocSet] = {}
    for summary in summaries:
        try:
            sets_by_slug[summary.slug] = docset.load(docs, summary.slug)
        except docset.DocSetError:
            continue

    existing_keys = {item.key for item in store.load(root) if item.key is not None}

    for slug, ds in sets_by_slug.items():
        default_writer = str(ds.roles.get("writer") or "whyline").strip() or "whyline"

        for doc in ds.documents:
            doc_kind = str(doc.get("kind") or "")
            doc_status = str(doc.get("status") or "")
            doc_path_rel = str(doc.get("path") or "")
            doc_writer = str(doc.get("written_by") or default_writer).strip() or "whyline"

            # 1. Approved PRD, spec or design: ## Risks and ## Assumptions
            if doc_kind in _DOC_RISK_ASSUMPTION_KINDS and doc_status == docset.Status.APPROVED.value:
                doc_path = docs / doc_path_rel
                if doc_path.is_file():
                    try:
                        text = doc_path.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        text = ""
                    for section, lineno, bullet in _section_bullets(
                        text, frozenset({"risks", "assumptions"})
                    ):
                        if bullet.lower().startswith("not applicable"):
                            continue
                        digest = hashlib.sha1(bullet.encode("utf-8")).hexdigest()
                        key = f"doc:{slug}:{doc_kind}:{section}:{digest}"
                        if key in existing_keys:
                            continue
                        item_kind = Kind.RISK if section == "risks" else Kind.ASSUMPTION
                        title = _truncate_first_line(bullet)
                        detail = bullet if len(bullet) > _MAX_TITLE_LEN else ""
                        store.add(
                            root,
                            item_kind,
                            title,
                            detail=detail,
                            source={"type": "docs", "path": doc_path_rel, "line": lineno},
                            set=slug,
                            key=key,
                            by=doc_writer,
                        )
                        existing_keys.add(key)
                        result.added[item_kind] += 1

            # 2. At approval, latest fresh-eyes review Major/Blocker findings -> risks
            if doc_status == docset.Status.APPROVED.value:
                latest = _latest_review_in_docs(docs, ds, doc_kind)
                if latest is not None:
                    version, review = latest
                    relevant = [
                        f for f in review.findings if f.severity in ("blocker", "major")
                    ]
                    review_rel = review.path.relative_to(docs).as_posix()
                    reviewer = (review.agent or "").strip() or "whyline"
                    for idx, finding in enumerate(relevant, start=1):
                        key = f"finding:{slug}:{doc_kind}:{version}:{idx}"
                        if key in existing_keys:
                            continue
                        severity = "high" if finding.severity == "blocker" else "medium"
                        raw_title = (
                            f"{finding.section}: {finding.problem}"
                            if finding.section
                            else finding.problem
                        )
                        title = _truncate_first_line(raw_title)
                        store.add(
                            root,
                            Kind.RISK,
                            title,
                            detail=finding.fix or "",
                            severity=severity,
                            source={"type": "docs", "path": review_rel},
                            set=slug,
                            key=key,
                            by=reviewer,
                        )
                        existing_keys.add(key)
                        result.added[Kind.RISK] += 1

            # 3. Build record's Known gaps -> major issues
            if doc_kind == "build-record":
                br_path = docs / doc_path_rel
                if br_path.is_file():
                    try:
                        br_text = br_path.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        br_text = ""
                    for _, lineno, bullet in _section_bullets(
                        br_text, frozenset({"known gaps"})
                    ):
                        if bullet.lower().startswith("not applicable"):
                            continue
                        req_match = _REQ_ID_RE.search(bullet)
                        if not req_match:
                            continue
                        req_id = req_match.group(1)
                        key = f"gap:{slug}:{req_id}"
                        if key in existing_keys:
                            continue
                        title = _truncate_first_line(bullet)
                        detail = bullet if len(bullet) > _MAX_TITLE_LEN else ""
                        store.add(
                            root,
                            Kind.ISSUE,
                            title,
                            detail=detail,
                            severity="major",
                            source={"type": "docs", "path": doc_path_rel, "line": lineno},
                            set=slug,
                            key=key,
                            by=doc_writer,
                        )
                        existing_keys.add(key)
                        result.added[Kind.ISSUE] += 1

            # 4a. Manual test cases in approved test plan -> actions
            if doc_kind == "plan" and doc_status == docset.Status.APPROVED.value:
                tests_path = docset.plan_file(docs, slug, tests=True)
                if tests_path is not None and tests_path.is_file():
                    try:
                        tests_text = tests_path.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        tests_text = ""
                    tests_rel = tests_path.relative_to(docs).as_posix()
                    for scenario in testplan.parse(tests_text):
                        if scenario.kind != "manual":
                            continue
                        key = f"manual:{slug}:{scenario.id}"
                        if key in existing_keys:
                            continue
                        raw_title = (
                            f"{scenario.id}: {scenario.title}"
                            if scenario.title
                            else scenario.id
                        )
                        store.add(
                            root,
                            Kind.ACTION,
                            _truncate_first_line(raw_title),
                            source={"type": "docs", "path": tests_rel},
                            set=slug,
                            key=key,
                            by="whyline",
                        )
                        existing_keys.add(key)
                        result.added[Kind.ACTION] += 1

            # 4b. Document in review -> action
            if doc_status == docset.Status.IN_REVIEW.value and ds.state not in ("stopped", "moved"):
                version = doc.get("version", 1)
                key = f"review-wait:{slug}:{doc_kind}:{version}"
                dropped = next((i for i in store.load(root) if i.key == key and i.status == "closed"
                                and i.closed_by == "whyline" and i.reason == "set stopped"), None)
                if dropped is not None:
                    store.reopen(root, dropped.id, reason="set resumed", by="whyline")
                elif key not in existing_keys:
                    store.add(
                        root,
                        Kind.ACTION,
                        f"Review the {doc_kind} for {ds.name}",
                        source={"type": "docs", "path": doc_path_rel},
                        set=slug,
                        key=key,
                        by="whyline",
                    )
                    existing_keys.add(key)
                    result.added[Kind.ACTION] += 1

        # 4c. Pull request URL and no merge -> action (closed only by user)
        if ds.pr_url and ds.state not in ("merged", "released"):
            key = f"pr:{slug}"
            if key not in existing_keys:
                manifest_rel = f"{docset.SDLC_DIR}/{slug}/{docset.MANIFEST}"
                store.add(
                    root,
                    Kind.ACTION,
                    f"Merge or close {ds.pr_url}",
                    source={"type": "docs", "path": manifest_rel, "url": ds.pr_url},
                    set=slug,
                    key=key,
                    by="whyline",
                )
                existing_keys.add(key)
                result.added[Kind.ACTION] += 1

    # Close open manual test actions and review-wait actions
    passed_cache: dict[str, set[str]] = {}
    open_actions = [
        item
        for item in store.load(root)
        if item.status == "open" and item.kind == Kind.ACTION and item.key
    ]
    for item in open_actions:
        key = item.key or ""
        if key.startswith("manual:"):
            parts = key.split(":", 2)
            if len(parts) != 3:
                continue
            slug, case_id = parts[1], parts[2]
            if slug not in passed_cache:
                passed_cache[slug] = _passed_manual_cases(docs, slug)
            if case_id in passed_cache[slug]:
                store.close(
                    root,
                    item.id,
                    outcome="Done",
                    reason="manual test passed in build inputs",
                    by="whyline",
                )
                result.closed[Kind.ACTION] += 1
        elif key.startswith("review-wait:"):
            parts = key.split(":", 3)
            if len(parts) != 4:
                continue
            slug, doc_kind, version_str = parts[1], parts[2], parts[3]
            ds = sets_by_slug.get(slug)
            if ds is None:
                continue
            if ds.state in ("stopped", "moved"):
                store.close(
                    root,
                    item.id,
                    outcome="Dropped",
                    reason="set stopped",
                    by="whyline",
                )
                result.closed[Kind.ACTION] += 1
                continue
            doc = ds.document(doc_kind)
            if (
                doc is not None
                and doc.get("status") == docset.Status.APPROVED.value
                and str(doc.get("version")) == version_str
            ):
                store.close(
                    root,
                    item.id,
                    outcome="Done",
                    reason=f"{doc_kind} v{version_str} approved",
                    by="whyline",
                )
                result.closed[Kind.ACTION] += 1


SourceFn = Callable[[Path, CollectResult], None]

_SOURCES: tuple[tuple[str, Callable[..., None]], ...] = (
    ("relay-pause", _collect_relay_pauses),
    ("review", _collect_review_issues),
    ("plan-header", _collect_plan_dependencies),
    ("prd-waits", _collect_prd_waits),
    ("docs", _collect_docsets),
)


def collect(root: Path | str, *, now: datetime | None = None) -> CollectResult:
    """Collect RAAID items from all configured sources."""
    root_path = Path(root)
    result = CollectResult()
    for name, source_fn in _SOURCES:
        try:
            source_fn(root_path, result, now=now)
        except Exception as exc:
            result.problems.append(f"{name}: {exc}")
    return result


__all__ = [
    "CollectResult",
    "Dep",
    "collect",
    "plan_dependencies",
]
