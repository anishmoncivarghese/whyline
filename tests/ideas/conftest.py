import pytest


@pytest.fixture(autouse=True)
def _no_real_listener(monkeypatch):
    """Turning the inbox on or off starts or stops the listener's LaunchAgent.
    A test must never bootstrap the developer's launchd or write ~/Library."""
    from whyline.agents import launchd

    monkeypatch.setattr(launchd, "listener_on", lambda run=None: None)
    monkeypatch.setattr(launchd, "listener_off", lambda run=None: None)
    monkeypatch.setattr(
        launchd, "listener_status", lambda run=None: launchd.Status(False, None, "")
    )


@pytest.fixture(autouse=True)
def _router_says_unclear(monkeypatch):
    """With no agent to ask, the router answers unclear and the turn falls back to propose.

    A test that wants the router to fail passes its own run_fn or patches decide.
    """
    from types import SimpleNamespace

    from whyline_relay import agents as relay_agents

    monkeypatch.setattr(
        relay_agents,
        "run",
        lambda *a, **k: SimpleNamespace(
            exit_code=0,
            output='```inbox-proposal\n{"route":"unclear","confidence":0}\n```',
        ),
    )


@pytest.fixture(autouse=True)
def _unclear_falls_back_to_propose(request, monkeypatch):
    """Older tests script the assistant's proposal behind an ``unclear`` route.

    The ask card (RT-5) is tested in test_turn_ask.py; everywhere else an unclear
    route still goes to ``assistant.propose`` through ``bot.free_turn``.
    """
    if request.node.fspath.basename in ("test_turn_ask.py", "test_turn.py"):
        return
    from whyline.ideas import bot, turn

    monkeypatch.setattr(
        turn,
        "_ask_card",
        lambda conn, row, routed, run_fn: bot.free_turn(conn, row, routed, run_fn),
    )
