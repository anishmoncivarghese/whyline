"""Demo capture for SDLC document sets: command output and Textual screen SVGs."""

from __future__ import annotations

import re
import shlex
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from whyline import ledgerops
from whyline.sdlc import docset as docset_mod
from whyline.sdlc import evidence, proc

DEMO_TEXT_FILE = "demo.txt"
DEMO_SCREEN_FILE = "demo.svg"
MAX_OUTPUT_BYTES = 1024 * 1024
SCREEN_TIMEOUT = 120
NO_DEMO_MESSAGE = "No demo for this feature."

ALLOWED_SCREENS: tuple[str, ...] = (
    "mode-relay",
    "mode-agents",
    "assistant",
    "docs",
    "release",
)

_DEMO_CMD_RE = re.compile(r"^Demo:\s*(.+?)\s*$", re.IGNORECASE)
_DEMO_SCREEN_RE = re.compile(r"^Demo\s+screen:\s*(.+?)\s*$", re.IGNORECASE)
_SECTION_RE = re.compile(r"^##\s+")
_TASK_RE = re.compile(r"^\s*-\s*\[[ xX]\]")


class DemoError(ValueError):
    """A plain refusal when a demo command or screen cannot be run."""


@dataclass(frozen=True)
class Demo:
    command: str = ""
    screen: str = ""


def declared(plan_text: str) -> Demo | None:
    """Parse `Demo:` and optional `Demo screen:` from a plan's header area."""
    command = ""
    screen = ""
    for line in str(plan_text or "").splitlines():
        if _SECTION_RE.match(line) or _TASK_RE.match(line):
            break
        screen_match = _DEMO_SCREEN_RE.match(line)
        if screen_match:
            screen = screen_match.group(1).strip()
            continue
        cmd_match = _DEMO_CMD_RE.match(line)
        if cmd_match:
            command = cmd_match.group(1).strip()
    if not command and not screen:
        return None
    return Demo(command=command, screen=screen)


def declared_for_set(docs: Path, slug: str) -> Demo | None:
    """Read the plan document for a set and return its declared Demo, if any."""
    found = docset_mod.load(Path(docs), slug)
    plan_doc = found.document("plan")
    if plan_doc is None:
        return None
    text = docset_mod._current_text(Path(docs), found, plan_doc)
    return declared(text)


def approved(docs: Path, slug: str) -> str | None:
    """Return the exact demo command approved in the set's manifest, or None."""
    found = docset_mod.load(Path(docs), slug)
    return found.demo_command or None


def approve(docs: Path, slug: str, command: str) -> str:
    """Record the exact approved demo command in the set's manifest."""
    found = docset_mod.load(Path(docs), slug)
    found.demo_command = command
    docset_mod.save(Path(docs), found)
    return command


def _truncate_bytes(text: str, limit: int = MAX_OUTPUT_BYTES) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    suffix = "\n[truncated to 1 MB]\n"
    suffix_bytes = suffix.encode("utf-8")
    keep = max(0, limit - len(suffix_bytes))
    trimmed = raw[:keep].decode("utf-8", errors="ignore")
    return trimmed + suffix


def _decode_stream(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def capture_command(
    root: Path,
    docs: Path,
    slug: str,
    command: str,
    *,
    run: Callable[..., object] = proc.run,
    timeout_seconds: int = 120,
) -> Path:
    """Run an approved demo command without a shell, redact and cap output to 1 MB, and write evidence/demo.txt."""
    approved_cmd = approved(docs, slug)
    if not command or command != approved_cmd:
        raise DemoError(
            "This demo command is not approved. Approve this exact command before running it."
        )
    try:
        argv = shlex.split(command)
    except ValueError as error:
        raise DemoError(f"Could not parse demo command: {error}") from None
    if not argv:
        raise DemoError("Demo command is empty.")

    timed_out = False
    exit_code: int | str
    stdout = ""
    stderr = ""
    try:
        completed = run(argv, cwd=Path(root), timeout=timeout_seconds)
        exit_code = getattr(completed, "returncode", 0)
        stdout = _decode_stream(getattr(completed, "stdout", ""))
        stderr = _decode_stream(getattr(completed, "stderr", ""))
    except (subprocess.TimeoutExpired, TimeoutError) as error:
        timed_out = True
        exit_code = "timeout"
        stdout = _decode_stream(getattr(error, "stdout", ""))
        stderr = _decode_stream(getattr(error, "stderr", ""))
    except OSError as error:
        exit_code = "error"
        stderr = str(error)

    combined_parts = [part for part in (stdout, stderr) if part]
    if timed_out:
        combined_parts.append(f"Timed out after {timeout_seconds}s.")
    combined = "\n".join(combined_parts)
    # Redact before the final cut, so a secret on the cut line isn't left half there.
    redacted = ledgerops.redact(_truncate_bytes(combined, 2 * MAX_OUTPUT_BYTES))
    capped = _truncate_bytes(redacted, MAX_OUTPUT_BYTES)

    out_dir = evidence.folder(Path(docs), slug)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / DEMO_TEXT_FILE
    content = f"Command: {ledgerops.redact(command)}\nExit code: {exit_code}\n\n{capped}"
    if not content.endswith("\n"):
        content += "\n"
    out_path.write_text(content, encoding="utf-8")
    return out_path


def _is_whyline_repo(root: Path) -> bool:
    return (Path(root) / "src" / "whyline" / "console" / "tui.py").is_file()


async def _export_whyline_screen(root: Path, screen: str) -> str:
    from whyline.console.tui import WhylineConsoleApp

    app = WhylineConsoleApp(root=Path(root))
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        if screen in ("mode-relay", "mode-agents"):
            await pilot.click(f"#{screen}")
            await pilot.pause()
        elif screen == "assistant":
            if hasattr(app, "_open_assistant"):
                app._open_assistant()
            await pilot.pause()
        elif screen == "docs":
            if hasattr(app, "_open_docs"):
                app._open_docs("", "")
            await pilot.pause()
        elif screen == "release":
            if hasattr(app, "_open_release"):
                app._open_release()
            await pilot.pause()
        return app.export_screenshot()


_SCREEN_SCRIPT = """
import asyncio, os, pathlib, shutil, sys, tempfile
home = tempfile.mkdtemp(prefix="whyline-demo-")
os.environ.update(HOME=home, USERPROFILE=home)
os.environ.pop("WHYLINE_HOME", None)
try:
    from whyline.sdlc import demo
    svg = asyncio.run(demo._export_whyline_screen(pathlib.Path(sys.argv[1]), sys.argv[2]))
    pathlib.Path(sys.argv[3]).write_text(svg, encoding="utf-8")
finally:
    shutil.rmtree(home, ignore_errors=True)
"""


def _drive_console(root: Path, screen: str) -> str:
    """The screen drawn by the repository's own code, in a process with an empty home folder.

    The console that is asking may be an older installed version, and the user's own
    chats and settings must not end up in a file that is committed.
    """
    with tempfile.TemporaryDirectory(prefix="whyline-demo-") as tmp:
        out = Path(tmp) / "screen.svg"
        done = proc.run(
            ["uv", "run", "python", "-c", _SCREEN_SCRIPT, str(root), screen, str(out)],
            cwd=root, timeout=SCREEN_TIMEOUT,
        )
        if not out.is_file():
            lines = [line for line in (done.stderr or "").splitlines() if line.strip()]
            raise RuntimeError(lines[-1].strip() if lines else f"exit code {done.returncode}")
        return out.read_text(encoding="utf-8")


def capture_screen(
    root: Path,
    docs: Path,
    slug: str,
    screen: str,
    *,
    driver: Callable[[Path, str], str] | None = None,
) -> Path | str:
    """Capture an SVG screenshot of a named console screen to evidence/demo.svg.

    Refuses unknown screen names with DemoError. When the repository cannot be
    driven as a Textual app, returns the reason string and writes nothing.
    """
    if screen not in ALLOWED_SCREENS:
        raise DemoError(
            f"Unknown demo screen {screen!r}. Allowed screens: {', '.join(ALLOWED_SCREENS)}."
        )
    root_path = Path(root)
    if driver is None and not _is_whyline_repo(root_path):
        return f"Cannot capture screen {screen!r}: repository does not expose a Textual console app."
    try:
        if driver is not None:
            svg = driver(root_path, screen)
        else:
            svg = _drive_console(root_path, screen)
    except Exception as error:
        return f"Cannot capture screen {screen!r}: {error}"
    if not svg or not str(svg).strip():
        return f"Cannot capture screen {screen!r}: empty screenshot."
    if len(str(svg).encode("utf-8")) > MAX_OUTPUT_BYTES:
        return f"Cannot capture screen {screen!r}: the screenshot is over 1 MB."
    out_dir = evidence.folder(Path(docs), slug)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / DEMO_SCREEN_FILE
    out_path.write_text(str(svg), encoding="utf-8")
    return out_path


def evidence_files(docs: Path, slug: str) -> list[str]:
    """Relative paths (from docs) of existing evidence files for a document set."""
    docs_path = Path(docs)
    folder = evidence.folder(docs_path, slug)
    if not folder.is_dir():
        return []
    found: list[str] = []
    for name in (evidence.RESULTS_FILE, DEMO_TEXT_FILE, DEMO_SCREEN_FILE):
        path = folder / name
        if path.is_file():
            found.append(path.relative_to(docs_path).as_posix())
    return found
