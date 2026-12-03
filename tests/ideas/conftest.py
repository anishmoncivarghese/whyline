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
