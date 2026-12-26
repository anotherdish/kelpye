"""The browser Plugin's contract (``browser/interfaces``), with fake browser
programs on a PATH of their own: the user's browser is never started."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.runtime.agent_sessions import Notice
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.runtime.requirement import NpmPackage, RequirementPhase
from kelpye_core_plugins.browser import BrowserPlugin
from kelpye_core_plugins.browser.interfaces import MCP_SERVER, PLAYWRIGHT, REMOTE_DEBUGGING_PAGE, SETTINGS
from kelpye_core_plugins.browser.interfaces.commands import browser_open, browser_show, browser_start
from tests.unit.fakes.npm import FakeNpm
from tests.unit.interfaces.harness import async_test, core
from tests.unit.interfaces.runtime.sessions_harness import CWD, SERVER, sessions_core
from tests.unit.interfaces.ui.ui_helpers import until

URL = "https://example.com/a?b=1#c"


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[[], list[str]]:
    """Fake browsers alone on PATH, no desktop default, and what they were started with."""
    bin, log = tmp_path / "bin", tmp_path / "opened"
    bin.mkdir()
    for name in ("google-chrome-stable", "firefox", "xdg-open", "gtk-launch"):
        (bin / name).write_text(f"#!{sys.executable} -I\nimport sys\n"
                                f"open({str(log)!r}, 'a').write(' '.join([{name!r}, *sys.argv[1:]]) + '\\n')\n")
        (bin / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(bin))
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CONFIG_DIRS", "XDG_DATA_DIRS"):
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.delenv("XDG_CURRENT_DESKTOP", raising=False)
    return lambda: log.read_text().splitlines() if log.exists() else []


def desktop_default(tmp_path: Path, entry: str, file: str = "XDG_CONFIG_HOME/mimeapps.list") -> None:
    path = tmp_path / file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"[Added Associations]\nx-scheme-handler/https=wrong.desktop;\n"
                    f"[Default Applications]\nx-scheme-handler/https={entry};other.desktop\n")


def enabled(**config: Any) -> Callable[[UserApi], None]:
    return lambda api: api.enable(BrowserPlugin, **config)


# --- opening ----------------------------------------------------------------------------------


@pytest.mark.parametrize(("choice", "program"), [("chrome", "google-chrome-stable"), ("firefox", "firefox")])
@async_test
async def test_the_chosen_browser_starts_and_opens_addresses(
        opened: Callable[[], list[str]], choice: str, program: str) -> None:
    async with core(enabled(default=choice), attach=False) as (api, _):
        await api.commands.run(browser_start)
        assert await api.commands.run(browser_open.with_args(url=URL)) == URL
        assert opened() == [program, f"{program} {URL}"]


@pytest.mark.parametrize(("entry", "start", "open"), [
    ("google-chrome.desktop", "google-chrome-stable", f"google-chrome-stable {URL}"),
    ("firefox.desktop", "firefox", f"firefox {URL}"),
    ("t-other.desktop", "gtk-launch t-other.desktop", f"xdg-open {URL}"),
])
@async_test
async def test_system_is_the_desktops_default(
        opened: Callable[[], list[str]], tmp_path: Path, entry: str, start: str, open: str) -> None:
    desktop_default(tmp_path, entry)
    async with core(enabled(), attach=False) as (api, _):
        await api.commands.run(browser_start)
        await api.commands.run(browser_open.with_args(url=URL))
        assert opened() == [start, open]


@async_test
async def test_the_users_default_beats_the_systems_and_a_desktops_beats_the_general(
        opened: Callable[[], list[str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async with core(enabled(), attach=False) as (api, _):
        desktop_default(tmp_path, "t-system.desktop", "XDG_CONFIG_DIRS/mimeapps.list")
        await api.commands.run(browser_start)
        desktop_default(tmp_path, "firefox.desktop")
        await api.commands.run(browser_start)
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "T-Desk")
        desktop_default(tmp_path, "google-chrome.desktop", "XDG_CONFIG_HOME/t-desk-mimeapps.list")
        await api.commands.run(browser_start)
        assert opened() == ["gtk-launch t-system.desktop", "firefox", "google-chrome-stable"]


@pytest.mark.security
@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "javascript:alert(1)", "chrome://settings", "--proxy-server=evil.example", "example.com",
    "https://good.example@evil.example/", "https://evil.example\\.good.example/", "https://ex\u0430mple.com/",
    "https://", "https://example.com/a b", "https://example.com/\u202ex",
])
@async_test
async def test_only_plain_web_addresses_open(opened: Callable[[], list[str]], url: str) -> None:
    async with core(enabled(default="chrome"), attach=False) as (api, _):
        with pytest.raises(ValueError):
            await api.commands.run(browser_open.with_args(url=url))
        assert opened() == []


@async_test
async def test_a_browser_that_is_missing_or_fails_says_so(opened: Callable[[], list[str]], tmp_path: Path) -> None:
    async with core(enabled(default="firefox"), attach=False) as (api, _):
        (tmp_path / "bin" / "firefox").write_text(f"#!{sys.executable} -I\nraise SystemExit(3)\n")
        with pytest.raises(RuntimeError, match="3"):
            await api.commands.run(browser_start)
        (tmp_path / "bin" / "firefox").unlink()
        with pytest.raises(FileNotFoundError, match="Firefox"):
            await api.commands.run(browser_start)


@pytest.mark.security
@async_test
async def test_a_program_in_the_current_directory_is_never_the_browser(
        opened: Callable[[], list[str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path / "bin")
    monkeypatch.setenv("PATH", ".")
    async with core(enabled(default="chrome"), attach=False) as (api, _):
        with pytest.raises(FileNotFoundError):
            await api.commands.run(browser_start)
        assert opened() == []


# --- agents ----------------------------------------------------------------------------------------


@pytest.mark.security
def test_only_init_py_decides_and_agents_have_no_access_by_default() -> None:
    found: dict[str, Setting[Any]] = {s.name: s for s in SETTINGS}
    assert all(s.user_only and s.read_at == "global" for s in found.values())
    assert found["browser.mcp"].default is False


@pytest.mark.parametrize(("config", "wanted"), [
    ({}, False), ({"default": "chrome"}, False), ({"mcp": True}, False), ({"mcp": True, "default": "firefox"}, False),
    ({"mcp": True, "default": "chrome"}, True),
])
@async_test
async def test_playwright_is_required_only_once_agents_can_use_chrome(
        opened: Callable[[], list[str]], config: dict[str, Any], wanted: bool) -> None:
    async with core(enabled(**config), attach=False) as (api, _):
        assert [s.requirement for s in api.requirements.status()] == ([PLAYWRIGHT] if wanted else [])


@pytest.mark.security
@async_test
async def test_an_agent_gets_chrome_once_the_package_is_approved(
        opened: Callable[[], list[str]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("KELPYE_OFFLINE", "1")
    async with sessions_core(monkeypatch, tmp_path, setup=enabled(mcp=True, default="chrome")) as t:
        info = await t.sessions.start(SERVER, directory=CWD)
        got = t.sessions.read(info.id)
        assert got is not None
        assert any(isinstance(e.body, Notice) and PLAYWRIGHT.name in e.body.text for e in got.entries)

        def command(requirement: NpmPackage, *args: str) -> tuple[str, ...]:
            assert requirement == PLAYWRIGHT
            return ("/t/python", *args)

        monkeypatch.setattr(t.api.core.requirements, "command", command)
        assert [i.id for i in t.sessions.outdated()] == [info.id]
        await t.sessions.restart(info.id)
        entry = next(e for e in list(t.agent.mcp.values())[-1] if e.name == MCP_SERVER)
        assert entry.command == "/t/python" and "--cdp-endpoint=remote-debugging://chrome" in entry.args
        [output] = [Path(a.partition("=")[2]) for a in entry.args if a.startswith("--output-dir=")]
        assert output.stat().st_mode & 0o777 == 0o700 and not output.is_relative_to("/ws")
        shown = str(await t.api.commands.run(browser_show))
        assert f"Running with access: {info.label}" in shown and REMOTE_DEBUGGING_PAGE in shown


@async_test
async def test_with_another_browser_the_agent_is_told_what_to_set(
        opened: Callable[[], list[str]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with sessions_core(monkeypatch, tmp_path, setup=enabled(mcp=True, default="firefox")) as t:
        info = await t.sessions.start(SERVER, directory=CWD)
        got = t.sessions.read(info.id)
        assert got is not None and info.need_conversation().mcp_servers == ()
        [notice] = [e.body.text for e in got.entries if isinstance(e.body, Notice)]
        assert "Firefox" in notice and "browser.default" in notice
        assert "browser.default" in str(await t.api.commands.run(browser_show))


@async_test
async def test_show_says_what_is_still_missing(opened: Callable[[], list[str]], monkeypatch: pytest.MonkeyPatch,
                                               tmp_path: Path) -> None:
    async with core(enabled(default="chrome"), attach=False) as (api, _):
        assert "browser.mcp is off" in str(await api.commands.run(browser_show))
    npm = FakeNpm(tmp_path / "npm")
    npm.publish(PLAYWRIGHT.name, "1.0.0")
    monkeypatch.delenv("KELPYE_OFFLINE", raising=False)  # the fake npm uses no network
    registry = npm.home / "registry.json"
    registry.write_text(registry.read_text().replace('"tool"', f'"{PLAYWRIGHT.bin}"'))
    monkeypatch.setenv("PATH", f"{npm.home / 'bin'}:{tmp_path / 'bin'}")
    async with core(enabled(mcp=True, default="chrome"), attach=False, state_dir=tmp_path / "state") as (api, _):
        def offered() -> bool:
            [status] = api.requirements.status()
            assert status.phase is not RequirementPhase.FAILED, status.detail
            return status.phase is RequirementPhase.AWAITING_APPROVAL

        await until(offered)
        assert "requirements-review" in str(await api.commands.run(browser_show))
