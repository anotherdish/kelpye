"""Agent Permissions (runtime/agent_permissions.py): the ``agent.permissions`` rules,
deciding a Permission's policy, session grants, and the one check that every
attach, Agent Tool call and checked Command run of an agent-marked actor
passes.

Grants are keyed by the topmost agent-marked Owner of the actor (the
session's sub-owner ``core:agent-<n>``, or a Plugin's
``Registrar.child(agent_session=True)``) and released with it. Each holds
the provider at grant time (a Command's registration, an Agent Tool's),
so a shadowing or re-registered provider isn't held.
"""

from __future__ import annotations

import asyncio
import json
import unicodedata
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal

from kelpye.implementations.core.owners import Owner, actor
from kelpye.interfaces.core_defaults import CORE_AGENT_PERMISSIONS
from kelpye.interfaces import core_settings
from kelpye.interfaces.config.scope import GLOBAL_PATH
from kelpye.interfaces.config.settings import ConfigurationRefused
from kelpye.interfaces.runtime.agent import AgentPermissionChanged
from kelpye.interfaces.runtime.agent_permissions import (
    ACP_PERMISSIONS,
    ATTACH,
    MAX_CONSEQUENCE,
    Decision,
    Glob,
    PermissionDenied,
    PermissionInfo,
    PermissionKey,
    PermissionKind,
    Policy,
    Tool,
    key_text,
)
from kelpye.interfaces.runtime.declaration import CommandRef
from kelpye.interfaces.ui import agent as ui_agent
from kelpye.interfaces.ui.prompt import ANYONE, USER as USER_ANSWERS, Answerer
from kelpye.interfaces.commands import config_reload

if TYPE_CHECKING:
    from kelpye.implementations.core.clients import ClientState
    from kelpye.implementations.core.core import Core

POLICIES: tuple[Policy, ...] = ("allow", "prompt", "deny")
MAX_ARGS_SHOWN = 1024
WAIT_POLL_SECONDS = 0.05
"""Characters of a call's arguments an ask shows."""

type Answer = Literal["no", "once", "session"]

ACP_PROVIDER = object()
"""What a grant of an ``ACP_PERMISSIONS`` Permission holds: the core provides
them for its life, so a Reload never makes such a grant stale."""
_ACP_NAMES = frozenset(p.name for p in ACP_PERMISSIONS)

approval: ContextVar[str | None] = ContextVar("kelpye.agent_permission_approval", default=None)
"""How the Permission of the Command run in progress let its agent-marked source
through (``config-reload``'s ``approved_by``); None for an unchecked run."""


def check_rules(value: Any) -> Mapping[PermissionKey, Policy]:
    """``core_settings.AGENT_PERMISSIONS``' validator: a read-only copy."""
    if not isinstance(value, Mapping):
        raise ValueError("agent.permissions is a table of Commands, Tools or Globs to allow, prompt or deny")
    out: dict[PermissionKey, Policy] = {}
    seen: dict[str, PermissionKey] = {}
    for key, policy in value.items():
        if not isinstance(key, (CommandRef, Tool, PermissionInfo, Glob)):
            raise ValueError(f"an agent.permissions key is a Command, a Tool or a Glob, not {key!r:.80}")
        text = key_text(key)
        if seen.setdefault(text, key) != key:
            raise ValueError(f"agent.permissions has two keys for {text}, from different declarations")
        if not isinstance(policy, str) or policy not in POLICIES:
            raise ValueError(f"agent.permissions[{text}] must be allow, prompt or deny, not {policy!r:.40}")
        out[key] = policy  # type: ignore[assignment]
    return MappingProxyType(out)


def deciding_key(rules: Mapping[PermissionKey, Policy], permission: str) -> PermissionKey | None:
    """The key that decides ``permission``: the one naming it, else the longest matching ``Glob``."""
    best: Glob | None = None
    for key in rules:
        if not isinstance(key, Glob):
            if key.name == permission:
                return key
        elif key.matches(permission) and (best is None or len(key.pattern) > len(best.pattern)):
            best = key
    return best


def consequence_line(text: str) -> str:
    """A doc's or description's first line, cut to ``MAX_CONSEQUENCE``."""
    line = next((ln.strip() for ln in text.strip().splitlines() if ln.strip()), "")
    line = "".join(c for c in line if unicodedata.category(c) not in ("Cc", "Cs"))
    return line if len(line) <= MAX_CONSEQUENCE else line[: MAX_CONSEQUENCE - 3] + "..."


def agent_root(owner: Owner) -> Owner:
    """The topmost agent-marked Owner ``owner`` is or acts within."""
    node = owner
    while node.parent is not None and node.parent.agent_session:
        node = node.parent
    return node


def shown_args(args: Mapping[str, Any]) -> str:
    """Arguments as one line of JSON for an ask, cut, with format and
    control characters escaped so they can't hide what the user reads."""
    try:
        text = json.dumps(dict(args), ensure_ascii=False, separators=(", ", ": "), default=repr)
    except (TypeError, ValueError):
        text = repr(type(args).__name__)
    if len(text) > MAX_ARGS_SHOWN:
        text = text[: MAX_ARGS_SHOWN - 3] + "..."
    return "".join(f"\\u{ord(c):04x}" if unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") else c for c in text)


@dataclass(frozen=True, slots=True)
class Use:
    """One use of a Permission to check. ``provider`` is what grants hold
    (a Command's or Agent Tool's registration); ``current`` gives the
    provider registered now, compared after an ask."""

    info: PermissionInfo
    provider: object
    current: Callable[[], object | None]
    args: Mapping[str, Any]
    detail: str = ""  # more lines for the ask, e.g. config-reload's changed files
    replaces: str | None = None  # whose implementation of the Command the provider overrides


class ReloadDenied(PermissionDenied, ConfigurationRefused):
    """An Agent Session's ``config-reload`` refused: a configuration load
    refused to it, so also ``ConfigurationRefused`` (runtime/agent.py)."""


def _denied(use: Use, message: str, *, asked: bool = False) -> PermissionDenied:
    info = use.info
    if info.name == config_reload.name and info.kind is PermissionKind.COMMAND and info.provenance.source == "core":
        return ReloadDenied(info.name, message, asked=asked)
    return PermissionDenied(info.name, message, asked=asked)


class AgentPermissionsImpl:
    """``PluginApi.agent_permissions``, grants, and the check."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self._grants: dict[Owner, dict[str, object]] = {}
        self._asking: set[tuple[Owner, str]] = set()

    # --- AgentPermissions ----------------------------------------------------------------

    def all(self) -> list[PermissionInfo]:
        core = self.core
        out = [PermissionInfo(s.name, s.consequence, PermissionKind.COMMAND, s.provenance) for s in core.commands.all()]
        out.extend(PermissionInfo(cls.name, tool_consequence(cls), PermissionKind.TOOL, prov)
                   for cls, prov in core.extensions.tool_permissions())
        out.append(ATTACH)
        out.extend(ACP_PERMISSIONS)
        return out

    def decide(self, permission: str) -> Decision:
        resolved = self.core.settings.resolve(core_settings.AGENT_PERMISSIONS)
        rules = resolved.value
        key = deciding_key(rules, permission)
        if key is None:
            return Decision(permission, "prompt", None, None)
        keys = resolved.keys or {}
        return Decision(permission, rules[key], key_text(key), keys.get(key, resolved.provenance))

    def answerer(self) -> Answerer:
        """``AgentPermissions.answerer``: from the actor, which in a Command
        body is the run's source."""
        who = actor()
        if who is None or who.is_user:
            return USER_ANSWERS
        if not who.agent_session:
            return ANYONE
        root = agent_root(who)
        session = next((s for s in self.core.agents.sessions if s.owner is root), None)
        return root.name if session is not None else USER_ANSWERS

    # --- grants -----------------------------------------------------------------------

    def held(self, root: Owner) -> frozenset[str]:
        return frozenset(self._grants.get(root, {}))

    def holds(self, root: Owner, permission: str, provider: object) -> bool:
        return self._grants.get(root, {}).get(permission, None) is provider

    def grant(self, session: str, permission: str) -> None:
        """``PluginApi.grant``."""
        _refuse_agent("grant")
        root = self._session_owner(session)
        provider = self.provider(permission)
        if provider is None:
            raise KeyError(f"no Command, Agent Tool or ACP Permission named {permission!r:.80}")
        if self.holds(root, permission, provider):
            return
        self._hold(root, permission, provider)

    def revoke(self, session: str, permission: str) -> None:
        """``PluginApi.revoke``: later uses are checked again."""
        _refuse_agent("revoke")
        root = self._session_owner(session)
        grants = self._grants.get(root, {})
        if grants.pop(permission, None) is None:
            return
        self._changed(root, permission, "revoked")

    def provider(self, permission: str) -> object | None:
        """What a grant of ``permission`` made now holds: the Command's
        registration, else the Agent Tool's, else ``ACP_PROVIDER`` for an
        ACP Permission; None for none of them (``ATTACH`` included)."""
        if permission in _ACP_NAMES:
            return ACP_PROVIDER
        return self.core.commands.provider(permission) or self.core.extensions.tool_provider(permission)

    def _session_owner(self, session: str) -> Owner:
        found = next((s for s in self.core.agents.sessions if s.owner.name == session), None)
        if found is None:
            raise KeyError(f"no attached Agent Session {session!r:.80}")
        return found.owner

    def _hold(self, root: Owner, permission: str, provider: object) -> None:
        grants = self._grants.get(root)
        if grants is None:
            grants = self._grants[root] = {}
            root.track(lambda: self._released(root))
        grants[permission] = provider
        self._changed(root, permission, "session")

    def _released(self, root: Owner) -> None:
        self._grants.pop(root, None)

    def _changed(self, root: Owner, permission: str, change: Literal["no", "once", "session", "revoked"]) -> None:
        self.core.publish(AgentPermissionChanged(
            scope=GLOBAL_PATH, session=self.core.agents.id_of(root), permission=permission, change=change),
                          source=root.name)
        self.core.agents.grants_changed(root)

    # --- the check --------------------------------------------------------------------

    async def check(self, who: Owner, use: Use, *, client: ClientState | None, unattended: bool,
                    wait: bool = False) -> str:
        """Let ``who``, an agent-marked actor, use ``use.info``'s Permission, or
        raise PermissionDenied. Asks the user under ``prompt`` unless a grant
        holds; with ``wait``, an ask the Client is too busy for waits up to
        ``ui_agent.ATTACH_SECONDS`` for it rather than being denied. Returns
        how it was let through (``approval``)."""
        permission = use.info.name
        root = agent_root(who)
        d = self.decide(permission)
        attrs: dict[str, str] = {"kelpye.agent.permission": permission, "kelpye.agent.policy": d.policy}
        if d.key is not None:
            attrs["kelpye.agent.key"] = d.key
        if d.provenance is not None and d.provenance.file is not None:
            attrs["kelpye.agent.file"] = d.provenance.file
        agents = self.core.agents
        with self.core.tracer.span("agent.permission", owner=root.name, event=None, **attrs) as span:
            if d.policy == "deny":
                span.set_core("kelpye.agent.answer", "none")
                agents.log_permission(root, permission, "deny", "denied")
                raise _denied(use, f"{permission} is denied for agents by agent.permissions {_where(d)}")
            if d.policy == "allow":
                span.set_core("kelpye.agent.answer", "none")
                agents.note_allowed(root, permission, "allow")
                return f"agent.permissions {_where(d)}"
            if self.holds(root, permission, use.provider):
                span.set_core("kelpye.agent.answer", "held")
                agents.note_allowed(root, permission, "held")
                return "user"
            reason = self._cant_ask(root, permission, client, unattended)
            if reason is not None and wait and client is not None and not client.closed and not unattended:
                reason = await self._wait_to_ask(root, permission, client)
                if self.holds(root, permission, use.provider):  # granted for the session meanwhile
                    span.set_core("kelpye.agent.answer", "held")
                    agents.note_allowed(root, permission, "held")
                    return "user"
            if reason is not None:
                span.set_core("kelpye.agent.answer", "none")
                agents.log_permission(root, permission, "prompt", f"denied without asking: {reason}")
                raise _denied(use, f"{permission} needs the user's approval (agent.permissions {_where(d)}), "
                                         f"which can't be asked now: {reason}")
            assert client is not None
            key = (root, permission)
            self._asking.add(key)
            try:
                answer = await agents.ask_permission(client, root, use)
            finally:
                self._asking.discard(key)
            span.set_core("kelpye.agent.answer", answer or "none")
        if answer is None:
            agents.log_permission(root, permission, "prompt", "withdrawn")
            raise _denied(use, f"the ask for {permission} was withdrawn")
        stale = self._stale(root, use)
        if stale is not None:
            agents.log_permission(root, permission, "prompt", f"{answer}, but {stale}")
            raise _denied(use, f"{permission} wasn't allowed: {stale}")
        agents.log_permission(root, permission, "prompt", answer)
        if answer == "session":
            self._hold(root, permission, use.provider)
        else:
            self._changed(root, permission, answer)
        if answer == "no":
            raise _denied(use, f"the user didn't allow {permission}", asked=True)
        return "user"

    async def _wait_to_ask(self, root: Owner, permission: str, client: ClientState) -> str | None:
        """Wait while ``client`` is busy asking something else; why it still can't ask, or None."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + ui_agent.ATTACH_SECONDS
        while (reason := self._cant_ask(root, permission, client, False)) is not None and loop.time() < deadline:
            if client.closed:
                return reason
            await asyncio.sleep(WAIT_POLL_SECONDS)
        return reason

    def _cant_ask(self, root: Owner, permission: str, client: ClientState | None, unattended: bool) -> str | None:
        if unattended:
            return "the run is unattended"
        if client is None or client.closed:
            return "no Client is attached to ask the user"
        if (root, permission) in self._asking:
            return f"the user is already being asked about {permission}"
        if not client.prompt.free:
            return "the Client already has an active prompt"
        return None

    def _stale(self, root: Owner, use: Use) -> str | None:
        """Why an answer no longer applies, or None."""
        if root.closed:
            return "the session ended while the user was asked"
        if self.decide(use.info.name).policy == "deny":
            return "agent.permissions now denies it"
        if use.info is not ATTACH and use.current() is not use.provider:
            return "its provider changed while the user was asked"
        return None

    def unknown_keys(self) -> list[str]:
        """``agent.permissions`` keys naming no registered Permission (Init Report).
        The core's own offers aren't listed: a Plugin may implement the Command they are for."""
        rules = self.core.settings.get(core_settings.AGENT_PERMISSIONS)
        names = {s.name for s in self.all()}
        return sorted(k.name for k in rules
                      if not isinstance(k, Glob) and k.name not in names and k not in CORE_AGENT_PERMISSIONS)


def tool_consequence(cls: type[Any]) -> str:
    own = getattr(cls, "consequence", "")
    return own if own else consequence_line(getattr(cls, "description", "") or "")


def _where(d: Decision) -> str:
    if d.key is None:
        return "(no key matched)"
    p = d.provenance
    origin = "" if p is None else f" in {p.file}" if p.file else " by default" if p.scope is None else f" by {p.source}"
    return f"key {d.key!r}{origin}"


def _refuse_agent(what: str) -> None:
    who = actor()
    if who is not None and who.agent_session:
        raise PermissionError(f"{who.label or who.name} is an Agent Session and can't {what} Agent Permissions")
