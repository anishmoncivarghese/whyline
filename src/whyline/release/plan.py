"""Assemble the whole release plan: ready, version, notes, commit, checks, GitHub, after."""

from __future__ import annotations

import inspect
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from whyline import cliargs, delivery, worktrees
from whyline.raaid import store as raaid_store
from whyline.release import github, notes, projectfiles, targets
from whyline.release import record as release_record
from whyline.release import source as source_mod
from whyline.release import ready as release_ready
from whyline.release import version as release_version
from whyline.release.config import ReleaseConfig
from whyline.release.engine import Plan, Step
from whyline.release.github import StepError
# Each target registers itself on import. Importing them here, where the plan is
# built, gives the CLI the same pypi/verify steps as the console; before this only the
# console imported them, so `whyline release resume` refused a console release.
from whyline.release.targets import custom, docker, homebrew, npm, pypi  # noqa: F401, E402

Say = Callable[[str], None]
# () -> (bot token, chat id), or None when the assistant's Telegram is not set up
TelegramTarget = Callable[[], "tuple[str, int] | None"]


def assistant_telegram() -> tuple[str, int] | None:
    """The assistant's bot token and its first allowed chat, or None."""
    from whyline.agents import telegram
    from whyline.ideas import store, telegram_in

    try:
        token = telegram.token_get()
        if not token:
            return None
        conn = store.connect()
        try:
            chats = telegram_in.allowed_chats(conn)
        finally:
            conn.close()
    except Exception:  # not set up on this Mac: skip quietly
        return None
    return (token, chats[0]) if chats else None


def absolute_settings(argv: list[str], root: Path) -> list[str]:
    """Point a relative --settings file at the repository, since the agent runs elsewhere."""
    out = list(argv)
    for i, token in enumerate(out):
        if token == "--settings" and i + 1 < len(out):
            path = cliargs.settings_file(out[i + 1])
            if path is not None:
                out[i + 1] = str(root / path)
        elif token.startswith("--settings="):
            path = cliargs.settings_file(token.split("=", 1)[1])
            if path is not None:
                out[i] = "--settings=" + str(root / path)
    return out


def default_ask_agent(root: Path, *, agent: str | None = None,
                      in_repo: bool = False) -> Callable[[str], str]:
    """Run the agent chat would use once, read-only, in an empty temporary folder.

    Nothing it does can touch the repository, so drafting notes never edits files or
    commits. Any failure raises, and notes fall back to the commit list.
    Pass agent to use that CLI; with None, pick as today. The returned function
    exposes the chosen name as .agent. With in_repo the agent works in the repository,
    still in its read-only mode, so it can read the code and logs a diagnosis needs.
    """
    from whyline.relaychat import agent_choice

    chosen = agent if agent is not None else agent_choice.pick(root, None).agent

    def ask(prompt: str) -> str:
        import tempfile
        from types import SimpleNamespace

        from whyline.relaychat import ask as relay_ask
        from whyline_relay import agents

        if chosen is None:
            raise RuntimeError("no agent is available")
        argv = relay_ask.command(root, chosen)
        if argv is None:
            raise RuntimeError(f"{chosen} has no verified read-only mode")
        argv = absolute_settings(argv, root)
        with tempfile.TemporaryDirectory(prefix="whyline-notes-") as tmp:
            folder = Path(tmp)
            answer_file = None
            try:
                from whyline.agents import runner as agent_runner

                adapter = agent_runner._adapter(SimpleNamespace(root=root), chosen)
                if adapter is not None and adapter.uses_output_file:
                    answer_file = folder / "answer.txt"
                    argv = [*argv, "-o", str(answer_file)]
            except Exception:  # noqa: BLE001 - no adapter: read the output as it is
                answer_file = None
            result = agents.run(
                argv, prompt, cwd=Path(root) if in_repo else folder,
                log_path=folder / "output.log",
                timeout_seconds=300, capture=True, echo=False, agent_name=chosen,
                env={"GIT_OPTIONAL_LOCKS": "0"},
            )
            out = result.output or ""
            if result.exit_code != 0 or not out.strip():
                raise RuntimeError(f"{chosen} gave no notes")
            return relay_ask.extract(root, chosen, out, answer_file)

    ask.agent = chosen
    return ask


def changed_files(root: Path, cfg: ReleaseConfig) -> list[Path]:
    """The files a version bump touches, including lock files that exist."""
    found = release_version.files_to_change(root, cfg)
    for name in ("uv.lock", "package-lock.json"):
        if (root / name).is_file():
            found.append(root / name)
    if cfg.changelog:
        target, _ = projectfiles.changelog_target(root)
        if target.is_file():
            found.append(target)
    return found


def notes_file(root: Path, cfg: ReleaseConfig, version: str) -> Path | None:
    return notes._notes_path(root, cfg, version)


def bring_confirmation(
    root: Path, cfg: ReleaseConfig, *,
    run: Callable[..., object] = release_ready.default_run,
    fetch: release_ready.Fetch = release_ready.default_fetch,
) -> str:
    """The text ask mode shows before the irreversible Bring in main step."""
    return source_mod.confirmation(source_mod.source(root, cfg, run=run, fetch=fetch), root)


def done_checklist(root: Path, *, plan: Path | None = None,
                   run: Callable[..., object] | None = None) -> list | None:
    """The Done checklist of the document set whose plan is being released, or None.

    None for a hand plan (no document set), and when the set can't be read: a release
    without a checklist behaves as it always has.
    """
    from whyline.console import relay_ops
    from whyline.sdlc import docset as docset_mod
    from whyline.sdlc import done, workspace

    try:
        path = plan if plan is not None else relay_ops.configured_plan(root)
        if path is None:
            return None
        slug = Path(path).name.removesuffix(".plan.md")
        docs = workspace.docs_root(root)
        found = docset_mod.load(docs, slug)
        return done.checklist(root, docs, found, **({"run": run} if run else {}))
    except Exception:  # noqa: BLE001 - no set, no checklist
        return None


def done_text(lines: list | None) -> str:
    """What the confirmation shows: `<n> items aren't done:` and the list, or the Done summary."""
    from whyline.sdlc import done

    if lines is None:
        return ""
    left = done.pending(lines)
    if not left:
        return done.summary(lines)
    head = f"{len(left)} items aren't done:" if len(left) != 1 else "1 item isn't done:"
    return "\n".join([head, *(
        f"- {line.label}" + (f": {line.detail}" if line.detail else "") for line in left)])


def has_pending(lines: list | None) -> bool:
    from whyline.sdlc import done

    return bool(lines and done.pending(lines))


@dataclass(frozen=True)
class CleanupCandidates:
    """Merged relay branches and clean merged relay worktrees safe to remove."""

    branches: tuple[str, ...] = ()
    worktrees: tuple[worktrees.Worktree, ...] = ()

    @property
    def empty(self) -> bool:
        return not self.branches and not self.worktrees

    def summary(self) -> str:
        if self.empty:
            return ""
        return (
            f"{len(self.branches)} merged branches and "
            f"{len(self.worktrees)} worktrees can be removed"
        )


@dataclass(frozen=True)
class CleanupResult:
    removed_worktrees: tuple[Path, ...] = ()
    removed_branches: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()


def cleanup_candidates(
    root: Path,
    cfg: ReleaseConfig,
    *,
    run: Callable[..., object] = release_ready.default_run,
    list_worktrees: Callable[[Path], list[worktrees.Worktree]] = worktrees.list_all,
) -> CleanupCandidates:
    """List local relay/* branches and clean relay worktrees merged into origin/<base>.

    Returns empty for Straight to main (`direct` delivery). Never includes the
    current branch or the current checkout's worktree.
    """
    root = Path(root)
    if delivery.deliver_as(root, run=run) == "direct":
        return CleanupCandidates()

    base = cfg.branch or "main"
    target = base if base.startswith("origin/") else f"origin/{base}"

    res = release_ready._git(run, root, "rev-parse", "--abbrev-ref", "HEAD")
    current_branch = res.stdout.strip() if res.returncode == 0 else ""

    def is_merged(branch: str) -> bool:
        if not branch:
            return False
        mres = release_ready._git(run, root, "merge-base", "--is-ancestor", branch, target)
        return mres.returncode == 0

    merged_branches: list[str] = []
    bres = release_ready._git(
        run, root, "for-each-ref", "--format=%(refname:short)", "refs/heads/relay/"
    )
    if bres.returncode == 0:
        for line in bres.stdout.splitlines():
            branch = line.strip()
            if not branch or branch == current_branch:
                continue
            if is_merged(branch):
                merged_branches.append(branch)

    clean_worktrees: list[worktrees.Worktree] = []
    try:
        all_worktrees = list_worktrees(root)
    except worktrees.WorktreeError:
        all_worktrees = []

    resolved_root = root.resolve()
    for wt in all_worktrees:
        if wt.kind != "relay" or not wt.exists:
            continue
        if wt.path.resolve() == resolved_root:
            continue
        if not wt.branch or wt.branch == current_branch:
            continue
        if not is_merged(wt.branch):
            continue
        sres = release_ready._git(run, wt.path, "status", "--porcelain")
        if sres.returncode == 0 and not sres.stdout.strip():
            clean_worktrees.append(wt)

    return CleanupCandidates(tuple(merged_branches), tuple(clean_worktrees))


def run_cleanup(
    root: Path,
    candidates: CleanupCandidates,
    *,
    run: Callable[..., object] = release_ready.default_run,
    remove_worktree: Callable[[Path, Path], None] = worktrees.remove,
) -> CleanupResult:
    """Remove clean merged relay worktrees and delete merged relay/* branches with -d."""
    root = Path(root)
    removed_wt: list[Path] = []
    removed_br: list[str] = []
    errors: list[str] = []

    for wt in candidates.worktrees:
        try:
            remove_worktree(root, wt.path)
            removed_wt.append(wt.path)
        except (worktrees.WorktreeError, OSError) as exc:
            errors.append(f"{wt.path}: {exc}")

    for branch in candidates.branches:
        res = release_ready._git(run, root, "branch", "-d", branch)
        if res.returncode == 0:
            removed_br.append(branch)
        else:
            msg = (res.stderr or res.stdout).strip() or f"git branch -d exited {res.returncode}"
            errors.append(f"{branch}: {msg}")

    return CleanupResult(tuple(removed_wt), tuple(removed_br), tuple(errors))


def build(
    root: Path,
    cfg: ReleaseConfig,
    version: str,
    *,
    run: Callable[..., object] = release_ready.default_run,
    run_shell: github.RunShell = github.shell_runner,
    ask_agent: Callable[[str], str] | None = None,
    ask_reviewer: Callable[[str], str] | None = None,
    confirm_notes: Callable[..., bool] = lambda path, checked: True,
    ready_check: Callable[[], list[release_ready.ReadyItem]] | None = None,
    fetch: release_ready.Fetch = release_ready.default_fetch,
    relay_running: Callable[[Path], bool] = source_mod._relay_running,
    telegram_target: TelegramTarget = assistant_telegram,
    done_lines: list | None = None,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.monotonic,
    on_progress: Callable[[str], None] | None = None,
    say: Say = print,
) -> Plan:
    root = Path(root)
    path = notes_file(root, cfg, version)
    detail = on_progress or (lambda text: None)
    chosen = targets.enabled(cfg)

    def check_ready(cancel: threading.Event) -> None:
        raaid_store.commit_log(root)
        from whyline.sdlc import pending

        pending.commit(root)
        items = ready_check() if ready_check else release_ready.check(root, cfg, version)
        for target in chosen:
            items = [*items, *target.ready_items(root, cfg, version, run=run, fetch=fetch)]
        bad = [i for i in items if not i.ok]
        if bad:
            raise StepError("Not ready: " + "; ".join(
                f"{i.text}. {i.fix}".strip() if i.fix else i.text for i in bad))

    def version_done() -> bool:
        try:
            return release_version.current(root, cfg) == version
        except release_version.VersionError:
            return False

    def bump(cancel: threading.Event) -> None:
        release_version.write(root, cfg, version, run=run)

    def notes_done() -> bool:
        return path is not None and path.is_file()

    def write_notes(cancel: threading.Event) -> None:
        writer = ask_agent or default_ask_agent(root)
        reviewer = ask_reviewer
        if cfg.notes_review and reviewer is None:
            from whyline.relaychat import agent_choice

            writer_name = getattr(writer, "agent", None)
            reviewer_name = cfg.notes_reviewer or (
                agent_choice.pick_other(root, writer_name) if writer_name else None
            )
            if reviewer_name:
                reviewer = default_ask_agent(root, agent=reviewer_name)
        result = notes.checked(
            root,
            cfg,
            version,
            ask_agent=writer,
            ask_reviewer=reviewer,
            run=run,
            say=say,
        )
        release_record.update(root, notes=result.summary)
        hint = notes.take_hint(root, version)
        if hint:
            result = replace(result, text=notes.with_hint(result.text, hint))
        written = notes.write(root, cfg, version, result.text)
        if written is not None and cfg.mode == "ask":
            say(f"Release notes written to {written}")
            try:
                parameters = inspect.signature(confirm_notes).parameters.values()
                takes_checked = any(p.kind == p.VAR_POSITIONAL for p in parameters) or sum(
                    p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
                    for p in parameters
                ) >= 2
            except (TypeError, ValueError):
                takes_checked = True
            approved = (
                confirm_notes(written, result) if takes_checked else confirm_notes(written)
            )
            if not approved:
                raise StepError("You stopped to edit the release notes; resume when ready")

    def verify(cancel: threading.Event) -> None:
        failed: list[str] = []
        for target in chosen:
            try:
                good, text = target.verify(root, cfg, version, run=run, fetch=fetch)
            except Exception as error:  # a broken check counts as a failed one
                good, text = False, str(error) or type(error).__name__
            url = getattr(target, "release_url", None)
            release_record.update(root, target=release_record.TargetRecord(
                target.title, "published" if good else "failed",
                url(root, version) if good and url else ""))
            if not good:
                failed.append(f"{target.title}: {text}" if text else target.title)
            elif text:
                say(text)
        if failed:
            raise StepError("Verify failed for " + "; ".join(failed))

    def after(cancel: threading.Event) -> None:
        for command in cfg.after:
            code, lines = run_shell(command, root, lambda line: None)
            if code != 0:
                say(f"Warning: after command failed ({code}): {command}")
        release_record.write_final(root, cfg, version, run=run)
        candidates = cleanup_candidates(root, cfg, run=run)
        if not candidates.empty:
            say(candidates.summary())
        target = telegram_target()
        if target is None:
            return
        from whyline.agents import telegram

        token, chat_id = target
        try:
            telegram.send_message(token, chat_id, f"Released v{version} of {root.name}")
        except Exception as error:
            say(f"Warning: could not send the Telegram message: "
                f"{str(error).replace(token, '•••')}")

    def current_source() -> source_mod.Source:
        return source_mod.source(root, cfg, run=run, fetch=fetch)

    def bring_done() -> bool:
        try:
            src = current_source()
        except RuntimeError:
            return False
        return src.behind == 0 and not src.finished_plans

    def bring(cancel: threading.Event) -> None:
        say(source_mod.bring_in_main(root, cfg, version, run=run, fetch=fetch,
                                     relay_running=relay_running))

    bring_step: list[Step] = []
    if source_mod.should_bring_in_main(root, cfg, run=run):
        bring_step.append(Step("bring-in-main", "Bring in main", True, bring_done, bring))

    gh_steps = github.build_steps(
        root, cfg, version,
        changed_files=lambda: changed_files(root, cfg),
        notes_path=path, run=run, run_shell=run_shell, sleep=sleep, now=now,
        on_progress=detail,
    )
    if cfg.changelog:
        updated_gh_steps: list[Step] = []
        for step in gh_steps:
            if step.id == "commit":
                orig_commit = step.run

                def commit_with_changelog(
                    cancel: threading.Event, _orig=orig_commit
                ) -> object:
                    projectfiles.write_changelog(
                        root, cfg, extra_version=version, run=run
                    )
                    return _orig(cancel)

                updated_gh_steps.append(replace(step, run=commit_with_changelog))
            else:
                updated_gh_steps.append(step)
        gh_steps = updated_gh_steps

    steps = [
        *bring_step,
        # a bumped version means an earlier run passed Ready; the tree is dirty by design now
        Step("ready", "Check ready", False, version_done, check_ready),
        Step("version", f"Set version {version}", False, version_done, bump),
        Step("notes", "Write release notes", False, notes_done, write_notes),
        *gh_steps,
        *[step for target in chosen
          for step in target.steps(root, cfg, version, run=run, fetch=fetch)],
        *([Step("verify", "Verify the release", False, lambda: False, verify)]
          if chosen else []),
        Step("after", "Run after steps", False, lambda: False, after),
    ]
    if done_lines is not None and cfg.mode == "auto":
        # no confirmation in auto: the list goes to the release log and the release goes on
        first = next((i for i, step in enumerate(steps) if step.irreversible), None)
        if first is not None:
            step = steps[first]
            text = done_text(done_lines)

            def logged(cancel: threading.Event, run_step=step.run) -> object:
                say(text)
                return run_step(cancel)

            steps[first] = replace(step, run=logged)
    return Plan(version, steps)
