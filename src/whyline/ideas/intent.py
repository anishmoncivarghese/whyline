"""Route one inbox message without calling a model.

Buttons, commands, and a message made only of ``key: value`` settings are
decided here. A message that starts with ``idea:`` or 💡 is captured. Anything
else stays ``free`` for the router.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

# Fuzzy order is part of the match. difflib breaks a tie by the later name,
# so this sequence stays stable.
COMMANDS = (
    "do",
    "new",
    "list",
    "status",
    "run",
    "ask",
    "remind",
    "remember",
    "forget",
    "recall",
    "excel",
    "brainstorm",
    "plan",
    "stop",
    "drop",
    "research",
    "help",
)
AGENTS = ("claude", "codex", "antigravity", "grok")
SETTING_KEYS = (
    "models",
    "passes",
    "final",
    "backup",
    "timeout",
    "repo",
    "implementer",
    "tester",
    "reviewer",
    "release",
    "drafter",
    "plan_reviewer",
)

_COMMAND_CUTOFF = 0.8
_AGENT_CUTOFF = 0.75
_COMMAND_SET = frozenset(COMMANDS)
_NO_ARG = frozenset({"new", "list", "excel", "help"})
_AGENT_SET = frozenset(AGENTS)
_SETTING_KEY_SET = frozenset(SETTING_KEYS)
_AGENT_LIST_KEYS = frozenset({"models", "backup"})
_ONE_AGENT_KEYS = frozenset({
    "final",
    "implementer",
    "tester",
    "reviewer",
    "drafter",
    "plan_reviewer",
})
# Checked before the fuzzy pass. "agy" is not within 0.75 of "antigravity".
_ALIASES = {
    "agy": "antigravity",
    "claud": "claude",
    "cluade": "claude",
    "codx": "codex",
    "grock": "grok",
}
_TIMEOUTS = frozenset({"15", "30", "45", "60", "none"})
_IDEA_PREFIXES = ("idea:", "💡")

_ID = re.compile(r"^[0-9]+$")
_DAY = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_REQ_CODE = re.compile(r"^[A-Za-z0-9]+$")
_REQ_ACTIONS = frozenset({"ok", "no"})
_TIDY_ACTIONS = frozenset({"keep", "skip", "drop", "leave"})
_SETTING_LINE = re.compile(r"^([A-Za-z][A-Za-z0-9_]*)\s*:\s*(.*)$")
_SPLIT = re.compile(r"[\s,]+")
_ALNUM = re.compile(r"[A-Za-z0-9]")


@dataclass(frozen=True)
class AgentWord:
    """One agent token from a settings value.

    ``name`` is the canonical agent, or None when nothing matched. ``raw``
    is the word as written, so an unknown such as ``banana`` stays visible.
    """

    raw: str
    name: str | None


@dataclass(frozen=True)
class Field:
    """One settings line.

    ``value`` is the normalised form. None means the value is not one this
    router accepts; ``raw`` still holds what was written.
    """

    raw: str
    value: str | int | AgentWord | tuple[AgentWord, ...] | None


_EMPTY_FIELDS: Mapping[str, Field] = MappingProxyType({})


@dataclass(frozen=True)
class Intent:
    """One routed message.

    ``fields`` is the settings map in the order the keys were written.
    ``args`` is the argument after a command, empty when none was given.
    """

    kind: str
    text: str = ""
    name: str = ""
    idea_id: int | None = None
    revision: int | None = None
    args: tuple[str, ...] = ()
    # A factory, not the proxy itself: Python 3.11 rejects any unhashable
    # dataclass default, and a mappingproxy is unhashable.
    fields: Mapping[str, Field] = field(default_factory=lambda: _EMPTY_FIELDS)
    request_id: int | None = None
    code: str = ""
    hint: str = ""
    day: str = ""
    index: int | None = None


def capture(text: str) -> Intent:
    return Intent(kind="capture", text=text)


def action(name: str, idea_id: int, revision: int) -> Intent:
    return Intent(kind="action", name=name, idea_id=idea_id, revision=revision)


def command(name: str, args: tuple[str, ...] = ()) -> Intent:
    return Intent(kind="command", name=name, args=tuple(args))


def settings(fields: Mapping[str, Field]) -> Intent:
    return Intent(kind="settings", fields=MappingProxyType(dict(fields)))


def answer(text: str) -> Intent:
    return Intent(kind="answer", text=text)


def free(text: str) -> Intent:
    return Intent(kind="free", text=text)


def request(name: str, request_id: int, code: str) -> Intent:
    return Intent(kind="request", name=name, request_id=request_id, code=code)


def tidy(name: str, day: str, index: int, code: str) -> Intent:
    return Intent(kind="tidy", name=name, day=day, index=index, code=code)


def normalise_agent(word: str) -> str | None:
    """Return the canonical agent for ``word``, or None.

    Aliases are exact. Anything else must be within cutoff 0.75 of
    ``claude``, ``codex``, ``antigravity``, or ``grok``.
    """
    token = _token(word)
    if not token:
        return None
    if token in _ALIASES:
        return _ALIASES[token]
    if token in _AGENT_SET:
        return token
    match = difflib.get_close_matches(token, AGENTS, n=1, cutoff=_AGENT_CUTOFF)
    return match[0] if match else None


def route(
    text: str | None,
    callback_data: str | None,
    *,
    open_question: object,
) -> Intent:
    """Route one message.

    A non-empty callback is parsed exactly as ``action:idea_id:revision``,
    or as ``req:ok|no:request_id:code`` for a request card, and wins over
    the text. Then a command, then a settings message, then a reply to an
    open question. What remains is ``capture`` when it starts with ``idea:``
    or 💡, and ``free`` otherwise, for the router to place. A leading ``?``
    adds a ``question`` hint.
    """
    if callback_data:
        parsed = _callback(callback_data)
        return parsed if parsed is not None else free(callback_data)
    body = "" if text is None else str(text).strip()
    if not body:
        return free("")
    parsed = _command(body)
    if parsed is not None:
        return parsed
    parsed = _settings(body)
    if parsed is not None:
        return parsed
    if open_question and _ALNUM.search(body):
        return answer(body)
    lowered = body.lower()
    for prefix in _IDEA_PREFIXES:
        if lowered.startswith(prefix):
            rest = body[len(prefix):].strip()
            return capture(rest) if rest else free("")
    if body.startswith("?"):
        return Intent(kind="free", text=body, hint="question")
    return free(body)


def _token(word: str) -> str:
    return word.strip().lower().strip(".,;:!?\"'`()[]{}")


def _callback(data: str) -> Intent | None:
    parts = data.split(":")
    if len(parts) == 5 and parts[0] == "tidy":
        _, name, day_s, idx_s, code = parts
        if name not in _TIDY_ACTIONS:
            return None
        if _DAY.fullmatch(day_s) is None:
            return None
        if _ID.fullmatch(idx_s) is None:
            return None
        if _REQ_CODE.fullmatch(code) is None:
            return None
        return tidy(name, day_s, int(idx_s), code.lower())
    if len(parts) == 4 and parts[0] == "req":
        _, name, request_s, code = parts
        if name not in _REQ_ACTIONS:
            return None
        if _ID.fullmatch(request_s) is None:
            return None
        if _REQ_CODE.fullmatch(code) is None:
            return None
        return request(name, int(request_s), code.lower())
    if len(parts) != 3:
        return None
    name, idea_s, rev_s = parts
    if not name or any(ch.isspace() for ch in name):
        return None
    if _ID.fullmatch(idea_s) is None or _ID.fullmatch(rev_s) is None:
        return None
    return action(name, int(idea_s), int(rev_s))


def _command(body: str) -> Intent | None:
    parts = body.split()
    if not parts:
        return None
    name = _command_name(parts[0])
    if name is None:
        return None
    args = parts[1:]
    # Run is deliberately strict, but all of its trailing text still reaches
    # the command handler so it can give the deterministic refusal instead of
    # sending an ad-hoc prompt through the assistant.
    if name == "run":
        if not args:
            return command(name, ())
        match = re.match(r"^\S+\s+(\S+)(?:\s+([\s\S]*))?$", body)
        if not match:
            return command(name, tuple(args))
        agent_name = match.group(1)
        rest = match.group(2)
        if rest:
            return command(name, (agent_name, rest))
        return command(name, (agent_name,))
    if name in {"ask", "remind", "remember", "forget", "recall", "do", "research"}:
        return command(name, tuple(args))
    if name == "new" and args and args[0].lower() == "agent":
        match = re.match(r"^\S+\s+agent(?:\s+([\s\S]*))?$", body, re.IGNORECASE)
        desc = (match.group(1) or "").strip() if match else ""
        if desc:
            return command("new", ("agent", desc))
        return command("new", ("agent",))
    # Every other command is one line. A newline means prose or settings.
    if "\n" in body or "\r" in body:
        return None
    if name in _NO_ARG:
        if args:
            return None
        return command(name, ())
    # Brainstorm, plan, and stop take an optional id. `/drop <id>` requires
    # one. A bare "drop", or any other extra word, is prose.
    if name == "drop":
        if len(args) == 1 and _ID.fullmatch(args[0]) is not None:
            return command(name, (args[0],))
        return None
    # Status also addresses saved agents and the relay. Its existing empty and
    # numeric forms still mean the latest idea and an explicit idea id.
    if name == "status":
        if len(args) <= 1:
            return command(name, tuple(args))
        return None
    if len(args) > 1 or (len(args) == 1 and _ID.fullmatch(args[0]) is None):
        return None
    return command(name, tuple(args))


def _command_name(token: str) -> str | None:
    word = token[1:] if token.startswith("/") else token
    word = word.lower()
    if not word:
        return None
    if word in _COMMAND_SET:
        return word
    match = difflib.get_close_matches(word, COMMANDS, n=1, cutoff=_COMMAND_CUTOFF)
    # "Researching ..." and "search ..." open ideas, so research is exact only.
    if not match or match[0] == "research":
        return None
    return match[0]


@dataclass(frozen=True)
class ResearchArgs:
    depth: str
    packs: tuple[str, ...]
    question: str


def parse_research(args: tuple[str, ...] | list[str]) -> ResearchArgs:
    """Split ``[quick|deep|pack:<name>] ... <question>``. Quick is the default.

    The leading words stop at the first one that is not an option, so a
    question may itself contain "quick" or "deep" later on.
    """
    depth = "quick"
    packs: list[str] = []
    index = 0
    for word in args:
        lowered = word.lower()
        if lowered in {"quick", "deep"}:
            depth = lowered
        elif lowered.startswith("pack:") and len(word) > len("pack:"):
            name = word[len("pack:"):]
            if name not in packs:
                packs.append(name)
        else:
            break
        index += 1
    return ResearchArgs(depth, tuple(packs), " ".join(args[index:]).strip())


def _settings(body: str) -> Intent | None:
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    if not lines:
        return None
    rows: list[tuple[str, str]] = []
    known = 0
    for line in lines:
        match = _SETTING_LINE.match(line)
        if match is None:
            return None
        key = match.group(1).lower()
        raw = match.group(2).strip()
        if key in _SETTING_KEY_SET:
            known += 1
        rows.append((key, raw))
    if known == 0:
        # "Idea: a bot that files receipts" is prose that happens to use a colon.
        return None
    if known != len(rows):
        # A real settings key beside an unknown one is a broken edit, not a new idea.
        return free(body)
    fields: dict[str, Field] = {}
    for key, raw in rows:
        fields[key] = _field(key, raw)
    return settings(fields)


def _field(key: str, raw: str) -> Field:
    if key in _AGENT_LIST_KEYS:
        return Field(raw=raw, value=_agent_list(raw))
    if key in _ONE_AGENT_KEYS or key == "release":
        return Field(raw=raw, value=_one_agent(raw, human=key == "release"))
    if key == "timeout":
        return Field(raw=raw, value=_timeout(raw))
    if key == "passes":
        return Field(raw=raw, value=_passes(raw))
    return Field(raw=raw, value=raw)


def _agent_list(raw: str) -> tuple[AgentWord, ...]:
    text = raw.strip()
    if not text or text.lower() == "none":
        return ()
    words = [word for word in _SPLIT.split(text) if word]
    return tuple(AgentWord(word, normalise_agent(word)) for word in words)


def _one_agent(raw: str, *, human: bool) -> AgentWord | None:
    words = [word for word in _SPLIT.split(raw.strip()) if word]
    if len(words) != 1:
        return None
    word = words[0]
    if human and word.lower() == "human":
        return AgentWord(word, "human")
    return AgentWord(word, normalise_agent(word))


def _timeout(raw: str) -> str | None:
    token = "".join(raw.split()).lower()
    if token.endswith("m") and token[:-1] in _TIMEOUTS:
        token = token[:-1]
    if token in _TIMEOUTS:
        return token
    return None


def _passes(raw: str) -> int | None:
    if raw.isascii() and raw.isdigit():
        return int(raw)
    return None
