import json

import pytest

from whyline.agents import definitions as d, service, state


class Result:
    exit_code, output = 0, json.dumps({"result": "ok", "permission_denials": []})


def _write(folder, name, extra=""):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.toml").write_text(f'name="{name}"\ninstructions="x"\nrunner="claude"\n{extra}')


def test_find_prefers_exact_kind_and_reports_ambiguity(repo, home):
    _write(repo / ".whyline/agents", "both")
    _write(home / ".whyline/agents", "both", 'workdir="~"')
    with pytest.raises(service.Ambiguous):
        service.find("both", repo)
    assert service.find("personal:both", repo).kind == "personal"
    with pytest.raises(service.AgentNotFound):
        service.find("nope", repo)


def test_save_new_accepts_and_describe_reads_like_the_spec(repo, home):
    text = ('name="digest"\ninstructions="x"\nrunner="claude"\nbackup=["codex"]\n'
            'sources=["docs"]\nreport_folder="~/Reports/d"\n[trigger]\nkind="weekdays"\nat="07:00"')
    defn = d.parse(text, kind="repo", path=repo / ".whyline/agents/digest.toml", repo_root=repo)
    service.save_new(defn)
    assert state.status_of(state.connect(), defn) == "active"
    assert service.describe(defn) == (
        "Every weekday at 07:00 on this Mac, claude reads docs (read-only) and answers your "
        "instructions. If claude is out of usage or logged out, codex runs it instead. It can't "
        "change files. Results go to history, a notification, and ~/Reports/d/<date>.md."
    )


def test_run_now_reaches_needs_attention_without_notifying(repo, home, monkeypatch):
    _write(repo / ".whyline/agents", "a")
    service.accept("a", repo)
    sent = []
    monkeypatch.setattr("whyline_relay.notify.send", lambda title, message: sent.append(message))

    class Fail:
        exit_code, output = 1, "boom"

    for _ in range(3):
        service.run_now("a", repo, run_fn=lambda *a, **k: Fail())
    act = state.get(state.connect(), service.find("a", repo).agent_id)
    assert act.status == "needs_attention" and act.consecutive_failures == 3
    assert sent == []


def test_rows_run_now_history_pause(repo, home):
    _write(repo / ".whyline/agents", "a")
    service.accept("a", repo)
    rec = service.run_now("a", repo, run_fn=lambda *a, **k: Result())
    assert rec.outcome == "succeeded"
    [row] = [r for r in service.rows(repo) if getattr(r.defn, "name", "") == "a"]
    assert (row.status, row.last_outcome, row.when) == ("active", "succeeded", "on demand")
    assert service.history("a", repo)[0].run_id == rec.run_id
    service.pause("a", repo)
    assert service.rows(repo)[0].status == "paused"


def test_delete_removes_file_and_activation(repo, home):
    _write(repo / ".whyline/agents", "a")
    service.accept("a", repo)
    service.delete("a", repo)
    assert not (repo / ".whyline/agents/a.toml").exists()
    assert state.all_activations(state.connect()) == []


def test_description_in_row_and_first_in_describe_and_edit_stays_accepted(repo, home):
    _write(
        repo / ".whyline/agents",
        "a",
        'description = "Checks daily notes"\nstarters = ["What changed?"]\n',
    )
    service.accept("a", repo)
    [row] = service.rows(repo)
    assert row.description == "Checks daily notes"
    assert service.describe(row.defn).startswith("Checks daily notes\n\n")

    # Editing description and starters keeps the accepted agent active.
    _write(
        repo / ".whyline/agents",
        "a",
        'description = "Checks weekly notes"\nstarters = ["Weekly summary"]\n',
    )
    [row] = service.rows(repo)
    assert row.status == "active"
    assert row.description == "Checks weekly notes"


def test_description_and_starters_survive_checkin_and_schedule_save(repo, home):
    _write(
        repo / ".whyline/agents",
        "a",
        'description = "Watches inbox"\nstarters = ["Any urgent mail?", "Unread count"]\n',
    )
    service.accept("a", repo)

    saved_schedule = service.save_schedule("a", kind="daily", at="08:30", repo_root=repo)
    assert saved_schedule.description == "Watches inbox"
    assert saved_schedule.starters == ("Any urgent mail?", "Unread count")

    saved_checkin = service.save_checkin(
        "a", gate="page", gate_args={"url": "https://example.com", "rule": "changed"},
        every_minutes=30, repo_root=repo,
    )
    assert saved_checkin.description == "Watches inbox"
    assert saved_checkin.starters == ("Any urgent mail?", "Unread count")

    reloaded = service.find("a", repo)
    assert reloaded.description == "Watches inbox"
    assert reloaded.starters == ("Any urgent mail?", "Unread count")


def test_callee_change_needs_review(repo, home):
    folder = repo / ".whyline/agents"
    _write(folder, "helper", 'description = "Helps out"\n')
    _write(folder, "caller", 'description = "Calls helper"\n[calls]\nhelper = "allowed"\n')
    service.accept("helper", repo)
    service.accept("caller", repo)
    by_name = {r.defn.name: r for r in service.rows(repo)}
    assert by_name["caller"].status == "active"

    # Re-accepting the callee without changing its definition changes nothing for its callers.
    service.accept("helper", repo)
    by_name = {r.defn.name: r for r in service.rows(repo)}
    assert by_name["caller"].status == "active"

    # Changing the callee's definition makes the caller need review.
    (folder / "helper.toml").write_text(
        'name="helper"\ndescription="Helps out"\ninstructions="changed"\nrunner="claude"\n',
        encoding="utf-8",
    )
    by_name = {r.defn.name: r for r in service.rows(repo)}
    assert by_name["helper"].status == "needs_review"
    assert by_name["caller"].status == "needs_review"


def test_callers_of_and_refused_delete(repo, home):
    folder = repo / ".whyline/agents"
    _write(folder, "helper", 'description = "Helps out"\n')
    _write(folder, "caller", 'description = "Calls helper"\n[calls]\nhelper = "allowed"\n')
    assert service.callers_of("helper", repo) == ["caller"]
    with pytest.raises(ValueError, match="caller"):
        service.delete("helper", repo)
    assert (folder / "helper.toml").exists()

    # Once the caller is deleted, helper can be deleted too.
    service.delete("caller", repo)
    assert service.callers_of("helper", repo) == []
    service.delete("helper", repo)
    assert not (folder / "helper.toml").exists()


def test_rows_does_not_crash_on_loop_or_missing_or_broken_callee(repo, home):
    folder = repo / ".whyline/agents"
    _write(folder, "a", 'description = "A"\n[calls]\nb = "allowed"\n')
    _write(folder, "b", 'description = "B"\n[calls]\na = "allowed"\n')
    _write(folder, "c", 'description = "C"\n[calls]\nmissing = "allowed"\n')
    (folder / "bad.toml").write_text("not = [valid", encoding="utf-8")
    rows = service.rows(repo)
    assert len(rows) == 4
    assert all(isinstance(r.defn, d.Broken) for r in rows)


def test_call_refuses_not_accepted_paused_broken_and_needs_review(repo, home):
    folder = repo / ".whyline/agents"
    caller = service.Caller(agent="boss", run_id="20261005-070000-boss-1111", depth=1)

    # Not accepted
    _write(folder, "unaccepted")
    res = service.call(caller, "unaccepted", "hi", repo)
    assert not res.ok and "not accepted" in res.text.lower() and res.run_id == ""

    # Paused
    _write(folder, "paused-one")
    service.accept("paused-one", repo)
    service.pause("paused-one", repo)
    res = service.call(caller, "paused-one", "hi", repo)
    assert not res.ok and "paused" in res.text.lower() and res.run_id == ""

    # Broken
    (folder / "broken-one.toml").write_text("not = [valid", encoding="utf-8")
    res = service.call(caller, "broken-one", "hi", repo)
    assert not res.ok and "broken" in res.text.lower() and res.run_id == ""

    # Needs review (changed after accept)
    _write(folder, "changed-one")
    service.accept("changed-one", repo)
    (folder / "changed-one.toml").write_text(
        'name="changed-one"\ninstructions="changed"\nrunner="claude"\n',
        encoding="utf-8",
    )
    res = service.call(caller, "changed-one", "hi", repo)
    assert not res.ok and "needs review" in res.text.lower() and res.run_id == ""


def test_call_cuts_long_answer_and_links_records(repo, home, monkeypatch):
    from whyline.agents import records

    folder = repo / ".whyline/agents"
    _write(folder, "helper")
    service.accept("helper", repo)

    sent = []
    monkeypatch.setattr("whyline_relay.notify.send", lambda title, message: sent.append(message))
    monkeypatch.setattr("whyline.agents.deliver.after_run", lambda *a, **k: sent.append("deliver"))

    long_answer = "x" * 25_000

    class LongResult:
        exit_code = 0
        output = json.dumps({"result": long_answer, "permission_denials": []})

    caller = service.Caller(agent="boss", run_id="20261005-070000-boss-2222", depth=1)
    res = service.call(caller, "helper", "give me details", repo, run_fn=lambda *a, **k: LongResult())

    assert res.ok
    assert res.run_id
    assert res.seconds >= 0
    suffix = f"… (cut; the full answer is in run {res.run_id})"
    assert res.text.endswith(suffix)
    assert res.text[:20_000] == "x" * 20_000
    assert len(res.text) == 20_000 + len(suffix)
    assert sent == []

    linked = records.calls_of("20261005-070000-boss-2222")
    assert len(linked) == 1
    assert linked[0].run_id == res.run_id
    assert linked[0].source == "call"
    assert linked[0].called_by == {"agent": "boss", "run_id": "20261005-070000-boss-2222"}
    assert linked[0].request == "give me details"


