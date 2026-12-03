import os
import urllib.error

import pytest

from whyline.agents import telegram as tg

TOKEN = "123:secret"


def fake(responses):
    calls = []

    def http(method, token, fields, files):
        calls.append((method, fields, files))
        item = responses[min(len(calls), len(responses)) - 1]
        if isinstance(item, Exception):
            raise item
        return item

    return http, calls


def test_check_token_ok_and_rejected():
    http, _ = fake([{"ok": True, "result": {"username": "JobsBot"}}])
    assert tg.check_token(TOKEN, http=http) == "@JobsBot"
    http, _ = fake([{"ok": False, "error_code": 401, "description": "Unauthorized"}])
    with pytest.raises(tg.TelegramError, match="token was rejected"):
        tg.check_token(TOKEN, http=http)


def test_find_chats_private_and_group():
    http, _ = fake([{"ok": True, "result": [
        {"message": {"chat": {"id": 11, "type": "private", "first_name": "Anish", "last_name": "V"}}},
        {"my_chat_member": {"chat": {"id": -100, "type": "supergroup", "title": "Family jobs"}}},
        {"message": {"chat": {"id": 11, "type": "private", "first_name": "Anish", "last_name": "V"}}},
    ]}])
    assert tg.find_chats(TOKEN, http=http) == {11: "Anish V (private)", -100: "Family jobs (group)"}


def test_known_chats_are_remembered_privately(home):
    tg.remember_chats({11: "Anish V (private)"})
    assert tg.remember_chats({-100: "Family jobs (group)"}) == {
        11: "Anish V (private)", -100: "Family jobs (group)",
    }
    assert tg.known_chats() == {11: "Anish V (private)", -100: "Family jobs (group)"}
    if os.name != "nt":
        path = home / ".whyline/agents/settings/telegram-chats.toml"
        assert (path.stat().st_mode & 0o777) == 0o600


def test_send_document_is_plain_text_and_caption_limited(tmp_path):
    report = tmp_path / "jobs.docx"
    report.write_bytes(b"PK")
    http, calls = fake([{"ok": True, "result": {}}])
    tg.send_document(TOKEN, -100, report, "x" * 3000, http=http)
    method, fields, files = calls[0]
    assert method == "sendDocument" and files == {"document": report}
    assert len(fields["caption"]) == tg.CAPTION_LIMIT and "parse_mode" not in fields


def test_a_chat_the_bot_cannot_reach():
    http, _ = fake([{"ok": False, "error_code": 403, "description": "Forbidden: bot was kicked"}])
    with pytest.raises(tg.TelegramError, match="can't reach Family jobs"):
        tg.send_message(TOKEN, -100, "hi", label="Family jobs (group)", http=http)


def test_one_retry_on_a_network_error_then_no_connection():
    slept = []
    http, calls = fake([urllib.error.URLError("down"), {"ok": True, "result": {}}])
    tg.send_message(TOKEN, 1, "hi", http=http, sleep=slept.append)
    assert len(calls) == 2 and slept == [30]
    http, _ = fake([OSError("down"), OSError("down")])
    with pytest.raises(tg.TelegramError, match="no connection"):
        tg.send_message(TOKEN, 1, "hi", http=http, sleep=lambda s: None)


def test_set_reaction_sends_one_emoji_or_clears():
    http, calls = fake([{"ok": True, "result": True}])
    assert tg.set_reaction(TOKEN, 5, 9, tg.SEEN, http=http) is True
    assert calls[0] == ("setMessageReaction", {
        "chat_id": 5, "message_id": 9, "reaction": [{"type": "emoji", "emoji": "👀"}],
    }, None)
    tg.set_reaction(TOKEN, 5, 9, None, http=http)
    assert calls[1][1]["reaction"] == []
    assert (tg.SEEN, tg.DONE, tg.FAILED) == ("👀", "👍", "😢")


def test_send_chat_action_fields():
    http, calls = fake([{"ok": True, "result": True}])
    assert tg.send_chat_action(TOKEN, 5, http=http) is True
    assert calls[0] == ("sendChatAction", {"chat_id": 5, "action": "typing"}, None)
    tg.send_chat_action(TOKEN, 5, "upload_document", http=http)
    assert calls[1][1]["action"] == "upload_document"


def test_feedback_errors_are_swallowed():
    api_error = {"ok": False, "error_code": 400, "description": f"bad /bot{TOKEN}/x"}
    for call in (
        lambda http: tg.set_reaction(TOKEN, 5, 9, tg.DONE, http=http, sleep=lambda s: None),
        lambda http: tg.send_chat_action(TOKEN, 5, http=http, sleep=lambda s: None),
    ):
        http, _ = fake([api_error])
        assert call(http) is False
        http, _ = fake([OSError("down"), OSError("down")])
        assert call(http) is False


def test_send_message_returns_the_message_id():
    http, _ = fake([{"ok": True, "result": {"message_id": 42}}])
    assert tg.send_message(TOKEN, 1, "hi", http=http) == 42
    http, _ = fake([{"ok": True, "result": True}])
    assert tg.send_message(TOKEN, 1, "hi", http=http) is None


def test_the_token_is_absent_from_feedback_and_send_errors():
    http, _ = fake([{"ok": False, "error_code": 400, "description": f"url /bot{TOKEN}/x"}])
    with pytest.raises(tg.TelegramError) as raised:
        tg.send_message(TOKEN, 1, "hi", http=http)
    assert TOKEN not in str(raised.value)
    http, _ = fake([OSError(f"/bot{TOKEN}"), OSError(f"/bot{TOKEN}")])
    with pytest.raises(tg.TelegramError) as raised:
        tg.send_message(TOKEN, 1, "hi", http=http, sleep=lambda s: None)
    assert TOKEN not in str(raised.value)


def test_the_token_is_redacted_from_errors():
    http, _ = fake([{"ok": False, "error_code": 400,
                     "description": f"Bad Request: url /bot{TOKEN}/sendMessage"}])
    with pytest.raises(tg.TelegramError) as raised:
        tg.send_message(TOKEN, 1, "hi", http=http)
    assert TOKEN not in str(raised.value) and "•••" in str(raised.value)


def test_keychain_token_on_mac():
    calls = []

    stdin = []

    def run(argv, **kwargs):
        calls.append(argv)
        stdin.append(kwargs.get("input"))
        class R:
            returncode = 0
            stdout = "123:secret\n"
        return R()

    tg.token_set(TOKEN, run=run, mac=True)
    assert calls[0] == ["security", "-i"]
    assert all(TOKEN not in part for part in calls[0])
    assert stdin[0].startswith("add-generic-password -U -s whyline-telegram")
    assert TOKEN in stdin[0]
    assert tg.token_get(run=run, mac=True) == TOKEN


def test_token_file_off_mac(home):
    assert tg.token_get(mac=False) is None
    tg.token_set(TOKEN, mac=False)
    assert tg.token_get(mac=False) == TOKEN
    if os.name != "nt":
        assert ((home / ".whyline/agents/settings/telegram-token").stat().st_mode & 0o777) == 0o600


def test_multipart_fields_send_structured_values_as_json(tmp_path, monkeypatch):
    # A document with buttons: reply_markup was written as Python repr
    # ({'inline_keyboard': ...}), which Telegram cannot parse, so every
    # brainstorm result (it has buttons) failed to send.
    import json
    import urllib.request

    sent = {}

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b'{"ok": true, "result": {}}'

    def fake_urlopen(request, timeout=60):
        sent["body"] = request.data.decode("utf-8", errors="replace")
        return _Response()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    doc = tmp_path / "r.docx"
    doc.write_bytes(b"x")
    keyboard = {"inline_keyboard": [[{"text": "Drop", "callback_data": "drop:1:5"}]]}
    tg._http(
        "sendDocument", "t", {"chat_id": 1, "reply_markup": keyboard}, {"document": doc}
    )
    part = sent["body"].split('name="reply_markup"\r\n\r\n', 1)[1].split("\r\n", 1)[0]
    assert json.loads(part) == keyboard
    assert 'name="chat_id"\r\n\r\n1\r\n' in sent["body"]
