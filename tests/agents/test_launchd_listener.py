import plistlib
import subprocess

import pytest

from whyline.agents import launchd


def test_listener_plist_keeps_the_listener_alive(home):
    data = plistlib.loads(launchd.render_listener_plist("/opt/bin/whyline", "/opt/cli:/usr/bin:/bin"))
    assert data["Label"] == "com.whyline.listen"
    assert data["ProgramArguments"] == ["/opt/bin/whyline", "idea", "listen"]
    assert data["KeepAlive"] is True
    assert data["ThrottleInterval"] == 30
    agents = plistlib.loads(launchd.render_plist("/opt/bin/whyline", "/opt/cli:/usr/bin:/bin"))
    assert data["EnvironmentVariables"] == agents["EnvironmentVariables"]


def test_listener_on_off_and_status_with_a_fake_run(home, monkeypatch):
    calls = []
    monkeypatch.setattr(launchd, "_whyline_path", lambda: "/opt/bin/whyline")

    def ok(argv, **k):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    path = launchd.listener_on(run=ok)
    assert path == home / "Library/LaunchAgents/com.whyline.listen.plist" and path.exists()
    assert calls[0][:2] == ["launchctl", "bootout"]
    assert calls[-1][:2] == ["launchctl", "bootstrap"] and calls[-1][-1] == str(path)
    info = launchd.listener_status(run=ok)
    assert info.loaded is True and info.plist == path
    assert calls[-1][:2] == ["launchctl", "print"] and calls[-1][-1].endswith("/com.whyline.listen")
    launchd.listener_off(run=ok)
    assert calls[-1][:2] == ["launchctl", "bootout"] and not path.exists()
    gone = launchd.listener_status(
        run=lambda argv, **k: subprocess.CompletedProcess(argv, 113, "", "")
    )
    assert gone.loaded is False and gone.plist is None


def test_listener_on_raises_when_bootstrap_fails(home, monkeypatch):
    monkeypatch.setattr(launchd, "_whyline_path", lambda: "/opt/bin/whyline")

    def run(argv, **k):
        code = 5 if argv[1] == "bootstrap" else 0
        return subprocess.CompletedProcess(argv, code, "", "busy")

    with pytest.raises(RuntimeError, match="busy"):
        launchd.listener_on(run=run)
