from pathlib import Path

import pytest

from whyline.agents import definitions as d

REPO_TOML = '''
name = "research-digest"
instructions = """Summarise what changed."""
runner = "claude"
backup = ["codex"]
sources = ["docs/notes.md"]
report_folder = "~/Reports/digest"
[trigger]
kind = "weekdays"
at = "07:00"
'''


def test_parse_a_repo_agent(repo):
    path = repo / ".whyline/agents/research-digest.toml"
    a = d.parse(REPO_TOML, kind="repo", path=path, repo_root=repo)
    assert (a.name, a.runner, a.backup) == ("research-digest", "claude", ("codex",))
    assert a.trigger == d.Trigger(kind="weekdays", at="07:00")
    assert a.root == repo and a.agent_id == f"repo:{repo.resolve()}:research-digest"
    assert a.label == "research-digest (repo)"


@pytest.mark.parametrize("bad, message", [
    ('name = "Bad Name"\ninstructions="x"\nrunner="claude"', "name"),
    ('name = "ok"\ninstructions=""\nrunner="claude"', "instructions"),
    ('name = "ok"\ninstructions="x"\nrunner="gpt"', "runner"),
    ('name = "ok"\ninstructions="x"\nrunner="claude"\nbackup=["claude"]', "backup"),
    ('name = "ok"\ninstructions="x"\nrunner="claude"\n[trigger]\nkind="daily"\nat="7am"', "at"),
    ('name = "ok"\ninstructions="x"\nrunner="claude"\n[trigger]\nkind="every"\nevery_hours=0', "every_hours"),
    ('name = "ok"\ninstructions="x"\nrunner="claude"\n[trigger]\nkind="folder"', "folder"),
    ('name = "ok"\ninstructions="x"\nrunner="claude"\nsources=["../outside.txt"]', "outside the repository"),
])
def test_invalid_definitions_say_what_is_wrong(repo, bad, message):
    with pytest.raises(d.DefinitionError, match=message):
        d.parse(bad, kind="repo", path=repo / ".whyline/agents/ok.toml", repo_root=repo)


@pytest.mark.parametrize("value", ['"daily"', "1", "0", "false", "true", "[]", '["daily"]', "1.5"])
def test_a_trigger_that_is_not_a_table_is_rejected(repo, value):
    text = f'name = "ok"\ninstructions = "x"\nrunner = "claude"\ntrigger = {value}\n'
    with pytest.raises(d.DefinitionError, match="trigger must be a table"):
        d.parse(text, kind="repo", path=repo / ".whyline/agents/ok.toml", repo_root=repo)


def test_a_trigger_array_of_tables_is_rejected(repo):
    text = 'name = "ok"\ninstructions = "x"\nrunner = "claude"\n[[trigger]]\nkind = "daily"\n'
    with pytest.raises(d.DefinitionError, match="trigger must be a table"):
        d.parse(text, kind="repo", path=repo / ".whyline/agents/ok.toml", repo_root=repo)


def test_omitted_or_empty_trigger_stays_manual(repo):
    base = 'name = "ok"\ninstructions = "x"\nrunner = "claude"\n'
    path = repo / ".whyline/agents/ok.toml"
    for text in (base, base + "trigger = {}\n", base + "[trigger]\n"):
        assert d.parse(text, kind="repo", path=path, repo_root=repo).trigger == d.Trigger()


def test_personal_agents_need_a_workdir(home):
    text = 'name = "p"\ninstructions="x"\nrunner="codex"'
    with pytest.raises(d.DefinitionError, match="workdir"):
        d.parse(text, kind="personal", path=home / ".whyline/agents/p.toml")
    a = d.parse(text + '\nworkdir = "~/work"', kind="personal", path=home / ".whyline/agents/p.toml")
    assert a.root == home / "work" and a.agent_id == "personal:p"


def test_render_round_trips_and_save_writes_the_file(repo):
    a = d.parse(REPO_TOML, kind="repo", path=repo / ".whyline/agents/research-digest.toml", repo_root=repo)
    text = d.render(a)
    assert d.parse(text, kind="repo", path=a.path, repo_root=repo) == a
    assert d.save(a) == a.path and a.path.read_text(encoding="utf-8") == text


def test_hash_ignores_formatting_but_not_content():
    a = 'name = "x"\ninstructions = "y"\nrunner = "claude"\n'
    b = 'runner="claude"\n\nname="x"\ninstructions="y"'
    assert d.definition_hash(a) == d.definition_hash(b)
    assert d.definition_hash(a) != d.definition_hash(a.replace('"y"', '"z"'))


_SKILL_AGENT = 'name = "x"\ninstructions = "y"\nrunner = "claude"\nskills = ["whyline:pdf"]\n'


def _skill_folder(tmp_path, monkeypatch, text="v1"):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    folder = tmp_path / ".whyline/skills/pdf"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(text)
    return folder


def test_changed_installed_skill_needs_accepting(tmp_path, monkeypatch):
    folder = _skill_folder(tmp_path, monkeypatch)
    plain = d.definition_hash(_SKILL_AGENT)
    (folder / "source.toml").write_text('source = "anthropic"\n')
    with_source = d.definition_hash(_SKILL_AGENT)
    assert with_source != plain
    (folder / "SKILL.md").write_text("v2")
    assert d.definition_hash(_SKILL_AGENT) != with_source


def test_skill_with_no_source_keeps_the_hash(tmp_path, monkeypatch):
    folder = _skill_folder(tmp_path, monkeypatch)
    before = d.definition_hash(_SKILL_AGENT)
    (folder / "SKILL.md").write_text("v2")
    assert d.definition_hash(_SKILL_AGENT) == before


def test_resolve_sources(repo, home):
    a = d.parse(REPO_TOML, kind="repo", path=repo / ".whyline/agents/r.toml", repo_root=repo)
    assert d.resolve_sources(a) == [repo / "docs/notes.md"]


def test_discover_lists_repo_then_personal_and_reports_broken_files(repo, home):
    (repo / ".whyline/agents").mkdir(parents=True)
    (repo / ".whyline/agents/b.toml").write_text('name="b"\ninstructions="x"\nrunner="claude"')
    (repo / ".whyline/agents/a.toml").write_text("not = [valid")
    personal = home / ".whyline/agents"
    personal.mkdir(parents=True)
    (personal / "p.toml").write_text('name="p"\ninstructions="x"\nrunner="codex"\nworkdir="~"')
    found = d.discover(repo)
    assert [type(x).__name__ for x in found] == ["Broken", "AgentDef", "AgentDef"]
    assert [getattr(x, "name", None) for x in found[1:]] == ["b", "p"]
    assert found[0].path.name == "a.toml"


def test_discover_sorts_each_scope_by_agent_name_not_filename(repo, home):
    repo_dir = repo / ".whyline/agents"
    repo_dir.mkdir(parents=True)
    # Filenames sort a, m, z. Declared names sort alpha, mu, and the broken
    # file's filename sits between the two valid filenames.
    (repo_dir / "z-file.toml").write_text(
        'name="alpha"\ninstructions="x"\nrunner="claude"')
    (repo_dir / "a-file.toml").write_text(
        'name="mu"\ninstructions="x"\nrunner="claude"')
    (repo_dir / "m-file.toml").write_text("not = [valid")
    personal = home / ".whyline/agents"
    personal.mkdir(parents=True)
    (personal / "z.toml").write_text(
        'name="ann"\ninstructions="x"\nrunner="codex"\nworkdir="~"')
    (personal / "a.toml").write_text(
        'name="zoe"\ninstructions="x"\nrunner="codex"\nworkdir="~"')
    found = d.discover(repo)
    assert [(type(x).__name__, getattr(x, "name", x.path.name)) for x in found] == [
        ("Broken", "m-file.toml"),
        ("AgentDef", "alpha"),
        ("AgentDef", "mu"),
        ("AgentDef", "ann"),
        ("AgentDef", "zoe"),
    ]


def test_discover_reports_a_non_table_trigger_as_broken(repo, home):
    folder = repo / ".whyline/agents"
    folder.mkdir(parents=True)
    (folder / "a.toml").write_text(
        'name="a"\ninstructions="x"\nrunner="claude"\ntrigger = "daily"\n')
    (folder / "b.toml").write_text(
        'name="b"\ninstructions="x"\nrunner="claude"\ntrigger = 1\n')
    (folder / "c.toml").write_text(
        'name="c"\ninstructions="x"\nrunner="claude"\ntrigger = false\n')
    (folder / "d.toml").write_text(
        'name="d"\ninstructions="x"\nrunner="claude"\ntrigger = []\n')
    (folder / "e.toml").write_text('name="e"\ninstructions="x"\nrunner="claude"\n')
    found = d.discover(repo)
    assert [type(x).__name__ for x in found] == [
        "Broken", "Broken", "Broken", "Broken", "AgentDef"]
    assert [x.error for x in found[:4]] == ["trigger must be a table"] * 4
    assert found[4].name == "e"


def test_load_enforces_timeout_minutes_between_1_and_240(repo):
    path = repo / ".whyline/agents/ok.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    base = 'name = "ok"\ninstructions = "x"\nrunner = "claude"\n'
    for bad in (0, -1, 241):
        path.write_text(f"{base}timeout_minutes = {bad}\n", encoding="utf-8")
        with pytest.raises(
            d.DefinitionError,
            match=r"^timeout_minutes must be between 1 and 240$",
        ):
            d.load(path, kind="repo", repo_root=repo)
    for valid in (1, 240):
        path.write_text(f"{base}timeout_minutes = {valid}\n", encoding="utf-8")
        loaded = d.load(path, kind="repo", repo_root=repo)
        assert loaded.timeout_minutes == valid



def test_before_accepts_only_built_in_names_and_round_trips(repo):
    base = 'name = "ok"\ninstructions="x"\nrunner="claude"\n'
    path = repo / ".whyline/agents/ok.toml"
    with pytest.raises(d.DefinitionError, match="before"):
        d.parse(base + 'before = "rm -rf /"', kind="repo", path=path, repo_root=repo)
    assert d.parse(base, kind="repo", path=path, repo_root=repo).before == ""
    a = d.parse(base + 'before = "brief-collect"', kind="repo", path=path, repo_root=repo)
    assert a.before == "brief-collect"
    assert d.parse(d.render(a), kind="repo", path=path, repo_root=repo) == a


def test_unknown_before_step_is_refused_at_parse(repo):
    base = 'name = "ok"\ninstructions="x"\nrunner="claude"\n'
    path = repo / ".whyline/agents/ok.toml"
    for bad in ("nope", "echo hi", "brief-collect "):
        with pytest.raises(d.DefinitionError, match="before"):
            d.parse(base + f'before = "{bad}"', kind="repo", path=path, repo_root=repo)


def test_old_agent_hash_is_unchanged():
    assert d.definition_hash(REPO_TOML) == (
        "bf7e44911e0be0e93bc5b2714ffe870058615d936e14877ae5f318576d48bce1"
    )


def test_description_and_starters_round_trip_and_omit_when_unset(repo):
    path = repo / ".whyline/agents/research-digest.toml"
    plain = d.parse(REPO_TOML, kind="repo", path=path, repo_root=repo)
    assert plain.description == "" and plain.starters == ()
    rendered_plain = d.render(plain)
    assert "description" not in rendered_plain
    assert "starters" not in rendered_plain

    extra = (
        f'description = "{"a" * 200}"\n'
        f'starters = ["{"b" * 120}", "Check inbox", "Summarise notes", "Draft update"]\n'
    )
    a = d.parse(extra + REPO_TOML, kind="repo", path=path, repo_root=repo)
    assert a.description == "a" * 200
    assert a.starters == ("b" * 120, "Check inbox", "Summarise notes", "Draft update")
    rendered = d.render(a)
    assert "description = " in rendered and "starters = " in rendered
    assert d.parse(rendered, kind="repo", path=path, repo_root=repo) == a


@pytest.mark.parametrize("extra, message", [
    (f'description = "{"a" * 201}"\n', "at most 200"),
    ('description = """line one\nline two"""\n', "one line"),
    ('description = "line one\\rline two"\n', "one line"),
    ('starters = ["1", "2", "3", "4", "5"]\n', "at most 4"),
    (f'starters = ["{"b" * 121}"]\n', "at most 120"),
    ('starters = ["""first\nsecond"""]\n', "one line"),
    ('starters = ["first\\rsecond"]\n', "one line"),
])
def test_description_and_starters_limits_make_agent_broken(repo, home, extra, message):
    folder = repo / ".whyline/agents"
    folder.mkdir(parents=True, exist_ok=True)
    text = f'name = "ok"\ninstructions = "x"\nrunner = "claude"\n{extra}'
    (folder / "ok.toml").write_text(text, encoding="utf-8")
    [found] = d.discover(repo)
    assert isinstance(found, d.Broken)
    assert message in found.error


def test_editing_description_or_starters_keeps_definition_hash():
    base = d.definition_hash(REPO_TOML)
    with_desc = d.definition_hash('description = "Daily summary"\n' + REPO_TOML)
    with_both = d.definition_hash(
        'description = "Updated summary"\nstarters = ["Run now", "Last week"]\n' + REPO_TOML
    )
    assert with_desc == base
    assert with_both == base


def _write_agent(folder: Path, name: str, *, desc: str = "Helper agent",
                 extra: str = "") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    desc_line = f'description = "{desc}"\n' if desc else ""
    path = folder / f"{name}.toml"
    path.write_text(
        f'name = "{name}"\n{desc_line}instructions = "x"\nrunner = "claude"\n{extra}',
        encoding="utf-8",
    )
    return path


def test_calls_round_trip_and_omit_when_unset(repo, home):
    folder = repo / ".whyline/agents"
    _write_agent(folder, "helper")
    plain = d.parse(REPO_TOML, kind="repo", path=folder / "research-digest.toml", repo_root=repo)
    assert plain.calls == {}
    assert "[calls]" not in d.render(plain)

    with_calls = d.parse(
        REPO_TOML + '\n[calls]\nhelper = "allowed"\n',
        kind="repo",
        path=folder / "research-digest.toml",
        repo_root=repo,
    )
    assert with_calls.calls == {"helper": "allowed"}
    rendered = d.render(with_calls)
    assert "[calls]" in rendered and '"helper" = "allowed"' in rendered
    assert d.parse(rendered, kind="repo", path=with_calls.path, repo_root=repo) == with_calls


def test_calls_validation_errors(repo, home):
    repo_dir = repo / ".whyline/agents"
    personal_dir = home / ".whyline/agents"
    _write_agent(repo_dir, "helper")
    _write_agent(repo_dir, "no-desc", desc="")

    base = 'name = "caller"\ninstructions = "x"\nrunner = "claude"\n'
    caller_path = repo_dir / "caller.toml"

    with pytest.raises(d.DefinitionError, match="unknown agent ghost"):
        d.parse(base + '[calls]\nghost = "allowed"\n', kind="repo", path=caller_path, repo_root=repo)

    with pytest.raises(d.DefinitionError, match="allowed or ask"):
        d.parse(base + '[calls]\nhelper = "always"\n', kind="repo", path=caller_path, repo_root=repo)

    with pytest.raises(d.DefinitionError, match="cannot call itself"):
        d.parse(base + '[calls]\ncaller = "allowed"\n', kind="repo", path=caller_path, repo_root=repo)

    with pytest.raises(d.DefinitionError, match="no-desc needs a description before it can be called"):
        d.parse(base + '[calls]\nno-desc = "ask"\n', kind="repo", path=caller_path, repo_root=repo)

    # A personal agent cannot see a repo agent.
    personal_base = 'name = "p"\ninstructions = "x"\nrunner = "claude"\nworkdir = "~"\n'
    with pytest.raises(d.DefinitionError, match="unknown agent helper"):
        d.parse(personal_base + '[calls]\nhelper = "allowed"\n',
                kind="personal", path=personal_dir / "p.toml")


def test_calls_cap_of_8(repo, home):
    folder = repo / ".whyline/agents"
    for i in range(9):
        _write_agent(folder, f"h{i}")
    base = 'name = "caller"\ninstructions = "x"\nrunner = "claude"\n[calls]\n'
    eight = base + "".join(f'h{i} = "allowed"\n' for i in range(8))
    parsed = d.parse(eight, kind="repo", path=folder / "caller.toml", repo_root=repo)
    assert len(parsed.calls) == 8

    nine = base + "".join(f'h{i} = "allowed"\n' for i in range(9))
    with pytest.raises(d.DefinitionError, match="at most 8"):
        d.parse(nine, kind="repo", path=folder / "caller.toml", repo_root=repo)


def test_loops_are_refused(repo, home):
    folder = repo / ".whyline/agents"
    _write_agent(folder, "a", extra='[calls]\nb = "allowed"\n')
    _write_agent(folder, "b", extra='[calls]\na = "allowed"\n')
    found = d.discover(repo)
    assert all(isinstance(item, d.Broken) for item in found)
    errors = {item.path.name: item.error for item in found}
    assert errors["a.toml"] == "a calls b, which calls a"
    assert errors["b.toml"] == "b calls a, which calls b"

    # Three-way loop a -> b -> c -> a
    _write_agent(folder, "b", extra='[calls]\nc = "allowed"\n')
    _write_agent(folder, "c", extra='[calls]\na = "allowed"\n')
    found3 = d.discover(repo)
    assert all(isinstance(item, d.Broken) for item in found3)
    errors3 = {item.path.name: item.error for item in found3}
    assert errors3["a.toml"] == "a calls b, which calls c, which calls a"


def test_definition_hash_is_safe_on_loops_and_missing_or_broken_callees(repo, home):
    folder = repo / ".whyline/agents"
    # Hand-written loop on disk must not recurse forever.
    a_path = _write_agent(folder, "a", extra='[calls]\nb = "allowed"\n')
    _write_agent(folder, "b", extra='[calls]\na = "allowed"\n')
    h_loop = d.definition_hash(a_path.read_text(encoding="utf-8"), repo_root=repo)
    assert isinstance(h_loop, str) and len(h_loop) == 64

    # Missing callee file must not crash.
    missing_path = _write_agent(folder, "c", extra='[calls]\nghost = "allowed"\n')
    h_missing = d.definition_hash(missing_path.read_text(encoding="utf-8"), repo_root=repo)
    assert isinstance(h_missing, str) and len(h_missing) == 64

    # Broken (invalid TOML) callee file must not crash.
    (folder / "broken.toml").write_text("not = [valid", encoding="utf-8")
    uses_broken = _write_agent(folder, "d", extra='[calls]\nbroken = "allowed"\n')
    h_broken = d.definition_hash(uses_broken.read_text(encoding="utf-8"), repo_root=repo)
    assert isinstance(h_broken, str) and len(h_broken) == 64


def test_calls_register_with_tools_users(repo, home, monkeypatch):
    from whyline.tools import users

    folder = repo / ".whyline/agents"
    _write_agent(folder, "helper")
    _write_agent(folder, "caller", extra='[calls]\nhelper = "allowed"\n')
    monkeypatch.chdir(repo)
    assert users.of("agent", "helper") == ["agent caller"]


