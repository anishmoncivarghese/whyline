"""`whyline release check|run|status|resume|why|rerun`: a thin command line over the release engine."""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, replace
from pathlib import Path

from whyline.release import ci_failure
from whyline.release import config as release_config
from whyline.release import conflicts as release_conflicts
from whyline.release import engine, github, pins as release_pins, plan as release_plan
from whyline.release import notes as release_notes
from whyline.release import projectfiles as release_projectfiles
from whyline.release import ready as release_ready
from whyline.release import recover as release_recover
from whyline.release import rehearse as release_rehearse
from whyline.release import resolve as release_resolve
from whyline.release import sbom as release_sbom
from whyline.release import setup_github
from whyline.release import state as release_state
from whyline.release import version as release_version
from whyline.release import workflows as release_workflows
from whyline.release.targets import npm as npm_target
from whyline.release.targets import pypi as pypi_target

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2

NOTES_PREVIEW_LINES = 40

VERBS = ("check", "run", "status", "resume", "why", "rerun", "ask", "setup", "settings",
         "notes", "resolve", "recover", "sbom")


CONFIRM_VIA = ("terminal", "telegram")


def _add_confirm_via(parser: argparse.ArgumentParser) -> None:
    """Where a question is asked: the terminal, or a Telegram card."""
    parser.add_argument("--confirm-via", choices=CONFIRM_VIA, default="terminal",
                        help=argparse.SUPPRESS)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="whyline release", description="Release this project")
    sub = parser.add_subparsers(dest="release_command", required=True)
    check = sub.add_parser("check", help="Show what must be ready before a release")
    check.add_argument("--version", help="the version to check (default: next patch)")
    run = sub.add_parser("run", help="Run a release")
    group = run.add_mutually_exclusive_group()
    group.add_argument("--bump", choices=release_version.BUMPS, default=None,
                       help="patch, minor or major (default: the current version if it "
                            "is not released yet, else patch)")
    group.add_argument("--version", help="release exactly this version")
    run.add_argument("--mode", choices=release_config.MODES)
    run.add_argument("--yes", action="store_true", help="do not ask")
    run.add_argument("--no-bring-in", action="store_true",
                     help="do not merge main into this branch first")
    run.add_argument("--rehearse", action="store_true",
                     help="rehearse the release in a temporary worktree without publishing")
    sub.add_parser("status", help="The release in progress, if any")
    setup = sub.add_parser("setup", help="Set up what releases need")
    setup_sub = setup.add_subparsers(dest="setup_target", required=True)
    github = setup_sub.add_parser("github", help="Sign in to GitHub and create the repository")
    github.add_argument("--create", metavar="NAME", help="create a repository with this name")
    github.add_argument("--public", action="store_true", help="make the new repository public")
    protect = setup_sub.add_parser("protect", help="Protect the default branch on GitHub")
    protect.add_argument("--yes", action="store_true", help="do not ask")
    unprotect = setup_sub.add_parser("unprotect", help="Restore the earlier branch protection")
    unprotect.add_argument("--yes", action="store_true", help="do not ask")
    wf = setup_sub.add_parser("workflows", help="Check and harden GitHub Actions workflows")
    wf.add_argument("--pin", action="store_true", help="pin unpinned actions to commit SHAs")
    wf.add_argument("--permissions", action="store_true",
                    help="add read-only permissions to workflows")
    wf.add_argument("--dependabot", action="store_true",
                    help="create or extend .github/dependabot.yml")
    wf.add_argument("--yes", action="store_true", help="do not ask")
    sec_md = setup_sub.add_parser("security-md", help="Create SECURITY.md")
    sec_md.add_argument("--contact", default="", help="security contact (email or URL)")
    sec_md.add_argument("--private-reporting", action="store_true",
                        help="use GitHub private vulnerability reporting")
    sec_md.add_argument("--yes", action="store_true", help="do not ask")
    cl = setup_sub.add_parser("changelog", help="Build CHANGELOG.md from release notes")
    cl.add_argument("--yes", action="store_true", help="do not ask")
    resume = sub.add_parser("resume", help="Continue a stopped release")
    resume.add_argument("--yes", action="store_true", help="do not ask")
    _add_confirm_via(resume)
    sub.add_parser("why", help="Why the stopped release failed")
    rerun = sub.add_parser("rerun", help="Rerun the failed CI jobs and continue the release")
    rerun.add_argument("--yes", action="store_true", help="do not ask")
    _add_confirm_via(rerun)
    settings = sub.add_parser("settings", help="Show or change Release settings")
    settings.add_argument("--on-no-runner", choices=release_config.NO_RUNNER_CHOICES,
                          help="what to do when GitHub had no runner for a job")
    settings.add_argument("--warn", action="store_true",
                          help="with 'checks add', add to warn_checks instead of checks")
    settings.add_argument("setting", nargs="?", choices=("notes-review", "notes-reviewer", "checks", "record"))
    settings.add_argument("value", nargs="?")
    settings.add_argument("extra", nargs="?")
    notes = sub.add_parser("notes", help="Check release notes")
    notes.add_argument("--check", type=Path, required=True, metavar="FILE",
                       help="lint a release-notes file")
    sub.add_parser("ask", help="Ask an agent why the stopped release failed")
    resolve = sub.add_parser("resolve", help="Fix what a failed Ready check or a stop found")
    resolve.add_argument("key", nargs="?", help="the failed check or stop to work on")
    resolve.add_argument("--version", help="the version to check (default: next patch)")
    resolve.add_argument("--do", metavar="OPTION", help="run this option (its id or number)")
    resolve.add_argument("--message", help="the commit message, for options that need one")
    resolve.add_argument("--yes", action="store_true", help="do not ask")
    resolve.add_argument("--conflicts", action="store_true",
                         help="show each conflicting file and how it reads")
    resolve.add_argument("--keep", action="append", default=[], metavar="FILE=CHOICE",
                         help="with --do merge: ours, theirs or ticks for one file")
    resolve.add_argument("--say", metavar="TEXT",
                         help="say what you want; an agent proposes steps")
    resolve.add_argument("--undo", action="store_true", help="undo the last option that can be")
    resolve.add_argument("--history", action="store_true", help="show what was resolved here")
    recover = sub.add_parser("recover", help="Recover from a bad release")
    recover.add_argument("version", help="the version to inspect or recover")
    recover.add_argument("--warn", metavar="REASON",
                         help="prepend a warning notice to the GitHub release")
    recover.add_argument("--prerelease", action="store_true",
                         help="with --warn, also mark the GitHub release as a pre-release")
    recover.add_argument("--yank", metavar="REASON",
                         help="show PyPI yank steps and wait for PyPI to show it as yanked")
    recover.add_argument("--deprecate", metavar="REASON",
                         help="deprecate the version on npm")
    recover.add_argument("--patch", action="store_true",
                         help="show patch base info and start the next patch release")
    sbom_p = sub.add_parser("sbom", help="Write a CycloneDX 1.5 SBOM for this project")
    sbom_p.add_argument("--out", type=Path, default=Path("dist-sbom"), metavar="DIR",
                        help="output directory (default: dist-sbom)")
    recover.add_argument("--yes", action="store_true", help="do not ask")
    return parser


def _root() -> Path | None:
    from whyline import paths

    return paths.find_repo_root()


def _interactive() -> bool:
    return sys.stdin.isatty()


def _ask(question: str) -> bool:
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def _edit(path: Path) -> None:
    """Open the file in the user's editor and wait for it to close."""
    import os
    import shlex
    import subprocess

    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
    try:
        subprocess.run([*shlex.split(editor), str(path)], check=False)
    except OSError as error:
        print(f"Could not open the editor: {error}", file=sys.stderr)


def _ask_current_instead(root: Path, cfg, current: str, args) -> bool:
    """A bump was chosen but the current version has notes and no tag: offer it instead."""
    if args.yes or not _interactive():
        return False
    path = release_plan.notes_file(root, cfg, current)
    if path is None or not path.is_file():
        return False
    if release_version.released(root, current, run=release_ready.default_run):
        return False
    answer = input(f"v{current} has notes and was never released. "
                   f"Release v{current} instead? [Y/n] ").strip().lower()
    return answer not in ("n", "no")


def _next_version(root: Path, cfg, args) -> str:
    if getattr(args, "version", None):
        return release_version.validate(args.version)
    current = release_version.starting(root, cfg, run=release_ready.default_run)
    kind = getattr(args, "bump", None)
    is_run = getattr(args, "release_command", "") == "run"
    if kind is None and is_run:
        if not release_version.released(root, current, run=release_ready.default_run):
            print(f"Using the current version {current}: it is not released yet.")
            return current
    elif kind is not None and is_run and _ask_current_instead(root, cfg, current, args):
        return current
    return release_version.bump(current, kind or "patch")


def _check(args, root: Path, cfg) -> int:
    items = release_ready.check(root, cfg, _next_version(root, cfg, args))
    for item in items:
        print(f"{'✓' if item.ok else '✗'} {item.text}")
        if not item.ok and item.fix:
            print(f"    {item.fix}")
    return EXIT_OK if release_ready.ok(items) else EXIT_ERROR


def _may_ask(args, mode: str) -> bool:
    """Whether the run may go ahead: asking needs a terminal unless --yes or auto."""
    return (args.yes or mode == "auto" or _interactive()
            or getattr(args, "confirm_via", "terminal") == "telegram")


def _notes_version(path: Path) -> str:
    """Best-effort version for linting a notes file named vX.Y.Z.md."""
    name = Path(path).stem
    return name[1:] if name.startswith("v") else name


def _fallback_notes(path: Path) -> str:
    from whyline import paths

    root = paths.find_repo_root(Path(path).parent)
    commits = release_notes.commits_since_last_tag(root) if root is not None else []
    return release_notes.fallback(_notes_version(path), commits)


def _confirmers(args, bring_text: str = "", *, root: Path | None = None,
                version: str = "", done_lines: list | None = None):
    if getattr(args, "confirm_via", "terminal") == "telegram" and root is not None:
        from whyline.ideas import goahead

        return (
            lambda step: goahead.confirm_step(root, version, step),
            lambda path, checked=None: goahead.confirm_notes(root, version, path),
        )

    shown: list[bool] = []

    def confirm(step) -> bool:
        if args.yes:
            return True
        if step.id == "bring-in-main" and bring_text:
            print(bring_text)
        # the list was printed before the run; the first question carries it
        if not shown and release_plan.has_pending(done_lines):
            shown.append(True)
            return _ask(f"Next: {step.title}. Release anyway?")
        shown.append(True)
        return _ask(f"{step.title}?")

    def confirm_notes(path: Path, checked=None) -> bool:
        if args.yes:
            return True
        if checked is not None and getattr(checked, "summary", ""):
            print(checked.summary)
        while True:
            try:
                lines = Path(path).read_text(encoding="utf-8").splitlines()
            except OSError:
                lines = []
            print("\n".join(lines[:NOTES_PREVIEW_LINES]))
            if len(lines) > NOTES_PREVIEW_LINES:
                print(f"... {len(lines) - NOTES_PREVIEW_LINES} more lines in {path}")
            answer = input("[a]pprove, [e]dit, [c]ommit list, [s]top: ").strip().lower()
            if answer in ("a", "approve"):
                text = "\n".join(lines) + ("\n" if lines else "")
                problems = release_notes.lint(text, version=_notes_version(Path(path)))
                if not problems:
                    return True
                for problem in problems:
                    print(f"line {problem.line}: {problem.reason}")
                choice = input(
                    "[a]pprove anyway, [r]emove these lines, [e]dit, [s]top: "
                ).strip().lower()
                if choice in ("a", "approve", "approve anyway"):
                    return True
                if choice in ("r", "remove", "remove these lines"):
                    Path(path).write_text(release_notes.clean(text, problems), encoding="utf-8")
                    return True
                if choice in ("e", "edit"):
                    _edit(Path(path))
                    continue
                return False
            if answer in ("e", "edit"):
                _edit(Path(path))
            elif answer in ("c", "commit", "commit list"):
                Path(path).write_text(_fallback_notes(Path(path)), encoding="utf-8")
            else:
                return False

    return confirm, confirm_notes


def _source(args) -> str:
    """Where this command's confirmations come from, for the release record."""
    return "telegram" if getattr(args, "confirm_via", "terminal") == "telegram" else "terminal"


def _progress_printer():
    last: list[tuple] = []

    def show(progress: engine.Progress) -> None:
        key = (progress.title, progress.detail)
        if last and last[-1] == key:
            return
        last[:] = [key]
        print(f"[{progress.step_index + 1}/{progress.total}] {progress.title}: {progress.detail}")

    return show


def _finish(result: engine.Result) -> int:
    if result.status == engine.DONE:
        print(result.message)
        return EXIT_OK
    stream = sys.stdout if result.status == engine.PAUSED else sys.stderr
    print(result.message, file=stream)
    print("Continue with: whyline release resume", file=stream)
    return EXIT_ERROR


def _plan(root: Path, cfg, version: str, args, done_lines: list | None = None):
    _, confirm_notes = _confirmers(args, root=root, version=version)
    if done_lines is None:
        done_lines = release_plan.done_checklist(root)
    return release_plan.build(root, cfg, version, confirm_notes=confirm_notes,
                              done_lines=done_lines,
                              on_progress=lambda text: print(f"  {text}"))


@dataclass(frozen=True)
class AutoResult(engine.Result):
    version: str = ""


def run_auto(root: Path, cfg, *, bump: str, say, on_progress=None,
             version: str | None = None) -> engine.Result:
    """One unattended release: the same plan `--mode auto --yes` builds."""
    args = argparse.Namespace(version=None, bump=bump, release_command="run", yes=True,
                              confirm_via="terminal")
    cfg = replace(cfg, mode="auto")
    if version is None:
        version = _next_version(root, cfg, args)
    plan = _plan(root, cfg, version, args)
    result = engine.run(root, plan, mode="auto", confirm=lambda step: True, confirm_source="auto",
                        on_progress=on_progress, say=say)
    return AutoResult(result.status, result.message, result.failed_id, version)


def format_rehearsal(result: release_rehearse.Rehearsal) -> str:
    """Format a Rehearsal result for both the console popup and the CLI."""
    if not result.ok:
        title = result.failed.title if result.failed is not None else "Rehearsal"
        reason = result.failed.reason if result.failed is not None else ""
        lines = [f"Rehearsal failed at {title}"]
        if reason:
            lines.append(reason)
        return "\n".join(lines)

    lines: list[str] = ["Would do:"]
    if result.would:
        for item in result.would:
            lines.append(f"  - {item}")
    else:
        lines.append("  (nothing irreversible left)")

    lines.append("")
    lines.append(f"Version: v{result.version}")

    lines.append("")
    lines.append(f"Commits ({len(result.commits)}):")
    if result.commits:
        for subject in result.commits:
            lines.append(f"  - {subject}")
    else:
        lines.append("  (none)")

    lines.append("")
    lines.append("Notes:")
    if result.notes.summary:
        lines.append(f"  Summary: {result.notes.summary}")
    if result.notes.text:
        for note_line in result.notes.text.splitlines():
            lines.append(f"  {note_line}")
    if not result.notes.summary and not result.notes.text:
        lines.append("  (none)")

    lines.append("")
    lines.append("Checks:")
    if result.checks:
        for check in result.checks:
            mark = "✓" if check.ok else "✗"
            lines.append(f"  {mark} {check.command}")
    else:
        lines.append("  (none)")

    sec = result.security
    lines.append("")
    lines.append("Security:")
    lines.append(
        f"  blocking: {sec.blocking}, warning: {sec.warning}, total: {sec.total} "
        f"(high: {sec.high}, medium: {sec.medium}, low: {sec.low})"
    )

    lines.append("")
    lines.append("Artifacts:")
    if result.artifacts:
        for artifact in result.artifacts:
            noun = "file" if artifact.file_count == 1 else "files"
            lines.append(f"  {artifact.name} ({artifact.size} bytes, {artifact.file_count} {noun})")
    else:
        lines.append("  (none)")

    return "\n".join(lines)


def _run(args, root: Path, cfg) -> int:
    if getattr(args, "rehearse", False):
        version = _next_version(root, cfg, args)
        if args.no_bring_in:
            cfg = release_config.ReleaseConfig(**{**cfg.__dict__, "bring_in_main": False})
        try:
            result = release_rehearse.run(root, cfg, version, on_progress=_progress_printer())
        except (RuntimeError, OSError) as error:
            _err(str(error))
            return EXIT_ERROR
        print(format_rehearsal(result))
        return EXIT_OK if result.ok else EXIT_ERROR
    mode = args.mode or cfg.mode
    if not _may_ask(args, mode):
        print("No terminal to ask on. Run again with --yes or --mode auto.", file=sys.stderr)
        return EXIT_ERROR
    version = _next_version(root, cfg, args)
    cfg = release_config.ReleaseConfig(**{**cfg.__dict__, "mode": mode})
    if args.no_bring_in:
        cfg = release_config.ReleaseConfig(**{**cfg.__dict__, "bring_in_main": False})
    bring_text = ""
    if cfg.bring_in_main:
        try:
            bring_text = release_plan.bring_confirmation(root, cfg)
        except Exception:  # noqa: BLE001 - not a git checkout or no network: no line
            pass
        if bring_text:
            print(bring_text)
    done_lines = release_plan.done_checklist(root)
    if done_lines is not None and mode != "auto":
        print(release_plan.done_text(done_lines))
    if mode == "auto" and args.yes and getattr(args, "confirm_via", "terminal") != "telegram":
        return _finish(run_auto(root, cfg, bump=getattr(args, "bump", None) or "patch",
                                say=print, on_progress=_progress_printer(), version=version))
    plan = _plan(root, cfg, version, args, done_lines)
    confirm, _ = _confirmers(args, bring_text, root=root, version=version, done_lines=done_lines)
    result = engine.run(root, plan, mode=mode, confirm=confirm, confirm_source=_source(args),
                        on_progress=_progress_printer(), say=print)
    return _finish(result)


def _status(args, root: Path, cfg) -> int:
    saved = release_state.load(root)
    if saved is None:
        print("No release in progress.")
        return EXIT_OK
    if saved.running:
        word = "running"
    elif saved.failed_id:
        word = f"failed at {saved.failed_id}"
    else:
        word = "stopped"
    print(f"Release v{saved.version}: {word} ({len(saved.done)} of {len(saved.step_ids)} steps done)")
    if saved.reason:
        print(saved.reason)
    return EXIT_OK


def _resume(args, root: Path, cfg) -> int:
    saved = release_state.load(root)
    if saved is None:
        print("There is no stopped release to resume.", file=sys.stderr)
        return EXIT_ERROR
    if not _may_ask(args, saved.mode):
        print("No terminal to ask on. Run again with --yes.", file=sys.stderr)
        return EXIT_ERROR
    cfg = release_config.ReleaseConfig(**{**cfg.__dict__, "mode": saved.mode})
    plan = _plan(root, cfg, saved.version, args)
    confirm, _ = _confirmers(args, root=root, version=saved.version)
    result = engine.resume(root, {s.id: s for s in plan.steps}, version=saved.version,
                           confirm=confirm, confirm_source=_source(args),
                           on_progress=_progress_printer(), say=print)
    return _finish(result)


def _why(args, root: Path, cfg) -> int:
    saved = release_state.load(root)
    failure = ci_failure.Failure.from_dict(saved.failure) if saved is not None else None
    if saved is None or saved.running or failure is None:
        print("The release isn't stopped")
        return EXIT_OK
    print(failure.text())
    return EXIT_OK


def _rerun(args, root: Path, cfg) -> int:
    saved = release_state.load(root)
    failure = ci_failure.Failure.from_dict(saved.failure) if saved is not None else None
    if saved is None or saved.running or failure is None or not failure.run_id:
        print("Nothing to rerun", file=sys.stderr)
        return EXIT_ERROR
    if failure.cause == ci_failure.TESTS and not args.yes:
        if not _interactive():
            print("No terminal to ask on. Run again with --yes.", file=sys.stderr)
            return EXIT_ERROR
        if not _ask("Tests failed. Rerunning won't fix a real failure. Rerun anyway?"):
            return EXIT_ERROR
    cfg = release_config.ReleaseConfig(**{**cfg.__dict__, "mode": saved.mode})
    plan = _plan(root, cfg, saved.version, args)
    confirm, _ = _confirmers(args, root=root, version=saved.version)
    try:
        result = engine.rerun_and_resume(
            root, {s.id: s for s in plan.steps}, run=release_ready.default_run,
            confirm=confirm, confirm_source=_source(args), on_progress=_progress_printer())
    except github.StepError as error:
        print(str(error), file=sys.stderr)
        return EXIT_ERROR
    if result.status == engine.NOTHING:
        print(result.message, file=sys.stderr)
        return EXIT_ERROR
    return _finish(result)


def _ask_agent(args, root: Path, cfg) -> int:
    saved = release_state.load(root)
    failure = ci_failure.Failure.from_dict(saved.failure) if saved is not None else None
    if saved is None or saved.running or failure is None:
        print("The release isn't stopped", file=sys.stderr)
        return EXIT_ERROR
    print("Asking the agent…", file=sys.stderr)
    try:
        answer = ci_failure.ask(root, failure, ask_agent=release_plan.default_ask_agent(root),
                                run=release_ready.default_run)
    except Exception as error:  # noqa: BLE001 - no agent or it failed: say so, don't crash
        print(f"The agent could not answer: {error}", file=sys.stderr)
        return EXIT_ERROR
    print(answer.text)
    if answer.needs_fix:
        print("The code needs a fix. Start a Fix session in the console: whyline console")
    return EXIT_OK


def _settings(args, root: Path, cfg) -> int:
    if args.setting == "checks":
        if args.value == "suggest":
            suggestions = release_ready.suggest_checks(root, cfg)
            if not suggestions:
                print("No checks to suggest.")
            else:
                for s in suggestions:
                    print(f"{s.name}: {s.command} ({s.why})")
            return EXIT_OK
        if args.value == "add":
            cmd = (args.extra or "").strip()
            if not cmd:
                print("checks add needs a command", file=sys.stderr)
                return EXIT_USAGE
            if args.warn:
                if cmd not in cfg.warn_checks:
                    cfg = replace(cfg, warn_checks=(*cfg.warn_checks, cmd))
                release_config.save(root, cfg)
                print(f"Added to warn_checks: {cmd}")
            else:
                if cmd not in cfg.checks:
                    cfg = replace(cfg, checks=(*cfg.checks, cmd))
                release_config.save(root, cfg)
                print(f"Added to checks: {cmd}")
            return EXIT_OK
        print("checks needs 'suggest' or 'add <command>'", file=sys.stderr)
        return EXIT_USAGE
    if args.setting == "notes-review":
        if args.value not in ("on", "off"):
            print("notes-review needs on or off", file=sys.stderr)
            return EXIT_USAGE
        cfg = replace(cfg, notes_review=args.value == "on")
    elif args.setting == "notes-reviewer":
        if not args.value:
            print("notes-reviewer needs an agent name or any", file=sys.stderr)
            return EXIT_USAGE
        cfg = replace(cfg, notes_reviewer="" if args.value == "any" else args.value)
    elif args.setting == "record":
        if args.value not in ("on", "off"):
            print("record needs on or off", file=sys.stderr)
            return EXIT_USAGE
        cfg = replace(cfg, record=args.value == "on")
    if args.on_no_runner is not None:
        cfg = replace(cfg, on_no_runner=args.on_no_runner)
    if args.setting is not None or args.on_no_runner is not None:
        release_config.save(root, cfg)
    print(f"release.on_no_runner = {cfg.on_no_runner}")
    print(f"release.notes_review = {'on' if cfg.notes_review else 'off'}")
    print(f"release.notes_reviewer = {cfg.notes_reviewer or 'any'}")
    return EXIT_OK


def _notes(args, root: Path, cfg) -> int:
    text = args.check.read_text(encoding="utf-8")
    problems = release_notes.lint(text, version=_notes_version(args.check))
    for problem in problems:
        print(f"line {problem.line}: {problem.reason}")
    return EXIT_ERROR if problems else EXIT_OK


def _setup_repo(root: Path) -> str | None:
    current = setup_github.status(root)
    if not current.gh_installed:
        _err("Install the GitHub CLI from https://cli.github.com, then run this again.")
        return None
    if not current.signed_in:
        _err("Not signed in to GitHub. Run: whyline release setup github")
        return None
    repo = setup_github.owner_repo(current.origin_url)
    if not repo:
        _err("Origin is not a GitHub repository.")
        return None
    return repo


def _setup_protect(args, root: Path, cfg) -> int:
    repo = _setup_repo(root)
    if repo is None:
        return EXIT_ERROR
    branch = cfg.branch
    checks = setup_github.latest_branch_checks(repo, branch)
    print(setup_github.protection_summary(branch, checks))
    stop = _go_ahead(args, f"Protect {branch} on {repo}?")
    if stop is not None:
        return stop
    error = setup_github.protect_branch(repo, branch, checks, root=root)
    if error:
        _err(error)
        return EXIT_ERROR
    print(f"Protected {branch} on {repo}.")
    return EXIT_OK


def _setup_unprotect(args, root: Path, cfg) -> int:
    repo = _setup_repo(root)
    if repo is None:
        return EXIT_ERROR
    branch = cfg.branch
    stop = _go_ahead(args, f"Restore earlier protection on {branch} ({repo})?")
    if stop is not None:
        return stop
    error = setup_github.unprotect_branch(repo, branch, root=root)
    if error:
        _err(error)
        return EXIT_ERROR
    print(f"Restored branch protection on {branch}.")
    return EXIT_OK


def _setup_workflows(args, root: Path, cfg) -> int:
    if not (args.pin or args.permissions or args.dependabot):
        found = False
        unpinned = [u for u in release_pins.scan(root) if u.applicable and not u.pinned]
        if unpinned:
            n = len(unpinned)
            noun = "action is" if n == 1 else "actions are"
            print(f"{n} {noun} not pinned")
            found = True
        for finding in release_pins.permissions(root):
            print(finding.message or f"{finding.file.name} has no permissions set")
            found = True
        if release_workflows.dependabot_text(root):
            if release_workflows.dependabot_path(root).is_file():
                print("Dependabot is missing ecosystems")
            else:
                print("No Dependabot file")
            found = True
        if not found:
            print("Workflows look good.")
        return EXIT_OK

    unresolved = False
    if args.pin:
        changes = release_pins.plan(root, run=release_ready.default_run)
        planned = {(c.file, c.line) for c in changes}
        for use in release_pins.scan(root):
            if use.applicable and not use.pinned and (use.file, use.line) not in planned:
                print(f"Couldn't check {use.action}@{use.ref} on GitHub; left as it is "
                      f"({use.file.as_posix()}:{use.line})")
                unresolved = True
        if not changes:
            print("Nothing was pinned." if unresolved else "Nothing to pin.")
        else:
            print(release_pins.diff(root, changes), end="")
            stop = _go_ahead(args, "Apply these pin changes?")
            if stop is not None:
                return stop
            release_pins.apply(root, changes)
            files = ", ".join(sorted({c.file.as_posix() for c in changes}))
            print(f"Changed {files}; commit it with your next change.")

    if args.permissions:
        findings = release_pins.permissions(root)
        changes = [release_pins.add_permissions(root, f.file) for f in findings]
        if not changes:
            print("All workflows already set permissions.")
        else:
            print(release_pins.diff(root, changes), end="")
            stop = _go_ahead(args, "Apply these permission changes?")
            if stop is not None:
                return stop
            release_pins.apply(root, changes)
            files = ", ".join(sorted({c.file.as_posix() for c in changes}))
            print(f"Changed {files}; commit it with your next change.")

    if args.dependabot:
        diff_text = release_workflows.dependabot_diff(root)
        if not diff_text:
            print("Dependabot is already up to date.")
        else:
            print(diff_text, end="")
            stop = _go_ahead(args, "Write .github/dependabot.yml?")
            if stop is not None:
                return stop
            written = release_workflows.apply_dependabot(root)
            if written is not None:
                rel = written.relative_to(root).as_posix()
                print(f"Changed {rel}; commit it with your next change.")

    return EXIT_OK


def _setup_security_md(args, root: Path, cfg) -> int:
    contact = (args.contact or "").strip()
    if not args.private_reporting and not contact:
        _err('security-md needs --contact "<text>" (or --private-reporting)')
        return EXIT_USAGE
    text = release_projectfiles.security_text(contact, private_reporting=args.private_reporting)
    print(text, end="")
    stop = _go_ahead(args, "Write SECURITY.md?")
    if stop is not None:
        return stop
    written = release_projectfiles.write_security_md(root, text)
    print(f"Created {written.relative_to(root).as_posix()}; commit it with your next change.")
    return EXIT_OK


def _setup_changelog(args, root: Path, cfg) -> int:
    target, is_foreign = release_projectfiles.changelog_target(root)
    if is_foreign:
        print(
            "CHANGELOG.md was not written by whyline and will not be overwritten; "
            f"offering {target.name} instead."
        )
    text = release_projectfiles.changelog(root, cfg)
    print(text, end="")
    stop = _go_ahead(args, f"Write {target.name} and keep it updated?")
    if stop is not None:
        return stop
    written = release_projectfiles.write_changelog(root, cfg)
    release_config.save(root, replace(cfg, changelog=True))
    print(
        f"Created {written.relative_to(root).as_posix()} and enabled changelog updates; "
        "commit it with your next change."
    )
    return EXIT_OK


def _setup(args, root: Path, cfg) -> int:
    if args.setup_target == "protect":
        return _setup_protect(args, root, cfg)
    if args.setup_target == "unprotect":
        return _setup_unprotect(args, root, cfg)
    if args.setup_target == "workflows":
        return _setup_workflows(args, root, cfg)
    if args.setup_target == "security-md":
        return _setup_security_md(args, root, cfg)
    if args.setup_target == "changelog":
        return _setup_changelog(args, root, cfg)
    current = setup_github.status(root)
    print(f"GitHub CLI: {'installed' if current.gh_installed else 'not installed'}")
    if current.signed_in:
        print(f"Signed in as {current.user or 'unknown'}")
    else:
        print("Not signed in")
    if current.origin_url:
        kind = "GitHub" if current.origin_is_github else "not GitHub"
        print(f"Origin: {current.origin_url} ({kind})")
    else:
        print("Origin: none")
    if not current.gh_installed:
        print("Install the GitHub CLI from https://cli.github.com, then run this again.",
              file=sys.stderr)
        return EXIT_ERROR
    if not current.signed_in:
        if not _interactive():
            print("Sign in needs a terminal. Run: gh auth login", file=sys.stderr)
            return EXIT_ERROR
        print("Opening GitHub sign in. Enter the one-time code in your browser.")
        if setup_github.sign_in(on_line=print) != 0:
            print("Sign in did not finish.", file=sys.stderr)
            return EXIT_ERROR
    if args.create:
        try:
            url = setup_github.create_repo(root, args.create, private=not args.public)
        except setup_github.SetupError as error:
            print(str(error), file=sys.stderr)
            return EXIT_ERROR
        print(f"Created {url}")
    return EXIT_OK


# --- resolve ----------------------------------------------------------------

MERGE = "merge"
KEEP_CHOICES = ("ours", "theirs", "ticks")
PREVIEW_LINES = 20


def _err(text: str) -> None:
    print(text, file=sys.stderr)


def _unknown(what: str, got: str, choices: list[str]) -> int:
    _err(f"Unknown {what} {got!r}. Choose one of: {', '.join(choices) or 'none'}")
    return EXIT_USAGE


def _gather(args, root: Path, cfg):
    """(resolutions, version, stopped): the stopped release if there is one, else Ready."""
    run, fetch = release_ready.default_run, release_ready.default_fetch
    saved = release_state.load(root)
    if saved is not None and not saved.running and saved.kind:
        found = release_resolve.explain_stop(root, cfg, saved.version, saved.kind, saved.data,
                                             saved.reason, run=run, fetch=fetch)
        return [found], saved.version, True
    version = _next_version(root, cfg, args)
    items = release_ready.check(root, cfg, version)
    found = [release_resolve.explain(root, cfg, version, item, run=run, fetch=fetch)
             for item in items if not item.ok]
    return found, version, False


def _show(res) -> None:
    print(f"✗ {res.title}")
    for fact in res.facts:
        print(f"    {fact}")
    for number, option in enumerate(res.options, 1):
        mark = " (recommended)" if option.recommended else ""
        print(f"  {number}. {option.label} [{option.id}]{mark}")
    if not res.options:
        print("  No option here; say what you want with --say")


def _option_names(res) -> list[str]:
    names = [o.id for o in res.options]
    if any(o.kind == "conflicts" for o in res.options):
        names.append(MERGE)
    return names


def _find_option(res, wanted: str):
    if wanted.isdigit() and 1 <= int(wanted) <= len(res.options):
        return res.options[int(wanted) - 1]
    for option in res.options:
        if wanted == option.id or (wanted == MERGE and option.kind == "conflicts"):
            return option
    return None


def _go_ahead(args, question: str) -> int | None:
    """None to go ahead, else the exit code to stop with."""
    if args.yes:
        return None
    if not _interactive():
        _err("No terminal to ask on. Run again with --yes.")
        return EXIT_ERROR
    if not _ask(question):
        print("Nothing was done.")
        return EXIT_ERROR
    return None


def _recheck(root: Path, cfg, version: str, key: str, stopped: bool) -> None:
    if stopped:
        print("Continue the stopped release with: whyline release resume")
        return
    for item in release_ready.check(root, cfg, version):
        if item.key == key:
            print(f"{'✓' if item.ok else '✗'} {item.text}")
            return
    print(f"✓ {key} is no longer in the Ready check")


def _history_lines(root: Path) -> int:
    entries = release_resolve.history(root, run=release_ready.default_run)
    if not entries:
        print("Nothing has been resolved here yet.")
    for entry in entries:
        text = f": {entry.text}" if entry.text else ""
        print(f"{entry.time} {entry.key} {entry.option} {entry.result}{text}")
    return EXIT_OK


def _undo_last(root: Path) -> int:
    run = release_ready.default_run
    undone: set[str] = set()
    target = ""
    for entry in release_resolve.history(root, run=run):  # newest first
        if not entry.snapshot_id:
            continue
        if entry.result == "undone":
            undone.add(entry.snapshot_id)
        elif entry.ok and entry.snapshot_id not in undone:
            target = entry.snapshot_id
            break
    if not target:
        _err("There is nothing to undo")
        return EXIT_ERROR
    text = release_resolve.undo(root, target, run=run)
    print(text)
    return EXIT_OK if text.startswith("Undone") else EXIT_ERROR


def _show_conflicts(root: Path, cfg) -> int:
    try:
        release_ready.default_fetch(root, cfg.branch)
    except Exception:  # noqa: BLE001 - read what is already here
        pass
    found = release_conflicts.read(root, cfg.branch, run=release_ready.default_run)
    if not found:
        print(f"Nothing conflicts with origin/{cfg.branch}")
        return EXIT_OK
    for item in found:
        places = f"{item.places} place{'s' if item.places != 1 else ''}"
        print(f"{item.path}: {places} ({item.kind})")
        if item.reading:
            print(f"    {item.reading}")
        print(f"    choices: {', '.join(item.choices)}")
    return EXIT_OK


def _parse_keep(root: Path, cfg, keep: list[str]) -> dict[str, str] | int:
    found = release_conflicts.read(root, cfg.branch, run=release_ready.default_run)
    files = {c.path: c for c in found}
    choices = {c.path: c.default for c in found if c.default}
    for spec in keep:
        path, _, choice = spec.rpartition("=")
        if not path or choice not in KEEP_CHOICES:
            _err(f"--keep needs FILE=CHOICE with CHOICE one of: {', '.join(KEEP_CHOICES)}")
            return EXIT_USAGE
        if path not in files:
            return _unknown("file", path, sorted(files))
        if choice not in files[path].choices:
            return _unknown(f"choice for {path}", choice, list(files[path].choices))
        choices[path] = choice
    return choices


def _do_merge(args, root: Path, cfg, version: str, key: str, stopped: bool) -> int:
    run = release_ready.default_run
    choices = _parse_keep(root, cfg, args.keep)
    if isinstance(choices, int):
        return choices
    if not choices:
        _err("Nothing to settle: give --keep FILE=ours|theirs|ticks for each file")
        return EXIT_USAGE
    try:
        texts = release_conflicts.preview(root, cfg.branch, choices, run=run)
    except ValueError as error:
        _err(str(error))
        return EXIT_USAGE
    for path, text in texts.items():
        lines = text.splitlines()
        print(f"{path}: keep {choices[path]}, {len(lines)} lines")
        for line in lines[:PREVIEW_LINES]:
            print(f"    {line}")
        if len(lines) > PREVIEW_LINES:
            print(f"    ... {len(lines) - PREVIEW_LINES} more lines")
    stop = _go_ahead(args, f"Merge origin/{cfg.branch} with these choices?")
    if stop is not None:
        return stop
    out = release_conflicts.merge(root, cfg, version, choices, run=run)
    release_resolve._record(run, root, MERGE, key, "", out)  # noqa: SLF001
    print(out.text)
    _recheck(root, cfg, version, key, stopped)
    return EXIT_OK if out.ok else EXIT_ERROR


def _do_option(args, root: Path, cfg, version: str, res, option, stopped: bool) -> int:
    run = release_ready.default_run
    if option.kind == "conflicts":
        if args.keep or args.do == MERGE:
            return _do_merge(args, root, cfg, version, res.key, stopped)
        return _show_conflicts(root, cfg)
    if args.keep:
        _err("--keep goes with --do merge")
        return EXIT_USAGE
    if option.kind == "recheck":
        _recheck(root, cfg, version, res.key, stopped)
        return EXIT_OK
    if option.kind == "version":
        print("Release it with: whyline release run --version "
              + option.id.removeprefix("version-"))
        return EXIT_OK
    if option.kind == "copy":
        print("\n".join(res.facts[1:] or res.facts))
        return EXIT_OK
    if option.kind != "run":
        print(f"{option.label}: open `whyline console` and use Resolve on this item")
        return EXIT_OK
    if option.needs == "message" and not (args.message or "").strip():
        _err(f'{option.label} needs --message "<text>"')
        return EXIT_USAGE
    message = args.message or ""
    shown = release_resolve.preview(root, cfg, version, option, message=message, run=run)
    print("\n".join(shown.lines))
    for argv in shown.argv:
        print(f"    $ {' '.join(argv)}")
    stop = _go_ahead(args, f"{option.label}?")
    if stop is not None:
        return stop
    out = release_resolve.apply(root, cfg, version, option, message=message, run=run,
                                fetch=release_ready.default_fetch, key=res.key)
    print(out.text)
    _recheck(root, cfg, version, res.key, stopped)
    return EXIT_OK if out.ok else EXIT_ERROR


def _fix_chain(root: Path) -> list[str]:
    from whyline.relaychat import agent_choice

    picked = agent_choice.pick(root, None).agent
    return [picked] if picked else []


def _say(args, root: Path, cfg, version: str, res, stopped: bool) -> int:
    from whyline.console import fixmode

    run = release_ready.default_run
    _err("Asking the agent…")
    try:
        proposal = release_resolve.propose(
            root, res, args.say, ask_agent=release_plan.default_ask_agent(root, in_repo=True),
            run=run)
    except Exception as error:  # noqa: BLE001 - no agent or it failed: say so, don't crash
        _err(f"The agent could not answer: {error}")
        return EXIT_ERROR
    if not proposal.answered:
        print("The agent didn't give an answer.")
        if proposal.cause:
            print(f"Its notes:\n{proposal.cause}")
        return EXIT_ERROR
    print(f"Cause: {proposal.cause or '(not known)'}")
    for number, step in enumerate(proposal.steps, 1):
        print(f"  {number}. {step}")
    for step in proposal.refused:
        print(f"  ✗ {release_resolve.refusal(step)}")
    if not proposal.steps:
        print("There are no steps to take.")
        return EXIT_ERROR
    if fixmode.fix_level(root) == fixmode.LEVEL_SUGGEST:
        _err("Your Fix level is Suggest, so the agent won't edit. "
             "Choose Fix with approval in Settings to let it.")
        return EXIT_ERROR
    chain = _fix_chain(root)
    if not chain:
        _err("No installed agent can run a guarded Fix.")
        return EXIT_ERROR
    stop = _go_ahead(args, "Let the agent make these changes?")
    if stop is not None:
        return stop
    session = fixmode.open_session(
        root, fixmode.pause_id(f"release-resolve-{res.key}", args.say), chain[0])
    session.turns.append(fixmode.Turn("you", release_resolve.fix_request(res, proposal, args.say)))
    fixed = fixmode.run_fix(root, session, agent_chain=chain, on_progress=print)
    release_resolve.record_fix(root, res, args.say, fixed.status, run=run)
    if fixed.status == "violation":
        for violation in fixed.violations:
            print(f"✗ {violation.message}")
        print("The agent broke a rule, so its changes were undone.")
        return EXIT_ERROR
    if fixed.status != "proposal":
        print("No agent could make a guarded fix.")
        return EXIT_ERROR
    for change in fixed.changes:
        added, removed = fixed.counts.get(change.path, (0, 0))
        print(f"  {change.kind} {change.path} (+{added} -{removed})")
    if not fixed.changes:
        print("The agent changed no files.")
    if fixed.changes and not args.yes and _interactive():
        if input("Keep? [Y/n] ").strip().lower() in ("n", "no"):
            try:
                restored = fixmode.undo(root, fixed.snapshot)
            except fixmode.FixModeError as error:
                _err(f"Could not undo the fix: {error}")
                return EXIT_ERROR
            print(f"Undone: {len(restored)} path(s) put back as they were")
            return EXIT_OK
    _recheck(root, cfg, version, res.key, stopped)
    return EXIT_OK


def _resolve(args, root: Path, cfg) -> int:
    if args.history:
        return _history_lines(root)
    if args.undo:
        return _undo_last(root)
    if args.key is None and (args.do or args.say or args.conflicts or args.keep or args.message):
        _err("Name the item first: whyline release resolve <key> ...")
        return EXIT_USAGE
    found, version, stopped = _gather(args, root, cfg)
    if args.key is None:
        if not found:
            print("Nothing to resolve: every check passed.")
        for res in found:
            _show(res)
        return EXIT_OK
    res = next((r for r in found if r.key == args.key), None)
    if res is None:
        return _unknown("key", args.key, [r.key for r in found])
    if args.say:
        return _say(args, root, cfg, version, res, stopped)
    if args.conflicts:
        if not any(o.kind == "conflicts" for o in res.options):
            return _unknown("option", "conflicts", _option_names(res))
        return _show_conflicts(root, cfg)
    if args.do:
        option = _find_option(res, args.do)
        if option is None:
            return _unknown("option", args.do, _option_names(res))
        return _do_option(args, root, cfg, version, res, option, stopped)
    _show(res)
    return EXIT_OK


def format_recovery_status(st: release_recover.Status) -> str:
    """Format a recover.Status for both the console popup and the CLI."""
    lines = [f"Release v{st.version}"]
    if st.github.exists:
        flags: list[str] = []
        if st.github.prerelease:
            flags.append("pre-release")
        if st.github.has_notice:
            flags.append("warning notice present")
        suffix = f" ({', '.join(flags)})" if flags else ""
        gh_line = f"GitHub: published{suffix}"
        if st.github.url:
            gh_line += f" — {st.github.url}"
        lines.append(gh_line)
    else:
        lines.append("GitHub: no release found")

    if st.pypi.configured:
        label = f"PyPI ({st.pypi.name})" if st.pypi.name else "PyPI"
        if st.pypi.exists:
            if st.pypi.yanked:
                reason = f" ({st.pypi.reason})" if st.pypi.reason else ""
                lines.append(f"{label}: yanked{reason}")
            else:
                lines.append(f"{label}: published")
        else:
            lines.append(f"{label}: not published")

    if st.npm.configured:
        label = f"npm ({st.npm.name})" if st.npm.name else "npm"
        if st.npm.exists:
            if st.npm.deprecated:
                reason = f" ({st.npm.reason})" if st.npm.reason else ""
                lines.append(f"{label}: deprecated{reason}")
            else:
                lines.append(f"{label}: published")
        else:
            lines.append(f"{label}: not published")

    return "\n".join(lines)


def format_patch_base(base: release_recover.PatchBase) -> str:
    """Format a recover.PatchBase for both the console popup and the CLI."""
    lines = [
        f"Bad tag: {base.bad_tag}",
        f"Previous tag: {base.previous_tag or '(none)'}",
        f"Current branch contains {base.bad_tag}: {'yes' if base.branch_contains_bad_tag else 'no'}",
    ]
    if base.next_patch:
        lines.append(f"Next patch: v{base.next_patch}")
    if base.notes_hint:
        lines.append(f"Notes hint: {base.notes_hint}")
    return "\n".join(lines)


def _recover(args, root: Path, cfg) -> int:
    version = args.version.strip().lstrip("v")
    has_action = bool(
        args.warn is not None
        or args.yank is not None
        or args.deprecate is not None
        or args.patch
    )
    if not has_action:
        st = release_recover.status(root, cfg, version)
        print(format_recovery_status(st))
        return EXIT_OK

    if args.warn is not None:
        question = (
            f"Add warning notice to GitHub release v{version}"
            + (" and mark as pre-release" if args.prerelease else "")
            + "?"
        )
        stop = _go_ahead(args, question)
        if stop is not None:
            return stop
        try:
            detail = release_recover.warn(
                root, version, args.warn, prerelease=args.prerelease, cfg=cfg
            )
        except github.StepError as error:
            _err(str(error))
            return EXIT_ERROR
        print(detail)

    if args.yank is not None:
        name = pypi_target.project_name(root)
        if not name:
            _err("Could not determine PyPI project name.")
            return EXIT_ERROR
        stop = _go_ahead(
            args, f"Show PyPI yank steps for {name} {version} and wait for it to be yanked?"
        )
        if stop is not None:
            return stop
        steps = release_recover.yank_steps(name, version, args.yank)
        for idx, step in enumerate(steps.steps, 1):
            print(f"  {idx}. {step}")
        print("Waiting for PyPI to show it as yanked…")
        yanked = release_recover.wait_yanked(
            name, version, root=root, cfg=cfg, reason=args.yank
        )
        if not yanked:
            _err(f"Timed out waiting for {name} {version} to show as yanked on PyPI.")
            return EXIT_ERROR
        print(f"Confirmed {name} {version} is yanked on PyPI.")

    if args.deprecate is not None:
        name, _private = npm_target.package_info(root)
        if not name:
            _err("Could not determine npm package name.")
            return EXIT_ERROR
        stop = _go_ahead(args, f"Deprecate {name}@{version} on npm?")
        if stop is not None:
            return stop
        try:
            detail = release_recover.deprecate_npm(
                name, version, args.deprecate, root=root, cfg=cfg
            )
        except github.StepError as error:
            _err(str(error))
            return EXIT_ERROR
        print(detail)

    if args.patch:
        base = release_recover.patch_base(root, version)
        print(format_patch_base(base))
        if not base.next_patch:
            _err("Could not determine the next patch version.")
            return EXIT_ERROR
        stop = _go_ahead(args, f"Start patch release v{base.next_patch}?")
        if stop is not None:
            return stop
        reason = args.warn or args.yank or args.deprecate or ""
        release_notes.save_hint(root, base.next_patch,
                                release_recover.patch_notes_hint(version, reason))
        patch_args = argparse.Namespace(
            release_command="run",
            version=base.next_patch,
            bump=None,
            mode=None,
            yes=args.yes,
            no_bring_in=False,
            rehearse=False,
            confirm_via="terminal",
        )
        return _run(patch_args, root, cfg)

    return EXIT_OK


def _sbom(args, root: Path, cfg) -> int:
    name = pypi_target.project_name(root) or root.name
    try:
        version = release_version.current(root, cfg)
    except release_version.VersionError:
        version = "0.0.0"
    out_dir = args.out if args.out.is_absolute() else root / args.out
    written = release_sbom.write(root, name, version, out_dir)
    try:
        shown = written.relative_to(root).as_posix()
    except ValueError:
        shown = str(written)
    print(shown)
    return EXIT_OK


_HANDLERS = {"check": _check, "run": _run, "status": _status, "resume": _resume,
             "why": _why, "rerun": _rerun, "ask": _ask_agent,
             "setup": _setup, "settings": _settings, "notes": _notes, "resolve": _resolve,
             "recover": _recover, "sbom": _sbom}


def run(args: argparse.Namespace) -> int:
    root = _root()
    if root is None:
        print("Not inside a git repository.", file=sys.stderr)
        return EXIT_ERROR
    try:
        cfg = release_config.load(root)
        return _HANDLERS[args.release_command](args, root, cfg)
    except (release_config.ConfigError, release_version.VersionError, engine.AlreadyReleasing,
            engine.VersionMismatch, FileNotFoundError) as error:
        print(str(error), file=sys.stderr)
        return EXIT_ERROR


def main(argv: list[str]) -> int:
    return run(build_parser().parse_args(argv))
