import io
import json

from whyline.connector.agents import AgentStatus, UnknownAgent
from whyline.connector.jobs import Job, TooManyRunning, UnknownJob
from whyline.connector.settings import WAIT_SECONDS, UnknownProject
from whyline.connector import serve
from whyline.tools.mcp import PROTOCOL_VERSION


STILL_WORKING = (
    "If the result says still working, call get_answer with its job id later."
)
READ_ONLY = "The agents only read and change nothing."


def _job(**fields) -> Job:
    data = dict(
        id="aabbccddeeff",
        agent="codex",
        project="alpha",
        folder="",
        question="What does this project do?",
        started_at="2026-12-20T00:00:00+00:00",
        pid=1,
        state="done",
        answer="it tracks decisions",
        seconds=3,
    )
    data.update(fields)
    return Job(**data)


def _handle(message, **options):
    return serve.Server(**options).handle(message)


def _call(name, arguments=None, ident=2):
    return {
        "jsonrpc": "2.0",
        "id": ident,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}},
    }


def _text(result):
    return [item["text"] for item in result["content"]]


def test_initialize():
    reply = _handle(
        {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {"protocolVersion": PROTOCOL_VERSION},
        }
    )
    assert reply["jsonrpc"] == "2.0"
    assert reply["id"] == 0
    assert reply["result"]["protocolVersion"] == PROTOCOL_VERSION
    assert reply["result"]["serverInfo"]["name"] == "whyline"
    assert reply["result"]["capabilities"]["tools"] == {}


def test_initialized_notification_has_no_reply():
    assert (
        _handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    )


def test_tools_list_names_and_schemas():
    tools = _handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"][
        "tools"
    ]
    names = [t["name"] for t in tools]
    assert names == [
        "list_agents",
        "list_projects",
        "ask_agent",
        "ask_agents",
        "get_answer",
    ]
    by_name = {t["name"]: t for t in tools}
    for tool in tools:
        assert READ_ONLY in tool["description"]
        assert tool["inputSchema"]["type"] == "object"
    assert STILL_WORKING in by_name["ask_agent"]["description"]
    assert STILL_WORKING in by_name["ask_agents"]["description"]
    assert STILL_WORKING in by_name["get_answer"]["description"]
    assert "idea repos" in by_name["list_projects"]["description"]

    agents = by_name["list_agents"]["inputSchema"]
    assert not agents.get("required")
    assert not agents.get("properties")

    projects = by_name["list_projects"]["inputSchema"]
    assert not projects.get("required")
    assert not projects.get("properties")

    ask = by_name["ask_agent"]["inputSchema"]
    assert ask["properties"]["agent"] == {"type": "string"}
    assert ask["properties"]["question"] == {"type": "string"}
    assert ask["properties"]["project"] == {"type": "string"}
    assert set(ask["required"]) == {"agent", "question"}

    many = by_name["ask_agents"]["inputSchema"]
    assert many["properties"]["agents"] == {
        "type": "array",
        "items": {"type": "string"},
        "minItems": 1,
        "maxItems": 4,
    }
    assert many["properties"]["question"] == {"type": "string"}
    assert many["properties"]["project"] == {"type": "string"}
    assert set(many["required"]) == {"agents", "question"}

    answer = by_name["get_answer"]["inputSchema"]
    assert answer["properties"]["job_id"] == {"type": "string"}
    assert answer["required"] == ["job_id"]


def test_list_agents():
    rows = [
        AgentStatus("claude", True, ""),
        AgentStatus("codex", False, "not installed"),
        AgentStatus("grok", False, "turned off in whyline"),
        AgentStatus("antigravity", True, ""),
    ]
    result = _handle(_call("list_agents"), readiness=lambda: rows)["result"]
    assert result["isError"] is False
    assert _text(result) == [
        "claude · ready\n"
        "codex · not installed\n"
        "grok · turned off in whyline\n"
        "antigravity · ready"
    ]


def test_list_projects(tmp_path):
    alpha = tmp_path / "alpha"
    beta = tmp_path / "beta"
    result = _handle(
        _call("list_projects"),
        projects=lambda: {"beta": beta, "alpha": alpha},
    )["result"]
    assert result["isError"] is False
    assert _text(result) == [f"alpha · {alpha}\nbeta · {beta}"]


def test_list_projects_empty():
    result = _handle(_call("list_projects"), projects=lambda: {})["result"]
    assert result["isError"] is False
    assert _text(result) == [
        "none yet; add one with whyline idea repos add <name> <path>"
    ]


def test_ask_agent_done():
    job = _job(state="done", seconds=3, answer="it tracks decisions")
    started = []

    def start(agent, question, project, **kw):
        started.append((agent, question, project))
        return job

    def wait(ids, seconds, **kw):
        wait.calls.append((list(ids), seconds))
        return [job]

    wait.calls = []
    result = _handle(
        _call(
            "ask_agent",
            {"agent": "codex", "question": "What does this project do?", "project": "alpha"},
        ),
        start=start,
        wait=wait,
    )["result"]
    assert started == [("codex", "What does this project do?", "alpha")]
    assert wait.calls == [([job.id], WAIT_SECONDS)]
    assert result["isError"] is False
    assert _text(result) == [
        "codex · alpha · 3s\n\nit tracks decisions"
    ]


def test_ask_agent_still_working():
    job = _job(id="112233445566", state="running", seconds=50, answer="", project="")

    def start(agent, question, project, **kw):
        return job

    result = _handle(
        _call("ask_agent", {"agent": "codex", "question": "hello"}),
        start=start,
        wait=lambda ids, seconds, **kw: [job],
    )["result"]
    assert result["isError"] is False
    assert _text(result) == [
        "codex · still working (50s) · job_id 112233445566"
    ]


def test_ask_agent_failed():
    job = _job(
        state="failed",
        seconds=4,
        project="",
        answer="codex could not answer: quota exceeded",
    )
    result = _handle(
        _call("ask_agent", {"agent": "codex", "question": "hello"}),
        start=lambda *a, **k: job,
        wait=lambda ids, seconds, **kw: [job],
    )["result"]
    assert result["isError"] is False
    assert _text(result) == [
        "codex · no project · 4s\n\ncodex could not answer: quota exceeded"
    ]


def test_ask_agent_stopped():
    job = _job(
        state="stopped",
        seconds=12,
        project="alpha",
        answer="stopped: no answer in 10 minutes",
    )
    result = _handle(
        _call("ask_agent", {"agent": "codex", "question": "hello", "project": "alpha"}),
        start=lambda *a, **k: job,
        wait=lambda ids, seconds, **kw: [job],
    )["result"]
    assert result["isError"] is False
    assert _text(result) == [
        "codex · alpha · 12s\n\nstopped: no answer in 10 minutes"
    ]


def test_ask_agents_one_block_per_job():
    done = _job(id="aaaaaaaaaaaa", agent="codex", state="done", seconds=2, answer="four")
    running = _job(
        id="bbbbbbbbbbbb",
        agent="grok",
        state="running",
        seconds=50,
        answer="",
        project="alpha",
    )
    failed = _job(
        id="cccccccccccc",
        agent="claude",
        state="failed",
        seconds=1,
        answer="claude could not answer: not signed in",
        project="alpha",
    )
    started = []

    def start(agent, question, project, **kw):
        started.append(agent)
        return {"codex": done, "grok": running, "claude": failed}[agent]

    def wait(ids, seconds, **kw):
        wait.calls.append((list(ids), seconds))
        return [done, running, failed]

    wait.calls = []
    result = _handle(
        _call(
            "ask_agents",
            {
                "agents": ["codex", "grok", "claude"],
                "question": "What is 2+2?",
                "project": "alpha",
            },
        ),
        start=start,
        wait=wait,
    )["result"]
    assert started == ["codex", "grok", "claude"]
    assert wait.calls == [
        (["aaaaaaaaaaaa", "bbbbbbbbbbbb", "cccccccccccc"], WAIT_SECONDS)
    ]
    assert result["isError"] is False
    assert _text(result) == [
        "codex · alpha · 2s\n\nfour",
        "grok · still working (50s) · job_id bbbbbbbbbbbb",
        "claude · alpha · 1s\n\nclaude could not answer: not signed in",
    ]


def test_get_answer_done():
    job = _job(id="dddddddddddd", state="done", seconds=8, answer="yes")
    result = _handle(
        _call("get_answer", {"job_id": job.id}),
        get=lambda job_id, **kw: job,
    )["result"]
    assert result["isError"] is False
    assert _text(result) == ["codex · alpha · 8s\n\nyes"]


def test_get_answer_still_working():
    job = _job(id="eeeeeeeeeeee", state="running", seconds=20, answer="")
    result = _handle(
        _call("get_answer", {"job_id": job.id}),
        get=lambda job_id, **kw: job,
    )["result"]
    assert _text(result) == ["codex · still working (20s) · job_id eeeeeeeeeeee"]


def test_get_answer_failed():
    job = _job(
        id="ffffffffffff",
        state="failed",
        seconds=5,
        answer="codex could not answer: missing program",
    )
    result = _handle(
        _call("get_answer", {"job_id": job.id}),
        get=lambda job_id, **kw: job,
    )["result"]
    assert result["isError"] is False
    assert _text(result) == [
        "codex · alpha · 5s\n\ncodex could not answer: missing program"
    ]


def test_refusal_is_tool_error_not_protocol_error():
    def start(agent, question, project, **kw):
        raise TooManyRunning(
            "3 questions are already running; collect them with get_answer first"
        )

    reply = _handle(
        _call("ask_agent", {"agent": "codex", "question": "q"}),
        start=start,
        wait=lambda *a, **k: [],
    )
    assert "error" not in reply
    result = reply["result"]
    assert result["isError"] is True
    assert _text(result) == [
        "3 questions are already running; collect them with get_answer first"
    ]


def test_unknown_agent_refusal_is_error():
    def start(agent, question, project, **kw):
        raise UnknownAgent(
            "Unknown agent cursor; ask one of: claude, codex, grok, antigravity"
        )

    result = _handle(
        _call("ask_agent", {"agent": "cursor", "question": "q"}),
        start=start,
        wait=lambda *a, **k: [],
    )["result"]
    assert result["isError"] is True
    assert "Unknown agent cursor" in result["content"][0]["text"]


def test_unknown_project_refusal_is_error():
    def start(agent, question, project, **kw):
        raise UnknownProject(
            "Unknown project gamma. Name a project, not a path. Projects: alpha"
        )

    result = _handle(
        _call("ask_agent", {"agent": "codex", "question": "q", "project": "gamma"}),
        start=start,
        wait=lambda *a, **k: [],
    )["result"]
    assert result["isError"] is True
    assert result["content"][0]["text"].startswith("Unknown project gamma.")


def test_unknown_job_id_is_error():
    def get(job_id, **kw):
        raise UnknownJob(f"No question with id {job_id}")

    result = _handle(
        _call("get_answer", {"job_id": "../x"}),
        get=get,
    )["result"]
    assert result["isError"] is True
    assert result["content"][0]["text"] == "No question with id ../x"


def test_unknown_method():
    reply = _handle({"jsonrpc": "2.0", "id": 9, "method": "tools/unknown"})
    assert reply["id"] == 9
    assert reply["error"]["code"] == -32601
    assert "result" not in reply


def test_malformed_line_is_parse_error_and_the_loop_continues():
    stdin = io.StringIO(
        json.dumps({"jsonrpc": "2.0", "id": 0, "method": "initialize"})
        + "\n"
        + "not-json\n"
        + json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        + "\n"
    )
    stdout = io.StringIO()
    code = serve.serve(stdin, stdout)
    replies = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert code == 0
    assert replies[0]["result"]["serverInfo"]["name"] == "whyline"
    assert replies[1]["error"]["code"] == -32700
    assert replies[1]["id"] is None
    assert [t["name"] for t in replies[2]["result"]["tools"]] == [
        "list_agents",
        "list_projects",
        "ask_agent",
        "ask_agents",
        "get_answer",
    ]


def test_ask_agents_rejects_bad_agents_list():
    for bad in ([], ["a", "b", "c", "d", "e"], "codex"):
        result = _handle(
            _call("ask_agents", {"agents": bad, "question": "q"}),
            start=lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not start")),
        )["result"]
        assert result["isError"] is True
        assert "1 to 4" in result["content"][0]["text"]


def test_ask_agents_over_the_limit_keeps_the_started_jobs():
    first = _job(id="aaaaaaaaaaaa", agent="codex", state="running", seconds=50, answer="")
    started = []

    def start(agent, question, project, **kw):
        if started:
            raise TooManyRunning(
                "3 questions are already running; collect them with get_answer first"
            )
        started.append(agent)
        return first

    result = _handle(
        _call("ask_agents", {"agents": ["codex", "grok", "claude"], "question": "Why?"}),
        start=start,
        wait=lambda ids, seconds, **kw: [first],
    )["result"]
    assert result["isError"] is False
    assert _text(result) == [
        "codex · still working (50s) · job_id aaaaaaaaaaaa",
        "grok · not asked: 3 questions are already running; collect them with get_answer first",
        "claude · not asked: 3 questions are already running; collect them with get_answer first",
    ]


def test_ask_agents_bad_name_refuses_before_any_job_starts():
    started = []

    def start(agent, question, project, **kw):
        started.append(agent)
        return _job(agent=agent)

    result = _handle(
        _call("ask_agents", {"agents": ["codex", "nobody"], "question": "Why?"}),
        start=start,
    )["result"]
    assert started == []
    assert result["isError"] is True
    assert _text(result) == [
        "Unknown agent nobody; ask one of: claude, codex, grok, antigravity"
    ]
