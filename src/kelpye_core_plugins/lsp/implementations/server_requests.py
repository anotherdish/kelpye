"""Answers to the server's requests: ``workspace/configuration``,
``workspace/workspaceFolders``, ``client/(un)registerCapability``,
``workspace/applyEdit`` (applied by the run's applier, if a feature set one),
``window/workDoneProgress/create`` and ``window/showMessageRequest``; and
its ``window/showMessage`` and ``window/logMessage`` notifications.

What the server shows is untrusted text: sanitized, cut short, and raised
by the client's labelled ``lsp:<server>`` owner."""

from __future__ import annotations

from collections.abc import Mapping

from lsprotocol import types as lsp

from kelpye.interfaces.runtime.command import Unattended
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.prompt import USER, Candidate, PromptCancelled
from kelpye_core_plugins.lsp.implementations.client import LspClient
from kelpye_core_plugins.lsp.implementations.log import clean
from kelpye_core_plugins.lsp.interfaces import SETTINGS
from kelpye_core_plugins.lsp.interfaces.jsonrpc import Json

MAX_MESSAGE = 2000
"""The most characters of a server's message shown."""

_LEVELS = {lsp.MessageType.Error: Level.ERROR, lsp.MessageType.Warning: Level.WARNING,
           lsp.MessageType.Info: Level.INFO}


def settings(api: PluginApi, client: LspClient) -> Json:
    """The spec's ``settings`` with ``lsp.settings`` for the server at its
    root (trusted Workspaces only) merged over them."""
    extra = api.settings.get(SETTINGS, client.key.root).get(client.key.server, {})
    return _merged(client.spec.settings, extra)


def install(api: PluginApi, client: LspClient) -> None:
    async def configuration(params: lsp.ConfigurationParams) -> list[Json]:
        values = settings(api, client)
        return [_section(values, item.section) for item in params.items]

    async def folders(_: None) -> list[lsp.WorkspaceFolder] | None:
        return client.workspace_folders()

    async def accepted(_: object) -> None:
        return None

    async def ask(params: lsp.ShowMessageRequestParams) -> lsp.MessageActionItem | None:
        titles = [a.title for a in params.actions or ()]
        ctx = api.active_client()
        if not titles or ctx is None:
            shown(lsp.ShowMessageParams(params.type, params.message))
            return None
        label = _short(" ".join(params.message.split()))
        with client.ui.acting():
            try:
                title = await ctx.prompt.choose(label, [Candidate(_short(t), t) for t in titles], answerer=USER)
            except (PromptCancelled, Unattended, RuntimeError):
                return None
        return lsp.MessageActionItem(title=title) if title in titles else None

    def shown(params: lsp.ShowMessageParams) -> None:
        level = _LEVELS.get(params.type)
        if level is None:
            logged(lsp.LogMessageParams(params.type, params.message))
            return
        with client.ui.acting():
            client.ui.notifications.notify(_short(params.message), level)

    def logged(params: lsp.LogMessageParams) -> None:
        kind = params.type.name.lower() if isinstance(params.type, lsp.MessageType) else str(params.type)
        client.log.line(f"[{kind}] {params.message}")

    client.on_request("workspace/configuration", lsp.ConfigurationParams, configuration)
    client.on_request("workspace/workspaceFolders", type(None), folders)
    async def register(params: lsp.RegistrationParams) -> None:
        client.register(params)

    async def unregister(params: lsp.UnregistrationParams) -> None:
        client.unregister(params)

    client.on_request("client/registerCapability", lsp.RegistrationParams, register)
    client.on_request("client/unregisterCapability", lsp.UnregistrationParams, unregister)
    client.on_request("workspace/applyEdit", lsp.ApplyWorkspaceEditParams, client.apply_edit)
    client.on_request("window/workDoneProgress/create", lsp.WorkDoneProgressCreateParams, accepted)
    client.on_request("window/showMessageRequest", lsp.ShowMessageRequestParams, ask)
    client.on_notification("window/showMessage", lsp.ShowMessageParams, shown)
    client.on_notification("window/logMessage", lsp.LogMessageParams, logged)


def _short(text: str) -> str:
    return clean(text if len(text) <= MAX_MESSAGE else text[:MAX_MESSAGE] + "...")


def _merged(base: Json, over: Json) -> Json:
    if not (isinstance(base, Mapping) and isinstance(over, Mapping)):
        return over
    out = dict(base)
    for k, v in over.items():
        out[k] = _merged(out[k], v) if k in out else v
    return out


def _section(values: Json, section: str | None) -> Json:
    """``section`` (dotted) of ``values``; all of them for none; None when missing."""
    for part in section.split(".") if section else ():
        if not isinstance(values, Mapping) or part not in values:
            return None
        values = values[part]
    return values
