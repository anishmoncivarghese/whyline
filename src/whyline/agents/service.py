"""The one API the console and `whyline agents` share."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, datetime
import json
from pathlib import Path
import shutil
import tempfile
import time

from whyline.agents import after, definitions as d, records, runner, state

Caller = runner.Caller
MAX_CALL_ANSWER = 20_000


@dataclass(frozen=True)
class CallResult:
    ok: bool
    text: str
    run_id: str = ""
    seconds: float = 0.0


class AgentNotFound(LookupError):
    pass


class Ambiguous(LookupError):
    pass


DEFAULT_CHECKIN_MINUTES = 60
NO_AGENTS ="No agents yet. Create one with New in the console's Agents tab."


@dataclass
class Row:
    defn: object  # AgentDef | Broken
    status: str
    last_outcome: str
    last_run: str
    next_due: str
    when: str
    reason: str = ""
    description: str = ""


def _day(value: str) -> str:
    parsed = date.fromisoformat(value)
    return f"{parsed.day} {parsed:%b}"


def _every_words(t: d.Trigger) -> str:
    if t.every_minutes:
        return f"every {t.every_minutes} minutes"
    if t.every_hours % 24 == 0:
        days = t.every_hours // 24
        return "every day" if days == 1 else f"every {days} days"
    return f"every {t.every_hours} hours"


def _range_text(t: d.Trigger) -> str:
    if t.starts and t.ends:
        return f" from {_day(t.starts)} to {_day(t.ends)}"
    if t.starts:
        return f" from {_day(t.starts)}"
    if t.ends:
        return f" until {_day(t.ends)}"
    return ""


def when_text(t: d.Trigger) -> str:
    at = ", ".join(d.times(t))
    base = {
        "manual": "on demand",
        "daily": f"daily at {at}",
        "weekdays": f"weekdays at {at}",
        "weekly": f"{', '.join(day.capitalize() for day in t.days)} at {at}",
        "once": f"once on {_day(t.on)} at {at}" if t.on else f"once at {at}",
        "every": _every_words(t),
        "folder": f"when files appear in {t.folder}",
    }[t.kind]
    return base + _range_text(t)


def find(name: str, repo_root: Path | None) -> d.AgentDef:
    kind = None
    if ":" in name:
        kind, name = name.split(":", 1)
    matches = [a for a in d.discover(repo_root)
               if isinstance(a, d.AgentDef) and a.name == name and (kind is None or a.kind == kind)]
    if not matches:
        raise AgentNotFound(f"No agent named {name}")
    if len(matches) > 1:
        raise Ambiguous(f"Both a repo and a personal agent are named {name}: "
                        f"use repo:{name} or personal:{name}")
    return matches[0]


def rows(repo_root: Path | None) -> list[Row]:
    conn = state.connect()
    out = []
    for item in d.discover(repo_root):
        if isinstance(item, d.Broken):
            out.append(Row(item, "needs_review", "", "", "", item.error))
            continue
        status = state.check_hash(conn, item)
        act = state.get(conn, item.agent_id)
        last = records.list_runs(item.agent_id, limit=1)
        out.append(Row(item, status, last[0].outcome if last else "",
                       last[0].started[:16].replace("T", " ") if last else "",
                       (act.next_due_at[:16].replace("T", " ") if act and act.next_due_at else ""),
                       when_text(item.trigger),
                       act.paused_reason if act and status == "finished" else "",
                       item.description))
    return out


def save_new(defn: d.AgentDef) -> Path:
    path = d.save(defn)
    state.accept(state.connect(), defn)
    return path


def accept(name: str, repo_root: Path | None) -> None:
    state.accept(state.connect(), find(name, repo_root))


def checkin_defn(defn: d.AgentDef, *, gate: str, gate_args: dict | None = None,
                 every_minutes: int | None = None, active_hours: str = "",
                 silent: bool = False) -> d.AgentDef:
    """The agent with a check-in set, or a ValueError saying what is wrong (a bad gate
    argument gives the gate's own reason). Nothing is written."""
    from dataclasses import replace

    from whyline.agents import gates

    if gate not in gates.GATES:
        raise ValueError(f"{gate or '(none)'} is not a gate; choose one of {', '.join(gates.GATES)}")
    try:
        args = gates.validate(gate, dict(gate_args or {}))
    except gates.GateError as error:
        raise ValueError(str(error)) from error
    trigger = defn.trigger
    if every_minutes is None and trigger.kind == "every" and trigger.every_minutes:
        every_minutes = trigger.every_minutes
    if every_minutes is None:
        every_minutes = DEFAULT_CHECKIN_MINUTES
    low, high = d.EVERY_MINUTES_RANGE
    if (isinstance(every_minutes, bool) or not isinstance(every_minutes, int)
            or not low <= every_minutes <= high):
        raise ValueError(f"every must be a whole number of minutes from {low} to {high}")
    out = replace(
        defn,
        trigger=replace(trigger, kind="every", every_minutes=every_minutes, every_hours=0),
        gate=gate, gate_args=args, active_hours=(active_hours or "").strip(), silent=bool(silent),
    )
    # The checks a saved file gets: the hours text and the trigger.
    d.parse(d.render(out), kind=out.kind, path=out.path,
            repo_root=out.root if out.kind == "repo" else None)
    return out


def _write_changed(before: d.AgentDef, out: d.AgentDef) -> None:
    conn = state.connect()
    try:
        status = state.check_hash(conn, before)
        d.save(out)
        if status not in ("not accepted", "needs_review"):
            # It was accepted as it stood: the edit you asked for stays accepted, and a
            # paused agent stays paused.
            act = state.get(conn, out.agent_id)
            state.accept(conn, out)
            if act is not None and act.status != "active":
                state.set_status(conn, out.agent_id, act.status, act.paused_reason)
    finally:
        conn.close()


def save_checkin(name: str, *, gate: str, gate_args: dict | None = None,
                 every_minutes: int | None = None, active_hours: str = "",
                 silent: bool = False, repo_root: Path | None = None) -> d.AgentDef:
    """Validate and save an agent's check-in. The CLI and the console both come here."""
    before = find(name, repo_root)
    out = checkin_defn(before, gate=gate, gate_args=gate_args, every_minutes=every_minutes,
                       active_hours=active_hours, silent=silent)
    _write_changed(before, out)
    return out


def remove_checkin(name: str, repo_root: Path | None = None) -> d.AgentDef:
    """Drop the [checkin] table: a plain agent again. Its schedule is left as it is."""
    from dataclasses import replace

    before = find(name, repo_root)
    out = replace(before, gate="", gate_args={}, active_hours="", silent=False)
    _write_changed(before, out)
    conn = state.connect()
    try:
        state.clear_gate_state(conn, out.agent_id)
    finally:
        conn.close()
    return out


def test_gate(agent_id: str | None, gate: str, gate_args: dict, *, now: datetime | None = None,
              readers=None, run=None):
    """Run a gate now against the agent's saved seen state (if any). Nothing is saved."""
    import subprocess

    from whyline.agents import gates

    old: dict = {}
    if agent_id:
        conn = state.connect()
        try:
            old = state.get_gate_state(conn, agent_id)
        finally:
            conn.close()
    try:
        return gates.check(gate, gate_args, old, now=now or datetime.now(),
                           run=run or subprocess.run, readers=readers)
    except gates.GateError as error:
        raise ValueError(str(error)) from error


def test_checkin(name: str, repo_root: Path | None = None, **kwargs):
    defn = find(name, repo_root)
    if not defn.gate:
        raise ValueError(f"{defn.name} has no check-in")
    return test_gate(defn.agent_id, defn.gate, defn.gate_args, **kwargs)


def _validated(out: d.AgentDef) -> d.AgentDef:
    """The checks a saved file gets; raises when the definition would not load."""
    d.parse(d.render(out), kind=out.kind, path=out.path,
            repo_root=out.root if out.kind == "repo" else None)
    return out


def save_schedule(name: str, *, kind: str, at: str = "", on: str = "", days=(),
                  every_minutes: int = 0, starts: str = "", ends: str = "", max_runs: int = 0,
                  repo_root: Path | None = None) -> d.AgentDef:
    """Validate and save the [trigger] table only. The CLI and the console both come here."""
    before = find(name, repo_root)
    trigger = replace(
        before.trigger, kind=kind, at=(at or "").strip(), on=on or "", days=tuple(days or ()),
        every_minutes=every_minutes or 0, every_hours=0, starts=starts or "", ends=ends or "",
        max_runs=max_runs or 0, folder=before.trigger.folder if kind == "folder" else "")
    out = _validated(replace(before, trigger=trigger))
    _write_changed(before, out)
    return out


def save_watch(name: str, *, url: str, rule: str, text: str = "", start: str = "", end: str = "",
               stop: str = "never", value: str = "", urgent: bool = False, daily_cap: int = 24,
               repo_root: Path | None = None) -> d.AgentDef:
    """Save the page gate (through save_checkin) and the [watch] table."""
    from whyline.agents import watch as watch_rules

    before = find(name, repo_root)
    if before.kind == "repo":
        raise ValueError(f"{before.name} is a repository agent; a watch must be a personal agent")
    if rule in ("appears", "gone") and not (text or "").strip():
        raise ValueError(f"the {rule} rule needs the text to look for")
    if bool(start) != bool(end):
        raise ValueError("give both the start and the end text, or neither")
    gate_args = {"url": url, "rule": rule, "text": text, "start": start, "end": end}
    watch = watch_rules.Watch(stop=stop, value=(value or "").strip(), urgent=bool(urgent),
                              daily_cap=daily_cap)
    # Check everything before anything is written.
    _validated(checkin_defn(replace(before, watch=watch), gate="page", gate_args=gate_args))
    saved = save_checkin(name, gate="page", gate_args=gate_args, repo_root=repo_root)
    out = replace(saved, watch=watch)
    _write_changed(saved, out)
    return out


def watch_off(name: str, repo_root: Path | None = None) -> d.AgentDef:
    """Remove the [checkin] and [watch] tables and what the watch remembered: a plain agent."""
    before = find(name, repo_root)
    out = _validated(replace(before, gate="", gate_args={}, active_hours="", silent=False,
                             watch=None))
    _write_changed(before, out)
    conn = state.connect()
    try:
        state.clear_gate_state(conn, out.agent_id)
        state.clear_watch_memory(conn, out.agent_id)
    finally:
        conn.close()
    return out


@dataclass(frozen=True)
class WatchPage:
    address: str
    state: str
    reason: str
    text: str


@dataclass(frozen=True)
class WatchTest:
    pages: list[WatchPage] = field(default_factory=list)
    would_fire: bool = False
    why: str = ""
    message: str = ""


def test_watch(name: str, repo_root: Path | None = None, *, now: datetime | None = None) -> WatchTest:
    """Look at the pages now and say what a run would do. Nothing is saved, written or sent."""
    import copy

    from whyline.agents import gates, pagefetch, watch as watch_rules

    defn = find(name, repo_root)
    if defn.watch is None:
        raise ValueError(f"{defn.name} is not a watch")
    conn = state.connect()
    try:
        old = copy.deepcopy(state.get_gate_state(conn, defn.agent_id))
    finally:
        conn.close()
    try:
        with pagefetch.uncached() as seen:
            found = gates.check(defn.gate, defn.gate_args, old, now=now or datetime.now())
    except gates.GateError as error:
        raise ValueError(str(error)) from error
    kept = found.state.get("pages") or {}
    fetched = {p.url: p for p in seen}
    pages = []
    for url in defn.gate_args.get("url", "").split():
        entry = kept.get(url) or {}
        page = fetched.get(url)
        if "hash" in entry and int(entry.get("failures", 0)) == 0:
            # the gate read it: show the part between the start and end text
            pages.append(WatchPage(url, "ok", "", entry.get("text", "")[:2000]))
            continue
        # the gate counted a failure: keep its reason, never fall back to old data
        if page is not None and page.state != "ok":
            reason = page.reason
        elif page is not None:
            reason = "the start or end text isn't on the page"
        else:
            reason = "couldn't read the page"
        state_name = page.state if page is not None and page.state != "ok" else "failed"
        pages.append(WatchPage(url, state_name, reason, (page.text if page else "")[:2000]))
    fire = bool(found.items)
    bad = next((p for p in pages if p.state != "ok"), None)
    if fire:
        why = "The page matches your rule."
    elif bad is not None:
        why = f"Couldn't read {bad.address}: {bad.reason or 'unknown reason'}."
    else:
        why = "Nothing matches your rule right now."
    message = ""
    if fire:
        message = (watch_rules.own_message(defn, found) if not defn.instructions
                   else "The agent would run and write the message.")
    return WatchTest(pages=pages, would_fire=fire, why=why, message=message)


def checkin_last(defn) -> str:
    """'3 found', 'nothing' or 'held until 09:00' from the latest run; '' when none."""
    last = records.list_runs(defn.agent_id, limit=1)
    if not getattr(defn, "gate", "") or not last:
        return ""
    run = last[0]
    for item in run.deliveries or []:
        detail = str(item.get("detail", ""))
        if item.get("to") == "held" and detail.startswith("held until"):
            return detail
    if run.outcome == "nothing_new":
        return "nothing"
    try:
        text = (records.run_folder(run.run_id) / "found.md").read_text(encoding="utf-8")
    except OSError:
        return run.outcome
    count = len([line for line in text.splitlines() if line.strip()])
    return f"{count} found" if count else "nothing"


def checkin_line(defn) -> str:
    if not getattr(defn, "gate", ""):
        return ""
    return f"check-in: {defn.gate}, last: {checkin_last(defn) or 'not yet'}"


def pause(name: str, repo_root: Path | None) -> None:
    state.set_status(state.connect(), find(name, repo_root).agent_id, "paused", "paused by you")


def resume(name: str, repo_root: Path | None) -> None:
    defn = find(name, repo_root)
    conn = state.connect()
    if state.check_hash(conn, defn) == "needs_review":
        raise ValueError(f"{defn.label} changed since you accepted it: accept it first")
    state.update(conn, defn.agent_id, status="active", paused_reason="", consecutive_failures=0)


def start_again(name: str, repo_root: Path | None, *, now: datetime | None = None) -> None:
    """Make a finished agent active again. Its run count starts at zero."""
    from whyline.agents import schedule

    defn = find(name, repo_root)
    conn = state.connect()
    act = state.get(conn, defn.agent_id)
    if act is None or act.status != "finished":
        raise ValueError(f"{defn.label} is not finished")
    now = now or datetime.now().replace(microsecond=0)
    if schedule.ended(defn.trigger, now=now):
        raise ValueError("Change the date first.")
    state.update(conn, defn.agent_id, status="active", paused_reason="",
                 accepted_at=now.isoformat(timespec="seconds"), consecutive_failures=0)


def callers_of(name: str, repo_root: Path | None) -> list[str]:
    """Names of agents whose `calls` list refers to `name`."""
    try:
        target = find(name, repo_root)
    except (AgentNotFound, Ambiguous):
        return []
    found: set[str] = set()
    for item in d.discover(repo_root):
        if not isinstance(item, d.AgentDef) or not item.calls:
            continue
        scope = item.root if item.kind == "repo" else None
        for called in item.calls:
            try:
                if find(called, scope).agent_id == target.agent_id:
                    found.add(item.name)
            except (AgentNotFound, Ambiguous):
                continue
    return sorted(found)


def delete(name: str, repo_root: Path | None) -> None:
    defn = find(name, repo_root)
    callers = callers_of(f"{defn.kind}:{defn.name}", repo_root)
    if callers:
        who = ", ".join(callers)
        raise ValueError(f"{defn.name} is called by {who}; remove it from their calls first")
    defn.path.unlink(missing_ok=True)
    state.remove(state.connect(), defn.agent_id)
    from whyline.agents import deliveries

    try:
        deliveries.remove(defn.agent_id)
    except deliveries.DeliveryError:
        pass  # an unreadable file is reported where it is edited, not here


def run_now(name: str, repo_root: Path | None, *, request: str = "", progress=None, run_fn=None) -> records.RunRecord:
    defn = find(name, repo_root)
    record = runner.execute_once(defn, source="manual", progress=progress, run_fn=run_fn, request=request)
    # A manual run counts toward the streak, backoff and pause. It does not
    # notify: the person who pressed Run now is already watching the result.
    after.finish(state.connect(), defn, record, notify=False)
    return record


def call(caller: Caller, name: str, request: str, repo_root: Path | None, *, run_fn=None,
         cancel_event=None) -> CallResult:
    """Run another agent on behalf of ``caller``, without delivery or failure alerts.

    A test's call is a test too: it runs in a folder inside the caller's, where its
    approvals are found, and leaves no record or state."""
    kind = None
    bare = name
    if ":" in name:
        kind, bare = name.split(":", 1)
    items = d.discover(repo_root)
    defs = [a for a in items if isinstance(a, d.AgentDef)
            and a.name == bare and (kind is None or a.kind == kind)]
    broken = [b for b in items if isinstance(b, d.Broken)
              and b.path.stem == bare and (kind is None or b.kind == kind)]
    if broken and not defs:
        return CallResult(ok=False, text=f"{bare} is broken: {broken[0].error}")
    if not defs:
        return CallResult(ok=False, text=f"No agent named {bare}")
    if len(defs) > 1:
        return CallResult(
            ok=False,
            text=f"Both a repo and a personal agent are named {bare}: use repo:{bare} or personal:{bare}",
        )
    defn = defs[0]
    conn = state.connect()
    try:
        status = state.check_hash(conn, defn)
    finally:
        conn.close()
    if status != "active":
        reasons = {
            "not accepted": f"{defn.label} is not accepted",
            "paused": f"{defn.label} is paused",
            "needs_review": f"{defn.label} needs review",
            "needs_attention": f"{defn.label} is paused (needs attention)",
            "finished": f"{defn.label} is finished",
        }
        return CallResult(ok=False, text=reasons.get(status, f"{defn.label} is {status}"))
    started = time.monotonic()
    test_run = None
    if caller.test_folder is not None:
        test_run = Path(tempfile.mkdtemp(prefix="called-", dir=caller.test_folder))
    record = runner.execute_once(
        defn,
        source="call",
        called_by=caller,
        request=request,
        run_fn=run_fn,
        unattended=caller.unattended,
        test=test_run is not None,
        run_folder=test_run,
        cancel_event=cancel_event,
    )
    elapsed = round(time.monotonic() - started, 2)
    if record.outcome.startswith("succeeded"):
        try:
            text = (records.read_final(record.run_id) if test_run is None
                    else (test_run / "final.md").read_text(encoding="utf-8"))
        except OSError:
            text = ""
        if len(text) > MAX_CALL_ANSWER:
            text = text[:MAX_CALL_ANSWER] + f"… (cut; the full answer is in run {record.run_id})"
        return CallResult(ok=True, text=text, run_id=record.run_id, seconds=elapsed)
    return CallResult(
        ok=False,
        text=record.reason or record.outcome,
        run_id=record.run_id,
        seconds=elapsed,
    )


@dataclass(frozen=True)
class TestResult:
    answer: str = ""
    cli: str = ""
    seconds: float = 0.0
    tool_calls: list[dict] = field(default_factory=list)
    error: str = ""


def _read_tool_calls(folder: Path) -> list[dict]:
    path = folder / "tool-calls.jsonl"
    if not path.is_file():
        return []
    calls: list[dict] = []
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict):
                calls.append(item)
    except OSError:
        return []
    return calls


def test(defn: d.AgentDef, *, request: str = "", progress=None, run_fn=None,
         cancel_event=None, run_folder: Path | None = None) -> TestResult:
    """Run an unsaved or saved AgentDef in test mode: no records, no state, no delivery."""
    try:
        _validated(defn)
    except ValueError as error:
        return TestResult(error=str(error))
    owns_folder = run_folder is None
    folder = Path(tempfile.mkdtemp(prefix="whyline-test-")) if owns_folder else Path(run_folder)
    started = time.monotonic()
    try:
        record = runner.execute_once(
            defn,
            source="test",
            request=request,
            progress=progress,
            run_fn=run_fn,
            cancel_event=cancel_event,
            test=True,
            run_folder=folder,
        )
        elapsed = round(time.monotonic() - started, 2)
        final_path = folder / "final.md"
        answer = final_path.read_text(encoding="utf-8") if final_path.is_file() else ""
        tool_calls = _read_tool_calls(folder)
        error = "" if record.outcome.startswith("succeeded") else (record.reason or record.outcome)
        return TestResult(
            answer=answer,
            cli=record.cli,
            seconds=elapsed,
            tool_calls=tool_calls,
            error=error,
        )
    finally:
        if owns_folder:
            shutil.rmtree(folder, ignore_errors=True)


def history(name: str, repo_root: Path | None, n: int = 20) -> list[records.RunRecord]:
    return records.list_runs(find(name, repo_root).agent_id, limit=n)


def resend(name: str, repo_root: Path | None, run_id: str | None = None) -> list[dict]:
    from whyline.agents import deliver

    defn = find(name, repo_root)
    if run_id:
        record = records.load(run_id)
    else:
        latest = records.list_runs(defn.agent_id, limit=1)
        record = latest[0] if latest else None
    if record is None or record.agent_id != defn.agent_id:
        raise AgentNotFound(f"no run of {defn.label} to resend")
    return deliver.after_run(defn, record)


class TooSoon(RuntimeError):
    def __init__(self, next_allowed):
        super().__init__(f"Too soon: the next run is allowed at {next_allowed:%H:%M}")
        self.next_allowed = next_allowed


def trigger(name, repo_root, files=(), *, now=None, spawn=None) -> int:
    from datetime import datetime, timedelta

    if name in ("idea", "ideas", "inbox", "idea-inbox", "email"):
        from whyline.ideas import email_in, store

        conn = store.connect()
        try:
            for f in files or []:
                email_in.handle(conn, Path(f))
        finally:
            conn.close()
        return 0

    from whyline.agents import capabilities, folders, tick

    now = now or datetime.now().replace(microsecond=0)
    defn = find(name, repo_root)
    conn = state.connect()
    status = state.check_hash(conn, defn)
    if status != "active":
        raise ValueError(f"{defn.label} is {status.replace('_', ' ')}; it can't be triggered")
    if not any(capabilities.can_run_unattended(c) for c in (defn.runner, *defn.backup)):
        raise ValueError(f"{defn.label} has no CLI cleared for unattended runs")
    act = state.get(conn, defn.agent_id)
    if act.last_run_at:
        allowed = datetime.fromisoformat(act.last_run_at) + timedelta(minutes=defn.trigger.min_gap_minutes)
        if now < allowed:
            raise TooSoon(allowed)
    target = folders.payload_dir(defn.name, now)
    folders.copy_into(target, files)
    occurrence = state.claim(conn, defn.agent_id, now.isoformat(), "trigger", str(target))
    if occurrence is None:
        raise TooSoon(now + timedelta(seconds=1))
    state.set_occurrence(conn, occurrence, status="running")
    (spawn or tick._spawn)(occurrence)
    return occurrence


def describe(defn: d.AgentDef) -> str:
    t = defn.trigger
    when = {
        "manual": "When you run it",
        "daily": f"Every day at {t.at} on this Mac",
        "weekdays": f"Every weekday at {t.at} on this Mac",
        "every": f"Every {t.every_hours} hours on this Mac",
        "folder": f"When files appear in {t.folder} on this Mac",
    }[t.kind]
    reads = " and ".join(defn.sources) if defn.sources else "your instructions only"
    text = f"{when}, {defn.runner} reads {reads} (read-only) and answers your instructions."
    if defn.backup:
        text += (f" If {defn.runner} is out of usage or logged out, "
                 f"{' then '.join(defn.backup)} runs it instead.")
    text += " It can't change files. Results go to history, a notification"
    text += f", and {defn.report_folder}/<date>.md." if defn.report_folder else "."
    if defn.description:
        return f"{defn.description}\n\n{text}"
    return text


_SCHEDULED = ("daily", "weekdays", "weekly", "once", "every", "folder")
_WONT_RUN = {
    "paused": "you resume it",
    "needs_review": "you accept its changes",
    "needs_attention": "you resume it after checking its failures",
    "not accepted": "you accept it",
}


def _schedule_words(t: d.Trigger) -> str:
    at = ", ".join(d.times(t))
    words = {
        "daily": f"every day at {at}",
        "weekdays": f"every weekday at {at}",
        "weekly": f"{', '.join(day.capitalize() for day in t.days)} at {at}",
        "once": f"once on {_day(t.on)} at {at}" if t.on else f"once at {at}",
        "every": _every_words(t),
        "folder": f"when files appear in {t.folder}",
    }[t.kind]
    return words + _range_text(t)


def scheduler_summary(found: list[Row], *, on: bool, now: datetime | None = None) -> str:
    """What turning the scheduler on or off means for this Mac's agents.
    Shared by the console's Scheduler button and `whyline agents scheduler`."""
    from whyline.agents import schedule

    if not on:
        return ("Scheduler off. Scheduled and folder agents won't run until you turn it back "
                "on. Run now still works.")
    now = now or datetime.now()
    agents = [row for row in found if isinstance(row.defn, d.AgentDef)]
    scheduled = [row for row in agents if row.defn.trigger.kind in _SCHEDULED]
    manual = [row for row in agents if row.defn.trigger.kind == "manual"]
    if not scheduled:
        return ("Scheduler on, but no agent has a schedule yet. Set When in an agent's Edit "
                "to schedule it.")
    lines = ["Scheduler on. whyline checks for due agents every 2 minutes, even when the "
             "console is closed.", f"Scheduled agents ({len(scheduled)}):"]
    for row in scheduled:
        defn = row.defn
        if row.status == "finished":
            tail = f"finished: {row.reason}"
        elif row.status in _WONT_RUN:
            tail = f"won't run until {_WONT_RUN[row.status]}"
        elif defn.trigger.kind == "folder":
            tail = "watching the folder"
        else:
            due = schedule.next_due(defn.trigger, now=now)
            tail = f"next: {due:%a %d %b, %H:%M}" if due else "next: —"
        lines.append(f"• {defn.label} — {_schedule_words(defn.trigger)} · {tail}")
    if manual:
        lines.append(f"Manual agents ({len(manual)}) run only when you start them.")
    lines.append("Runs need this Mac on and you logged in. If it's asleep or off at a scheduled "
                 "time, that agent runs once when it wakes or you log in.")
    return "\n".join(lines)
