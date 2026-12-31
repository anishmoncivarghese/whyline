"""The MCP server the Claude app talks to: list agents and projects, ask, collect."""
from __future__ import annotations

import json
import os
import sys

from whyline.connector import agents as connector_agents
from whyline.connector import jobs
from whyline.connector.agents import UnknownAgent
from whyline.connector.jobs import TooManyRunning, UnknownJob
from whyline.connector.settings import WAIT_SECONDS, UnknownProject, projects as listed_projects
from whyline.tools.mcp import PROTOCOL_VERSION

READ_ONLY = "The agents only read and change nothing."
STILL_WORKING = (
    "If the result says still working, call get_answer with its job id later."
)
_EMPTY = {"type": "object"}
_REFUSALS = (UnknownAgent, UnknownProject, TooManyRunning, UnknownJob)

TOOLS = (
    {
        "name": "list_agents",
        "description": (
            "Which agents whyline can ask on this Mac. " + READ_ONLY
        ),
        "inputSchema": dict(_EMPTY),
    },
    {
        "name": "list_projects",
        "description": (
            "Named projects from the whyline idea repos list "
            "(whyline idea repos add <name> <path>). " + READ_ONLY
        ),
        "inputSchema": dict(_EMPTY),
    },
    {
        "name": "ask_agent",
        "description": (
            "Ask one agent a question about a named project, or omit project "
            "for a general question. " + READ_ONLY + " " + STILL_WORKING
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent": {"type": "string"},
                "question": {"type": "string"},
                "project": {"type": "string"},
            },
            "required": ["agent", "question"],
        },
    },
    {
        "name": "ask_agents",
        "description": (
            "Ask several agents the same question at once, 1 to 4. "
            + READ_ONLY
            + " "
            + STILL_WORKING
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agents": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "maxItems": 4,
                },
                "question": {"type": "string"},
                "project": {"type": "string"},
            },
            "required": ["agents", "question"],
        },
    },
    {
        "name": "get_answer",
        "description": (
            "Collect an answer that was still working. "
            + READ_ONLY
            + " "
            + STILL_WORKING
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "string"}},
            "required": ["job_id"],
        },
    },
)


class Server:
    def __init__(
        self,
        *,
        start=None,
        wait=None,
        get=None,
        readiness=None,
        projects=None,
        workflows: bool = False,
    ):
        self._start = start or jobs.start
        self._wait = wait or jobs.wait
        self._get = get or jobs.get
        self._readiness = readiness or connector_agents.readiness
        self._projects = projects or listed_projects
        self._workflows = workflows and os.environ.get("WHYLINE_CONNECTOR_CHILD") != "1"

    def handle(self, message: dict) -> dict | None:
        method, ident = message.get("method"), message.get("id")
        if method == "notifications/initialized" or ident is None:
            return None
        params = message.get("params")
        params = params if isinstance(params, dict) else {}
        if method == "initialize":
            result = {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "whyline", "version": "1"},
            }
            if self._workflows:
                from whyline.connector.workflow_tools import INSTRUCTIONS
                result["instructions"] = INSTRUCTIONS
            return self._result(ident, result)
        if method == "tools/list":
            tools = list(TOOLS)
            if self._workflows:
                from whyline.connector.workflow_tools import TOOLS as workflow_tools
                tools.extend(workflow_tools)
            return self._result(ident, {"tools": [dict(t) for t in tools]})
        if method == "tools/call":
            name = str(params.get("name", ""))
            arguments = params.get("arguments")
            arguments = arguments if isinstance(arguments, dict) else {}
            try:
                body = self._call(name, arguments)
            except (*_REFUSALS, ValueError, OSError) as exc:
                return self._result(ident, self._text(str(exc), error=True))
            return self._result(ident, body)
        return self._error(ident, -32601, f"no such method: {method}")

    def _call(self, name: str, arguments: dict) -> dict:
        if self._workflows:
            from whyline.connector import workflow_tools
            if name in {t["name"] for t in workflow_tools.TOOLS}:
                return self._text(json.dumps(workflow_tools.call(name, arguments), ensure_ascii=False, default=str))
        if name == "list_agents":
            return self._list_agents()
        if name == "list_projects":
            return self._list_projects()
        if name == "ask_agent":
            return self._ask([str(arguments.get("agent") or "")], arguments)
        if name == "ask_agents":
            names = arguments.get("agents")
            if not isinstance(names, list) or not (1 <= len(names) <= 4):
                return self._text(
                    "agents must be a list of 1 to 4 agent names", error=True
                )
            return self._ask([str(item) for item in names], arguments)
        if name == "get_answer":
            job = self._get(str(arguments.get("job_id") or ""))
            return self._blocks([job])
        return self._text(f"unknown tool: {name}", error=True)

    def _list_agents(self) -> dict:
        lines = []
        for row in self._readiness():
            status = "ready" if row.ready else row.why
            lines.append(f"{row.name} · {status}")
        return self._text("\n".join(lines))

    def _list_projects(self) -> dict:
        found = self._projects()
        if not found:
            return self._text(
                "none yet; add one with whyline idea repos add <name> <path>"
            )
        lines = [f"{name} · {found[name]}" for name in sorted(found)]
        return self._text("\n".join(lines))

    def _ask(self, agents: list[str], arguments: dict) -> dict:
        question = str(arguments.get("question") or "")
        project = str(arguments.get("project") or "")
        for agent in agents:
            connector_agents.normal(agent)  # a bad name refuses before any job starts
        ids: list[str] = []
        not_asked: list[str] = []
        for index, agent in enumerate(agents):
            try:
                ids.append(self._start(agent, question, project).id)
            except TooManyRunning as exc:
                if not ids:
                    raise
                # Keep the jobs already started: their ids are the only way
                # Claude can collect those answers.
                not_asked = [f"{name} · not asked: {exc}" for name in agents[index:]]
                break
        body = self._blocks(self._wait(ids, WAIT_SECONDS))
        body["content"] += [{"type": "text", "text": text} for text in not_asked]
        return body

    def _blocks(self, found: list) -> dict:
        return {
            "content": [{"type": "text", "text": _format(job)} for job in found],
            "isError": False,
        }

    @staticmethod
    def _text(text: str, *, error: bool = False) -> dict:
        return {"content": [{"type": "text", "text": text}], "isError": error}

    @staticmethod
    def _result(ident, body: dict) -> dict:
        return {"jsonrpc": "2.0", "id": ident, "result": body}

    @staticmethod
    def _error(ident, code: int, text: str) -> dict:
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": text}}


def _format(job) -> str:
    if job.state == "running":
        return f"{job.agent} · still working ({job.seconds}s) · job_id {job.id}"
    project = job.project or "no project"
    return f"{job.agent} · {project} · {job.seconds}s\n\n{job.answer}"


def serve(stdin=None, stdout=None, **options) -> int:
    stdin = stdin if stdin is not None else sys.stdin
    stdout = stdout if stdout is not None else sys.stdout
    server = Server(**options)
    for line in stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except ValueError:
            stdout.write(json.dumps({
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            }) + "\n")
            stdout.flush()
            continue
        if not isinstance(message, dict):
            stdout.write(json.dumps({
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request"},
            }) + "\n")
            stdout.flush()
            continue
        reply = server.handle(message)
        if reply is not None:
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()
    return 0
