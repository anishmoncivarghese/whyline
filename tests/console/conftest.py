import pytest

# Console tests drive a real Textual app and wait for screens with short
# pauses. On a loaded machine (the 25-minute full suite, a relay's tester
# running beside other work) a screen can still be mounting when the test
# looks for it, and a different test failed each release (0.3.75-0.3.77).
# A console test is rerun up to twice before it counts as failed; a real bug
# fails every time, so it still stops the run. `-rfER` in pyproject lists every
# rerun test in the summary, so a flaky one stays visible and can be fixed.
CONSOLE_RERUNS = 2


def pytest_collection_modifyitems(config, items):
    here = config.rootpath / "tests" / "console"
    for item in items:
        if item.path.is_relative_to(here) and not item.get_closest_marker("flaky"):
            item.add_marker(pytest.mark.flaky(reruns=CONSOLE_RERUNS))


@pytest.fixture(autouse=True)
def _isolated_agent_detection(monkeypatch, tmp_path_factory):
    """/model now re-runs detection when an agent looks unavailable, and
    reads the global account file for labels. Unisolated, a console test
    would run the real `claude auth status` and read or write the
    developer's own ~/.whyline/account.json. Tests that want detection
    results set them explicitly."""
    from whyline import account, paths

    home = tmp_path_factory.mktemp("whyline-home")
    monkeypatch.setattr(paths, "global_whyline_dir", lambda: home)
    monkeypatch.setattr(account, "refresh", lambda: {})


@pytest.fixture(autouse=True)
def _no_real_scheduler(monkeypatch):
    """Agents mode asks whether the scheduler is loaded. A test must never
    bootstrap the developer's LaunchAgent or create ~/Library/LaunchAgents."""
    from whyline.agents import launchd

    monkeypatch.setattr(launchd, "status", lambda run=None: launchd.Status(False, None, ""))
    monkeypatch.setattr(launchd, "listener_on", lambda run=None: None)
    monkeypatch.setattr(launchd, "listener_off", lambda run=None: None)
    monkeypatch.setattr(
        launchd, "listener_status", lambda run=None: launchd.Status(False, None, "")
    )

    def refuse(*_args, **_kwargs):
        raise AssertionError("console test called the real scheduler; stub launchd.turn_on or turn_off")

    monkeypatch.setattr(launchd, "turn_on", refuse)
    monkeypatch.setattr(launchd, "turn_off", refuse)


@pytest.fixture
def installed_agents(monkeypatch):
    """Pretend these relay agents are installed. `relay_ops.relay_agents`
    looks the CLIs up on PATH, so a test that fakes `account.agent_status`
    alone passes on a developer Mac and fails on CI, where none is installed."""
    from whyline.console import relay_ops

    def install(*names: str) -> None:
        monkeypatch.setattr(relay_ops, "relay_agents", lambda root=None, which=None: sorted(names))

    install("antigravity", "claude", "codex", "grok")
    return install


@pytest.fixture(autouse=True)
def _no_update_check(monkeypatch):
    """The console asks PyPI for a newer whyline when it starts. A test must
    never reach the network or offer to reinstall the developer's whyline;
    tests/console/test_update.py sets its own fakes."""
    from whyline.console import update

    monkeypatch.setattr(update, "check", lambda current, **_kwargs: None)
    monkeypatch.setattr(update, "install_problem", lambda **_kwargs: "whyline runs from a test.")


@pytest.fixture(autouse=True)
def _no_real_battery(monkeypatch):
    """The low-battery safe pause and the Awake hint read `pmset`. A test must
    not depend on the developer's battery level; a test that passes its own
    `run` still reaches the real parser."""
    from whyline.console import power

    real = power.battery
    monkeypatch.setattr(
        power, "battery", lambda run=None: real(run) if run is not None else None
    )


@pytest.fixture
def wait_until_settled():
    """Pause until the current screen's Select widgets are fully built.

    A pilot test that ends as soon as a screen appears can tear the app down
    while that screen's Selects are still mounting; Textual's Select then
    fails looking for its own "#label" child (NoMatches) and the test fails at
    random. Await this before the test ends.
    """

    def settled(screen) -> bool:
        from textual.widgets._select import SelectCurrent

        if not screen.is_mounted:
            return False
        return all(current.query("#label") for current in screen.query(SelectCurrent))

    async def wait(pilot, tries: int = 100) -> None:
        calm = 0
        for _ in range(tries):
            await pilot.pause(0.02)
            calm = calm + 1 if settled(pilot.app.screen) else 0
            if calm >= 2:
                return
        raise AssertionError(f"{pilot.app.screen!r} did not finish mounting")

    return wait
