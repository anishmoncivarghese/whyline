"""MCP descriptions and dispatch for the explicitly enabled workflow surface."""
from __future__ import annotations

from whyline.connector import workflows

_STRING = {"type": "string"}
_AGENT = {"type": "string", "enum": ["claude", "codex", "grok", "antigravity", "gemini"]}
_OPTIONS = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "name": {"type": "string", "description": "Name for a new Auto plan"},
        "topic": {"type": "string", "description": "Goal, requirements and scope for brainstorm/spec/plan"},
        "agents": {"type": "array", "items": _AGENT, "minItems": 1, "maxItems": 4},
        "passes": {"type": "integer", "minimum": 0, "maximum": 5},
        "final_agent": _AGENT, "drafter": _AGENT, "plan_reviewer": _AGENT,
        "implementer": _AGENT, "tester": _AGENT, "reviewer": _AGENT,
        "timeout_minutes": {"type": "integer", "minimum": 1, "maximum": 120},
        "plan": {"type": "string", "description": "Existing plan filename inside the named project"},
        "allow_dirty": {"type": "boolean", "description": "Keep existing work when explicitly resuming it"},
        "publish": {"type": "boolean", "description": "Continue a completed auto/relay job through release"},
        "version": {"type": "string", "description": "Exact release version, required for publishing"},
    },
}


def _tool(name, description, properties, required, *, reads=False):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": properties,
                            "required": required, "additionalProperties": False},
            "annotations": {"readOnlyHint": reads, "destructiveHint": not reads,
                            "openWorldHint": True}}


TOOLS = (
    _tool("run_workflow", (
        "Run Whyline's full software lifecycle in a named local project using installed agent subscriptions. "
        "auto brainstorms, writes a specification and plan, then runs implementation, tests and review; "
        "plan stops after documents; relay_start/relay_resume execute an existing plan. "
        "release_check checks readiness; release_rehearse previews; release/release_resume publish through "
        "the project's configured release engine (merge, version, tag, GitHub and configured registries). "
        "Use only for work the user requested. Publishing requires an exact version and user authorization "
        "in the conversation; set publish=true on auto/relay to continue through release. "
        "Defaults use Claude, Grok and Antigravity; call list_agents and choose only ready enabled agents. "
        "Returns a durable workflow id immediately; poll get_workflow. Never treat queued/running as completion."
    ), {"project": _STRING, "operation": {"type": "string", "enum": list(workflows.OPERATIONS)},
        "options": _OPTIONS}, ["project", "operation"]),
    _tool("get_workflow", "Inspect a connector workflow's state, pause reason and recent progress. "
          "Poll while queued/running; report failures honestly and use resume_workflow for paused jobs.",
          {"job_id": _STRING}, ["job_id"], reads=True),
    _tool("project_status", "Inspect a named project's current relay, saved plans and connector workflows "
          "before starting or resuming work. Does not run an agent.",
          {"project": _STRING}, ["project"], reads=True),
    _tool("resume_workflow", "Continue a paused, failed, stopped or interrupted workflow. "
          "Pass answer for planning questions, and allow_dirty only to explicitly keep the existing work. "
          "Returns a new workflow id. Publishing retains the original goal and exact version.",
          {"job_id": _STRING, "answer": _STRING, "allow_dirty": {"type": "boolean"}}, ["job_id"]),
    _tool("stop_workflow", "Request cancellation of this connector's workflow. "
          "Does not reset, stash or discard project files. Inspect its state before resuming.",
          {"job_id": _STRING}, ["job_id"]),
)

INSTRUCTIONS = (
    "Whyline connects local Claude, Grok, Antigravity and Codex CLIs using the user's existing sign-ins. "
    "For user-requested lifecycle work: list_agents, list_projects, project_status, run_workflow, then "
    "get_workflow until done or paused. Resolve planning questions with resume_workflow. "
    "Use the release engine only when the user's request authorizes publishing; specify the exact version. "
    "A running job or successful agent reply is not evidence of a completed release. "
    "ask_agent/ask_agents are read-only questions; run_workflow can edit, commit, merge, push and publish."
)


def call(name: str, args: dict) -> dict:
    schema = next(t["inputSchema"] for t in TOOLS if t["name"] == name)
    if set(args) - set(schema["properties"]) or any(k not in args for k in schema["required"]):
        raise workflows.WorkflowError("Missing or unknown workflow tool argument")
    if name == "run_workflow":
        return workflows.start(args["project"], args["operation"], args.get("options"))
    if name == "get_workflow":
        return workflows.get(args["job_id"])
    if name == "project_status":
        return workflows.project_status(args["project"])
    if name == "resume_workflow":
        return workflows.resume(args["job_id"], answer=args.get("answer", ""),
                                allow_dirty=args.get("allow_dirty", False))
    return workflows.stop(args["job_id"])
