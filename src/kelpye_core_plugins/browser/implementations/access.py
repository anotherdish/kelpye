"""The MCP server agents get: Playwright's, connected to the running Chrome."""

from __future__ import annotations

from kelpye.interfaces.runtime.agent_sessions import McpServer, McpUnavailable
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.requirement import RequirementNotReady, RequirementPhase
from kelpye.interfaces.ui.client import default_state_dir
from kelpye_core_plugins.browser.implementations import desktop
from kelpye_core_plugins.browser.interfaces import DEFAULT, MCP_SERVER, PLAYWRIGHT, BrowserChoice

APPROVE_SECONDS = 60
"""How long Playwright waits for the user to answer Chrome's question."""


def server(api: PluginApi) -> McpServer:
    b = desktop.browser(api.settings.get(DEFAULT))
    if b.kind is not BrowserChoice.CHROME:
        raise McpUnavailable(f"agents can control only Chrome, and your browser is {b.name}. "
                             'Set browser.default to "chrome" in init.py')
    # Playwright's screenshots and downloads, which it otherwise puts in the agent's directory.
    output = default_state_dir() / "browser"
    try:
        command, *args = api.requirements.command(
            PLAYWRIGHT, "--cdp-endpoint=remote-debugging://chrome", f"--cdp-timeout={APPROVE_SECONDS * 1000}",
            f"--output-dir={output}")
    except RequirementNotReady as e:
        raise McpUnavailable(_why(e)) from None
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    return McpServer(MCP_SERVER, command, tuple(args))


def _why(e: RequirementNotReady) -> str:
    phase = e.status.phase if e.status is not None else RequirementPhase.CHECKING
    what = {
        RequirementPhase.AWAITING_APPROVAL: "needs your approval: run requirements-review",
        RequirementPhase.DENIED: "was denied: run requirements-review to approve it",
        RequirementPhase.CHECKING: "is still being looked up",
        RequirementPhase.INSTALLING: "is still being installed",
    }.get(phase, "isn't ready")
    detail = e.status.detail if e.status is not None and phase is RequirementPhase.FAILED else ""
    return f"the package {PLAYWRIGHT.name} {what}" + (f" ({detail})" if detail else "")
