"""Free-text turns: queued by the poll, answered by a detached process.

``bot.handle`` only inserts a ``queued`` row. The worker starts
``whyline idea turn <id>`` for it, and ``run`` answers through the outbox.
While it runs the child shows typing, and after a short delay a
``Working on it…`` message that the answer later replaces.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime

from whyline.agents import telegram
from whyline.ideas import confirm, feedback, intent, notes, store

log = logging.getLogger(__name__)

TYPING_SECONDS = 4.0
RETRY_PREFIX = "turn:retry:"
UNREAD_KEY = "unread_idea:"
ASK_PREFIX = "turn:ask:"
FORCE_KEY = "turn:force:"
ASK_SCOPE = "ask"
FACTS_PREFIX = "turn:facts:"
FACTS_SCOPE = "facts"
FACTS_ASK = "This may need some facts first."
RESEARCH_THIS = "Research this"
OUT_OF_DATE = "This card is out of date."
CANT_DO = "I couldn't turn that into something I can do. Try: help"
_ASK_CHOICES = {"i": "idea", "d": "task", "a": "question"}
_ASK_INSTRUCTION = {
    "task": "the user says this is a task",
    "question": "the user says this is a question",
}
STOPPED = "Stopped without an answer (the Mac slept or the agent was cut off)."
_MESSAGE_LIMIT = 4096


def enqueue(conn: sqlite3.Connection, row) -> int | None:
    """Insert a queued turn for this inbound row, once per update."""
    from whyline.ideas import bot

    update_id = bot._field(row, "update_id")
    chat_id = bot._field(row, "chat_id")
    if update_id is None or chat_id is None:
        return None
    conn.execute(
        """
        INSERT OR IGNORE INTO turns (update_id, chat_id, message_id, state, created)
        VALUES (?, ?, ?, 'queued', ?)
        """,
        (int(update_id), int(chat_id), bot._message_id(row), store._now()),
    )
    found = conn.execute(
        "SELECT id FROM turns WHERE update_id = ?", (int(update_id),)
    ).fetchone()
    return int(found["id"]) if found else None


def is_tap(data: str | None) -> bool:
    return bool(data) and data.startswith(RETRY_PREFIX)


def is_ask_tap(data: str | None) -> bool:
    return bool(data) and data.startswith(ASK_PREFIX)


def is_facts_tap(data: str | None) -> bool:
    return bool(data) and data.startswith(FACTS_PREFIX)


def _start_research(
    conn, chat_id: int, question: str, depth: str, *, idea_id: int | None = None,
    brainstorm_after: bool = False,
) -> str | None:
    """Start the research job. Returns text to say when research cannot start."""
    from whyline.ideas import actions, bot

    if not actions.policy(conn)["research"]["enabled"]:
        return "research is turned off in the console."
    if not question.strip():
        return "research needs a question."
    bot._research_begin(
        conn, chat_id, question.strip()[:2000], depth, [], idea_id, brainstorm_after=brainstorm_after
    )
    return None


def _facts_card(conn, row, routed: intent.Intent, decided, text: str, choices, question: str, depth: str):
    """A card whose buttons carry a code bound to this turn. Nothing starts before a tap."""
    from whyline.ideas import bot

    chat_id = int(bot._field(row, "chat_id"))
    turn_id = _turn_id(conn, row)
    if turn_id is None:
        return False
    code = confirm.issue(
        conn, scope=FACTS_SCOPE, subject=f"facts:{turn_id}", actor=str(chat_id)
    )
    bot._kv_put(conn, f"{FACTS_PREFIX}{turn_id}", json.dumps({"question": question, "depth": depth}))
    cells = []
    for label, key in choices:
        data = f"{FACTS_PREFIX}{key}:{turn_id}:{code}"
        if len(data.encode("utf-8")) > bot.CALLBACK_DATA_LIMIT:
            raise ValueError(f"callback_data exceeds {bot.CALLBACK_DATA_LIMIT} bytes: {data!r}")
        cells.append({"text": label, "callback_data": data})
    bot._say(conn, row, text, [cells])
    return True


def handle_facts_tap(conn, data: str, chat_id: int) -> str | None:
    """Settle a facts card or a Research this button. Returns text to say, or None."""
    from whyline.ideas import bot, router

    parts = data[len(FACTS_PREFIX):].split(":")
    if len(parts) != 3 or parts[0] not in "rbos" or len(parts[0]) != 1 or not parts[1].isdigit():
        return OUT_OF_DATE
    key, turn_id, code = parts[0], int(parts[1]), parts[2]
    old = conn.execute(
        "SELECT * FROM turns WHERE id = ? AND chat_id = ?", (turn_id, chat_id)
    ).fetchone()
    row = (
        conn.execute("SELECT * FROM inbound WHERE update_id = ?", (old["update_id"],)).fetchone()
        if old is not None
        else None
    )
    if row is None or not confirm.consume(
        conn, code, scope=FACTS_SCOPE, subject=f"facts:{turn_id}", actor=str(chat_id)
    ):
        return OUT_OF_DATE
    text = row["text"] or ""
    try:
        saved = json.loads(bot._kv(conn, f"{FACTS_PREFIX}{turn_id}") or "{}")
    except ValueError:
        saved = {}
    question = str(saved.get("question") or text)
    depth = str(saved.get("depth") or "quick")
    if key == "b":
        idea = bot._capture(conn, row, intent.capture(text))
        bot._open_brainstorm(conn, row, store.get(conn, idea.id) or idea)
        router.add_example(conn, text, "brainstorm")
        return None
    router.add_example(conn, text, "research")
    if key in ("r", "s"):
        return _start_research(conn, chat_id, question, depth)
    idea = bot._capture(conn, row, intent.capture(text))
    return _start_research(conn, chat_id, question, depth, idea_id=idea.id, brainstorm_after=True)


def _ask_card(conn, row, routed: intent.Intent, run_fn) -> bool:
    """Unclear message: ask what to do. Nothing is captured or requested yet."""
    from whyline.ideas import bot

    chat_id = int(bot._field(row, "chat_id"))
    turn_id = _turn_id(conn, row)
    if turn_id is None:
        bot.free_turn(conn, row, routed, run_fn)
        return False
    code = confirm.issue(
        conn, scope=ASK_SCOPE, subject=f"ask:{turn_id}", actor=str(chat_id)
    )
    cells = []
    for label, key in (("Save as idea", "i"), ("Do it", "d"), ("Just answer", "a")):
        data = f"{ASK_PREFIX}{key}:{turn_id}:{code}"
        if len(data.encode("utf-8")) > bot.CALLBACK_DATA_LIMIT:
            raise ValueError(f"callback_data exceeds {bot.CALLBACK_DATA_LIMIT} bytes: {data!r}")
        cells.append({"text": label, "callback_data": data})
    lines = routed.text.strip().splitlines()
    first = lines[0].strip()[:100] if lines else ""
    bot._say(conn, row, f"What should I do with this?\n\n{first}", [cells])
    return True


def handle_ask_tap(conn, data: str, chat_id: int) -> str | None:
    """Settle an unclear message. Returns text to say, or None when a card says it."""
    from whyline.ideas import bot, router

    parts = data[len(ASK_PREFIX):].split(":")
    if len(parts) != 3 or parts[0] not in _ASK_CHOICES or not parts[1].isdigit():
        return OUT_OF_DATE
    choice, turn_id, code = _ASK_CHOICES[parts[0]], int(parts[1]), parts[2]
    old = conn.execute(
        "SELECT * FROM turns WHERE id = ? AND chat_id = ?", (turn_id, chat_id)
    ).fetchone()
    row = (
        conn.execute(
            "SELECT * FROM inbound WHERE update_id = ?", (old["update_id"],)
        ).fetchone()
        if old is not None
        else None
    )
    if row is None or not confirm.consume(
        conn, code, scope=ASK_SCOPE, subject=f"ask:{turn_id}", actor=str(chat_id)
    ):
        return OUT_OF_DATE
    text = row["text"] or ""
    if choice == "idea":
        bot._capture(conn, row, intent.capture(text))
        router.add_example(conn, text, "idea")
        return None
    update_id = -(10**9 + turn_id)
    conn.execute(
        "INSERT OR IGNORE INTO inbound "
        "(update_id, chat_id, at, kind, text, message_id, handled) "
        "VALUES (?, ?, ?, 'message', ?, ?, 1)",
        (update_id, chat_id, store._now(), text, old["message_id"]),
    )
    bot._kv_put(conn, FORCE_KEY + str(update_id), choice)
    copy = conn.execute(
        "SELECT * FROM inbound WHERE update_id = ?", (update_id,)
    ).fetchone()
    enqueue(conn, copy)
    return "On it." if choice == "task" else "Answering."


def one_line(reason: object) -> str:
    text = " ".join(str(reason or "").split()).rstrip(".")
    return (text[:200] or "unknown error") + "."


def fail(conn, turn_id: int, reason: object, *, http=None) -> bool:
    """Mark a turn failed, react 😢, and queue the reply with Try again.

    Returns False when the turn had already finished.
    """
    from whyline.ideas import bot

    changed = conn.execute(
        "UPDATE turns SET state = 'failed', error = ?, finished = ? "
        "WHERE id = ? AND state IN ('queued', 'running')",
        (str(reason) or "unknown error", store._now(), turn_id),
    )
    if changed.rowcount != 1:
        return False
    found = conn.execute("SELECT * FROM turns WHERE id = ?", (turn_id,)).fetchone()
    _react(conn, found, telegram.FAILED, http)
    button = {"text": "Try again", "callback_data": f"{RETRY_PREFIX}{turn_id}"}
    bot._enqueue(
        conn,
        int(found["chat_id"]),
        "message",
        f"Couldn't do that: {one_line(reason)}",
        buttons=[[button]],
    )
    return True


def handle_tap(conn, data: str, chat_id: int) -> str:
    """Queue one new turn for the same text as a failed one."""
    try:
        old_id = int(data[len(RETRY_PREFIX):])
    except ValueError:
        return "That button is out of date."
    old = conn.execute(
        "SELECT * FROM turns WHERE id = ? AND chat_id = ?", (old_id, chat_id)
    ).fetchone()
    if old is None:
        return "That button is out of date."
    row = conn.execute(
        "SELECT * FROM inbound WHERE update_id = ?", (old["update_id"],)
    ).fetchone()
    if row is None:
        return "I no longer have that message."
    # One retry per failed turn: the copy's update id comes from the old
    # turn's id, so a second tap finds it and does nothing.
    update_id = -old_id
    if conn.execute("SELECT 1 FROM turns WHERE update_id = ?", (update_id,)).fetchone():
        return "Already trying again."
    # handled = 1 keeps the poll's pending pass from queueing it twice.
    conn.execute(
        "INSERT OR IGNORE INTO inbound "
        "(update_id, chat_id, at, kind, text, message_id, handled) "
        "VALUES (?, ?, ?, 'message', ?, ?, 1)",
        (update_id, chat_id, store._now(), row["text"], old["message_id"]),
    )
    copy = conn.execute(
        "SELECT * FROM inbound WHERE update_id = ?", (update_id,)
    ).fetchone()
    enqueue(conn, copy)
    return "Trying again."


def _react(conn, found, emoji: str, http) -> None:
    if found is None or found["message_id"] is None:
        return
    token = telegram.token_get()
    if token:
        feedback.reaction(
            conn, token, int(found["chat_id"]), int(found["message_id"]), emoji, http=http
        )


class _Feedback:
    """Typing every 4 seconds, and Working on it… after a delay.

    One thread does both. ``stop`` joins it, so the working message id is
    settled before the answer is delivered. The thread never touches the
    database.
    """

    def __init__(self, token, chat_id, agent, *, http, clock, wait, delay):
        self.token = token
        self.chat_id = chat_id
        self.agent = agent
        self.http = http
        self.clock = clock
        self.wait = wait
        self.delay = delay
        self.working_id: int | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._loop, name="turn-feedback", daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=30)

    def _loop(self) -> None:
        begun = self.clock()
        last = None
        pending = self.delay > 0
        while not self._stop.is_set():
            now = self.clock()
            if last is None or now - last >= TYPING_SECONDS:
                telegram.send_chat_action(
                    self.token, self.chat_id, http=self.http, sleep=lambda _s: None
                )
                last = now
            if pending and now - begun >= self.delay:
                pending = False
                self._send_working()
            now = self.clock()
            until = TYPING_SECONDS - (now - last)
            if pending:
                until = min(until, self.delay - (now - begun))
            if self.wait(self._stop, max(until, 0.0)):
                break

    def _send_working(self) -> None:
        try:
            self.working_id = telegram.send_message(
                self.token,
                self.chat_id,
                f"Working on it… ({self.agent})",
                http=self.http,
                sleep=lambda _s: None,
            )
        except telegram.TelegramError:
            self.working_id = None

    def edit(self, text: str) -> bool:
        try:
            telegram.edit_message_text(
                self.token,
                self.chat_id,
                self.working_id,
                text,
                http=self.http,
                sleep=lambda _s: None,
            )
        except telegram.TelegramError:
            return False
        return True


def _agent_name(conn) -> str:
    try:
        from whyline.ideas import assistant

        return assistant.selected(conn)[0] or "agent"
    except Exception:  # noqa: BLE001 - a label only
        return "agent"


def _deliver_answer(conn, fb: _Feedback, chat_id: int, before: int) -> None:
    """Edit the working message into the answer, or into Done ↓."""
    rows = conn.execute(
        "SELECT * FROM outbox WHERE id > ? AND chat_id = ? AND sent_at IS NULL "
        "ORDER BY id",
        (before, chat_id),
    ).fetchall()
    plain = (
        len(rows) == 1
        and rows[0]["kind"] == "message"
        and not rows[0]["buttons_json"]
        and not rows[0]["document_path"]
        and 0 < len((rows[0]["text"] or "").strip()) <= _MESSAGE_LIMIT
    )
    if plain and fb.edit(rows[0]["text"].strip()):
        # Delivered by the edit; the outbox must not send it again.
        conn.execute(
            "UPDATE outbox SET sent_at = ?, tg_message_id = ? WHERE id = ?",
            (store._now(), fb.working_id, rows[0]["id"]),
        )
    elif not plain:
        fb.edit("Done ↓")


def _turn_id(conn, row) -> int | None:
    from whyline.ideas import bot

    found = conn.execute(
        "SELECT id FROM turns WHERE update_id = ?", (bot._field(row, "update_id"),)
    ).fetchone()
    return int(found["id"]) if found else None


def _keep_unread(conn, row, routed: intent.Intent, reason: str) -> None:
    """Both agents failed: save the message as an idea and offer Try again."""
    from whyline.ideas import bot

    chat_id = int(bot._field(row, "chat_id"))
    message_id = bot._message_id(row)
    source_ref = f"{chat_id}:{message_id}" if message_id is not None else None
    idea = store.add(conn, routed.text, source="telegram", source_ref=source_ref)
    keyboard = bot._keyboard(bot.buttons_for("captured"), idea.id, idea.revision)
    turn_id = _turn_id(conn, row)
    if turn_id is not None:
        keyboard.append(
            [{"text": "Try again", "callback_data": f"{RETRY_PREFIX}{turn_id}"}]
        )
        bot._kv_put(conn, f"{UNREAD_KEY}{turn_id}", str(idea.id))
    # A later retry that routes to ``idea`` finds this flag and sends no second card.
    bot._kv_put(conn, f"capture_card:{idea.id}", "1")
    text = f"Couldn't read this now ({one_line(reason).rstrip('.')}). Saved as an idea so it isn't lost."
    outbox_id = bot._enqueue(conn, chat_id, "message", text, buttons=keyboard, idea_id=idea.id)
    bot._remember_card_in(conn, chat_id, "capture", idea.id, None, outbox_id=outbox_id)


def _drop_unread(conn, row, route: str) -> None:
    """A retry routed somewhere better: drop the idea saved for the failed turn."""
    from whyline.ideas import bot

    update_id = bot._field(row, "update_id")
    if update_id is None or int(update_id) >= 0:
        return
    saved = bot._kv(conn, f"{UNREAD_KEY}{-int(update_id)}")
    idea = store.get(conn, int(saved)) if saved and saved.isdigit() else None
    if idea is None or idea.status != "captured":
        return
    if route == "brainstorm":
        # The brainstorm opens on the saved idea, so keep it and forget the link.
        bot._kv_put(conn, f"{UNREAD_KEY}{-int(update_id)}", "")
        return
    store.transition(
        conn,
        idea.id,
        "dropped",
        expected_revision=idea.revision,
        actor="telegram",
        note=f"re-routed as {route}",
    )
    bot._kv_put(conn, f"{UNREAD_KEY}{-int(update_id)}", "")


def _do_task(conn, row, decided, allowed) -> str:
    from whyline.ideas import actions, assistant, bot

    chat_id = int(bot._field(row, "chat_id"))
    idea = bot._latest_for_chat(conn, chat_id)
    parsed = assistant.Proposal(
        kind=decided.action,
        fields=decided.fields,
        summary=actions.REGISTRY[decided.action].summary,
        agent=decided.agent or None,
    )
    proposal = assistant.accept(
        conn,
        parsed,
        current=idea,
        allowed=allowed,
        chat_id=chat_id,
        channel="telegram",
        actor=str(chat_id),
    )
    bot.deliver_proposal(conn, row, idea, proposal)
    if proposal.request is not None and proposal.request.state == "waiting_tap":
        return "waiting for a tap"
    if proposal.error:
        return f"failed: {one_line(proposal.error)}"
    return "done"


def _forced(conn, row, routed, decided, forced: str, allowed) -> tuple[str, str]:
    """The user settled an unclear message: run it as they said."""
    from whyline.ideas import bot, router

    if forced == "task":
        if decided.route != "task" or decided.error:
            bot._say(conn, row, CANT_DO)
            return ("task", "done")
        outcome = _do_task(conn, row, decided, allowed)
        router.add_example(conn, routed.text, "task")
        return ("task", outcome)
    if decided.error:
        bot._say(conn, row, decided.error)
        return ("question", f"failed: {one_line(decided.error)}")
    text = decided.reply.strip() or "I don't have an answer for that."
    note = router.footer(decided)
    bot._say(conn, row, f"{text}\n\n{note}" if note else text)
    router.add_example(conn, routed.text, "question")
    return ("question", "done")


def _brainstorm(conn, row, routed: intent.Intent, decided) -> str:
    from whyline.ideas import bot, router

    mode = router.facts(conn) if decided.needs_facts else "brainstorm"
    if mode == "ask":
        if _facts_card(
            conn, row, routed, decided, FACTS_ASK,
            (("Research", "r"), ("Brainstorm", "b"), ("Both", "o")), routed.text, "quick",
        ):
            return "asked what to do"
        mode = "brainstorm"
    idea = bot._capture(conn, row, routed)
    if mode == "both":
        problem = _start_research(
            conn, int(bot._field(row, "chat_id")), routed.text, "quick",
            idea_id=idea.id, brainstorm_after=True,
        )
        if problem is None:
            return "done"
        bot._say(conn, row, problem)
    bot._open_brainstorm(conn, row, store.get(conn, idea.id) or idea)
    return "done"


def _research(conn, row, routed: intent.Intent, decided) -> str:
    from whyline.ideas import bot, router

    question = str(decided.fields.get("question") or "").strip() or routed.text
    depth = str(decided.fields.get("depth") or "quick")
    if router.auto_research(conn) or decided.confidence >= router.AUTO_CONFIDENCE:
        problem = _start_research(conn, int(bot._field(row, "chat_id")), question, depth)
        if problem:
            bot._say(conn, row, problem)
        return "done"
    text = decided.reply.strip() or "This looks like something to look up."
    note = router.footer(decided)
    text = f"{text}\n\n{note}" if note else text
    if not _facts_card(conn, row, routed, decided, text, ((RESEARCH_THIS, "s"),), question, depth):
        bot._say(conn, row, text)
        return "done"
    return "asked what to do"


def _route(conn, row, routed: intent.Intent, run_fn) -> tuple[str, str]:
    """Place one message: an idea shortcut stays local, the rest asks the router."""
    from whyline.ideas import assistant, bot, memory, router

    if routed.kind == "capture":
        bot._capture(conn, row, routed)
        return ("idea", "saved as idea")
    chat_id = int(bot._field(row, "chat_id"))
    allowed = assistant.allowlist(conn)
    update_id = bot._field(row, "update_id")
    forced = bot._kv(conn, FORCE_KEY + str(update_id)) or ""
    recent = [
        str(found["text"])
        for found in conn.execute(
            "SELECT text FROM inbound WHERE chat_id = ? AND update_id != ? "
            "AND COALESCE(text, '') != '' ORDER BY update_id DESC LIMIT ?",
            (chat_id, update_id, router.MAX_RECENT),
        ).fetchall()
    ][::-1]
    prompt = router.build_prompt(
        routed.text,
        recent=recent,
        examples=router.examples(conn),
        allowed=allowed,
        memory=memory.for_prompt(routed.text),
        notes=router.note_hits(conn, routed.text),
        instruction=_ASK_INSTRUCTION.get(forced, ""),
    )
    started = time.monotonic()
    decided = router.validate(
        router.decide(conn, prompt, chat_id=chat_id, run_fn=run_fn), allowed
    )
    router.record(
        conn,
        routed.text,
        decided,
        chat_id=chat_id,
        turn_id=_turn_id(conn, row),
        seconds=time.monotonic() - started,
    )
    if forced:
        return _forced(conn, row, routed, decided, forced, allowed)
    route = decided.route
    if route == "unclear" and decided.error and decided.skipped and not decided.agent:
        _keep_unread(conn, row, routed, decided.error)
        return ("unclear", "saved as idea")
    if route not in ("idea", "unclear") and not decided.error:
        _drop_unread(conn, row, route)
    if route == "unclear" and not decided.error:
        asked = _ask_card(conn, row, routed, run_fn)
        return ("unclear", "asked what to do" if asked else "done")
    if route == "unclear":
        bot.free_turn(conn, row, routed, run_fn)
        return ("unclear", "done")
    if decided.error:
        bot._say(conn, row, decided.error)
        return (route, f"failed: {one_line(decided.error)}")
    if route == "idea":
        bot._capture(conn, row, routed)
        return ("idea", "saved as idea")
    if route == "brainstorm":
        return ("brainstorm", _brainstorm(conn, row, routed, decided))
    if route == "research":
        return ("research", _research(conn, row, routed, decided))
    if route == "task":
        return ("task", _do_task(conn, row, decided, allowed))
    text = decided.reply.strip() or "I don't have an answer for that."
    note = router.footer(decided)
    bot._say(conn, row, f"{text}\n\n{note}" if note else text)
    return (route or "question", "done")


def _record_note(asked: str, route: str, outcome: str) -> None:
    try:
        now = datetime.now()
        notes.add(now.date(), now, asked, route, outcome)
    except Exception:  # noqa: BLE001 - a note failure must never fail a turn
        log.exception("could not write daily note for turn")


def run(
    turn_id: int,
    *,
    run_fn=None,
    conn=None,
    flush=None,
    http=None,
    clock=time.monotonic,
    wait=None,
) -> int:
    """Answer one turn. Returns a process exit code."""
    from whyline.ideas import bot

    own = conn is None
    if own:
        conn = store.connect()
    fb = None
    try:
        turn = conn.execute("SELECT * FROM turns WHERE id = ?", (turn_id,)).fetchone()
        if turn is None:
            return 1
        if turn["state"] not in ("queued", "running"):
            return 0
        agent = _agent_name(conn)
        conn.execute(
            "UPDATE turns SET state = 'running', pid = ?, agent = ?, "
            "started = COALESCE(started, ?) WHERE id = ?",
            (os.getpid(), agent, store._now(), turn_id),
        )
        row = conn.execute(
            "SELECT * FROM inbound WHERE update_id = ?", (turn["update_id"],)
        ).fetchone()
        chat_id = int(turn["chat_id"])
        before = conn.execute("SELECT COALESCE(MAX(id), 0) FROM outbox").fetchone()[0]
        token = telegram.token_get()
        if token:
            fb = _Feedback(
                token,
                chat_id,
                agent,
                http=http,
                clock=clock,
                wait=wait or (lambda event, seconds: event.wait(seconds)),
                delay=feedback.working_delay(conn),
            )
            fb.start()
        asked_text = (row["text"] or "") if row is not None else ""
        try:
            if row is None:
                raise RuntimeError("inbound message is gone")
            routed = intent.route(asked_text, None, open_question=None)
            route_name, outcome = _route(conn, row, routed, run_fn)
        except Exception as exc:  # noqa: BLE001 - recorded on the row
            if fb is not None:
                fb.stop()
                if fb.working_id is not None:
                    fb.edit("Couldn't finish ↓")
            reason = str(exc) or type(exc).__name__
            fail(conn, turn_id, reason, http=http)
            _record_note(asked_text, "turn", f"failed: {one_line(reason)}")
            if own:
                (flush or bot.flush_outbox)(conn)
            return 1
        if fb is not None:
            fb.stop()
            if fb.working_id is not None:
                conn.execute(
                    "UPDATE turns SET working_message_id = ? WHERE id = ?",
                    (fb.working_id, turn_id),
                )
                _deliver_answer(conn, fb, chat_id, before)
        finished = conn.execute(
            "UPDATE turns SET state = 'done', finished = ? "
            "WHERE id = ? AND state = 'running'",
            (store._now(), turn_id),
        )
        if finished.rowcount == 1:
            _react(conn, turn, telegram.DONE, http)
            _record_note(asked_text, route_name, outcome)
        if own:
            (flush or bot.flush_outbox)(conn)
        return 0
    finally:
        if fb is not None:
            fb.stop()
        if own:
            conn.close()
