"""The Release popup: pick a version and mode, run the Ready check, see the
planned steps, and Start. Starting is handed to an injected `start_release`
(the console wires it to the real run); nothing here publishes anything."""

from __future__ import annotations

import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.widgets import (
    Button, Checkbox, Collapsible, Input, Label, Select, Static, TabbedContent, TabPane, TextArea,
)

from whyline import account, delivery
from whyline.console import security_screens
from whyline.release import ci_failure
from whyline.release import config as release_config
from whyline.release import conflicts as release_conflicts
from whyline.release import notes as release_notes
from whyline.release import pins as release_pins
from whyline.release import plan as release_plan
from whyline.release import projectfiles as release_projectfiles
from whyline.release import ready as release_ready
from whyline.release import record as release_record
from whyline.release import recover as release_recover
from whyline.release import rehearse as release_rehearse
from whyline.release import resolve as release_resolve
from whyline.release import setup_github
from whyline.release import state as release_state
from whyline.release import targets as release_targets
from whyline.release import version as release_version
from whyline.release import workflows as release_workflows
from whyline.release.targets import custom as custom_target  # noqa: F401 - registers it
from whyline.release.targets import docker as docker_target
from whyline.release.targets import homebrew as homebrew_target
from whyline.release.targets import npm as npm_target
from whyline.release.targets import pypi as pypi_target
from whyline.security import hook

CUSTOM = "custom"
CURRENT = "current"
VERSION_KINDS = (*release_version.BUMPS, CURRENT, CUSTOM)
IRREVERSIBLE_MARK = "⚠"
SUGGESTED = "Suggested; press Save to keep."
UNSAVED_PROMPT = "You have unsaved changes."
PART_2 = "Comes with release part 2"
GITHUB_WHY = "GitHub is ticked because every release target publishes through it."
PROTECTION_NOTE = ("GitHub's push protection is a second net, not a replacement for the "
                   "local secret scan.")
PROTECTION_LABELS = (
    ("secret_scanning", "Secret scanning"),
    ("secret_scanning_push_protection", "Push protection"),
    ("dependabot_alerts", "Dependabot alerts"),
)
BREW_HINT ="GitHub's gh tool is missing. Install it with: brew install gh"
BREW_COMMAND = "brew install gh"
FOREIGN_HOOK_LINE = f"Another pre-commit hook is installed. Add this line to it: {hook.COMMAND}"
HOOK_OFF_LINE = "Secrets are only checked at release. Check every commit?"
TARGETS = (
    ("github", "GitHub"), ("pypi", "PyPI"), ("npm", "npm"), ("docker", "Docker"),
    ("homebrew", "Homebrew"), (CUSTOM, "Custom"),
)
PRIVATE, PUBLIC = "private", "public"
PREVIEW_LINES = 20
BY_HAND = "This one needs an agent or a hand merge"
CHOICE_LABELS = {
    "ticks": "Keep the ticked tasks", "ours": "Keep this branch's",
    "theirs": "Keep main's", "agent": "Ask an agent",
}


def _lines(text: str) -> tuple[str, ...]:
    return tuple(line.strip() for line in text.splitlines() if line.strip())


def _custom_text(entries) -> str:
    return "\n".join(f"{e.name}: {e.run}" + (f"  (verify: {e.verify})" if e.verify else "")
                     for e in entries) or "No custom targets yet."


@dataclass(frozen=True)
class ReleaseChoice:
    version: str
    mode: str
    notes_hint: str = ""


def next_versions(current: str) -> dict[str, str]:
    """The version each choice gives; a choice that cannot be worked out is left out."""
    found = {CURRENT: current}
    for kind in release_version.BUMPS:
        try:
            found[kind] = release_version.bump(current, kind)
        except release_version.VersionError:
            pass
    return found


def _default_steps(root: Path, cfg, version: str) -> list[tuple[str, bool]]:
    plan = release_plan.build(root, cfg, version)
    return [(step.title, step.irreversible) for step in plan.steps]


class ReleaseSecurityScreen(security_screens.SecurityScreen):
    """Security as opened from Release: its tab content sits right under the tab bar."""
    DEFAULT_CSS = """
    #sec-box TabPane { padding: 0; }
    """


class ReleaseScreen(ModalScreen):
    """Closes with None on Close, or after calling start_release(choice) on Start."""

    BINDINGS = [("escape", "close", "Close")]
    DEFAULT_CSS = """
    ReleaseScreen { align: center middle; }
    #release-box { width: 90%; max-width: 100; height: 90%; border: round $accent; background: $surface; padding: 1 2; }
    /* The tabs take the room left above the action row and scroll inside it, so
       Check, Start and Close never fall below the box on a tall Set up form. */
    #release-box TabbedContent, #release-box ContentSwitcher, #release-box TabPane { height: 1fr; }
    #release-body, #rs-body { height: 1fr; }
    #release-custom { display: none; }
    #release-actions { height: auto; }
    #release-actions Button { min-width: 0; padding: 0 1; }
    #release-resolve { height: auto; }
    #release-resolve Button { height: 1; border: none; min-width: 0; padding: 0 1; }
    .-hidden { display: none; }
    /* The tab content sits right under the tab bar, and a row with no status is one line. */
    #release-box TabPane { padding: 0; }
    .rs-row, .rs-wf-row, .rs-suggest-row, .rs-pf-row { height: auto; }
    .rs-row Static, .rs-wf-row Static, .rs-suggest-row Static, .rs-pf-row Static { width: 1fr; padding: 0 1; height: auto; }
    .rs-row Checkbox, .rs-row Button, .rs-wf-row Button, .rs-suggest-row Button, .rs-pf-row Button { height: 1; border: none; min-width: 0; padding: 0 1; }
    #rs-checks, #rs-warn-checks, #rs-ci-ignore, #rs-after { height: 5; }
    #rs-gh { height: auto; border: round $primary; padding: 0 1; margin-top: 1; }
    #rs-pypi, #rs-npm, #rs-docker, #rs-brew, #rs-custom { height: auto; border: round $primary; padding: 0 1; margin-top: 1; }
    #rs-gh-code { text-style: bold; text-align: center; border: heavy $accent; padding: 1 2; }
    #rs-confirm { height: auto; }
    #rs-workflows, #rs-project-files { height: auto; border: round $primary; padding: 0 1; margin-top: 1; }
    #rs-wf-diff-view, #rs-pf-security-preview, #rs-pf-changelog-preview { height: 10; }
    """

    def __init__(
        self,
        root: Path | str,
        *,
        start_release: Callable[[ReleaseChoice], object],
        start_rehearse: Callable[[ReleaseChoice], object] | None = None,
        config: release_config.ReleaseConfig | None = None,
        current_version: str | None = None,
        released: Callable[[str], bool] | None = None,
        ready_check: Callable[[str], list[release_ready.ReadyItem]] | None = None,
        steps: Callable[[str], list[tuple[str, bool]]] | None = None,
        source_text: Callable[[], str] | None = None,
        gh_run: setup_github.Run | None = None,
        gh_run_streaming: setup_github.RunStreaming | None = None,
        chat_turn: Callable[..., object] | None = None,
        agent: str | None = None,
        security_screen: Callable[[], ModalScreen] | None = None,
        pypi_get: Callable[[str], int] | None = None,
        npm_get: Callable[[str], int] | None = None,
        docker_ask: Callable[[str], str] | None = None,
        docker_run: Callable[..., object] | None = None,
        homebrew_ask: Callable[[str], str] | None = None,
        homebrew_download: Callable[[str], bytes] | None = None,
        open_url: Callable[[str], object] | None = None,
        target_check: Callable[[str, release_config.ReleaseConfig, str],
                               list[release_ready.ReadyItem]] | None = None,
        enabled_agents: tuple[str, ...] | None = None,
        resolve_run: release_ready.Run | None = None,
        resolve_fetch: release_ready.Fetch | None = None,
        recent_releases: Callable[[], list[str]] | None = None,
        recover_status: Callable[..., release_recover.Status] | None = None,
        recover_warn: Callable[..., str] | None = None,
        recover_yank_steps: Callable[[str, str, str], release_recover.Steps] | None = None,
        recover_wait_yanked: Callable[..., bool] | None = None,
        recover_deprecate_npm: Callable[..., str] | None = None,
        recover_patch_base: Callable[..., release_recover.PatchBase] | None = None,
        pins_run: release_ready.Run | None = None,
        try_check: Callable[[str], tuple[int, str]] | None = None,
    ) -> None:
        super().__init__()
        self.root = Path(root)
        self._pins_run = pins_run
        self._try_check = try_check
        self._suggest_try_buttons: dict[str, tuple[int, release_ready.Suggestion]] = {}
        self._suggest_add_buttons: dict[str, tuple[int, release_ready.Suggestion]] = {}
        self._suggest_results: dict[int, int] = {}
        self._wf_perm_buttons: dict[str, Path] = {}
        self._wf_pending: tuple[str, object] | None = None
        self._resolve_run = resolve_run
        self._resolve_fetch = resolve_fetch
        self._recent_releases_fn = recent_releases
        self._recover_status = recover_status
        self._recover_warn = recover_warn
        self._recover_yank_steps = recover_yank_steps
        self._recover_wait_yanked = recover_wait_yanked
        self._recover_deprecate_npm = recover_deprecate_npm
        self._recover_patch_base = recover_patch_base
        self._recover_buttons: dict[str, str] = {}
        self._resolve_buttons: dict[str, release_ready.ReadyItem] = {}
        self._resolve_gen = 0
        self._target_check = target_check
        self._target_results = release_state.load_targets(self.root)
        self._security_screen = security_screen
        self._gh_run = gh_run
        self._pypi = pypi_target.PyPITarget(get=pypi_get)
        self._npm = npm_target.NpmTarget(get=npm_get)
        self._docker_ask = docker_ask
        self._docker_run = docker_run
        self._docker_draft = ""
        self._homebrew_ask = homebrew_ask
        self._homebrew = homebrew_target.HomebrewTarget(download=homebrew_download)
        self._brew_draft = ""
        self._brew_lines: list[str] = []
        self._brew_install = ""
        self._open_url = open_url
        self._gh_run_streaming = gh_run_streaming
        self._chat_turn = chat_turn
        self._agent = agent
        self._gh_status: setup_github.GitHubStatus | None = None
        self._gh_error = ""
        self._gh_repo = ""
        self._branch_checks: list[str] = []
        self._pypi_lines: list[str] = []
        self._npm_lines: list[str] = []
        self._docker_lines: list[str] = []
        self._suggested = False
        self._saved_form: release_config.ReleaseConfig | None = None
        self._setup_base = release_config.ReleaseConfig()
        self._setup_error = ""
        self._given_config = config is not None
        self._start_release = start_release
        self._start_rehearse = start_rehearse
        self._cfg = config
        self._current = current_version
        self._released = released
        self._is_unreleased: bool | None = None
        self._ready_check = ready_check
        self._steps = steps
        self._source_text = source_text
        self._items: list[release_ready.ReadyItem] | None = None
        self._checked_version = ""
        self._load_error = ""
        enabled = account.enabled_agents() if enabled_agents is None else set(enabled_agents)
        self._enabled_agents = tuple(name for name in account.AGENT_ORDER if name in enabled)

    # -- inputs -------------------------------------------------------------

    def _config(self) -> release_config.ReleaseConfig:
        if self._cfg is None:
            self._cfg = release_config.load(self.root)
        return self._cfg

    def current_version(self) -> str:
        if self._current is None:
            self._current = release_version.starting(
                self.root, self._config(), run=release_ready.default_run)
        return self._current

    def _version_options(self) -> dict[str, str]:
        try:
            return next_versions(self.current_version())
        except Exception as exc:  # noqa: BLE001 - shown in the popup instead of crashing it
            self._load_error = str(exc)
            return {}

    def _unreleased(self, options: dict[str, str]) -> bool:
        if CURRENT not in options:
            return False
        if self._is_unreleased is None:
            check = self._released or (lambda v: release_version.released(
                self.root, v, run=release_ready.default_run))
            try:
                self._is_unreleased = not check(options[CURRENT])
            except Exception:  # noqa: BLE001 - unknown counts as released: keep patch
                self._is_unreleased = False
        return self._is_unreleased

    def chosen_version(self) -> str:
        """The version the form currently asks for; "" when it is not valid."""
        kind = self.query_one("#release-kind", Select).value
        if kind == CUSTOM:
            text = self.query_one("#release-custom", Input).value.strip()
            try:
                return release_version.validate(text)
            except release_version.VersionError:
                return ""
        return self._version_options().get(str(kind), "")

    def chosen_mode(self) -> str:
        value = self.query_one("#release-mode", Select).value
        return str(value) if value in release_config.MODES else "ask"

    # -- layout -------------------------------------------------------------

    def compose(self) -> ComposeResult:
        options = self._version_options()
        unreleased = self._unreleased(options)
        order = (CURRENT, *(k for k in VERSION_KINDS if k != CURRENT)) if unreleased \
            else VERSION_KINDS
        kinds = [(f"{kind} → {options[kind]}" + (" (not released yet)" if kind == CURRENT
                                                  and unreleased else "")
                  if kind in options else kind, kind)
                 for kind in order if kind == CUSTOM or kind in options]
        first = CURRENT if unreleased else "patch" if "patch" in options else CUSTOM
        try:
            mode = self._config().mode
        except Exception:  # noqa: BLE001 - the popup still opens; the versions line says why
            mode = "ask"
        with Vertical(id="release-box"):
            yield Label("Release", id="release-title")
            with TabbedContent(initial="release-tab"):
                with TabPane("Release", id="release-tab"):
                    with VerticalScroll(id="release-body"):
                        yield Static(self._versions_text(options), id="release-versions",
                                     markup=False)
                        yield Select(kinds, value=first, allow_blank=False, id="release-kind")
                        yield Input(placeholder="X.Y.Z", id="release-custom")
                        yield Select([(m, m) for m in release_config.MODES], value=mode,
                                     allow_blank=False, id="release-mode")
                        yield Static("", id="release-check-result", markup=False)
                        yield Vertical(id="release-resolve")
                        with Collapsible(title="What was resolved", collapsed=True,
                                         id="release-history"):
                            yield Static("", id="release-history-text", markup=False)
                        yield Static("", id="release-source", markup=False)
                        yield Static("", id="release-steps", markup=False)
                        recent = self._recent_releases()
                        self._recover_buttons.clear()
                        if recent:
                            with Vertical(id="release-recent"):
                                yield Label("Recent releases", id="release-recent-title")
                                for idx, ver in enumerate(recent):
                                    btn_id = f"release-recover-{idx}"
                                    self._recover_buttons[btn_id] = ver
                                    with Horizontal(classes="rs-row"):
                                        yield Static(f"v{ver}", markup=False)
                                        yield Button("Release went wrong…", id=btn_id)
                with TabPane("Set up", id="setup-tab"):
                    yield from self._compose_setup()
            with Horizontal(id="rs-confirm", classes="-hidden"):
                yield Static(UNSAVED_PROMPT)
                yield Button("Save", id="rs-confirm-save", variant="success")
                yield Button("Discard", id="rs-confirm-discard")
                yield Button("Keep editing", id="rs-confirm-keep")
            with Horizontal(id="release-actions"):
                yield Button("Check", id="release-check")
                yield Button("Security…", id="release-security")
                yield Button("Rehearse", id="release-rehearse")
                yield Button("Start", id="release-start", variant="primary", disabled=True)
                yield Button("Close", id="release-close")

    def _versions_text(self, options: dict[str, str]) -> str:
        if not options:
            return f"Could not read the version: {self._load_error}" if self._load_error else ""
        text = f"Current version: {options[CURRENT]}"
        if self._unreleased(options):
            return f"{text} (not released yet)"
        nxt = options.get("patch")
        return f"{text} · next: {nxt}" if nxt else text

    def on_mount(self) -> None:
        self._show_steps()
        self._show_history()
        self._refresh_hook_ui()
        self._saved_form = self._collect()
        self.run_worker(self._source_in_thread, thread=True, exclusive=True,
                        group="release-source", name="release-source")

    def _default_source_text(self) -> str:
        cfg = self._config()
        if not cfg.bring_in_main:
            return ""
        return release_plan.bring_confirmation(self.root, cfg)

    def _source_in_thread(self) -> None:
        try:
            text = (self._source_text or self._default_source_text)()
        except Exception:  # noqa: BLE001 - not a git checkout or no network: show no line
            text = ""
        self.app.call_from_thread(self._show_source, text)

    def _show_source(self, text: str) -> None:
        # The lookup runs git and can outlast the screen: Start or Close may
        # already have dismissed it, and the line then has nowhere to go.
        try:
            self.query_one("#release-source", Static).update(text)
        except NoMatches:
            return

    # -- events -------------------------------------------------------------

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "rs-custom-pick":
            self._fill_custom(str(event.value) if isinstance(event.value, str) else "")
            return
        if event.select.id == "release-kind":
            self.query_one("#release-custom", Input).display = event.value == CUSTOM
            self._invalidate()
            self._show_steps()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "release-custom":
            self._invalidate()
            self._show_steps()
        elif event.input.id == "rs-pf-security-contact":
            self._update_security_md_preview()

    def _invalidate(self) -> None:
        """A different version needs its own check; Start waits for it."""
        self._items = None
        self.query_one("#release-start", Button).disabled = True
        self.query_one("#release-check-result", Static).update("")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        button_id = event.button.id
        if button_id == "release-close":
            self.action_close()
        elif button_id == "release-check":
            self._run_check()
        elif button_id in self._resolve_buttons:
            self._open_resolve(self._resolve_buttons[button_id])
        elif button_id in self._recover_buttons:
            self._open_recover(self._recover_buttons[button_id])
        elif button_id in ("release-security", "rs-sec-open"):
            self._open_security()
        elif button_id == "rs-sec-copy":
            self.app.copy_to_clipboard(security_screens.BREW_COMMAND)
            self._set_status("Copied.")
        elif button_id == "rs-sec-hook-copy":
            self.app.copy_to_clipboard(hook.COMMAND)
            self._set_status("Copied.")
        elif button_id == "rs-sec-hook-turn-on":
            self._turn_on_hook()
        elif button_id == "release-start":
            self._start()
        elif button_id == "release-rehearse":
            self._rehearse()
        elif button_id is None:
            return
        elif button_id.startswith("rs-setup-"):
            self._setup_target(button_id[len("rs-setup-"):])
        elif button_id == "rs-save":
            self._save_setup()
        elif button_id == "rs-confirm-save":
            if self._save_setup():
                self.dismiss(None)
        elif button_id == "rs-confirm-discard":
            self.dismiss(None)
        elif button_id == "rs-confirm-keep":
            self._show_confirm(False)
        elif button_id == "rs-gh-signin":
            self._start_sign_in()
        elif button_id == "rs-gh-create":
            self._start_create()
        elif button_id == "rs-gh-copy":
            self.app.copy_to_clipboard(BREW_COMMAND)
            self._set_status("Copied.")
        elif button_id == "rs-gh-ask":
            self._start_ask()
        elif button_id == "rs-pypi-add":
            self._add_pypi_workflow()
        elif button_id == "rs-pypi-open":
            self._open_pypi()
        elif button_id == "rs-pypi-ask":
            self._start_ask("rs-pypi", self._pypi_ask_prompt())
        elif button_id == "rs-npm-add":
            self._add_npm_workflow()
        elif button_id == "rs-npm-open":
            self._open_npm()
        elif button_id == "rs-npm-ask":
            self._start_ask("rs-npm", self._npm_ask_prompt())
        elif button_id == "rs-docker-add":
            self._add_docker_workflow()
        elif button_id == "rs-docker-draft":
            self._start_docker_draft()
        elif button_id == "rs-docker-save":
            self._save_docker_draft()
        elif button_id == "rs-docker-discard":
            self._discard_docker_draft()
        elif button_id == "rs-docker-store":
            self._store_docker_secrets()
        elif button_id == "rs-docker-ask":
            self._start_ask("rs-docker", self._docker_ask_prompt())
        elif button_id == "rs-brew-create":
            self._create_tap()
        elif button_id == "rs-brew-draft":
            self._start_brew_draft()
        elif button_id == "rs-brew-push":
            self._push_brew_draft()
        elif button_id == "rs-brew-discard":
            self._discard_brew_draft()
        elif button_id == "rs-brew-copy":
            if self._brew_install:
                self.app.copy_to_clipboard(self._brew_install)
        elif button_id == "rs-brew-ask":
            self._start_ask("rs-brew", self._brew_ask_prompt())
        elif button_id in ("rs-custom-add", "rs-custom-edit", "rs-custom-remove"):
            self._change_custom(button_id[len("rs-custom-"):])
        elif button_id.startswith("rs-gh-prot-on-"):
            self._start_protection(button_id[len("rs-gh-prot-on-"):])
        elif button_id == "rs-gh-branch-protect":
            self._start_branch_preview()
        elif button_id == "rs-gh-branch-confirm-yes":
            self._start_branch_protect()
        elif button_id == "rs-gh-branch-confirm-no":
            self.query_one("#rs-gh-branch-confirm", Vertical).add_class("-hidden")
        elif button_id == "rs-gh-branch-undo":
            self._start_branch_unprotect()
        elif button_id == "rs-wf-pin":
            self._preview_wf_pin()
        elif button_id in self._wf_perm_buttons:
            self._preview_wf_permissions(button_id, self._wf_perm_buttons[button_id])
        elif button_id == "rs-wf-dependabot":
            self._preview_wf_dependabot()
        elif button_id == "rs-wf-attest":
            self._preview_wf_attest()
        elif button_id == "rs-wf-apply":
            self._apply_wf_pending()
        elif button_id == "rs-wf-cancel":
            self._cancel_wf_pending()
        elif button_id in self._suggest_try_buttons:
            idx, suggestion = self._suggest_try_buttons[button_id]
            self._try_suggestion(idx, suggestion)
        elif button_id in self._suggest_add_buttons:
            idx, suggestion = self._suggest_add_buttons[button_id]
            self._add_suggestion(idx, suggestion)
        elif button_id == "rs-pf-security-add":
            self._open_security_md_box()
        elif button_id == "rs-pf-security-create":
            self._create_security_md()
        elif button_id == "rs-pf-security-cancel":
            self.query_one("#rs-pf-security-box", Vertical).add_class("-hidden")
        elif button_id == "rs-pf-changelog-build":
            self._open_changelog_box()
        elif button_id == "rs-pf-changelog-create":
            self._create_changelog()
        elif button_id == "rs-pf-changelog-cancel":
            self.query_one("#rs-pf-changelog-box", Vertical).add_class("-hidden")

    def _recent_releases(self) -> list[str]:
        """Recent release versions from record.versions, and git v* tags."""
        if self._recent_releases_fn is not None:
            try:
                return list(self._recent_releases_fn())[:5]
            except Exception:  # noqa: BLE001
                return []
        try:
            recorded = release_record.versions(self.root, self._config())
        except Exception:  # noqa: BLE001
            recorded = []
        run = self._resolve_run or release_ready.default_run
        tags: list[str] = []
        try:
            proc = run(["git", "tag", "--list", "v*", "--sort=-v:refname"], cwd=self.root)
            if getattr(proc, "returncode", 1) == 0:
                out = str(getattr(proc, "stdout", "") or "")
                tags = [line.strip().lstrip("v") for line in out.splitlines() if line.strip()]
        except Exception:  # noqa: BLE001
            pass
        # A release from before records, or whose record is on another branch, has only a tag.
        found = {v for v in (*recorded, *tags) if v}
        return sorted(found, key=release_record._version_sort_key, reverse=True)[:5]

    def _open_recover(self, version: str) -> None:
        """Look the version up on GitHub, PyPI and npm off the UI thread, then open the window."""
        cfg = self._config()
        load_status = self._recover_status or release_recover.status
        load_base = self._recover_patch_base or release_recover.patch_base

        def work() -> None:
            try:
                status = load_status(self.root, cfg, version)
                base = load_base(self.root, version)
            except Exception as exc:  # noqa: BLE001 - shown instead of closing the console
                self.app.call_from_thread(
                    self.app.notify, f"Could not look up v{version}: {exc}", severity="error",
                    markup=False)
                return
            self.app.call_from_thread(self._show_recover, version, cfg, status, base)

        self.run_worker(work, thread=True, exclusive=True, group="recover-open")

    def _show_recover(self, version: str, cfg, status, base) -> None:
        if not self.is_current:
            return
        self.app.push_screen(
            ReleaseRecoverScreen(
                self.root,
                version,
                config=cfg,
                load_status=lambda *_a, **_k: status,
                do_warn=self._recover_warn,
                get_yank_steps=self._recover_yank_steps,
                do_wait_yanked=self._recover_wait_yanked,
                do_deprecate_npm=self._recover_deprecate_npm,
                load_patch_base=lambda *_a, **_k: base,
                start_patch=self._start_patch_release,
                open_url=self._open_url,
            )
        )

    def _start_patch_release(self, version: str, notes_hint: str) -> None:
        choice = ReleaseChoice(version=version, mode=self.chosen_mode(), notes_hint=notes_hint)
        self.dismiss(None)
        self._start_release(choice)

    def action_close(self) -> None:
        if self._has_unsaved():
            self._show_confirm(True)
            return
        self.dismiss(None)

    # -- set up: the form ---------------------------------------------------

    def _load_setup(self) -> release_config.ReleaseConfig:
        """The saved file, or what detection suggests when there is none."""
        if self._given_config and self._cfg is not None:
            return self._cfg
        if (self.root / release_config.CONFIG_PATH).exists():
            try:
                return release_config.load(self.root)
            except release_config.ConfigError as exc:
                self._setup_error = str(exc)
        self._suggested = True
        return release_config.detect(self.root)

    def _compose_setup(self) -> ComposeResult:
        cfg = self._load_setup()
        self._setup_base = cfg
        t = cfg.targets
        ticked = {"github": t.github, "pypi": t.pypi, "npm": t.npm, "docker": t.docker,
                  "homebrew": t.homebrew, CUSTOM: bool(t.custom)}
        note = self._setup_error or (SUGGESTED if self._suggested else "")
        with VerticalScroll(id="rs-body"):
            yield Static(note, id="rs-source", markup=False)
            for key, label in TARGETS:
                with Horizontal(classes="rs-row"):
                    yield Checkbox(label, ticked[key], id=f"rs-t-{key}")
                    yield Static(self._target_text(key, ticked[key]), id=f"rs-s-{key}",
                                 markup=False)
                    yield Button("Set up…", id=f"rs-setup-{key}")
            yield Static("", id="rs-why", markup=False)
            yield Label("Mode")
            yield Select([(m, m) for m in release_config.MODES], value=cfg.mode,
                         allow_blank=False, id="rs-mode")
            yield Label("When GitHub has no runner")
            yield Select([(c, c) for c in release_config.NO_RUNNER_CHOICES],
                         value=cfg.on_no_runner, allow_blank=False, id="rs-no-runner")
            yield Label("Branch")
            yield Input(cfg.branch, id="rs-branch")
            yield Checkbox("Release when a plan completes", cfg.start_after_plan,
                           id="rs-after-plan")
            yield Checkbox("Bring in main before releasing", cfg.bring_in_main,
                           id="rs-bring-in")
            yield Checkbox("Keep a record of each release", cfg.record, id="rs-record")
            yield Checkbox("Check release notes with a second agent", cfg.notes_review,
                           id="rs-notes-review")
            yield Label("Reviewer")
            reviewers = [(name, name) for name in self._enabled_agents]
            reviewers.append(("Any other agent", ""))
            reviewer = cfg.notes_reviewer if cfg.notes_reviewer in self._enabled_agents else ""
            yield Select(reviewers, value=reviewer, allow_blank=False, id="rs-notes-reviewer")
            yield Label("Checks (one per line)")
            yield TextArea("\n".join(cfg.checks), id="rs-checks")
            yield Label("Warn checks (one per line)")
            yield TextArea("\n".join(cfg.warn_checks), id="rs-warn-checks")
            yield from self._compose_check_suggestions(cfg)
            yield Label("CI jobs to ignore (one per line): a job name as GitHub shows it, such as test (windows-latest, 3.13), or a whole workflow name")
            yield TextArea("\n".join(cfg.ci_ignore), id="rs-ci-ignore")
            yield Label("Notes path")
            yield Input(cfg.notes, id="rs-notes")
            yield Label("After-commands (one per line)")
            yield TextArea("\n".join(cfg.after), id="rs-after")
            with Vertical(id="rs-gh", classes="-hidden"):
                yield Label("GitHub")
                yield Static("", id="rs-gh-status", markup=False)
                yield Static("", id="rs-gh-code", markup=False, classes="-hidden")
                yield Static(BREW_HINT, id="rs-gh-install", markup=False, classes="-hidden")
                yield Button("Copy", id="rs-gh-copy", classes="-hidden")
                yield Button("Sign in", id="rs-gh-signin", classes="-hidden")
                with Vertical(id="rs-gh-create-box", classes="-hidden"):
                    yield Label("Repository name")
                    yield Input(self.root.name, id="rs-gh-name")
                    yield Select([("Private", PRIVATE), ("Public", PUBLIC)], value=PRIVATE,
                                 allow_blank=False, id="rs-gh-visibility")
                    yield Label("Description")
                    yield Input("", id="rs-gh-description")
                    yield Button("Create repository", id="rs-gh-create")
                with Vertical(id="rs-gh-prot-box", classes="-hidden"):
                    yield Label("GitHub's own protection")
                    yield Static(PROTECTION_NOTE, id="rs-gh-prot-note", markup=False)
                    for key, label in PROTECTION_LABELS:
                        yield Static(label, id=f"rs-gh-prot-{key}", markup=False)
                        yield Button("Turn on", id=f"rs-gh-prot-on-{key}",
                                     classes="-hidden")
                    yield Static("", id="rs-gh-prot-msg", markup=False)
                    with Vertical(id="rs-gh-branch-box", classes="-hidden"):
                        yield Static("", id="rs-gh-branch-status", markup=False)
                        yield Static("", id="rs-gh-branch-note", markup=False)
                        yield Button("Protect main…", id="rs-gh-branch-protect",
                                     classes="-hidden")
                        yield Button("Undo", id="rs-gh-branch-undo", classes="-hidden")
                        with Vertical(id="rs-gh-branch-confirm", classes="-hidden"):
                            yield Static("", id="rs-gh-branch-preview", markup=False)
                            yield Button("Protect", id="rs-gh-branch-confirm-yes",
                                         variant="primary")
                            yield Button("Cancel", id="rs-gh-branch-confirm-no")
                        yield Static("", id="rs-gh-branch-msg", markup=False)
                yield Button("Ask agent", id="rs-gh-ask")
                yield Static("", id="rs-gh-reply", markup=False)
            with Vertical(id="rs-pypi", classes="-hidden"):
                yield Label("PyPI")
                yield Static("", id="rs-pypi-status", markup=False)
                yield Button("Add workflow", id="rs-pypi-add", classes="-hidden")
                yield Button("Open pypi.org", id="rs-pypi-open")
                yield Button("Ask agent", id="rs-pypi-ask")
                yield Static("", id="rs-pypi-reply", markup=False)
            with Vertical(id="rs-npm", classes="-hidden"):
                yield Label("npm")
                yield Static("", id="rs-npm-status", markup=False)
                yield Button("Add workflow", id="rs-npm-add", classes="-hidden")
                yield Button("Open npmjs.com", id="rs-npm-open")
                yield Button("Ask agent", id="rs-npm-ask")
                yield Static("", id="rs-npm-reply", markup=False)
            docker = cfg.targets.docker_options
            with Vertical(id="rs-docker", classes="-hidden"):
                yield Label("Docker")
                yield Static("", id="rs-docker-status", markup=False)
                yield Checkbox("GHCR", "ghcr" in docker.registries, id="rs-docker-ghcr")
                yield Checkbox("Docker Hub", "dockerhub" in docker.registries,
                               id="rs-docker-hub")
                yield Input(docker.image, placeholder="Image name (default: owner/repo)",
                            id="rs-docker-image")
                yield Button("Add workflow", id="rs-docker-add", classes="-hidden")
                yield Button("Draft Dockerfile", id="rs-docker-draft")
                yield TextArea("", read_only=True, id="rs-docker-draft-view",
                               classes="-hidden")
                yield Button("Save as Dockerfile", id="rs-docker-save", classes="-hidden")
                yield Button("Discard", id="rs-docker-discard", classes="-hidden")
                yield Input(placeholder="Docker Hub username", id="rs-docker-user")
                yield Input(placeholder="Docker Hub access token", password=True,
                            id="rs-docker-token")
                yield Button("Store as GitHub secrets", id="rs-docker-store")
                yield Button("Ask agent", id="rs-docker-ask")
                yield Static("", id="rs-docker-reply", markup=False)
            brew = cfg.targets.homebrew_options
            with Vertical(id="rs-brew", classes="-hidden"):
                yield Label("Homebrew")
                yield Static("", id="rs-brew-status", markup=False)
                yield Input(brew.tap, placeholder="Tap (default: owner/homebrew-tap)",
                            id="rs-brew-tap")
                yield Input(brew.formula, placeholder="Formula (default: project name)",
                            id="rs-brew-formula")
                yield Static(homebrew_target.PUBLIC_NOTE, markup=False)
                yield Button("Create tap", id="rs-brew-create")
                yield Button("Draft formula", id="rs-brew-draft")
                yield TextArea("", read_only=True, id="rs-brew-draft-view", classes="-hidden")
                yield Button("Push to tap", id="rs-brew-push", classes="-hidden")
                yield Button("Discard", id="rs-brew-discard", classes="-hidden")
                yield Static("", id="rs-brew-install", markup=False)
                yield Button("Copy", id="rs-brew-copy", classes="-hidden")
                yield Button("Ask agent", id="rs-brew-ask")
                yield Static("", id="rs-brew-reply", markup=False)
            with Vertical(id="rs-custom", classes="-hidden"):
                yield Label("Custom")
                yield Static(_custom_text(cfg.targets.custom), id="rs-custom-list", markup=False)
                yield Select([(e.name, e.name) for e in cfg.targets.custom],
                             prompt="Choose an entry to edit or remove", id="rs-custom-pick")
                yield Input(placeholder="Name", id="rs-custom-name")
                yield Input(placeholder="Command to run", id="rs-custom-run")
                yield Input(placeholder="Verify command (optional)", id="rs-custom-verify")
                yield Button("Add", id="rs-custom-add")
                yield Button("Edit", id="rs-custom-edit")
                yield Button("Remove", id="rs-custom-remove")
                yield Static("", id="rs-custom-msg", markup=False)
            yield from security_screens.compose_security_setup(cfg.security)
            yield Static(HOOK_OFF_LINE, id="rs-sec-hook-offer", markup=False, classes="-hidden")
            yield Button("Turn on", id="rs-sec-hook-turn-on", classes="-hidden")
            yield from self._compose_workflows_setup()
            yield from self._compose_project_files_setup()
            yield Static("", id="rs-status", markup=False)
            yield Button("Save", id="rs-save", variant="success")

    def _compose_check_suggestions(self, cfg: release_config.ReleaseConfig) -> ComposeResult:
        self._suggest_try_buttons.clear()
        self._suggest_add_buttons.clear()
        self._suggest_results.clear()
        suggestions = release_ready.suggest_checks(self.root, cfg)
        if not suggestions:
            return
        with Vertical(id="rs-suggest"):
            yield Label("Suggested checks")
            for idx, s in enumerate(suggestions):
                try_id = f"rs-suggest-try-{idx}"
                add_id = f"rs-suggest-add-{idx}"
                self._suggest_try_buttons[try_id] = (idx, s)
                self._suggest_add_buttons[add_id] = (idx, s)
                with Horizontal(classes="rs-suggest-row", id=f"rs-suggest-row-{idx}"):
                    yield Static(f"{s.name}: {s.command} ({s.why})", id=f"rs-suggest-text-{idx}",
                                 markup=False)
                    yield Button("Try it", id=try_id)
                    yield Button("Add", id=add_id)
            yield Static("", id="rs-suggest-output", markup=False)
            yield Static("", id="rs-suggest-msg", markup=False)

    def _run_try_check(self, command: str) -> tuple[int, str]:
        if self._try_check is not None:
            return self._try_check(command)
        proc = subprocess.run(
            command, shell=True, cwd=self.root, capture_output=True, text=True, check=False,
            encoding="utf-8", errors="replace", timeout=600,
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        return proc.returncode, out

    def _try_suggestion(self, idx: int, suggestion: release_ready.Suggestion) -> None:
        button = self.query_one(f"#rs-suggest-try-{idx}", Button)
        button.disabled = True
        self.query_one("#rs-suggest-msg", Static).update(f"Running {suggestion.command}…")

        def show(code: int, output: str) -> None:
            if not self.is_mounted:
                return
            button.disabled = False
            self._suggest_results[idx] = code
            tail = "\n".join(output.splitlines()[-PREVIEW_LINES:])
            self.query_one("#rs-suggest-output", Static).update(tail)
            status = "passed" if code == 0 else f"failed (exit {code})"
            self.query_one("#rs-suggest-msg", Static).update(f"{suggestion.name}: {status}")

        def work() -> None:
            try:
                code, output = self._run_try_check(suggestion.command)
            except Exception as exc:  # noqa: BLE001 - a check that can't run is a failed one
                code, output = 1, str(exc)
            self.app.call_from_thread(show, code, output)

        self.run_worker(work, thread=True, group=f"suggest-try-{idx}")

    def _add_suggestion(self, idx: int, suggestion: release_ready.Suggestion) -> None:
        code = self._suggest_results.get(idx)
        if code is not None and code != 0:
            area = self.query_one("#rs-warn-checks", TextArea)
            existing = _lines(area.text)
            if suggestion.command not in existing:
                area.load_text("\n".join((*existing, suggestion.command)))
            self.query_one("#rs-suggest-msg", Static).update(
                "It fails today, so it's added as a warning. Move it to Checks once it passes."
            )
        else:
            area = self.query_one("#rs-checks", TextArea)
            existing = _lines(area.text)
            if suggestion.command not in existing:
                area.load_text("\n".join((*existing, suggestion.command)))
            self.query_one("#rs-suggest-msg", Static).update(
                f"Added {suggestion.command} to Checks."
            )
        self.query_one(f"#rs-suggest-row-{idx}", Horizontal).add_class("-hidden")

    def _compose_workflows_setup(self) -> ComposeResult:
        self._wf_perm_buttons.clear()
        unpinned = [u for u in release_pins.scan(self.root) if u.applicable and not u.pinned]
        perm_findings = release_pins.permissions(self.root)
        dep_text = release_workflows.dependabot_text(self.root)
        attest_plan = release_workflows.plan_attestations(self.root)
        with Vertical(id="rs-workflows"):
            yield Label("Workflows")
            with Vertical(id="rs-wf-list"):
                if unpinned:
                    n = len(unpinned)
                    noun = "action is" if n == 1 else "actions are"
                    with Horizontal(classes="rs-wf-row", id="rs-wf-row-pin"):
                        yield Static(f"{n} {noun} not pinned", id="rs-wf-text-pin", markup=False)
                        yield Button("Pin…", id="rs-wf-pin")
                for idx, finding in enumerate(perm_findings):
                    btn_id = f"rs-wf-perm-{idx}"
                    self._wf_perm_buttons[btn_id] = finding.file
                    with Horizontal(classes="rs-wf-row", id=f"rs-wf-row-perm-{idx}"):
                        yield Static(
                            finding.message or f"{finding.file.name} has no permissions set",
                            id=f"rs-wf-text-perm-{idx}",
                            markup=False,
                        )
                        yield Button("Set read-only…", id=btn_id)
                if dep_text:
                    dep_label = (
                        "Dependabot is missing ecosystems"
                        if release_workflows.dependabot_path(self.root).is_file()
                        else "No Dependabot file"
                    )
                    with Horizontal(classes="rs-wf-row", id="rs-wf-row-dependabot"):
                        yield Static(dep_label, id="rs-wf-text-dependabot", markup=False)
                        yield Button("Add…", id="rs-wf-dependabot")
                if attest_plan is not None:
                    with Horizontal(classes="rs-wf-row", id="rs-wf-row-attest"):
                        yield Static(
                            "Your publish workflow doesn't attest its files",
                            id="rs-wf-text-attest",
                            markup=False,
                        )
                        yield Button("Show the change", id="rs-wf-attest")
                if not unpinned and not perm_findings and not dep_text and attest_plan is None:
                    yield Static("Workflows look good.", id="rs-wf-empty", markup=False)
            with Vertical(id="rs-wf-diff-box", classes="-hidden"):
                yield Static("", id="rs-wf-diff-title", markup=False)
                yield TextArea("", read_only=True, id="rs-wf-diff-view")
                with Horizontal(classes="rs-wf-row"):
                    yield Button("Apply", id="rs-wf-apply", variant="primary")
                    yield Button("Cancel", id="rs-wf-cancel")
            yield Static("", id="rs-wf-msg", markup=False)

    def _show_wf_diff(self, title: str, diff_text: str, pending: tuple[str, object]) -> None:
        self._wf_pending = pending
        self.query_one("#rs-wf-diff-title", Static).update(title)
        self.query_one("#rs-wf-diff-view", TextArea).load_text(diff_text)
        self.query_one("#rs-wf-apply", Button).remove_class("-hidden")
        self.query_one("#rs-wf-diff-box", Vertical).remove_class("-hidden")
        self.query_one("#rs-wf-msg", Static).update("")

    def _cancel_wf_pending(self) -> None:
        self._wf_pending = None
        self.query_one("#rs-wf-diff-box", Vertical).add_class("-hidden")

    def _preview_wf_pin(self) -> None:
        run = self._pins_run or release_ready.default_run
        self.query_one("#rs-wf-msg", Static).update("Asking GitHub for the commits…")

        def show(changes: list[release_pins.Change]) -> None:
            if not self.is_mounted:
                return
            if not changes:
                self.query_one("#rs-wf-msg", Static).update(
                    "Could not resolve any unpinned actions.")
                return
            self._show_wf_diff("Pin actions", release_pins.diff(self.root, changes),
                               ("pin", changes))

        self.run_worker(
            lambda: self.app.call_from_thread(show, release_pins.plan(self.root, run=run)),
            thread=True, exclusive=True, group="wf-pin")

    def _preview_wf_permissions(self, btn_id: str, rel_file: Path) -> None:
        try:
            change = release_pins.add_permissions(self.root, rel_file)
        except release_pins.PinApplyError as exc:
            self.query_one("#rs-wf-msg", Static).update(str(exc))
            return
        diff_text = release_pins.diff(self.root, [change])
        self._show_wf_diff(f"Set read-only permissions for {rel_file.name}", diff_text,
                           ("permissions", (btn_id, [change])))

    def _preview_wf_dependabot(self) -> None:
        diff_text = release_workflows.dependabot_diff(self.root)
        if not diff_text:
            self.query_one("#rs-wf-msg", Static).update("Dependabot is already up to date.")
            return
        self._show_wf_diff("Dependabot", diff_text, ("dependabot", None))

    def _preview_wf_attest(self) -> None:
        plan = release_workflows.plan_attestations(self.root)
        if plan is None:
            self.query_one("#rs-wf-msg", Static).update("Publish workflow already attests its files.")
            return
        if plan.can_apply:
            self._show_wf_diff(f"Attest {plan.file.name}", plan.diff, ("attest", plan))
            return
        self._wf_pending = None
        self.query_one("#rs-wf-diff-title", Static).update(
            f"Add these lines to {plan.file.name} by hand"
        )
        self.query_one("#rs-wf-diff-view", TextArea).load_text(plan.manual_lines)
        self.query_one("#rs-wf-apply", Button).add_class("-hidden")
        self.query_one("#rs-wf-diff-box", Vertical).remove_class("-hidden")
        self.query_one("#rs-wf-msg", Static).update("")

    def _apply_wf_pending(self) -> None:
        if self._wf_pending is None:
            return
        kind, payload = self._wf_pending
        self._wf_pending = None
        self.query_one("#rs-wf-diff-box", Vertical).add_class("-hidden")
        changed_files: list[str] = []
        if kind == "pin":
            changes = payload
            release_pins.apply(self.root, changes)
            changed_files = sorted({c.file.as_posix() for c in changes})
            left = sum(u.applicable and not u.pinned for u in release_pins.scan(self.root))
            self.query_one("#rs-wf-text-pin", Static).update(
                f"✓ Pinned {len(changes)}; {left} could not be looked up" if left
                else "✓ Actions pinned (done)")
            self.query_one("#rs-wf-pin", Button).set_class(not left, "-hidden")
        elif kind == "permissions":
            btn_id, changes = payload
            release_pins.apply(self.root, changes)
            changed_files = sorted({c.file.as_posix() for c in changes})
            idx = btn_id[len("rs-wf-perm-"):]
            self.query_one(f"#rs-wf-text-perm-{idx}", Static).update(
                f"✓ {changes[0].file.name} permissions set (done)"
            )
            self.query_one(f"#{btn_id}", Button).add_class("-hidden")
        elif kind == "dependabot":
            written = release_workflows.apply_dependabot(self.root)
            if written is not None:
                changed_files = [written.relative_to(self.root).as_posix()]
            self.query_one("#rs-wf-text-dependabot", Static).update("✓ Dependabot added (done)")
            self.query_one("#rs-wf-dependabot", Button).add_class("-hidden")
        elif kind == "attest":
            plan = payload
            written = release_workflows.apply_attestations(self.root, plan)
            changed_files = [written.relative_to(self.root).as_posix()]
            self.query_one("#rs-wf-text-attest", Static).update("✓ Publish workflow attests its files (done)")
            self.query_one("#rs-wf-attest", Button).add_class("-hidden")
        if changed_files:
            self.query_one("#rs-wf-msg", Static).update(
                f"Changed {', '.join(changed_files)}; commit it with your next change."
            )

    def _compose_project_files_setup(self) -> ComposeResult:
        has_sec = release_projectfiles.has_security_md(self.root)
        cl_target, cl_foreign = release_projectfiles.changelog_target(self.root)
        has_cl = cl_target.is_file()
        with Vertical(id="rs-project-files"):
            yield Label("Project files")
            if not has_sec:
                with Horizontal(classes="rs-pf-row", id="rs-pf-row-security"):
                    yield Static("No SECURITY.md", id="rs-pf-text-security", markup=False)
                    yield Button("Add…", id="rs-pf-security-add")
                with Vertical(id="rs-pf-security-box", classes="-hidden"):
                    yield Label("Security contact (email or URL)")
                    yield Input("", placeholder="security@example.com",
                                id="rs-pf-security-contact")
                    yield Checkbox("Use GitHub private vulnerability reporting", False,
                                   id="rs-pf-security-private")
                    yield TextArea(
                        release_projectfiles.security_text("", private_reporting=False),
                        read_only=True,
                        id="rs-pf-security-preview",
                    )
                    with Horizontal(classes="rs-pf-row"):
                        yield Button("Create", id="rs-pf-security-create", variant="primary")
                        yield Button("Cancel", id="rs-pf-security-cancel")
            if not has_cl:
                cl_label = (
                    f"CHANGELOG.md was not written by whyline; offering {cl_target.name} instead"
                    if cl_foreign
                    else "No changelog"
                )
                with Horizontal(classes="rs-pf-row", id="rs-pf-row-changelog"):
                    yield Static(cl_label, id="rs-pf-text-changelog", markup=False)
                    yield Button("Build from release notes…", id="rs-pf-changelog-build")
                with Vertical(id="rs-pf-changelog-box", classes="-hidden"):
                    yield Static(cl_target.name, id="rs-pf-changelog-title", markup=False)
                    yield TextArea("", read_only=True, id="rs-pf-changelog-preview")
                    with Horizontal(classes="rs-pf-row"):
                        yield Button("Create and keep it updated", id="rs-pf-changelog-create",
                                     variant="primary")
                        yield Button("Cancel", id="rs-pf-changelog-cancel")
            if has_sec and has_cl:
                yield Static("Project files look good.", id="rs-pf-empty", markup=False)
            yield Static("", id="rs-pf-msg", markup=False)

    def _open_security_md_box(self) -> None:
        self._update_security_md_preview()
        self.query_one("#rs-pf-security-box", Vertical).remove_class("-hidden")
        self.query_one("#rs-pf-msg", Static).update("")

    def _update_security_md_preview(self) -> None:
        try:
            contact = self.query_one("#rs-pf-security-contact", Input).value
            private = self.query_one("#rs-pf-security-private", Checkbox).value
            preview = self.query_one("#rs-pf-security-preview", TextArea)
        except NoMatches:
            return
        preview.load_text(release_projectfiles.security_text(contact, private_reporting=private))

    def _create_security_md(self) -> None:
        contact = self.query_one("#rs-pf-security-contact", Input).value
        private = self.query_one("#rs-pf-security-private", Checkbox).value
        if not contact.strip() and not private:
            self.query_one("#rs-pf-msg", Static).update(
                "Type a security contact, or use GitHub's private reporting.")
            return
        text = release_projectfiles.security_text(contact, private_reporting=private)
        release_projectfiles.write_security_md(self.root, text)
        self.query_one("#rs-pf-security-box", Vertical).add_class("-hidden")
        self.query_one("#rs-pf-security-add", Button).add_class("-hidden")
        self.query_one("#rs-pf-text-security", Static).update("✓ SECURITY.md created")
        self.query_one("#rs-pf-msg", Static).update(
            "Created SECURITY.md; commit it with your next change."
        )

    def _open_changelog_box(self) -> None:
        target, _ = release_projectfiles.changelog_target(self.root)
        text = release_projectfiles.changelog(self.root, self._collect())
        self.query_one("#rs-pf-changelog-title", Static).update(target.name)
        self.query_one("#rs-pf-changelog-preview", TextArea).load_text(text)
        self.query_one("#rs-pf-changelog-box", Vertical).remove_class("-hidden")
        self.query_one("#rs-pf-msg", Static).update("")

    def _create_changelog(self) -> None:
        cfg = self._collect()
        written = release_projectfiles.write_changelog(self.root, cfg)
        updated = replace(cfg, changelog=True)
        release_config.save(self.root, updated)
        self._cfg = updated
        self._setup_base = updated
        self._saved_form = updated
        self.query_one("#rs-pf-changelog-box", Vertical).add_class("-hidden")
        self.query_one("#rs-pf-changelog-build", Button).add_class("-hidden")
        self.query_one("#rs-pf-text-changelog", Static).update(f"✓ {written.name} created")
        self.query_one("#rs-pf-msg", Static).update(
            f"Created {written.name} and enabled changelog updates; commit it with your next change."
        )

    def _collect(self) -> release_config.ReleaseConfig:
        """The form as a config; unticked Custom drops the custom targets."""
        def box(name: str) -> bool:
            return self.query_one(f"#rs-t-{name}", Checkbox).value

        base = self._setup_base
        mode = self.query_one("#rs-mode", Select).value
        no_runner = self.query_one("#rs-no-runner", Select).value
        targets = replace(
            base.targets,
            github=box("github"), pypi=box("pypi"), npm=box("npm"),
            docker=box("docker"), homebrew=box("homebrew"),
            docker_options=self._docker_options(base.targets.docker_options),
            homebrew_options=self._homebrew_options(base.targets.homebrew_options),
            custom=base.targets.custom if box(CUSTOM) else (),
        )
        return replace(
            base,
            mode=str(mode) if mode in release_config.MODES else base.mode,
            on_no_runner=(str(no_runner) if no_runner in release_config.NO_RUNNER_CHOICES
                          else base.on_no_runner),
            branch=self.query_one("#rs-branch", Input).value.strip() or base.branch,
            start_after_plan=self.query_one("#rs-after-plan", Checkbox).value,
            bring_in_main=self.query_one("#rs-bring-in", Checkbox).value,
            record=self.query_one("#rs-record", Checkbox).value,
            notes_review=self.query_one("#rs-notes-review", Checkbox).value,
            notes_reviewer=str(self.query_one("#rs-notes-reviewer", Select).value or ""),
            checks=_lines(self.query_one("#rs-checks", TextArea).text),
            warn_checks=_lines(self.query_one("#rs-warn-checks", TextArea).text),
            ci_ignore=_lines(self.query_one("#rs-ci-ignore", TextArea).text),
            notes=self.query_one("#rs-notes", Input).value.strip() or base.notes,
            after=_lines(self.query_one("#rs-after", TextArea).text),
            targets=targets,
            security=security_screens.collect_security(self, base.security),
        )

    def _docker_options(self, base: release_config.DockerTarget) -> release_config.DockerTarget:
        try:
            regs = tuple(name for name, box in (("ghcr", "#rs-docker-ghcr"),
                                                ("dockerhub", "#rs-docker-hub"))
                         if self.query_one(box, Checkbox).value)
            image = self.query_one("#rs-docker-image", Input).value.strip()
        except NoMatches:
            return base
        return release_config.DockerTarget(registries=regs or ("ghcr",), image=image)

    def _homebrew_options(self, base: release_config.HomebrewTarget
                          ) -> release_config.HomebrewTarget:
        try:
            tap = self.query_one("#rs-brew-tap", Input).value.strip()
            formula = self.query_one("#rs-brew-formula", Input).value.strip()
        except NoMatches:
            return base
        return release_config.HomebrewTarget(tap=tap, formula=formula)

    def _has_unsaved(self) -> bool:
        if self._saved_form is None:
            return False
        try:
            return self._collect() != self._saved_form
        except NoMatches:
            return False

    def _show_confirm(self, show: bool) -> None:
        self.query_one("#rs-confirm", Horizontal).set_class(not show, "-hidden")

    def _set_status(self, text: str) -> None:
        self.query_one("#rs-status", Static).update(text)

    # -- set up: target status ----------------------------------------------

    def _target_text(self, key: str, ticked: bool) -> str:
        """Nothing for an unticked target; else the saved result of its last check."""
        if not ticked:
            return ""
        return release_state.target_line(self._target_results.get(key))

    def _show_target_rows(self) -> None:
        for key, _ in TARGETS:
            ticked = self.query_one(f"#rs-t-{key}", Checkbox).value
            self.query_one(f"#rs-s-{key}", Static).update(self._target_text(key, ticked))

    def on_tabbed_content_tab_activated(self, event: TabbedContent.TabActivated) -> None:
        if event.pane.id == "setup-tab":
            self._start_target_check()

    def _start_target_check(self) -> None:
        cfg = self._collect()
        keys = [key for key, _ in TARGETS if self.query_one(f"#rs-t-{key}", Checkbox).value]
        if not keys:
            return
        try:
            version = self.current_version()
        except Exception:  # noqa: BLE001 - the items say what they could not read
            version = ""
        self.run_worker(lambda: self._targets_in_thread(keys, cfg, version), thread=True,
                        exclusive=True, group="release-targets", name="release-targets")

    def _default_target_items(self, key: str, cfg: release_config.ReleaseConfig,
                              version: str) -> list[release_ready.ReadyItem]:
        run = release_ready.default_run
        if key == "github":
            items = [release_ready._gh_installed(self.root, cfg, version, run),
                     release_ready._gh_auth(self.root, cfg, version, run),
                     release_ready._origin(self.root, cfg, version, run)]
            return [item for item in items if item is not None]
        target = release_targets.REGISTRY.get(key)
        if target is None:
            return []
        return target.ready_items(self.root, cfg, version, run=run,
                                  fetch=release_ready.default_fetch)

    def _targets_in_thread(self, keys: list[str], cfg: release_config.ReleaseConfig,
                           version: str) -> None:
        check = self._target_check or self._default_target_items
        for key in keys:
            try:
                items = check(key, cfg, version)
            except Exception as exc:  # noqa: BLE001
                items = [release_ready.ReadyItem(key, False, f"could not check: {exc}")]
            failed = next((item for item in items if not item.ok), None)
            status = release_state.TargetStatus(
                failed is None, failed.text if failed else "",
                datetime.now().astimezone().isoformat(timespec="seconds"))
            try:
                release_state.save_target(self.root, key, status)
            except OSError:
                pass  # shown for now; just not remembered
            self.app.call_from_thread(self._show_target, key, status)

    def _show_target(self, key: str, status: release_state.TargetStatus) -> None:
        self._target_results[key] = status
        try:
            self._show_target_rows()
        except NoMatches:
            pass  # the popup closed while the check ran

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if event.checkbox.id == "rs-pf-security-private":
            self._update_security_md_preview()
            return
        if not (event.checkbox.id or "").startswith("rs-t-"):
            return
        self._show_target_rows()
        others = any(self.query_one(f"#rs-t-{key}", Checkbox).value
                     for key, _ in TARGETS if key != "github")
        github = self.query_one("#rs-t-github", Checkbox)
        why = self.query_one("#rs-why", Static)
        if others and not github.value:
            github.value = True
            why.update(GITHUB_WHY)
        elif not others:
            why.update("")

    def _save_setup(self) -> bool:
        cfg = release_config.normalise(self._collect())
        try:
            release_config.save(self.root, cfg)
        except (OSError, release_config.ConfigError) as exc:
            self._set_status(f"Could not save: {exc}")
            return False
        self._cfg = cfg
        self._setup_base = cfg
        hook_note = security_screens.apply_commit_hook(self.root, cfg.security)
        self._suggested = False
        self.query_one("#rs-source", Static).update("")
        github = self.query_one("#rs-t-github", Checkbox)
        if cfg.targets.github != github.value:
            github.value = cfg.targets.github
        self._saved_form = self._collect()
        self._show_confirm(False)
        self._refresh_hook_ui()
        self._set_status(f"Saved to {release_config.CONFIG_PATH.as_posix()}."
                         + (f" {hook_note}" if hook_note else ""))
        self._invalidate()
        self._show_steps()
        return True

    def _refresh_hook_ui(self) -> None:
        is_foreign = hook.foreign(self.root)
        is_on = hook.installed(self.root)
        is_off = not is_on and not is_foreign
        self.query_one("#rs-sec-hook-line", Static).update(
            FOREIGN_HOOK_LINE if is_foreign else "")
        self.query_one("#rs-sec-hook-line", Static).set_class(not is_foreign, "-hidden")
        self.query_one("#rs-sec-hook-copy", Button).set_class(not is_foreign, "-hidden")
        self.query_one("#rs-sec-hook-offer", Static).set_class(not is_off, "-hidden")
        self.query_one("#rs-sec-hook-turn-on", Button).set_class(not is_off, "-hidden")

    def _turn_on_hook(self) -> None:
        self.query_one("#rs-sec-pre-commit", Checkbox).value = True
        self._save_setup()

    def _setup_target(self, key: str) -> None:
        if key == "pypi":
            self.query_one("#rs-pypi", Vertical).remove_class("-hidden")
            self._refresh_pypi()
            return
        if key == "npm":
            self.query_one("#rs-npm", Vertical).remove_class("-hidden")
            self._refresh_npm()
            return
        if key == "docker":
            self.query_one("#rs-docker", Vertical).remove_class("-hidden")
            self._refresh_docker()
            return
        if key == "homebrew":
            self.query_one("#rs-brew", Vertical).remove_class("-hidden")
            self._refresh_brew()
            return
        if key == CUSTOM:
            self.query_one("#rs-custom", Vertical).remove_class("-hidden")
            return
        if key != "github":
            self.query_one(f"#rs-s-{key}", Static).update(PART_2)
            return
        self.query_one("#rs-gh", Vertical).remove_class("-hidden")
        self._refresh_github()

    # -- set up: Custom -----------------------------------------------------

    def _custom_message(self, text: str) -> None:
        self.query_one("#rs-custom-msg", Static).update(text)

    def _fill_custom(self, name: str) -> None:
        entry = next((e for e in self._setup_base.targets.custom if e.name == name), None)
        if entry is None:
            return
        self.query_one("#rs-custom-name", Input).value = entry.name
        self.query_one("#rs-custom-run", Input).value = entry.run
        self.query_one("#rs-custom-verify", Input).value = entry.verify

    def _change_custom(self, action: str) -> None:
        """Add, Edit or Remove one entry and save the list at once. Only the list is
        written; the rest of the form stays as the last save left it."""
        entries = list(self._setup_base.targets.custom)
        picked = self.query_one("#rs-custom-pick", Select).value
        picked = picked if isinstance(picked, str) else ""
        name = self.query_one("#rs-custom-name", Input).value.strip()
        command = self.query_one("#rs-custom-run", Input).value.strip()
        verify = self.query_one("#rs-custom-verify", Input).value.strip()
        names = [e.name for e in entries]
        if action != "add" and picked not in names:
            self._custom_message("Choose an entry first.")
            return
        if action == "remove":
            entries = [e for e in entries if e.name != picked]
        else:
            if not name or not command:
                self._custom_message("Enter a name and a command.")
                return
            if name in names and (action == "add" or name != picked):
                self._custom_message(f"There is already an entry called {name}.")
                return
            entry = release_config.CustomTarget(name, command, verify)
            if action == "add":
                entries.append(entry)
            else:
                entries = [entry if e.name == picked else e for e in entries]
        base = self._setup_base
        cfg = release_config.normalise(replace(
            base, targets=replace(base.targets, custom=tuple(entries))))
        try:
            release_config.save(self.root, cfg)
        except (OSError, release_config.ConfigError) as exc:
            self._custom_message(f"Could not save: {exc}")
            return
        self._setup_base = self._cfg = cfg
        if self._saved_form is not None:
            self._saved_form = replace(self._saved_form, targets=replace(
                self._saved_form.targets, custom=cfg.targets.custom,
                github=cfg.targets.github))
        for key, value in ((CUSTOM, bool(cfg.targets.custom)), ("github", cfg.targets.github)):
            box = self.query_one(f"#rs-t-{key}", Checkbox)
            if box.value != value and (value or key == CUSTOM):
                box.value = value
        self.query_one("#rs-custom-list", Static).update(_custom_text(cfg.targets.custom))
        self.query_one("#rs-custom-pick", Select).set_options(
            [(e.name, e.name) for e in cfg.targets.custom])
        for field_id in ("name", "run", "verify"):
            self.query_one(f"#rs-custom-{field_id}", Input).value = ""
        self._custom_message({"add": "Added.", "edit": "Saved.", "remove": "Removed."}[action])
        self._invalidate()
        self._show_steps()

    # -- set up: GitHub -----------------------------------------------------

    def _run_kwargs(self) -> dict:
        return {"run": self._gh_run} if self._gh_run is not None else {}

    def _refresh_github(self) -> None:
        self.query_one("#rs-gh-status", Static).update("Checking GitHub…")
        self.run_worker(self._status_in_thread, thread=True, exclusive=True,
                        group="rs-gh-status", name="release-gh-status")

    def _status_in_thread(self) -> None:
        try:
            found = setup_github.status(self.root, **self._run_kwargs())
        except Exception as exc:  # noqa: BLE001 - shown in the panel
            self.app.call_from_thread(self._github_failed, str(exc))
            return
        self.app.call_from_thread(self._show_github, found)

    def _github_failed(self, message: str) -> None:
        self._gh_error = message
        self.query_one("#rs-gh-status", Static).update(f"Could not check GitHub: {message}")

    def _show_github(self, found: setup_github.GitHubStatus) -> None:
        self._gh_status = found
        if not found.gh_installed:
            line = "gh is not installed."
        elif not found.signed_in:
            line = "gh is installed; not signed in."
        else:
            who = found.user or "unknown user"
            line = f"Signed in as {who}."
        origin = found.origin_url or "none"
        self.query_one("#rs-gh-status", Static).update(f"{line}\nOrigin: {origin}")

        def show(widget_id: str, visible: bool) -> None:
            self.query_one(widget_id).set_class(not visible, "-hidden")

        show("#rs-gh-install", not found.gh_installed)
        show("#rs-gh-copy", not found.gh_installed)
        show("#rs-gh-signin", found.gh_installed and not found.signed_in)
        show("#rs-gh-create-box",
             found.gh_installed and found.signed_in and not found.origin_url)
        self._gh_repo = (setup_github.owner_repo(found.origin_url)
                         if found.signed_in else "")
        show("#rs-gh-prot-box", bool(self._gh_repo))
        if self._gh_repo:
            self._load_protection()

    def _load_protection(self) -> None:
        repo = self._gh_repo
        self.run_worker(lambda: self._protection_in_thread(repo), thread=True,
                        exclusive=True, group="rs-gh-prot", name="release-gh-protection")

    def _branch_name(self) -> str:
        try:
            branch = self.query_one("#rs-branch", Input).value.strip()
        except NoMatches:
            branch = ""
        return branch or self._setup_base.branch or "main"

    def _protection_in_thread(self, repo: str, enable: str = "") -> None:
        error = ""
        branch = self._setup_base.branch or "main"
        deliver_pr = False
        branch_rule: dict | str | None = None
        try:
            if enable:
                error = setup_github.enable_protection(repo, enable, **self._run_kwargs())
            states = setup_github.protection_status(repo, **self._run_kwargs())
            if not enable:
                deliver_pr = delivery.deliver_as(self.root, **self._run_kwargs()) == "pr"
                if deliver_pr:
                    branch_rule = setup_github.branch_protection(
                        repo, branch, **self._run_kwargs()
                    )
        except Exception as exc:  # noqa: BLE001 - shown in the panel
            self.app.call_from_thread(self._show_protection, {}, str(exc), False, branch, None)
            return
        self.app.call_from_thread(
            self._show_protection, states, error, deliver_pr, branch, branch_rule,
            update_branch=not enable,
        )

    def _start_protection(self, key: str) -> None:
        if not self._gh_repo or key not in setup_github.PROTECTIONS:
            return
        self.query_one(f"#rs-gh-prot-on-{key}", Button).disabled = True
        self.query_one("#rs-gh-prot-msg", Static).update("Turning on…")
        repo = self._gh_repo
        self.run_worker(lambda: self._protection_in_thread(repo, key), thread=True,
                        exclusive=True, group="rs-gh-prot", name="release-gh-protect")

    def _show_protection(
        self,
        states: dict,
        error: str,
        deliver_pr: bool = False,
        branch: str = "main",
        branch_rule: dict | str | None = None,
        *,
        update_branch: bool = True,
    ) -> None:
        self.query_one("#rs-gh-prot-msg", Static).update(error)
        for key, label in PROTECTION_LABELS:
            state = states.get(key, setup_github.UNAVAILABLE)
            self.query_one(f"#rs-gh-prot-{key}", Static).update(f"{label}: {state}")
            button = self.query_one(f"#rs-gh-prot-on-{key}", Button)
            button.disabled = False
            button.set_class(state != setup_github.OFF, "-hidden")
        if update_branch:
            self._show_branch_protection(deliver_pr, branch, branch_rule, "")

    def _show_branch_protection(
        self,
        deliver_pr: bool,
        branch: str,
        rule: dict | str | None,
        error: str,
    ) -> None:
        try:
            box = self.query_one("#rs-gh-branch-box", Vertical)
        except NoMatches:
            return
        box.set_class(not deliver_pr, "-hidden")
        if not deliver_pr:
            return
        self.query_one("#rs-gh-branch-note", Static).update(
            f"With {branch} protected, releases go through a small pull request."
        )
        self.query_one("#rs-gh-branch-msg", Static).update(error)
        protect_btn = self.query_one("#rs-gh-branch-protect", Button)
        undo_btn = self.query_one("#rs-gh-branch-undo", Button)
        protect_btn.label = f"Protect {branch}…"
        protect_btn.disabled = False
        undo_btn.disabled = False
        if rule is None:
            self.query_one("#rs-gh-branch-status", Static).update(f"{branch} is not protected")
            protect_btn.remove_class("-hidden")
            undo_btn.add_class("-hidden")
        elif isinstance(rule, dict):
            self.query_one("#rs-gh-branch-status", Static).update(f"{branch} is protected")
            protect_btn.add_class("-hidden")
            undo_btn.remove_class("-hidden")
        else:
            self.query_one("#rs-gh-branch-status", Static).update(
                f"{branch} protection: unavailable"
            )
            protect_btn.add_class("-hidden")
            undo_btn.add_class("-hidden")

    def _start_branch_preview(self) -> None:
        if not self._gh_repo:
            return
        repo = self._gh_repo
        branch = self._branch_name()
        self.query_one("#rs-gh-branch-protect", Button).disabled = True
        self.query_one("#rs-gh-branch-msg", Static).update("Checking latest CI run…")
        self.run_worker(
            lambda: self._branch_preview_in_thread(repo, branch),
            thread=True, exclusive=True, group="rs-gh-branch", name="release-gh-branch-preview",
        )

    def _branch_preview_in_thread(self, repo: str, branch: str) -> None:
        checks = setup_github.latest_branch_checks(repo, branch, **self._run_kwargs())
        self.app.call_from_thread(self._show_branch_preview, branch, checks)

    def _show_branch_preview(self, branch: str, checks: list[str]) -> None:
        self._branch_checks = checks
        self.query_one("#rs-gh-branch-protect", Button).disabled = False
        self.query_one("#rs-gh-branch-msg", Static).update("")
        self.query_one("#rs-gh-branch-preview", Static).update(
            setup_github.protection_summary(branch, checks)
        )
        self.query_one("#rs-gh-branch-confirm", Vertical).remove_class("-hidden")

    def _start_branch_protect(self) -> None:
        if not self._gh_repo:
            return
        repo = self._gh_repo
        branch = self._branch_name()
        checks = list(self._branch_checks)
        self.query_one("#rs-gh-branch-confirm", Vertical).add_class("-hidden")
        self.query_one("#rs-gh-branch-protect", Button).disabled = True
        self.query_one("#rs-gh-branch-msg", Static).update(f"Protecting {branch}…")
        self.run_worker(
            lambda: self._branch_mutate_in_thread(repo, branch, protect=True, checks=checks),
            thread=True, exclusive=True, group="rs-gh-branch", name="release-gh-branch-protect",
        )

    def _start_branch_unprotect(self) -> None:
        if not self._gh_repo:
            return
        repo = self._gh_repo
        branch = self._branch_name()
        self.query_one("#rs-gh-branch-undo", Button).disabled = True
        self.query_one("#rs-gh-branch-msg", Static).update(f"Restoring {branch}…")
        self.run_worker(
            lambda: self._branch_mutate_in_thread(repo, branch, protect=False, checks=[]),
            thread=True, exclusive=True, group="rs-gh-branch", name="release-gh-branch-unprotect",
        )

    def _branch_mutate_in_thread(
        self, repo: str, branch: str, *, protect: bool, checks: list[str]
    ) -> None:
        if protect:
            error = setup_github.protect_branch(
                repo, branch, checks, root=self.root, **self._run_kwargs()
            )
        else:
            error = setup_github.unprotect_branch(
                repo, branch, root=self.root, **self._run_kwargs()
            )
        rule = setup_github.branch_protection(repo, branch, **self._run_kwargs())
        self.app.call_from_thread(self._show_branch_protection, True, branch, rule, error)

    def _start_sign_in(self) -> None:
        self.query_one("#rs-gh-signin", Button).disabled = True
        self.query_one("#rs-gh-status", Static).update("Signing in; finish in your browser…")
        self.run_worker(self._sign_in_in_thread, thread=True, exclusive=True,
                        group="rs-gh-action", name="release-gh-sign-in")

    def _sign_in_in_thread(self) -> None:
        def on_line(line: str) -> None:
            self.app.call_from_thread(self._sign_in_line, line)

        kwargs = ({"run_streaming": self._gh_run_streaming}
                  if self._gh_run_streaming is not None else {})
        try:
            code = setup_github.sign_in(on_line=on_line, **kwargs)
        except Exception as exc:  # noqa: BLE001
            self.app.call_from_thread(self._sign_in_done, 1, str(exc))
            return
        self.app.call_from_thread(self._sign_in_done, code, "")

    def _sign_in_line(self, line: str) -> None:
        if re.search(r"\b[A-Z0-9]{4}-[A-Z0-9]{4}\b", line):
            code = self.query_one("#rs-gh-code", Static)
            code.update(line.strip())
            code.remove_class("-hidden")

    def _sign_in_done(self, code: int, error: str) -> None:
        self.query_one("#rs-gh-signin", Button).disabled = False
        self.query_one("#rs-gh-code", Static).add_class("-hidden")
        if code == 0:
            self._gh_error = ""
            self._refresh_github()
            return
        self._gh_error = error or f"gh sign in ended with exit code {code}"
        self.query_one("#rs-gh-status", Static).update(f"Sign in failed: {self._gh_error}")

    def _start_create(self) -> None:
        name = self.query_one("#rs-gh-name", Input).value.strip()
        private = self.query_one("#rs-gh-visibility", Select).value != PUBLIC
        description = self.query_one("#rs-gh-description", Input).value.strip()
        self.query_one("#rs-gh-create", Button).disabled = True
        self.query_one("#rs-gh-status", Static).update("Creating the repository…")
        self.run_worker(lambda: self._create_in_thread(name, private, description),
                        thread=True, exclusive=True, group="rs-gh-action",
                        name="release-gh-create")

    def _create_in_thread(self, name: str, private: bool, description: str) -> None:
        try:
            url = setup_github.create_repo(self.root, name, private=private,
                                           description=description, **self._run_kwargs())
        except setup_github.SetupError as exc:
            self.app.call_from_thread(self._create_done, "", str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            self.app.call_from_thread(self._create_done, "", str(exc))
            return
        self.app.call_from_thread(self._create_done, url, "")

    def _create_done(self, url: str, error: str) -> None:
        self.query_one("#rs-gh-create", Button).disabled = False
        if error:
            self._gh_error = error
            self.query_one("#rs-gh-status", Static).update(error)
            return
        self._gh_error = ""
        self._set_status(f"Created {url}" if url else "Created the repository.")
        self._refresh_github()

    def _ask_prompt(self) -> str:
        found = self._gh_status
        if found is None:
            state = "GitHub status has not been checked yet."
        else:
            state = (f"gh installed: {found.gh_installed}; signed in: {found.signed_in}; "
                     f"user: {found.user or 'none'}; origin: {found.origin_url or 'none'}; "
                     f"origin is GitHub: {found.origin_is_github}.")
        return ("I am setting up GitHub releases for this project. "
                f"{state}\nLast error: {self._gh_error or 'none'}\n"
                "Explain what to do next in plain words. Answer in text only: do not run "
                "commands and do not change files.")

    def _start_ask(self, prefix: str = "rs-gh", prompt: str | None = None) -> None:
        self.query_one(f"#{prefix}-ask", Button).disabled = True
        self.query_one(f"#{prefix}-reply", Static).update("Asking…")
        prompt = self._ask_prompt() if prompt is None else prompt
        self.run_worker(lambda: self._ask_in_thread(prompt, prefix), thread=True,
                        exclusive=True, group=f"{prefix}-ask", name=f"release-{prefix}-ask")

    def _ask_in_thread(self, prompt: str, prefix: str = "rs-gh") -> None:
        try:
            turn = self._chat_turn
            if turn is None:
                from whyline.console import adapters
                turn = adapters.run_chat_turn
            agent = self._agent
            if agent is None:
                from whyline import model
                agent = model.resolve(self.root)[0]
            event = turn(self.root, agent=agent, prompt=prompt)
            text = str(getattr(event, "text", event))
        except Exception as exc:  # noqa: BLE001
            text = f"Could not ask the agent: {exc}"
        self.app.call_from_thread(self._show_reply, text, prefix)

    def _show_reply(self, text: str, prefix: str = "rs-gh") -> None:
        self.query_one(f"#{prefix}-ask", Button).disabled = False
        self.query_one(f"#{prefix}-reply", Static).update(text)

    # -- set up: PyPI -------------------------------------------------------

    def _pypi_ask_prompt(self) -> str:
        lines = "\n".join(self._pypi_lines) or "PyPI status has not been checked yet."
        return ("I am setting up PyPI releases with a trusted publisher for this project. "
                f"Current status:\n{lines}\nExplain what to do next on pypi.org in plain "
                "words. Answer in text only: do not run commands and do not change files.")

    def _refresh_pypi(self) -> None:
        self.query_one("#rs-pypi-status", Static).update("Checking PyPI…")
        self.run_worker(self._pypi_in_thread, thread=True, exclusive=True,
                        group="rs-pypi-status", name="release-pypi-status")

    def _pypi_in_thread(self) -> None:
        try:
            lines = self._pypi.setup_status(self.root, self._config(),
                                            **self._run_kwargs_or_default())
        except Exception as exc:  # noqa: BLE001 - shown in the panel
            self.app.call_from_thread(self._show_pypi, [f"Could not check PyPI: {exc}"], False)
            return
        has_workflow = pypi_target.workflow_path(self.root) is not None
        self.app.call_from_thread(self._show_pypi, lines, has_workflow)

    def _run_kwargs_or_default(self) -> dict:
        return {"run": self._gh_run or release_ready.default_run}

    def _show_pypi(self, lines: list[str], has_workflow: bool) -> None:
        self._pypi_lines = lines
        self.query_one("#rs-pypi-status", Static).update("\n".join(lines))
        self.query_one("#rs-pypi-add", Button).set_class(has_workflow, "-hidden")

    def _add_pypi_workflow(self) -> None:
        try:
            path = pypi_target.add_workflow(self.root)
        except OSError as exc:
            self.query_one("#rs-pypi-reply", Static).update(f"Could not add the workflow: {exc}")
            return
        self.query_one("#rs-pypi-reply", Static).update(
            f"Added {path.relative_to(self.root).as_posix()}. Commit it with the release.")
        self._refresh_pypi()

    def _open_pypi(self) -> None:
        opener = self._open_url or (lambda url: subprocess.run(["open", url], check=False))
        try:
            opener(pypi_target.PUBLISHING_URL)
        except OSError as exc:
            self.query_one("#rs-pypi-reply", Static).update(f"Could not open the page: {exc}")

    # -- set up: npm --------------------------------------------------------

    def _npm_ask_prompt(self) -> str:
        lines = "\n".join(self._npm_lines) or "npm status has not been checked yet."
        return ("I am setting up npm releases with a trusted publisher for this project. "
                f"Current status:\n{lines}\nExplain what to do next on npmjs.com in plain "
                "words. Answer in text only: do not run commands and do not change files.")

    def _refresh_npm(self) -> None:
        self.query_one("#rs-npm-status", Static).update("Checking npm…")
        self.run_worker(self._npm_in_thread, thread=True, exclusive=True,
                        group="rs-npm-status", name="release-npm-status")

    def _npm_in_thread(self) -> None:
        try:
            lines = self._npm.setup_status(self.root, self._config(),
                                           **self._run_kwargs_or_default())
        except Exception as exc:  # noqa: BLE001 - shown in the panel
            self.app.call_from_thread(self._show_npm, [f"Could not check npm: {exc}"], False)
            return
        has_workflow = npm_target.workflow_path(self.root) is not None
        self.app.call_from_thread(self._show_npm, lines, has_workflow)

    def _show_npm(self, lines: list[str], has_workflow: bool) -> None:
        self._npm_lines = lines
        self.query_one("#rs-npm-status", Static).update("\n".join(lines))
        self.query_one("#rs-npm-add", Button).set_class(has_workflow, "-hidden")

    def _add_npm_workflow(self) -> None:
        try:
            path = npm_target.add_workflow(self.root)
        except OSError as exc:
            self.query_one("#rs-npm-reply", Static).update(f"Could not add the workflow: {exc}")
            return
        self.query_one("#rs-npm-reply", Static).update(
            f"Added {path.relative_to(self.root).as_posix()}. Commit it with the release.")
        self._refresh_npm()

    def _open_npm(self) -> None:
        opener = self._open_url or (lambda url: subprocess.run(["open", url], check=False))
        try:
            opener(npm_target.PUBLISHING_URL)
        except OSError as exc:
            self.query_one("#rs-npm-reply", Static).update(f"Could not open the page: {exc}")

    # -- set up: Docker -----------------------------------------------------

    def _docker_ask_prompt(self) -> str:
        lines = "\n".join(self._docker_lines) or "Docker status has not been checked yet."
        return ("I am setting up Docker image releases for this project. "
                f"Current status:\n{lines}\nExplain what to do next in plain words. "
                "Answer in text only: do not run commands and do not change files.")

    def _docker_reply(self, text: str) -> None:
        self.query_one("#rs-docker-reply", Static).update(text)

    def _refresh_docker(self) -> None:
        self.query_one("#rs-docker-status", Static).update("Checking Docker…")
        cfg = self._collect()
        self.run_worker(lambda: self._docker_in_thread(cfg), thread=True, exclusive=True,
                        group="rs-docker-status", name="release-docker-status")

    def _docker_in_thread(self, cfg: release_config.ReleaseConfig) -> None:
        try:
            lines = docker_target.DockerTarget().setup_status(
                self.root, cfg, **self._run_kwargs_or_default())
        except Exception as exc:  # noqa: BLE001 - shown in the panel
            self.app.call_from_thread(self._show_docker, [f"Could not check Docker: {exc}"],
                                      False)
            return
        has_workflow = docker_target.workflow_path(self.root) is not None
        self.app.call_from_thread(self._show_docker, lines, has_workflow)

    def _show_docker(self, lines: list[str], has_workflow: bool) -> None:
        self._docker_lines = lines
        self.query_one("#rs-docker-status", Static).update("\n".join(lines))
        self.query_one("#rs-docker-add", Button).set_class(has_workflow, "-hidden")

    def _add_docker_workflow(self) -> None:
        try:
            path = docker_target.add_workflow(self.root, self._collect(),
                                              **self._run_kwargs_or_default())
        except OSError as exc:
            self._docker_reply(f"Could not add the workflow: {exc}")
            return
        self._docker_reply(
            f"Added {path.relative_to(self.root).as_posix()}. Commit it with the release.")
        self._refresh_docker()

    def _start_docker_draft(self) -> None:
        self.query_one("#rs-docker-draft", Button).disabled = True
        self._docker_reply("Drafting a Dockerfile…")
        self.run_worker(self._draft_in_thread, thread=True, exclusive=True,
                        group="rs-docker-draft", name="release-docker-draft")

    def _draft_in_thread(self) -> None:
        try:
            ask = self._docker_ask or release_plan.default_ask_agent(self.root)
            text = docker_target.draft_dockerfile(self.root, ask_agent=ask)
        except Exception as exc:  # noqa: BLE001
            self.app.call_from_thread(self._show_draft, "", f"Could not draft: {exc}")
            return
        self.app.call_from_thread(self._show_draft, text, "")

    def _show_draft(self, text: str, error: str) -> None:
        self.query_one("#rs-docker-draft", Button).disabled = False
        self._docker_draft = text
        view = self.query_one("#rs-docker-draft-view", TextArea)
        view.load_text(text)
        for widget in ("#rs-docker-draft-view", "#rs-docker-save", "#rs-docker-discard"):
            self.query_one(widget).set_class(not text, "-hidden")
        self._docker_reply(error or "Review the draft, then save or discard it.")

    def _save_docker_draft(self) -> None:
        path = self.root / "Dockerfile"
        if path.exists():
            self._docker_reply("A Dockerfile already exists; it was not changed.")
            return
        try:
            path.write_text(self._docker_draft, encoding="utf-8")
            release_config.add_pending(self.root, path)
        except OSError as exc:
            self._docker_reply(f"Could not save the Dockerfile: {exc}")
            return
        self._show_draft("", "")
        self._docker_reply("Saved Dockerfile. Commit it with the release.")
        self._refresh_docker()

    def _discard_docker_draft(self) -> None:
        self._show_draft("", "")
        self._docker_reply("Draft discarded.")

    def _store_docker_secrets(self) -> None:
        user = self.query_one("#rs-docker-user", Input)
        token = self.query_one("#rs-docker-token", Input)
        run = self._docker_run or docker_target.stdin_run
        try:
            docker_target.store_dockerhub_secrets(self.root, user.value, token.value, run=run)
        except Exception as exc:  # noqa: BLE001 - messages never carry the token
            self._docker_reply(str(exc))
            return
        finally:
            token.value = ""
        self._docker_reply("Stored DOCKERHUB_USERNAME and DOCKERHUB_TOKEN as GitHub secrets.")
        self._refresh_docker()

    # -- set up: Homebrew ---------------------------------------------------

    def _brew_ask_prompt(self) -> str:
        lines = "\n".join(self._brew_lines) or "Homebrew status has not been checked yet."
        return ("I am setting up Homebrew releases through a tap repository for this project. "
                f"Current status:\n{lines}\nExplain what to do next in plain words. "
                "Answer in text only: do not run commands and do not change files.")

    def _brew_reply(self, text: str) -> None:
        self.query_one("#rs-brew-reply", Static).update(text)

    def _brew_names(self) -> tuple[str, str]:
        cfg, run = self._collect(), self._run_kwargs_or_default()["run"]
        return (homebrew_target.tap_repo(self.root, cfg, run),
                homebrew_target.formula_name(self.root, cfg, run))

    def _refresh_brew(self) -> None:
        self.query_one("#rs-brew-status", Static).update("Checking Homebrew…")
        cfg = self._collect()
        self.run_worker(lambda: self._brew_in_thread(cfg), thread=True, exclusive=True,
                        group="rs-brew-status", name="release-brew-status")

    def _brew_in_thread(self, cfg: release_config.ReleaseConfig) -> None:
        run = self._run_kwargs_or_default()["run"]
        try:
            lines = self._homebrew.setup_status(self.root, cfg, run=run)
            install = "\n".join(homebrew_target.install_lines(self.root, cfg, run))
        except Exception as exc:  # noqa: BLE001 - shown in the panel
            self.app.call_from_thread(self._show_brew, [f"Could not check Homebrew: {exc}"], "")
            return
        self.app.call_from_thread(self._show_brew, lines, install)

    def _show_brew(self, lines: list[str], install: str) -> None:
        self._brew_lines, self._brew_install = lines, install
        self.query_one("#rs-brew-status", Static).update("\n".join(lines))
        self.query_one("#rs-brew-install", Static).update(
            f"Users will run:\n{install}" if install else "")
        self.query_one("#rs-brew-copy", Button).set_class(not install, "-hidden")

    def _create_tap(self) -> None:
        repo, _ = self._brew_names()
        owner, _, name = repo.partition("/")
        run = self._run_kwargs_or_default()["run"]
        try:
            made = homebrew_target.create_tap(owner, name, run=run)
        except Exception as exc:  # noqa: BLE001
            self._brew_reply(str(exc))
            return
        self._brew_reply(f"Created {made} (public).")
        self._refresh_brew()

    def _start_brew_draft(self) -> None:
        self.query_one("#rs-brew-draft", Button).disabled = True
        self._brew_reply("Drafting a formula…")
        self.run_worker(self._brew_draft_in_thread, thread=True, exclusive=True,
                        group="rs-brew-draft", name="release-brew-draft")

    def _brew_draft_in_thread(self) -> None:
        try:
            ask = self._homebrew_ask or release_plan.default_ask_agent(self.root)
            _, formula = self._brew_names()
            text = homebrew_target.draft_formula(self.root, ask_agent=ask, formula=formula)
        except Exception as exc:  # noqa: BLE001
            self.app.call_from_thread(self._show_brew_draft, "", f"Could not draft: {exc}")
            return
        self.app.call_from_thread(self._show_brew_draft, text, "")

    def _show_brew_draft(self, text: str, error: str) -> None:
        self.query_one("#rs-brew-draft", Button).disabled = False
        self._brew_draft = text
        self.query_one("#rs-brew-draft-view", TextArea).load_text(text)
        for widget in ("#rs-brew-draft-view", "#rs-brew-push", "#rs-brew-discard"):
            self.query_one(widget).set_class(not text, "-hidden")
        self._brew_reply(error or "Review the draft, then push it to the tap or discard it.")

    def _push_brew_draft(self) -> None:
        repo, formula = self._brew_names()
        run = self._run_kwargs_or_default()["run"]
        try:
            homebrew_target.push_draft(self.root, repo, formula, self._brew_draft, run=run)
        except Exception as exc:  # noqa: BLE001
            self._brew_reply(str(exc))
            return
        self._show_brew_draft("", "")
        self._brew_reply(f"Pushed Formula/{formula}.rb to {repo}.")
        self._refresh_brew()

    def _discard_brew_draft(self) -> None:
        self._show_brew_draft("", "")
        self._brew_reply("Draft discarded.")

    # -- steps --------------------------------------------------------------

    def steps_text(self, version: str) -> str:
        if not version:
            return "Pick a valid version to see the steps."
        try:
            source = self._steps or (lambda v: _default_steps(self.root, self._config(), v))
            steps = source(version)
        except Exception as exc:  # noqa: BLE001
            return f"Could not list the steps: {exc}"
        lines = [f"Steps for {version}:"]
        for title, irreversible in steps:
            lines.append(f"  {IRREVERSIBLE_MARK} {title} (cannot be undone)" if irreversible
                         else f"    {title}")
        return "\n".join(lines)

    def _show_steps(self) -> None:
        self.query_one("#release-steps", Static).update(self.steps_text(self.chosen_version()))

    # -- check --------------------------------------------------------------

    def _run_check(self) -> None:
        version = self.chosen_version()
        if not version:
            self.query_one("#release-check-result", Static).update("Pick a valid version first.")
            return
        self.query_one("#release-check", Button).disabled = True
        self.query_one("#release-start", Button).disabled = True
        self.query_one("#release-check-result", Static).update("Checking…")
        self.run_worker(lambda: self._check_in_thread(version), thread=True, exclusive=True,
                        name="release-check")

    def _check_in_thread(self, version: str) -> None:
        try:
            check = self._ready_check or (
                lambda v: release_ready.check(self.root, self._config(), v))
            items = list(check(version))
            if self._ready_check is None and not any(i.key == "security-hook" for i in items):
                items.append(hook.ready_item(self.root))
        except Exception as exc:  # noqa: BLE001
            items = [release_ready.ReadyItem("check", False, f"could not check: {exc}")]
        self.app.call_from_thread(self._show_check, version, items)
        if self._target_check is None and self._ready_check is not None:
            return  # a stand-in Check: do not run the real target checks beside it
        try:
            self._targets_in_thread(self._ticked_targets(), self._config(), version)
        except Exception:  # noqa: BLE001 - the Check result is already shown
            pass

    def _ticked_targets(self) -> list[str]:
        cfg = self._config()
        return [key for key, _ in TARGETS if getattr(cfg.targets, key, False)]

    def _show_check(self, version: str, items: list[release_ready.ReadyItem]) -> None:
        self.query_one("#release-check", Button).disabled = False
        if version != self.chosen_version():
            return  # the form moved on while the check ran
        self._items, self._checked_version = items, version
        lines = []
        for item in items:
            lines.append(f"{'✓' if item.ok else '✗'} {item.text}")
            if not item.ok and item.fix:
                lines.append(f"    {item.fix}")
        self.query_one("#release-check-result", Static).update("\n".join(lines))
        self._show_resolve_buttons(items)
        self.query_one("#release-start", Button).disabled = not (
            items and release_ready.ok(items))

    # -- resolve ------------------------------------------------------------

    def _show_resolve_buttons(self, items: list[release_ready.ReadyItem]) -> None:
        """One Resolve… per failed line; the first is the default button."""
        box = self.query_one("#release-resolve", Vertical)
        box.remove_children()
        self._resolve_gen += 1
        self._resolve_buttons = {}
        for item in items:
            if item.ok:
                continue
            button_id = f"release-resolve-{self._resolve_gen}-{len(self._resolve_buttons)}"
            self._resolve_buttons[button_id] = item
            first = len(self._resolve_buttons) == 1
            box.mount(Button(f"Resolve… {item.key}", id=button_id, classes="release-resolve",
                             variant="primary" if first else "default"))

    def _open_resolve(self, item: release_ready.ReadyItem) -> None:
        screen = ResolveScreen(self.root, self._config(), self._checked_version
                               or self.chosen_version(), item,
                               run=self._resolve_run, fetch=self._resolve_fetch)
        self.app.push_screen(screen, self._resolved)

    def _resolved(self, result: tuple[str, object] | None) -> None:
        self._show_history()
        if not result:
            return
        action, option = result
        if action == "recheck":
            self._run_check()
        elif action == "open":
            self._open_place(option)
        elif action == "version":
            self._use_version(str(option.id)[len("version-"):])
        elif action == "fix":
            begin = getattr(self.app, "_begin_resolve_fix", None)
            if begin is not None:
                begin(option, lambda kept: self._run_check() if kept else None)

    def _open_place(self, option: release_resolve.Option) -> None:
        if option.id == "open-security":
            self._open_security()
        elif option.id.startswith("open-setup-"):
            self.query_one(TabbedContent).active = "setup-tab"
        elif option.id in ("open-files", "open-relay", "open-relay-resolve"):
            self._open_console(option.id)
        else:
            self.query_one("#release-check-result", Static).update(
                f"{option.label}: open it from the console's main screen.")

    def _open_console(self, option_id: str) -> None:
        """Close the Release window and show the console's file pane or relay
        controls; for a paused relay, press its Resolve button."""
        app = self.app
        self.dismiss(None)
        if option_id == "open-files":
            select = getattr(app, "_select_file_choice", None)
            if select is not None:
                select("all")
        elif option_id == "open-relay-resolve":
            main = getattr(app, "_main", None)
            if main is not None:
                try:
                    button = main("#relay-resolve", Button)
                except Exception:  # noqa: BLE001 - not a console screen
                    return
                if not button.disabled:
                    button.press()

    def _use_version(self, version: str) -> None:
        self.query_one("#release-kind", Select).value = CUSTOM
        self.query_one("#release-custom", Input).value = version

    def _show_history(self) -> None:
        self.run_worker(self._history_in_thread, thread=True, exclusive=True,
                        group="release-history", name="release-history")

    def _history_in_thread(self) -> None:
        try:
            entries = release_resolve.history(
                self.root, run=self._resolve_run or release_ready.default_run)
        except Exception:  # noqa: BLE001 - the list is a convenience
            entries = []
        self.app.call_from_thread(self._fill_history, entries)

    def _fill_history(self, entries: list[release_resolve.Entry]) -> None:
        rows = [f"{e.time} · {e.key} · {e.option}"
                + (f" · {e.text}" if e.text else "") + f" ({e.result})" for e in entries]
        try:
            target = self.query_one("#release-history-text", Static)
        except NoMatches:  # the window closed while history was being read
            return
        target.update("\n".join(rows) or "Nothing has been resolved here yet.")

    # -- security -----------------------------------------------------------

    def _open_security(self) -> None:
        screen = (self._security_screen() if self._security_screen is not None
                  else ReleaseSecurityScreen(self.root, config=self._cfg))
        self.app.push_screen(screen)

    # -- start --------------------------------------------------------------

    def _start(self) -> None:
        version = self.chosen_version()
        if not (self._items and release_ready.ok(self._items)) or version != self._checked_version:
            return
        mode = self.chosen_mode()
        options = self._version_options()
        current = options.get(CURRENT, "")
        kind = self.query_one("#release-kind", Select).value
        if kind in release_version.BUMPS and current and self._current_has_notes(current) \
                and self._unreleased(options):
            def answered(use_current: bool | None) -> None:
                self._go(ReleaseChoice(current if use_current is not False else version, mode))

            self.app.push_screen(UnreleasedVersionScreen(current), answered)
            return
        self._go(ReleaseChoice(version, mode))

    def _current_has_notes(self, current: str) -> bool:
        try:
            path = release_plan.notes_file(self.root, self._config(), current)
        except Exception:  # noqa: BLE001 - no readable config: no question
            return False
        return path is not None and path.is_file()

    def _go(self, choice: ReleaseChoice) -> None:
        self.dismiss(None)
        self._start_release(choice)

    def _rehearse(self) -> None:
        if self._start_rehearse is None:
            return
        version = self.chosen_version()
        if not version:
            return
        choice = ReleaseChoice(version, self.chosen_mode())
        self.dismiss(None)
        self._start_rehearse(choice)


class RehearsalResultScreen(ModalScreen):
    """Shows the result of a release rehearsal.

    Dismisses with None on Close, or calls release_now(version) on Release now.
    """

    BINDINGS = [("escape", "close", "Close")]
    DEFAULT_CSS = """
    RehearsalResultScreen { align: center middle; }
    #rehearsal-box {
        width: 90%;
        max-width: 100;
        height: 90%;
        border: round $accent;
        background: $surface;
        padding: 1 2;
    }
    #rehearsal-body { height: 1fr; }
    #rehearsal-actions { height: auto; margin-top: 1; }
    """

    def __init__(
        self,
        result: release_rehearse.Rehearsal,
        *,
        release_now: Callable[[str], object] | None = None,
    ) -> None:
        super().__init__()
        self._result = result
        self._release_now = release_now

    def compose(self) -> ComposeResult:
        from whyline.release import cli as release_cli

        title = "Rehearsal" if self._result.ok else "Rehearsal failed"
        text = release_cli.format_rehearsal(self._result)
        with Vertical(id="rehearsal-box"):
            yield Label(title, id="rehearsal-title")
            with VerticalScroll(id="rehearsal-body"):
                yield Static(text, id="rehearsal-text", markup=False)
            with Horizontal(id="rehearsal-actions"):
                if self._result.ok and self._release_now is not None:
                    yield Button("Release now", id="rehearsal-release-now", variant="primary")
                yield Button("Close", id="rehearsal-close")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "rehearsal-close":
            self.action_close()
        elif event.button.id == "rehearsal-release-now":
            self.dismiss(None)
            if self._release_now is not None:
                self._release_now(self._result.version)

    def action_close(self) -> None:
        self.dismiss(None)


@dataclass(frozen=True)
class FixAsk:
    """A proposal the user accepted: the Fix instruction and what to record about it."""

    request: str
    resolution: release_resolve.Resolution
    text: str


class ResolveScreen(ModalScreen):
    """What is wrong with one failed check, and the options to put it right.

    Dismisses with None, or (action, option) where action is recheck, open, version or
    fix (the option is then a FixAsk). Nothing that changes the repository runs before
    Do it or Do this.
    """

    BINDINGS = [("escape", "close", "Close")]
    DEFAULT_CSS = """
    ResolveScreen { align: center middle; }
    #resolve-box { width: 90%; max-width: 100; height: 90%; border: round $accent;
                   background: $surface; padding: 1 2; }
    #resolve-body { height: 1fr; }
    #resolve-options, #resolve-actions, #resolve-after, #resolve-ask,
    #resolve-propose-actions { height: auto; }
    #resolve-title { text-style: bold; }
    #resolve-asking { height: auto; margin-top: 1; color: $accent; }
    #resolve-say { width: 1fr; }
    .-hidden { display: none; }
    """

    def __init__(self, root: Path | str, cfg: release_config.ReleaseConfig, version: str,
                 item: release_ready.ReadyItem, *, run: release_ready.Run | None = None,
                 fetch: release_ready.Fetch | None = None,
                 explain: Callable[[], release_resolve.Resolution] | None = None,
                 ask_agent: Callable[[str], str] | None = None) -> None:
        super().__init__()
        self.root = Path(root)
        self._cfg = cfg
        self._version = version
        self._item = item
        self._run = run or release_ready.default_run
        self._fetch = fetch or release_ready.default_fetch
        self._explain = explain
        self._ask_agent = ask_agent
        self._proposal: release_resolve.Proposal | None = None
        self._typed = ""
        self._res: release_resolve.Resolution | None = None
        self._option: release_resolve.Option | None = None
        self._buttons: dict[str, release_resolve.Option] = {}
        self._acted = False
        self._snapshot = ""
        self._working = False
        self._asking = False
        self._asked_at = 0.0
        self._asked_by = ""
        self._ticker = None
        self._gone = False

    def compose(self) -> ComposeResult:
        with Vertical(id="resolve-box"):
            yield Static(self._item.text, id="resolve-title", markup=False)
            yield Static("", id="resolve-asking", classes="-hidden", markup=False)
            with VerticalScroll(id="resolve-body"):
                yield Static("Reading…", id="resolve-facts", markup=False)
                yield Vertical(id="resolve-options")
                yield Static("", id="resolve-preview", classes="-hidden", markup=False)
                yield Input(placeholder="Commit message", id="resolve-message",
                            classes="-hidden")
                yield Static("", id="resolve-proposal", classes="-hidden", markup=False)
                yield Static("", id="resolve-result", markup=False)
            with Horizontal(id="resolve-propose-actions", classes="-hidden"):
                yield Button("Do this", id="resolve-dothis", variant="primary")
                yield Button("Change it", id="resolve-change")
                yield Button("Cancel", id="resolve-pcancel")
            with Horizontal(id="resolve-actions", classes="-hidden"):
                yield Button("Do it", id="resolve-do", variant="primary")
                yield Button("Cancel", id="resolve-cancel")
            with Horizontal(id="resolve-after", classes="-hidden"):
                yield Button("Undo", id="resolve-undo")
            with Horizontal(id="resolve-ask"):
                yield Input(placeholder="Say what you want to do", id="resolve-say")
                yield Button("Ask", id="resolve-ask-go", disabled=True)
            yield Button("Close", id="resolve-close")

    def on_mount(self) -> None:
        self._work(self._explain_in_thread)

    # -- work ---------------------------------------------------------------

    def _controls(self) -> list[Button]:
        ids = {"resolve-do", "resolve-cancel", "resolve-undo", "resolve-close",
               "resolve-dothis", "resolve-change", "resolve-pcancel", *self._buttons}
        return [b for b in self.query(Button) if b.id in ids]

    def _busy(self, busy: bool) -> None:
        self._working = busy
        for button in self._controls():
            # An agent asked only reads, so Close stays usable while it answers.
            button.disabled = busy and not (self._asking and button.id == "resolve-close")
        self._sync_ask()

    def _sync_ask(self) -> None:
        """Ask needs the facts read and something typed."""
        typed = bool(self.query_one("#resolve-say", Input).value.strip())
        self.query_one("#resolve-ask-go", Button).disabled = (
            self._working or self._res is None or not typed)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "resolve-say":
            event.stop()
            self._sync_ask()

    def _work(self, fn, *args) -> None:
        self._busy(True)
        self.run_worker(lambda: fn(*args), thread=True, exclusive=True, name="release-resolve")

    def _explain_in_thread(self) -> None:
        if self._explain is not None:
            res = self._explain()
        else:
            res = release_resolve.explain(self.root, self._cfg, self._version, self._item,
                                          run=self._run, fetch=self._fetch)
        self.app.call_from_thread(self._show_resolution, res)

    def _show_resolution(self, res: release_resolve.Resolution) -> None:
        self._res = res
        self.query_one("#resolve-title", Static).update(res.title)
        self.query_one("#resolve-facts", Static).update("\n".join(res.facts))
        options = sorted(res.options, key=lambda o: not o.recommended)
        box = self.query_one("#resolve-options", Vertical)
        for index, option in enumerate(options):
            button_id = f"resolve-opt-{index}"
            self._buttons[button_id] = option
            box.mount(Button(option.label, id=button_id,
                             variant="primary" if index == 0 else "default"))
        self._busy(False)

    # -- ask --------------------------------------------------------------

    def _ask(self, text: str) -> None:
        """Show what was asked and who is working on it, then ask."""
        self._typed = text
        self._asking = True
        self._asked_at = time.monotonic()
        self._asked_by = ""
        self.query_one("#resolve-say", Input).value = ""
        self.query_one("#resolve-result", Static).update("")
        self.query_one("#resolve-asking").remove_class("-hidden")
        self._tick()
        self._ticker = self.set_interval(1, self._tick)
        self._work(self._propose_in_thread, text)

    def _tick(self) -> None:
        who = self._asked_by or "The agent"
        seconds = int(time.monotonic() - self._asked_at)
        self.query_one("#resolve-asking", Static).update(
            f"You asked: {self._typed}\n{who} is working… {seconds}s")

    def _named(self, agent: str) -> None:
        if not self._gone and self._asking and agent:
            self._asked_by = agent
            self._tick()

    def _asked(self) -> None:
        """The agent answered or failed: keep the question, drop the working line."""
        self._asking = False
        if self._ticker is not None:
            self._ticker.stop()
            self._ticker = None
        self.query_one("#resolve-asking", Static).update(f"You asked: {self._typed}")

    def _propose_in_thread(self, text: str) -> None:
        try:
            ask = (self._ask_agent or getattr(self.app, "_release_ask_agent", None)
                   or release_plan.default_ask_agent(self.root, in_repo=True))
            agent = getattr(ask, "agent", None)
            if isinstance(agent, str):
                self.app.call_from_thread(self._named, agent)
            proposal = release_resolve.propose(self.root, self._res, text, ask_agent=ask,
                                               run=self._run)
        except Exception as exc:  # noqa: BLE001 - the agent may be missing or time out
            self.app.call_from_thread(self._propose_failed, str(exc) or "it failed")
            return
        self.app.call_from_thread(self._show_proposal, proposal, text)

    def _propose_failed(self, message: str) -> None:
        if self._gone:
            return
        self._asked()
        self.query_one("#resolve-result", Static).update(
            f"The agent could not answer: {message}")
        self._busy(False)

    def _show_proposal(self, proposal: release_resolve.Proposal, text: str) -> None:
        if self._gone:
            return
        self._asked()
        self._proposal = proposal
        self._typed = text
        if not proposal.answered:
            lines = ["The agent didn't give an answer. Change it to ask again."]
            if proposal.cause:
                lines += ["", "Its notes:", proposal.cause]
        elif proposal.steps:
            lines = [f"Cause: {proposal.cause or '(not known)'}", "", "Steps:"]
            lines += [f"{n}. {step}" for n, step in enumerate(proposal.steps, 1)]
        else:
            lines = [f"Cause: {proposal.cause or '(not known)'}", "", "No steps to take."]
        if proposal.refused:
            lines += ["", "Not done:"]
            lines += [f"- {release_resolve.refusal(step)}" for step in proposal.refused]
        self.query_one("#resolve-proposal", Static).update("\n".join(lines))
        self.query_one("#resolve-proposal").remove_class("-hidden")
        for widget_id in ("#resolve-options", "#resolve-ask"):
            self.query_one(widget_id).add_class("-hidden")
        self.query_one("#resolve-result", Static).update("")
        self.query_one("#resolve-propose-actions").remove_class("-hidden")
        for widget_id in ("#resolve-dothis", "#resolve-pcancel"):
            self.query_one(widget_id).set_class(not proposal.steps, "-hidden")
        # With steps the way out is Cancel; with none it is Close.
        self.query_one("#resolve-close").set_class(bool(proposal.steps), "-hidden")
        self._busy(False)

    def _leave_proposal(self) -> None:
        """Back to the box; what was typed stays."""
        self._proposal = None
        self.query_one("#resolve-say", Input).value = self._typed
        self.query_one("#resolve-proposal").add_class("-hidden")
        self.query_one("#resolve-propose-actions").add_class("-hidden")
        self.query_one("#resolve-options").remove_class("-hidden")
        self.query_one("#resolve-ask").remove_class("-hidden")
        self.query_one("#resolve-close").remove_class("-hidden")
        self.query_one("#resolve-result", Static).update("")

    def _do_this(self) -> None:
        if self._proposal is None or self._res is None or not self._proposal.steps:
            return
        request = release_resolve.fix_request(self._res, self._proposal, self._typed)
        self.dismiss(("fix", FixAsk(request, self._res, self._typed)))

    def _preview_in_thread(self, option: release_resolve.Option) -> None:
        shown = release_resolve.preview(self.root, self._cfg, self._version, option,
                                        run=self._run)
        self.app.call_from_thread(self._show_preview, option, shown)

    def _show_preview(self, option: release_resolve.Option,
                      shown: release_resolve.Preview) -> None:
        self._option = option
        lines = [*shown.lines, *(" ".join(argv) for argv in shown.argv)]
        self.query_one("#resolve-preview", Static).update("\n".join(lines))
        self.query_one("#resolve-preview").remove_class("-hidden")
        self.query_one("#resolve-message").set_class(option.needs != "message", "-hidden")
        self.query_one("#resolve-options").add_class("-hidden")
        self.query_one("#resolve-actions").remove_class("-hidden")
        self.query_one("#resolve-result", Static).update("")
        self._busy(False)

    def _apply_in_thread(self, option: release_resolve.Option, message: str) -> None:
        out = release_resolve.apply(self.root, self._cfg, self._version, option,
                                    message=message, run=self._run, fetch=self._fetch,
                                    key=self._item.key)
        self.app.call_from_thread(self._show_outcome, out)

    def _show_outcome(self, out: release_resolve.Outcome) -> None:
        self._acted = True
        self._snapshot = out.snapshot_id
        for widget_id in ("#resolve-preview", "#resolve-message", "#resolve-actions"):
            self.query_one(widget_id).add_class("-hidden")
        self.query_one("#resolve-result", Static).update(
            f"{'✓' if out.ok else '✗'} {out.text}")
        self.query_one("#resolve-after").set_class(not out.snapshot_id, "-hidden")
        self._busy(False)

    def _undo_in_thread(self, snapshot: str) -> None:
        text = release_resolve.undo(self.root, snapshot, run=self._run)
        self.app.call_from_thread(self._show_undone, text)

    def _show_undone(self, text: str) -> None:
        self.query_one("#resolve-result", Static).update(text)
        self.query_one("#resolve-after").add_class("-hidden")
        self._busy(False)

    # -- events -------------------------------------------------------------

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        button_id = event.button.id or ""
        if self._working and not (self._asking and button_id == "resolve-close"):
            return
        if button_id in self._buttons:
            self._pick(self._buttons[button_id])
        elif button_id == "resolve-do":
            self._do_it()
        elif button_id == "resolve-cancel":
            self._cancel()
        elif button_id == "resolve-undo":
            self._work(self._undo_in_thread, self._snapshot)
        elif button_id == "resolve-ask-go":
            self._ask(self.query_one("#resolve-say", Input).value.strip())
        elif button_id == "resolve-dothis":
            self._do_this()
        elif button_id == "resolve-change":
            self._leave_proposal()
        elif button_id == "resolve-pcancel":
            self.action_close()
        elif button_id == "resolve-close":
            self.action_close()

    def _pick(self, option: release_resolve.Option) -> None:
        if option.kind == "run":
            self._work(self._preview_in_thread, option)
        elif option.kind == "copy":
            self.app.copy_to_clipboard(self._item.fix or self._item.text)
            self.query_one("#resolve-result", Static).update("Copied.")
        elif option.kind in ("open", "version"):
            self.dismiss((option.kind, option))
        elif option.kind == "recheck":
            self.dismiss(("recheck", option))
        elif option.kind == "conflicts":
            self.app.push_screen(
                ConflictScreen(self.root, self._cfg, self._version, key=self._item.key,
                               run=self._run, fetch=self._fetch), self._conflicts_done)
        else:
            self.query_one("#resolve-result", Static).update(
                "Settle these from a terminal: whyline release resolve --conflicts")

    def _conflicts_done(self, result) -> None:
        if result and result[0] == "recheck":
            self._acted = True
            self.dismiss(("recheck", None))
        elif result and result[0] == "ask":
            box = self.query_one("#resolve-say", Input)
            box.value = f"Settle the conflict in {result[1]}"
            box.focus()
            self._sync_ask()

    def _do_it(self) -> None:
        option = self._option
        if option is None:
            return
        message = self.query_one("#resolve-message", Input).value.strip()
        if option.needs == "message" and not message:
            self.query_one("#resolve-result", Static).update("Type a commit message first")
            return
        self._work(self._apply_in_thread, option, message)

    def _cancel(self) -> None:
        self._option = None
        for widget_id in ("#resolve-preview", "#resolve-message", "#resolve-actions"):
            self.query_one(widget_id).add_class("-hidden")
        self.query_one("#resolve-options").remove_class("-hidden")
        self.query_one("#resolve-result", Static).update("")

    def action_close(self) -> None:
        if self._working and not self._asking:
            return
        # The agent may still answer; its reply is dropped once the window is gone.
        self._gone = True
        if self._ticker is not None:
            self._ticker.stop()
            self._ticker = None
        self.dismiss(("recheck", None) if self._acted else None)


class ConflictScreen(ModalScreen):
    """Settle the files that conflict when main is brought in.

    Dismisses with None, ("recheck", None) after a merge, or ("ask", path) for Ask an agent.
    Nothing touches the repository before Do it.
    """

    BINDINGS = [("escape", "close", "Close")]
    DEFAULT_CSS = """
    ConflictScreen { align: center middle; }
    #conflict-box { width: 90%; max-width: 110; height: 90%; border: round $accent;
                    background: $surface; padding: 1 2; }
    #conflict-body { height: 1fr; }
    #conflict-top, #conflict-actions, #conflict-after { height: auto; }
    #conflict-title { text-style: bold; }
    .conflict-file { height: auto; margin-bottom: 1; }
    .conflict-sides { height: auto; }
    .conflict-side { width: 1fr; border: round $primary; padding: 0 1; }
    .-hidden { display: none; }
    """

    def __init__(self, root: Path | str, cfg: release_config.ReleaseConfig, version: str, *,
                 key: str = "merge-conflict", run: release_ready.Run | None = None,
                 fetch: release_ready.Fetch | None = None) -> None:
        super().__init__()
        self.root = Path(root)
        self._cfg = cfg
        self._version = version
        self._key = key
        self._run = run or release_ready.default_run
        self._fetch = fetch or release_ready.default_fetch
        self._files: list[tuple[release_conflicts.Conflict, list]] = []
        self._picks: dict[str, str] = {}
        self._pending: dict[str, str] = {}
        self._snapshot = ""
        self._merged = False
        self._working = False

    def compose(self) -> ComposeResult:
        with Vertical(id="conflict-box"):
            yield Static("Settle the conflicts", id="conflict-title", markup=False)
            with Horizontal(id="conflict-top"):
                yield Button("Open both", id="conflict-open", disabled=True)
                yield Button("Merge now", id="conflict-merge", variant="primary", disabled=True)
            with VerticalScroll(id="conflict-body"):
                yield Static("Reading…", id="conflict-status", markup=False)
                yield Vertical(id="conflict-files")
                yield Vertical(id="conflict-both", classes="-hidden")
                yield Static("", id="conflict-preview", classes="-hidden", markup=False)
                yield Static("", id="conflict-result", markup=False)
            with Horizontal(id="conflict-actions", classes="-hidden"):
                yield Button("Do it", id="conflict-do", variant="primary")
                yield Button("Cancel", id="conflict-cancel")
            with Horizontal(id="conflict-after", classes="-hidden"):
                yield Button("Undo the merge", id="conflict-undo")
            yield Button("Close", id="conflict-close")

    def on_mount(self) -> None:
        self._work(self._read_in_thread)

    # -- work ---------------------------------------------------------------

    def _busy(self, busy: bool) -> None:
        self._working = busy
        for button in self.query(Button):
            if button.id not in ("conflict-merge", "conflict-open"):
                button.disabled = busy
        self._refresh_merge()

    def _work(self, fn, *args) -> None:
        self._busy(True)
        self.run_worker(lambda: fn(*args), thread=True, exclusive=True, name="release-conflicts")

    def _read_in_thread(self) -> None:
        try:
            self._fetch(self.root, self._cfg.branch)
        except Exception:  # noqa: BLE001 - read what is already here
            pass
        try:
            found = release_conflicts._scan(self.root, self._cfg.branch, self._run)  # noqa: SLF001
        except Exception as exc:  # noqa: BLE001
            self.app.call_from_thread(self._show_files, None, str(exc) or "it failed")
            return
        self.app.call_from_thread(self._show_files, found, "")

    def _show_files(self, found, error: str) -> None:
        status = self.query_one("#conflict-status", Static)
        if found is None:
            status.update(f"✗ {error}")
        elif not found:
            status.update(f"Nothing conflicts with origin/{self._cfg.branch}")
        else:
            self._files = list(found)
            status.update("")
            files = self.query_one("#conflict-files", Vertical)
            both = self.query_one("#conflict-both", Vertical)
            for index, (conflict, segments) in enumerate(self._files):
                if conflict.default:
                    self._picks[conflict.path] = conflict.default
                files.mount(self._file_row(index, conflict))
                both.mount(self._both_row(conflict, segments))
            self.query_one("#conflict-open", Button).disabled = False
        self._busy(False)

    def _file_row(self, index: int, conflict) -> Vertical:
        places = f"{conflict.places} place{'s' if conflict.places != 1 else ''}"
        children: list = [Static(f"{conflict.path}: {places} ({conflict.kind})", markup=False)]
        if conflict.reading:
            children.append(Static(conflict.reading, markup=False))
        if conflict.kind == "lines":
            children.append(Select(
                [(CHOICE_LABELS[c], c) for c in conflict.choices],
                value=conflict.default or Select.BLANK, prompt="Choose",
                id=f"conflict-pick-{index}"))
        hand = Vertical(
            Static(BY_HAND, markup=False),
            Static(f"git merge origin/{self._cfg.branch}\n"
                   f"# fix {conflict.path}, then:\n"
                   f"git add {conflict.path} && git commit", markup=False),
            Button("Ask an agent", id=f"conflict-ask-{index}"),
            id=f"conflict-hand-{index}", classes="" if conflict.kind != "lines" else "-hidden")
        children.append(hand)
        return Vertical(*children, classes="conflict-file")

    def _both_row(self, conflict, segments) -> Vertical:
        rows: list = [Static(conflict.path, markup=False)]
        for ours, theirs in release_conflicts._places(segments):  # noqa: SLF001
            rows.append(Horizontal(
                Static("This branch\n" + "".join(ours).rstrip("\n"),
                       classes="conflict-side", markup=False),
                Static(f"{self._cfg.branch}\n" + "".join(theirs).rstrip("\n"),
                       classes="conflict-side", markup=False),
                classes="conflict-sides"))
        return Vertical(*rows)

    def _refresh_merge(self) -> None:
        settled = bool(self._files) and all(
            self._picks.get(c.path, "") not in ("", "agent") for c, _ in self._files)
        try:
            self.query_one("#conflict-merge", Button).disabled = not settled or self._working
        except NoMatches:
            pass

    def _preview_in_thread(self, choices: dict[str, str]) -> None:
        try:
            texts = release_conflicts.preview(self.root, self._cfg.branch, choices,
                                              run=self._run)
        except Exception as exc:  # noqa: BLE001
            self.app.call_from_thread(
                self._show_outcome, release_resolve.Outcome(False, str(exc) or "it failed"))
            return
        self.app.call_from_thread(self._show_preview, choices, texts)

    def _show_preview(self, choices: dict[str, str], texts: dict[str, str]) -> None:
        lines: list[str] = []
        for path, text in texts.items():
            body = text.splitlines()
            lines.append(f"{path}: keep {choices[path]}, {len(body)} lines")
            lines.extend(f"    {line}" for line in body[:PREVIEW_LINES])
            if len(body) > PREVIEW_LINES:
                lines.append(f"    ... {len(body) - PREVIEW_LINES} more lines")
        self._pending = dict(choices)
        self.query_one("#conflict-preview", Static).update("\n".join(lines))
        self.query_one("#conflict-preview").remove_class("-hidden")
        self.query_one("#conflict-actions").remove_class("-hidden")
        self.query_one("#conflict-result", Static).update("")
        self._busy(False)

    def _merge_in_thread(self, choices: dict[str, str]) -> None:
        out = release_conflicts.merge(self.root, self._cfg, self._version, choices,
                                      run=self._run)
        try:
            release_resolve._record(self._run, self.root, "merge", self._key, "", out)  # noqa: SLF001
        except Exception:  # noqa: BLE001 - the history is best effort
            pass
        self.app.call_from_thread(self._show_outcome, out)

    def _show_outcome(self, out: release_resolve.Outcome) -> None:
        self._merged = self._merged or out.ok
        self._snapshot = out.snapshot_id
        for widget_id in ("#conflict-preview", "#conflict-actions"):
            self.query_one(widget_id).add_class("-hidden")
        self.query_one("#conflict-result", Static).update(
            f"{'✓' if out.ok else '✗'} {out.text}")
        self.query_one("#conflict-after").set_class(not (out.ok and out.snapshot_id), "-hidden")
        self._busy(False)

    def _undo_in_thread(self, snapshot: str) -> None:
        text = release_resolve.undo(self.root, snapshot, run=self._run)
        self.app.call_from_thread(self._show_undone, text)

    def _show_undone(self, text: str) -> None:
        self.query_one("#conflict-result", Static).update(text)
        self.query_one("#conflict-after").add_class("-hidden")
        self._busy(False)

    # -- events -------------------------------------------------------------

    def on_select_changed(self, event: Select.Changed) -> None:
        event.stop()
        select_id = event.select.id or ""
        if not select_id.startswith("conflict-pick-"):
            return
        index = int(select_id.removeprefix("conflict-pick-"))
        value = event.value
        self._picks[self._files[index][0].path] = "" if value is Select.BLANK else str(value)
        self.query_one(f"#conflict-hand-{index}").set_class(value != "agent", "-hidden")
        self._refresh_merge()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        button_id = event.button.id or ""
        if self._working:
            return
        if button_id == "conflict-open":
            both = self.query_one("#conflict-both")
            both.set_class(not both.has_class("-hidden"), "-hidden")
        elif button_id == "conflict-merge":
            self._work(self._preview_in_thread, {p: c for p, c in self._picks.items() if c})
        elif button_id == "conflict-do":
            self._work(self._merge_in_thread, dict(self._pending))
        elif button_id == "conflict-cancel":
            for widget_id in ("#conflict-preview", "#conflict-actions"):
                self.query_one(widget_id).add_class("-hidden")
        elif button_id == "conflict-undo":
            self._work(self._undo_in_thread, self._snapshot)
        elif button_id.startswith("conflict-ask-"):
            index = int(button_id.removeprefix("conflict-ask-"))
            self.dismiss(("ask", self._files[index][0].path))
        elif button_id == "conflict-close":
            self.action_close()

    def action_close(self) -> None:
        if self._working:
            return
        self.dismiss(("recheck", None) if self._merged else None)


# -- the run's popups ---------------------------------------------------------

GO = "Go"
STOP_HERE = "Stop here"
RELEASE_ANYWAY = "Release anyway"
STOP_LABEL = "Stop"
EDIT = "edit"
USE = "use"
STOP = "stop"
RESUME = "resume"
OPEN_PR = "open-pr"
RERUN = "rerun"
ASK = "ask"
RERUN_FIRST = (ci_failure.NO_RUNNER, ci_failure.TIMEOUT)
RERUN_TESTS_QUESTION = (
    "Tests failed. Rerunning won't fix a real failure. Rerun anyway?")


class ConfirmStepScreen(ModalScreen):
    """Names the step about to run and what it will do. True on Go, False on Stop here."""

    BINDINGS = [("escape", "stop_here", STOP_HERE)]
    DEFAULT_CSS = """
    ConfirmStepScreen { align: center middle; }
    ConfirmStepScreen > Vertical { width: 70; height: auto; padding: 1 2;
        border: thick $warning; background: $surface; }
    ConfirmStepScreen Horizontal { height: auto; margin-top: 1; }
    ConfirmStepScreen Button { margin-right: 2; }
    """

    def __init__(self, title: str, irreversible: bool, detail: str = "",
                 checklist: str = "", unfinished: bool = False) -> None:
        super().__init__()
        self._title = title
        self._irreversible = irreversible
        self._detail = detail
        self._checklist = checklist
        self._unfinished = unfinished

    def compose(self) -> ComposeResult:
        what = ("This cannot be undone once it runs." if self._irreversible
                else "This changes your project.")
        with Vertical():
            yield Label(f"Next step: {self._title}", id="release-confirm-title")
            if self._detail:
                yield Static(self._detail, id="release-confirm-detail", markup=False)
            if self._checklist:
                yield Static(self._checklist, id="release-confirm-done", markup=False)
            yield Label(what, id="release-confirm-what")
            with Horizontal():
                yield Button(RELEASE_ANYWAY if self._unfinished else GO,
                             id="release-go", variant="warning")
                yield Button(STOP_LABEL if self._unfinished else STOP_HERE, id="release-stop-here")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(event.button.id == "release-go")

    def action_stop_here(self) -> None:
        self.dismiss(False)


class UnreleasedVersionScreen(ModalScreen):
    """Asks whether to release the current version, which has notes but no tag.
    Closes with True on Yes, False on No."""

    BINDINGS = [("escape", "no", "No")]
    DEFAULT_CSS = """
    UnreleasedVersionScreen { align: center middle; }
    UnreleasedVersionScreen > Vertical { width: 70; height: auto; padding: 1 2;
        border: thick $warning; background: $surface; }
    UnreleasedVersionScreen Horizontal { height: auto; margin-top: 1; }
    UnreleasedVersionScreen Button { margin-right: 2; }
    """

    def __init__(self, current: str) -> None:
        super().__init__()
        self._current = current

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(f"v{self._current} has notes and was never released. "
                        f"Release v{self._current} instead?", id="release-unreleased-ask")
            with Horizontal():
                yield Button("Yes", id="release-unreleased-yes", variant="primary")
                yield Button("No", id="release-unreleased-no")

    def on_mount(self) -> None:
        self.query_one("#release-unreleased-yes", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(event.button.id == "release-unreleased-yes")

    def action_no(self) -> None:
        self.dismiss(False)


class NotesReviewScreen(ModalScreen):
    """Confirm checked notes, with the first draft and safe cleanup choices."""

    BINDINGS = [("escape", "stop", "Stop")]
    DEFAULT_CSS = """
    NotesReviewScreen { align: center middle; }
    NotesReviewScreen > Vertical { width: 95%; max-width: 120; height: 90%; padding: 1 2;
        border: round $accent; background: $surface; }
    NotesReviewScreen TextArea { height: 1fr; }
    NotesReviewScreen Horizontal { height: auto; margin-top: 1; }
    NotesReviewScreen #release-notes-comparison { height: 1fr; }
    NotesReviewScreen #release-notes-comparison Vertical { width: 1fr; }
    NotesReviewScreen #release-notes-actions { height: auto; }
    NotesReviewScreen #release-notes-actions Horizontal { margin-top: 0; }
    NotesReviewScreen Button { margin-right: 2; }
    NotesReviewScreen .-hidden { display: none; }
    """

    def __init__(
        self,
        path: Path | str,
        checked: str | release_notes.Checked,
        *,
        fallback_text: str | None = None,
    ) -> None:
        super().__init__()
        self._path = Path(path)
        if isinstance(checked, release_notes.Checked):
            self._text = checked.text
            self._summary = checked.summary
            self._before = checked.before
            self._removed = checked.removed
        else:  # compatibility with callers that only have the written text
            self._text = checked
            self._summary = ""
            self._before = checked
            self._removed = ()
        self._fallback_text = fallback_text
        self._problems: list[release_notes.Problem] = []

    def _version(self) -> str:
        name = self._path.stem
        return name[1:] if name.startswith("v") else name

    def _fallback(self) -> str:
        if self._fallback_text is not None:
            return self._fallback_text
        from whyline import paths

        root = paths.find_repo_root(self._path.parent)
        commits = release_notes.commits_since_last_tag(root) if root is not None else []
        return release_notes.fallback(self._version(), commits)

    def _marked_before(self) -> str:
        removed = list(self._removed)
        shown = []
        for line in self._before.splitlines():
            if line in removed:
                shown.append(f"✗ {line}")
                removed.remove(line)
            else:
                shown.append(f"  {line}")
        return "\n".join(shown)

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(f"Release notes drafted in {self._path}",
                         id="release-notes-title", markup=False)
            yield Static(self._summary, id="release-notes-summary", markup=False)
            yield TextArea(self._text, read_only=True, id="release-notes-text")
            with Horizontal(id="release-notes-comparison", classes="-hidden"):
                with Vertical():
                    yield Static("First draft (✗ means removed)", markup=False)
                    yield TextArea(self._marked_before(), read_only=True,
                                   id="release-notes-before")
                with Vertical():
                    yield Static("Final text", markup=False)
                    yield TextArea(self._text, read_only=True, id="release-notes-after")
            yield Static("", id="release-notes-problems", markup=False, classes="-hidden")
            with Vertical(id="release-notes-actions"):
                with Horizontal():
                    yield Button("See what was removed", id="release-notes-removed")
                    yield Button("Use the commit list instead", id="release-notes-commits")
                with Horizontal():
                    yield Button("Edit", id="release-notes-edit")
                    yield Button("Approve", id="release-notes-use", variant="primary")
                    yield Button("Stop", id="release-notes-stop")
            with Horizontal(id="release-notes-problem-actions", classes="-hidden"):
                yield Button("Approve anyway", id="release-notes-approve-anyway",
                             variant="warning")
                yield Button("Remove these lines", id="release-notes-remove")
                yield Button("Edit", id="release-notes-edit-problems")
                yield Button("Stop", id="release-notes-stop-problems")

    def _persist(self, text: str) -> None:
        self._text = text
        self._path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
        self.query_one("#release-notes-text", TextArea).load_text(text)
        self.query_one("#release-notes-after", TextArea).load_text(text)

    def _show_problems(self) -> None:
        message = "\n".join(
            f"line {problem.line}: {problem.reason}" for problem in self._problems
        )
        self.query_one("#release-notes-problems", Static).update(message)
        self.query_one("#release-notes-problems").remove_class("-hidden")
        self.query_one("#release-notes-actions").add_class("-hidden")
        self.query_one("#release-notes-problem-actions").remove_class("-hidden")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        button_id = event.button.id or ""
        if button_id == "release-notes-removed":
            comparison = self.query_one("#release-notes-comparison")
            comparison.toggle_class("-hidden")
            self.query_one("#release-notes-text").toggle_class("-hidden")
            return
        if button_id == "release-notes-commits":
            self._persist(self._fallback())
            return
        if button_id == "release-notes-use":
            self._problems = release_notes.lint(self._text, version=self._version())
            if self._problems:
                self._show_problems()
            else:
                self.dismiss(USE)
            return
        if button_id == "release-notes-approve-anyway":
            self.dismiss(USE)
            return
        if button_id == "release-notes-remove":
            self._persist(release_notes.clean(self._text, self._problems))
            self.dismiss(USE)
            return
        if button_id in ("release-notes-edit", "release-notes-edit-problems"):
            self.dismiss(EDIT)
            return
        self.dismiss(STOP)

    def action_stop(self) -> None:
        self.dismiss(STOP)


class RerunTestsScreen(ModalScreen):
    """Asks before rerunning jobs whose tests really failed. True on Rerun."""

    BINDINGS = [("escape", "cancel", "Cancel")]
    DEFAULT_CSS = """
    RerunTestsScreen { align: center middle; }
    RerunTestsScreen > Vertical { width: 70; height: auto; padding: 1 2;
        border: thick $warning; background: $surface; }
    RerunTestsScreen Horizontal { height: auto; margin-top: 1; }
    RerunTestsScreen Button { margin-right: 2; }
    """

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(RERUN_TESTS_QUESTION, id="release-rerun-question")
            with Horizontal():
                yield Button("Rerun", id="release-rerun-yes", variant="warning")
                yield Button("Cancel", id="release-rerun-no")

    def on_mount(self) -> None:
        self.query_one("#release-rerun-no", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(event.button.id == "release-rerun-yes")

    def action_cancel(self) -> None:
        self.dismiss(False)


class ReleaseFailedScreen(ModalScreen):
    """Shows why the release stopped. Closes with RESUME, RERUN, ASK, OPEN_PR or None."""

    BINDINGS = [("escape", "close", "Close")]
    DEFAULT_CSS = """
    ReleaseFailedScreen { align: center middle; }
    ReleaseFailedScreen > Vertical { width: 80; height: auto; max-height: 90%; padding: 1 2;
        border: thick $error; background: $surface; }
    ReleaseFailedScreen #release-failed-scroll { height: auto; max-height: 20; }
    ReleaseFailedScreen Horizontal { height: auto; margin-top: 1; }
    ReleaseFailedScreen Button { margin-right: 2; }
    """

    def __init__(
        self,
        reason: str,
        open_pr: bool = False,
        failure: ci_failure.Failure | None = None,
        open_url: Callable[[str], object] | None = None,
        on_no_runner: str | None = None,
        stop_kind: str = "",
        conflicts: Callable[[], ConflictScreen] | None = None,
        resolve: Callable[[], ResolveScreen] | None = None,
        fix_kept: bool = False,
    ) -> None:
        super().__init__()
        self._stop_kind = stop_kind
        self._conflicts = conflicts
        self._resolve = resolve
        self._fix_kept = fix_kept
        self._on_no_runner = on_no_runner
        self._reason = reason
        self._open_pr = open_pr
        self._failure = failure
        self._open_url = open_url

    def _no_runner_setting(self) -> str:
        if self._on_no_runner is not None:
            return self._on_no_runner
        try:
            return release_config.load(self.app.session.root).on_no_runner
        except Exception:  # noqa: BLE001 - no config or no session: the default
            return "ask"

    def compose(self) -> ComposeResult:
        failure = self._failure
        with Vertical():
            yield Label("The release stopped", id="release-failed-title")
            with VerticalScroll(id="release-failed-scroll"):
                yield Static(failure.text() if failure else self._reason,
                             id="release-failed-reason", markup=False)
            with Horizontal():
                if failure is None:
                    resolving = self._resolve is not None
                    yield Button("Resume release", id="release-resume",
                                 variant="primary" if self._fix_kept or not resolving
                                 else "default")
                    if resolving:
                        yield Button("Resolve…", id="release-resolve",
                                     variant="default" if self._fix_kept else "primary")
                else:
                    rerun_first = (failure.cause in RERUN_FIRST
                                   and self._no_runner_setting() != "off")
                    yield Button("Rerun failed jobs", id="release-rerun",
                                 variant="primary" if rerun_first else "default")
                    yield Button("Ask an agent", id="release-ask",
                                 variant="default" if rerun_first else "primary")
                    yield Button("Open run", id="release-open-run")
                if self._stop_kind == "merge-conflict" and self._conflicts is not None:
                    yield Button("Settle the conflicts", id="release-conflicts",
                                 variant="primary")
                if self._open_pr:
                    yield Button("Open PR", id="release-open-pr")
                yield Button("Close", id="release-failed-close")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        button = event.button.id or ""
        if button == "release-rerun":
            if self._failure is not None and self._failure.cause == ci_failure.TESTS:
                self.app.push_screen(RerunTestsScreen(), self._rerun_answer)
            else:
                self.dismiss(RERUN)
        elif button == "release-open-run":
            self._open_run()
        elif button == "release-conflicts":
            if self._conflicts is not None:
                self.app.push_screen(self._conflicts(), self._conflicts_done)
        elif button == "release-resolve":
            if self._resolve is not None:
                self.app.push_screen(self._resolve(), self._resolve_done)
        else:
            choices = {"release-resume": RESUME, "release-ask": ASK,
                       "release-open-pr": OPEN_PR}
            self.dismiss(choices.get(button))

    def _conflicts_done(self, result) -> None:
        if result and result[0] == "recheck":
            self.dismiss(RESUME)

    def _resolve_done(self, result) -> None:
        if not result:
            return
        if result[0] == "recheck":
            self.dismiss(RESUME)
        elif result[0] == "fix":
            self.dismiss(result[1])  # a FixAsk; the console starts the Fix turn
        elif result[0] == "open" and getattr(result[1], "url", ""):
            self._open(result[1].url)  # the stop stays; Resume or Resolve again after

    def _rerun_answer(self, rerun: bool | None) -> None:
        if rerun:
            self.dismiss(RERUN)

    def _open_run(self) -> None:
        self._open(self._failure.url if self._failure else "")

    def _open(self, url: str) -> None:
        if not url:
            return
        opener = self._open_url or (lambda target: subprocess.run(["open", target], check=False))
        try:
            opener(url)
        except OSError:
            pass

    def action_close(self) -> None:
        self.dismiss(None)


FIX = "fix"
FIX_DONE_TEXT = "Start a new release when the fix is in; v{version} is already tagged."


class ReleaseAnswerScreen(ModalScreen):
    """Shows the agent's answer about the failed run. Closes with FIX or None."""

    BINDINGS = [("escape", "close", "Close")]
    DEFAULT_CSS = """
    ReleaseAnswerScreen { align: center middle; }
    ReleaseAnswerScreen > Vertical { width: 80; height: auto; max-height: 90%; padding: 1 2;
        border: thick $accent; background: $surface; }
    ReleaseAnswerScreen #release-answer-scroll { height: auto; max-height: 24; }
    ReleaseAnswerScreen Horizontal { height: auto; margin-top: 1; }
    ReleaseAnswerScreen Button { margin-right: 2; }
    """

    def __init__(self, text: str, needs_fix: bool, agent: str = "") -> None:
        super().__init__()
        self._text = text
        self._needs_fix = needs_fix
        self._agent = agent

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label((self._agent or "The agent") + " says", id="release-answer-title")
            with VerticalScroll(id="release-answer-scroll"):
                yield Static(self._text or "(no answer)", id="release-answer-text",
                             markup=False)
            with Horizontal():
                if self._needs_fix:
                    yield Button("Fix with an agent", id="release-fix", variant="primary")
                yield Button("Close", id="release-answer-close")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(FIX if event.button.id == "release-fix" else None)

    def action_close(self) -> None:
        self.dismiss(None)


class ReleaseFixResultScreen(ModalScreen):
    """A Fix turn's result for a failed release. Closes with keep, undo or stop."""

    BINDINGS = [("escape", "stop", "Stop")]
    DEFAULT_CSS = """
    ReleaseFixResultScreen { align: center middle; }
    ReleaseFixResultScreen > Vertical { width: 80; height: auto; max-height: 90%; padding: 1 2;
        border: thick $accent; background: $surface; }
    ReleaseFixResultScreen #release-fix-scroll { height: auto; max-height: 24; }
    ReleaseFixResultScreen Horizontal { height: auto; margin-top: 1; }
    ReleaseFixResultScreen Button { margin-right: 2; }
    """

    def __init__(self, result: object) -> None:
        super().__init__()
        self._result = result

    def compose(self) -> ComposeResult:
        res = self._result
        violated = getattr(res, "status", "") == "violation"
        agent = getattr(res, "agent", "") or "The agent"
        if violated:
            body = "Undone:\n" + "\n".join(
                "- " + v.message for v in getattr(res, "violations", []))
            title = agent + " broke the Fix rules. Its changes were undone."
        else:
            changes = "\n".join(
                "- " + c.path for c in getattr(res, "changes", [])) or "(none)"
            body = getattr(res, "diagnosis", "") + "\n\nChanged files:\n" + changes
            title = agent + " made a fix"
        with Vertical():
            yield Label(title, id="release-fix-title")
            with VerticalScroll(id="release-fix-scroll"):
                yield Static(body, id="release-fix-body", markup=False)
            with Horizontal():
                if not violated:
                    yield Button("Keep changes", id="release-fix-keep", variant="primary")
                    yield Button("Undo fix", id="release-fix-undo")
                yield Button("Stop", id="release-fix-stop")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        answers = {"release-fix-keep": "keep", "release-fix-undo": "undo"}
        self.dismiss(answers.get(event.button.id or "", "stop"))

    def action_stop(self) -> None:
        self.dismiss("stop")


class ReleaseCleanupScreen(ModalScreen):
    """Post-release cleanup of merged relay/* branches and clean merged relay worktrees."""

    BINDINGS = [("escape", "close", "Close")]
    DEFAULT_CSS = """
    ReleaseCleanupScreen { align: center middle; }
    ReleaseCleanupScreen > Vertical { width: 80; height: auto; max-height: 90%; padding: 1 2;
        border: thick $accent; background: $surface; }
    ReleaseCleanupScreen #release-cleanup-scroll { height: auto; max-height: 20; }
    ReleaseCleanupScreen Horizontal { height: auto; margin-top: 1; }
    ReleaseCleanupScreen Button { margin-right: 2; }
    """

    def __init__(
        self,
        root: Path | str,
        candidates: release_plan.CleanupCandidates,
        *,
        run_cleanup: Callable[
            [Path, release_plan.CleanupCandidates], release_plan.CleanupResult
        ] | None = None,
    ) -> None:
        super().__init__()
        self.root = Path(root)
        self._candidates = candidates
        self._run_cleanup = run_cleanup or release_plan.run_cleanup

    def _details_text(self) -> str:
        lines: list[str] = []
        if self._candidates.branches:
            lines.append("Merged branches:")
            lines.extend(f"- {branch}" for branch in self._candidates.branches)
        if self._candidates.worktrees:
            if lines:
                lines.append("")
            lines.append("Clean merged worktrees:")
            lines.extend(f"- {wt.path} ({wt.branch})" for wt in self._candidates.worktrees)
        return "\n".join(lines)

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("Clean up after release", id="release-cleanup-title")
            yield Static(
                self._candidates.summary(), id="release-cleanup-summary", markup=False
            )
            with VerticalScroll(id="release-cleanup-scroll"):
                yield Static(
                    self._details_text(), id="release-cleanup-details", markup=False
                )
            yield Static("", id="release-cleanup-status", markup=False)
            with Horizontal():
                yield Button(
                    "Clean up",
                    id="release-cleanup-run",
                    variant="primary",
                    disabled=self._candidates.empty,
                )
                yield Button("Close", id="release-cleanup-close")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "release-cleanup-run":
            self._do_cleanup()
        elif event.button.id == "release-cleanup-close":
            self.action_close()

    def _do_cleanup(self) -> None:
        result = self._run_cleanup(self.root, self._candidates)
        parts = [
            f"Removed {len(result.removed_branches)} branches and "
            f"{len(result.removed_worktrees)} worktrees."
        ]
        if result.errors:
            parts.append("Errors:\n" + "\n".join(f"- {err}" for err in result.errors))
        self.query_one("#release-cleanup-status", Static).update("\n".join(parts))
        self.query_one("#release-cleanup-run", Button).disabled = True

    def action_close(self) -> None:
        self.dismiss(None)


_DOCKER_RECOVER_STEPS = (
    "Docker recovery steps:\n"
    "  1. Re-tag the previous good image as :latest and push it.\n"
    "  2. Do not delete the bad version tag if users may have pinned it; "
    "ship a patched tag instead."
)
_HOMEBREW_RECOVER_STEPS = (
    "Homebrew recovery steps:\n"
    "  1. Update the formula in your Homebrew tap repository to point to the "
    "previous good release or the new patch release.\n"
    "  2. Commit and push the updated formula."
)


class ReleaseRecoverScreen(ModalScreen):
    """Recovery actions when a published release went wrong.

    Each action asks for confirmation before running.
    """

    BINDINGS = [("escape", "close", "Close")]
    DEFAULT_CSS = """
    ReleaseRecoverScreen { align: center middle; }
    #recover-box {
        width: 90%;
        max-width: 100;
        height: 90%;
        border: round $accent;
        background: $surface;
        padding: 1 2;
    }
    #recover-body { height: 1fr; }
    #recover-actions { height: auto; margin-top: 1; }
    .recover-section { height: auto; border: round $primary; padding: 0 1; margin-top: 1; }
    .recover-confirm { height: auto; margin-top: 1; }
    .-hidden { display: none; }
    """

    def __init__(
        self,
        root: Path | str,
        version: str,
        *,
        config: release_config.ReleaseConfig | None = None,
        load_status: Callable[..., release_recover.Status] | None = None,
        do_warn: Callable[..., str] | None = None,
        get_yank_steps: Callable[[str, str, str], release_recover.Steps] | None = None,
        do_wait_yanked: Callable[..., bool] | None = None,
        do_deprecate_npm: Callable[..., str] | None = None,
        load_patch_base: Callable[..., release_recover.PatchBase] | None = None,
        start_patch: Callable[[str, str], object] | None = None,
        open_url: Callable[[str], object] | None = None,
    ) -> None:
        super().__init__()
        self.root = Path(root)
        self._version = version.strip().lstrip("v")
        self._cfg = config or release_config.load(self.root)
        self._load_status = load_status or release_recover.status
        self._do_warn = do_warn or release_recover.warn
        self._get_yank_steps = get_yank_steps or release_recover.yank_steps
        self._do_wait_yanked = do_wait_yanked or release_recover.wait_yanked
        self._do_deprecate_npm = do_deprecate_npm or release_recover.deprecate_npm
        self._load_patch_base = load_patch_base or release_recover.patch_base
        self._start_patch = start_patch
        self._open_url = open_url
        self._status = self._load_status(self.root, self._cfg, self._version)
        self._patch_base = self._load_patch_base(self.root, self._version)
        self._yank_steps: release_recover.Steps | None = None

    def compose(self) -> ComposeResult:
        from whyline.release import cli as release_cli

        st = self._status
        base = self._patch_base
        with Vertical(id="recover-box"):
            yield Label(f"Release went wrong: v{self._version}", id="recover-title")
            with VerticalScroll(id="recover-body"):
                yield Static(
                    release_cli.format_recovery_status(st),
                    id="recover-status",
                    markup=False,
                )
                yield Static("", id="recover-result", markup=False)

                if st.github.exists:
                    with Vertical(id="recover-warn-section", classes="recover-section"):
                        yield Label("Warn users")
                        yield Input(
                            placeholder="Reason for warning users",
                            id="recover-warn-reason",
                        )
                        yield Checkbox(
                            "Mark as pre-release",
                            st.github.prerelease,
                            id="recover-warn-prerelease",
                        )
                        yield Button("Warn users", id="recover-warn-btn")
                        with Horizontal(
                            id="recover-warn-confirm",
                            classes="recover-confirm -hidden",
                        ):
                            yield Static(
                                f"Update GitHub release v{self._version}?",
                                id="recover-warn-confirm-text",
                                markup=False,
                            )
                            yield Button(
                                "Confirm warn",
                                id="recover-warn-confirm-yes",
                                variant="warning",
                            )
                            yield Button("Cancel", id="recover-warn-confirm-no")

                if st.pypi.configured and st.pypi.exists:
                    with Vertical(id="recover-pypi-section", classes="recover-section"):
                        yield Label("Yank from PyPI")
                        yield Input(
                            placeholder="Reason for yanking from PyPI",
                            id="recover-pypi-reason",
                        )
                        yield Button("Yank from PyPI", id="recover-pypi-btn")
                        with Vertical(
                            id="recover-pypi-confirm",
                            classes="recover-confirm -hidden",
                        ):
                            yield Static("", id="recover-pypi-steps", markup=False)
                            with Horizontal():
                                yield Button("Open the page", id="recover-pypi-open")
                                yield Button(
                                    "Confirm & wait for PyPI",
                                    id="recover-pypi-confirm-yes",
                                    variant="warning",
                                )
                                yield Button("Cancel", id="recover-pypi-confirm-no")

                if st.npm.configured and st.npm.exists:
                    with Vertical(id="recover-npm-section", classes="recover-section"):
                        yield Label("Deprecate on npm")
                        yield Input(
                            placeholder="Reason for deprecating on npm",
                            id="recover-npm-reason",
                        )
                        yield Button("Deprecate on npm", id="recover-npm-btn")
                        with Horizontal(
                            id="recover-npm-confirm",
                            classes="recover-confirm -hidden",
                        ):
                            yield Static(
                                f"Deprecate {st.npm.name}@{self._version} on npm?",
                                id="recover-npm-confirm-text",
                                markup=False,
                            )
                            yield Button(
                                "Confirm deprecate",
                                id="recover-npm-confirm-yes",
                                variant="warning",
                            )
                            yield Button("Cancel", id="recover-npm-confirm-no")

                if self._cfg.targets.docker:
                    with Vertical(id="recover-docker-section", classes="recover-section"):
                        yield Static(
                            _DOCKER_RECOVER_STEPS,
                            id="recover-docker-steps",
                            markup=False,
                        )

                if self._cfg.targets.homebrew:
                    with Vertical(id="recover-homebrew-section", classes="recover-section"):
                        yield Static(
                            _HOMEBREW_RECOVER_STEPS,
                            id="recover-homebrew-steps",
                            markup=False,
                        )

                with Vertical(id="recover-patch-section", classes="recover-section"):
                    yield Label("Ship a fix")
                    yield Static(
                        release_cli.format_patch_base(base),
                        id="recover-patch-base",
                        markup=False,
                    )
                    patch_label = (
                        f"Start patch release v{base.next_patch}"
                        if base.next_patch
                        else "Start patch release"
                    )
                    yield Button(
                        patch_label,
                        id="recover-patch-btn",
                        variant="primary",
                        disabled=not base.next_patch,
                    )
                    with Horizontal(
                        id="recover-patch-confirm",
                        classes="recover-confirm -hidden",
                    ):
                        yield Static(
                            f"Start patch release v{base.next_patch}?",
                            id="recover-patch-confirm-text",
                            markup=False,
                        )
                        yield Button(
                            "Confirm patch release",
                            id="recover-patch-confirm-yes",
                            variant="primary",
                        )
                        yield Button("Cancel", id="recover-patch-confirm-no")

            with Horizontal(id="recover-actions"):
                yield Button("Close", id="recover-close")

    _REASONS = {
        "recover-warn-btn": "#recover-warn-reason",
        "recover-pypi-btn": "#recover-pypi-reason",
        "recover-npm-btn": "#recover-npm-reason",
    }

    def _act(self, doing: str, action: Callable[[], str]) -> None:
        """Run one recovery action off the UI thread and show what came of it."""
        self._set_result(doing)

        def work() -> None:
            try:
                text = action()
            except Exception as exc:  # noqa: BLE001 - shown in the window
                text = f"Error: {exc}"
            self.app.call_from_thread(self._set_result, text)

        self.run_worker(work, thread=True, group="recover-action")

    def _set_result(self, text: str) -> None:
        try:
            self.query_one("#recover-result", Static).update(text)
        except NoMatches:
            return

    def _open(self, url: str) -> None:
        if not url:
            return
        opener = self._open_url or (lambda target: subprocess.run(["open", target], check=False))
        try:
            opener(url)
        except OSError:
            pass

    def _reason_for_patch(self) -> str:
        for input_id in ("#recover-warn-reason", "#recover-pypi-reason", "#recover-npm-reason"):
            try:
                val = self.query_one(input_id, Input).value.strip()
            except NoMatches:
                continue
            if val:
                return release_recover.patch_notes_hint(self._version, val)
        return self._patch_base.notes_hint

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        bid = event.button.id or ""
        if bid == "recover-close":
            self.action_close()
        elif bid in self._REASONS and not self.query_one(self._REASONS[bid], Input).value.strip():
            self._set_result("Type a reason first; users see it.")
        elif bid == "recover-warn-btn":
            self.query_one("#recover-warn-confirm").remove_class("-hidden")
        elif bid == "recover-warn-confirm-no":
            self.query_one("#recover-warn-confirm").add_class("-hidden")
        elif bid == "recover-warn-confirm-yes":
            self.query_one("#recover-warn-confirm").add_class("-hidden")
            reason = self.query_one("#recover-warn-reason", Input).value.strip()
            prerelease = self.query_one("#recover-warn-prerelease", Checkbox).value
            self._act("Updating the GitHub release…", lambda: self._do_warn(
                self.root, self._version, reason, prerelease=prerelease, cfg=self._cfg))
        elif bid == "recover-pypi-btn":
            reason = self.query_one("#recover-pypi-reason", Input).value.strip()
            steps = self._get_yank_steps(self._status.pypi.name, self._version, reason)
            self._yank_steps = steps
            body = "\n".join(f"{i}. {line}" for i, line in enumerate(steps.steps, 1))
            self.query_one("#recover-pypi-steps", Static).update(body)
            self.query_one("#recover-pypi-confirm").remove_class("-hidden")
        elif bid == "recover-pypi-confirm-no":
            self.query_one("#recover-pypi-confirm").add_class("-hidden")
        elif bid == "recover-pypi-open":
            if self._yank_steps is not None:
                self._open(self._yank_steps.url)
        elif bid == "recover-pypi-confirm-yes":
            self.query_one("#recover-pypi-confirm").add_class("-hidden")
            reason = self.query_one("#recover-pypi-reason", Input).value.strip()
            self._set_result("Waiting for PyPI to show it as yanked…")
            self.run_worker(
                lambda: self._wait_yanked_in_thread(reason),
                thread=True,
                exclusive=True,
                group="recover-pypi-wait",
                name="recover-pypi-wait",
            )
        elif bid == "recover-npm-btn":
            self.query_one("#recover-npm-confirm").remove_class("-hidden")
        elif bid == "recover-npm-confirm-no":
            self.query_one("#recover-npm-confirm").add_class("-hidden")
        elif bid == "recover-npm-confirm-yes":
            self.query_one("#recover-npm-confirm").add_class("-hidden")
            reason = self.query_one("#recover-npm-reason", Input).value.strip()
            self._act("Deprecating on npm…", lambda: self._do_deprecate_npm(
                self._status.npm.name, self._version, reason, root=self.root, cfg=self._cfg))
        elif bid == "recover-patch-btn":
            self.query_one("#recover-patch-confirm").remove_class("-hidden")
        elif bid == "recover-patch-confirm-no":
            self.query_one("#recover-patch-confirm").add_class("-hidden")
        elif bid == "recover-patch-confirm-yes":
            self.query_one("#recover-patch-confirm").add_class("-hidden")
            hint = self._reason_for_patch()
            next_v = self._patch_base.next_patch
            self.dismiss(None)
            if self._start_patch is not None and next_v:
                self._start_patch(next_v, hint)

    def _wait_yanked_in_thread(self, reason: str) -> None:
        name = self._status.pypi.name
        try:
            ok = self._do_wait_yanked(
                name,
                self._version,
                root=self.root,
                cfg=self._cfg,
                reason=reason,
            )
        except Exception as exc:  # noqa: BLE001
            self.app.call_from_thread(self._set_result, f"Error: {exc}")
            return
        msg = (
            f"Confirmed {name} {self._version} is yanked on PyPI."
            if ok
            else f"Timed out waiting for {name} {self._version} to show as yanked on PyPI."
        )
        self.app.call_from_thread(self._set_result, msg)

    def action_close(self) -> None:
        self.dismiss(None)
