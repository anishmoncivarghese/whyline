"""Console counterpart of every connector workflow action."""
from __future__ import annotations

import json

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Label, Select, Static, TextArea

from whyline.connector import settings, workflows

_LABELS = {
    "auto": "Idea → reviewed code", "plan": "Brainstorm, spec and plan",
    "relay_start": "Run saved plan", "relay_resume": "Resume relay",
    "release_check": "Check release", "release_rehearse": "Rehearse release",
    "release": "Publish release", "release_resume": "Resume release",
}


class WorkflowScreen(ModalScreen):
    BINDINGS = [("escape", "close", "Close")]
    DEFAULT_CSS = """
    WorkflowScreen { align: center middle; }
    WorkflowScreen > Vertical { width: 100; max-width: 95%; height: 95%;
      padding: 0 1; border: thick $accent; background: $surface; }
    WorkflowScreen #wf-body { height: 1fr; }
    WorkflowScreen Input, WorkflowScreen Select { height: 3; }
    WorkflowScreen TextArea { height: 8; min-height: 4; }
    WorkflowScreen Horizontal { height: auto; }
    WorkflowScreen Button { width: auto; min-width: 6; margin-right: 1; }
    WorkflowScreen #wf-result { height: auto; }
    """

    def compose(self) -> ComposeResult:
        projects = settings.projects()
        yield Vertical(
            Label("Whyline workflows"),
            VerticalScroll(
                Label("Project"), Select([(n, n) for n in sorted(projects)], id="wf-project"),
                Label("Action"), Select([(v, k) for k, v in _LABELS.items()],
                                        value="auto", allow_blank=False, id="wf-operation"),
                Label("Plan name / idea"), Input(placeholder="New plan name", id="wf-name"),
                TextArea(id="wf-topic"),
                Label("Brainstorm agents (comma separated)"),
                Input("claude,grok,antigravity", id="wf-agents"),
                Label("Implementer / tester / reviewer"),
                Input("claude", id="wf-implementer"), Input("grok", id="wf-tester"),
                Input("antigravity", id="wf-reviewer"),
                Label("Final brainstorm writer (blank = first brainstorm agent)"),
                Input(id="wf-final-agent"),
                Label("Document drafter / document reviewer (blank = team defaults)"),
                Input(id="wf-drafter"), Input(id="wf-plan-reviewer"),
                Label("Brainstorm review passes / timeout per agent in minutes"),
                Input("1", id="wf-passes"), Input("30", id="wf-timeout"),
                Label("Saved plan filename (Run saved plan)"), Input(id="wf-plan"),
                Label("Exact release version"), Input(placeholder="1.2.3", id="wf-version"),
                Checkbox("Continue through publishing when the reviewed plan finishes", id="wf-publish"),
                Horizontal(Button("Start", id="wf-start", variant="success"),
                           Button("Project status", id="wf-project-status")),
                Label("Workflow id (recent jobs shown below)"), Input(id="wf-id"),
                Static(self._recent_text(), id="wf-recent", markup=False),
                Label("Answer to planning questions, if paused"), TextArea(id="wf-answer"),
                Checkbox("Keep existing uncommitted work when resuming", id="wf-dirty"),
                Horizontal(Button("Refresh", id="wf-refresh"), Button("Resume", id="wf-resume"),
                           Button("Stop", id="wf-stop", variant="warning")),
                Static("", id="wf-result", markup=False),
                id="wf-body",
            ),
            Horizontal(Button("Close", id="wf-close")),
        )

    def _recent_text(self):
        return "\n".join(f"{j['id']} · {j['project']} · {j['operation']} · {j['state']}"
                         for j in workflows.recent()[:10]) or "No workflows yet."

    def action_close(self):
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        action = event.button.id
        if action == "wf-close":
            self.action_close()
            return
        try:
            project = self.query_one("#wf-project", Select).value
            job_id = self.query_one("#wf-id", Input).value.strip()
            if action == "wf-start":
                operation = self.query_one("#wf-operation", Select).value
                options = {}
                if operation in ("auto", "plan"):
                    options = {
                        "name": self.query_one("#wf-name", Input).value,
                        "topic": self.query_one("#wf-topic", TextArea).text,
                        "agents": [s.strip() for s in self.query_one("#wf-agents", Input).value.split(",") if s.strip()],
                        **{role: self.query_one(f"#wf-{role}", Input).value.strip()
                           for role in ("implementer", "tester", "reviewer")},
                    }
                    for key in ("final_agent", "drafter", "plan_reviewer"):
                        selected = self.query_one(f"#wf-{key.replace('_', '-')}", Input).value.strip()
                        if selected:
                            options[key] = selected
                    for key, ident in (("passes", "passes"), ("timeout_minutes", "timeout")):
                        raw = self.query_one(f"#wf-{ident}", Input).value.strip()
                        if not raw.isdecimal():
                            raise workflows.WorkflowError("Passes and timeout must be whole numbers")
                        options[key] = int(raw)
                version = self.query_one("#wf-version", Input).value.strip()
                plan = self.query_one("#wf-plan", Input).value.strip()
                if version:
                    options["version"] = version
                if plan and operation in ("relay_start", "relay_resume"):
                    options["plan"] = plan
                if self.query_one("#wf-dirty", Checkbox).value:
                    options["allow_dirty"] = True
                if self.query_one("#wf-publish", Checkbox).value:
                    options["publish"] = True
                result = workflows.start(project, operation, options)
                self.query_one("#wf-id", Input).value = result["id"]
            elif action == "wf-project-status":
                result = workflows.project_status(project)
            elif action == "wf-resume":
                result = workflows.resume(job_id, answer=self.query_one("#wf-answer", TextArea).text,
                                          allow_dirty=self.query_one("#wf-dirty", Checkbox).value)
                self.query_one("#wf-id", Input).value = result["id"]
            elif action == "wf-stop":
                result = workflows.stop(job_id)
            else:
                result = workflows.get(job_id)
            self.query_one("#wf-result", Static).update(json.dumps(result, indent=2, ensure_ascii=False, default=str))
            self.query_one("#wf-recent", Static).update(self._recent_text())
        except (ValueError, OSError) as exc:
            self.query_one("#wf-result", Static).update(str(exc))
