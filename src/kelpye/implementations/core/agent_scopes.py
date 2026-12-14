"""Agent Scopes (runtime/agent_scopes.py): the ``agent.scopes`` rules,
deciding a Scope's policy, session grants, and the one check that every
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
import re
import unicodedata
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal

from kelpye.implementations.core.owners import Owner, actor
from kelpye.interfaces import core_settings
from kelpye.interfaces.config.scope import DEFAULT, USER
from kelpye.interfaces.config.settings import ConfigurationRefused
from kelpye.interfaces.runtime.agent import AgentScopeChanged
from kelpye.interfaces.runtime.agent_scopes import ATTACH, MAX_CONSEQUENCE, Decision, Policy, ScopeDenied, ScopeInfo
from kelpye.interfaces.ui.prompt import ANYONE, USER as USER_ANSWERS, Answerer

if TYPE_CHECKING:
    from kelpye.implementations.core.clients import ClientState
    from kelpye.implementations.core.core import Core

GLOBAL = (USER, DEFAULT)
POLICIES: tuple[Policy, ...] = ("allow", "prompt", "deny")
_KEY = re.compile(r"[a-z0-9][a-z0-9.-]*\*?|\*")
MAX_ARGS_SHOWN = 1024
"""Characters of a call's arguments an ask shows."""

type Answer = Literal["no", "once", "session"]

approval: ContextVar[str | None] = ContextVar("kelpye.agent_scope_approval", default=None)
"""How the Scope of the Command run in progress let its agent-marked source
through (``reload-config``'s ``approved_by``); None for an unchecked run."""


def check_rules(value: Any) -> Mapping[str, Policy]:
    """``core_settings.AGENT_SCOPES``' validator: a read-only copy."""
    if not isinstance(value, Mapping):
        raise ValueError("agent.scopes is a table of Scope names or prefixes to allow, prompt or deny")
    out: dict[str, Policy] = {}
    for key, policy in value.items():
        if not isinstance(key, str) or not _KEY.fullmatch(key):
            raise ValueError(f"invalid agent.scopes key {key!r:.80}: a Scope name, a prefix ending in *, or *")
        if not isinstance(policy, str) or policy not in POLICIES:
            raise ValueError(f"agent.scopes[{key!r}] must be allow, prompt or deny, not {policy!r:.40}")
        out[key] = policy  # type: ignore[assignment]
    return MappingProxyType(out)


def deciding_key(rules: Mapping[str, Policy], scope: str) -> str | None:
    """The key that decides ``scope``: exact, else the longest matching prefix."""
    if scope in rules:
        return scope
    best: str | None = None
    for key in rules:
        if key.endswith("*") and scope.startswith(key[:-1]) and (best is None or len(key) > len(best)):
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
    """One use of a Scope to check. ``provider`` is what grants hold
    (a Command's or Agent Tool's registration); ``current`` gives the
    provider registered now, compared after an ask."""

    info: ScopeInfo
    provider: object
    current: Callable[[], object | None]
    args: Mapping[str, Any]
    detail: str = ""  # more lines for the ask, e.g. reload-config's changed files


class ReloadDenied(ScopeDenied, ConfigurationRefused):
    """An Agent Session's ``reload-config`` refused: a configuration load
    refused to it, so also ``ConfigurationRefused`` (runtime/agent.py)."""


def _denied(use: Use, message: str) -> ScopeDenied:
    from kelpye.implementations.core.builtins import RELOAD_CONFIG  # builtins imports this module

    info = use.info
    if info.name == RELOAD_CONFIG and info.kind == "command" and info.provenance.source == "core":
        return ReloadDenied(info.name, message)
    return ScopeDenied(info.name, message)


class AgentScopesImpl:
    """``PluginApi.agent_scopes``, grants, and the check."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self._grants: dict[Owner, dict[str, object]] = {}
        self._asking: set[tuple[Owner, str]] = set()

    # --- AgentScopes ----------------------------------------------------------------

    def all(self) -> list[ScopeInfo]:
        core = self.core
        out = [ScopeInfo(s.name, s.consequence, "command", s.provenance) for s in core.commands.all()]
        out.extend(ScopeInfo(cls.name, tool_consequence(cls), "tool", prov)
                   for cls, prov in core.extensions.tool_scopes())
        out.append(ATTACH)
        return out

    def decide(self, scope: str) -> Decision:
        resolved = self.core.settings.resolve(core_settings.AGENT_SCOPES, GLOBAL)
        rules = resolved.value
        key = deciding_key(rules, scope)
        if key is None:
            return Decision(scope, "prompt", None, None)
        keys = resolved.keys or {}
        return Decision(scope, rules[key], key, keys.get(key, resolved.provenance))

    def answerer(self) -> Answerer:
        """``AgentScopes.answerer``: from the actor, which in a Command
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

    def holds(self, root: Owner, scope: str, provider: object) -> bool:
        return self._grants.get(root, {}).get(scope, None) is provider

    def grant(self, session: str, scope: str) -> None:
        """``PluginApi.grant``."""
        _refuse_agent("grant")
        root = self._session_owner(session)
        provider = self.provider(scope)
        if provider is None:
            raise KeyError(f"no Command or Agent Tool named {scope!r:.80}")
        if self.holds(root, scope, provider):
            return
        self._hold(root, scope, provider)

    def revoke(self, session: str, scope: str) -> None:
        """``PluginApi.revoke``: later uses are checked again."""
        _refuse_agent("revoke")
        root = self._session_owner(session)
        grants = self._grants.get(root, {})
        if grants.pop(scope, None) is None:
            return
        self._changed(root, scope, "revoked")

    def provider(self, scope: str) -> object | None:
        """What a grant of ``scope`` made now holds: the Command's
        registration, else the Agent Tool's; None for neither (``ATTACH``
        included)."""
        return self.core.commands.provider(scope) or self.core.extensions.tool_provider(scope)

    def _session_owner(self, session: str) -> Owner:
        found = next((s for s in self.core.agents.sessions if s.owner.name == session), None)
        if found is None:
            raise KeyError(f"no attached Agent Session {session!r:.80}")
        return found.owner

    def _hold(self, root: Owner, scope: str, provider: object) -> None:
        grants = self._grants.get(root)
        if grants is None:
            grants = self._grants[root] = {}
            root.track(lambda: self._released(root))
        grants[scope] = provider
        self._changed(root, scope, "session")

    def _released(self, root: Owner) -> None:
        self._grants.pop(root, None)

    def _changed(self, root: Owner, scope: str, change: Literal["no", "once", "session", "revoked"]) -> None:
        self.core.publish(AgentScopeChanged(scope=GLOBAL, session=root.name, agent_scope=scope, change=change),
                          source=root.name)
        self.core.agents.grants_changed(root)

    # --- the check --------------------------------------------------------------------

    async def check(self, who: Owner, use: Use, *, client: ClientState | None, unattended: bool) -> str:
        """Let ``who``, an agent-marked actor, use ``use.info``'s Scope, or
        raise ScopeDenied. Asks the user under ``prompt`` unless a grant
        holds. Returns how it was let through (``approval``)."""
        scope = use.info.name
        root = agent_root(who)
        d = self.decide(scope)
        attrs: dict[str, str] = {"kelpye.agent.scope": scope, "kelpye.agent.policy": d.policy}
        if d.key is not None:
            attrs["kelpye.agent.key"] = d.key
        if d.provenance is not None and d.provenance.file is not None:
            attrs["kelpye.agent.file"] = d.provenance.file
        agents = self.core.agents
        with self.core.tracer.span("agent.scope", owner=root.name, event=None, **attrs) as span:
            if d.policy == "deny":
                span.set_core("kelpye.agent.answer", "none")
                agents.log_scope(root, scope, "deny", "denied")
                raise _denied(use, f"{scope} is denied for agents by agent.scopes {_where(d)}")
            if d.policy == "allow":
                span.set_core("kelpye.agent.answer", "none")
                agents.note_allowed(root, scope, "allow")
                return f"agent.scopes {_where(d)}"
            if self.holds(root, scope, use.provider):
                span.set_core("kelpye.agent.answer", "held")
                agents.note_allowed(root, scope, "held")
                return "user"
            reason = self._cant_ask(root, scope, client, unattended)
            if reason is not None:
                span.set_core("kelpye.agent.answer", "none")
                agents.log_scope(root, scope, "prompt", f"denied without asking: {reason}")
                raise _denied(use, f"{scope} needs the user's approval (agent.scopes {_where(d)}), "
                                         f"which can't be asked now: {reason}")
            assert client is not None
            key = (root, scope)
            self._asking.add(key)
            try:
                answer = await agents.ask_scope(client, root, use)
            finally:
                self._asking.discard(key)
            span.set_core("kelpye.agent.answer", answer or "none")
        if answer is None:
            agents.log_scope(root, scope, "prompt", "withdrawn")
            raise _denied(use, f"the ask for {scope} was withdrawn")
        stale = self._stale(root, use)
        if stale is not None:
            agents.log_scope(root, scope, "prompt", f"{answer}, but {stale}")
            raise _denied(use, f"{scope} wasn't allowed: {stale}")
        agents.log_scope(root, scope, "prompt", answer)
        if answer == "session":
            self._hold(root, scope, use.provider)
        else:
            self._changed(root, scope, answer)
        if answer == "no":
            raise _denied(use, f"the user didn't allow {scope}")
        return "user"

    def _cant_ask(self, root: Owner, scope: str, client: ClientState | None, unattended: bool) -> str | None:
        if unattended:
            return "the run is unattended"
        if client is None or client.closed:
            return "no Client is attached to ask the user"
        if (root, scope) in self._asking:
            return f"the user is already being asked about {scope}"
        if not client.prompt.free:
            return "the Client already has an active prompt"
        return None

    def _stale(self, root: Owner, use: Use) -> str | None:
        """Why an answer no longer applies, or None."""
        if root.closed:
            return "the session ended while the user was asked"
        if self.decide(use.info.name).policy == "deny":
            return "agent.scopes now denies it"
        if use.info is not ATTACH and use.current() is not use.provider:
            return "its provider changed while the user was asked"
        return None

    def unknown_keys(self) -> list[str]:
        """Exact ``agent.scopes`` keys naming no registered Scope (Init Report)."""
        rules = self.core.settings.get(core_settings.AGENT_SCOPES, GLOBAL)
        names = {s.name for s in self.all()}
        return sorted(k for k in rules if not k.endswith("*") and k not in names)


def tool_consequence(cls: type[Any]) -> str:
    own = getattr(cls, "consequence", "")
    return own if own else consequence_line(getattr(cls, "description", "") or "")


def _where(d: Decision) -> str:
    if d.key is None:
        return "(no key matched)"
    p = d.provenance
    origin = "" if p is None else f" in {p.file}" if p.file else " by default" if p.scope == DEFAULT else f" by {p.source}"
    return f"key {d.key!r}{origin}"


def _refuse_agent(what: str) -> None:
    who = actor()
    if who is not None and who.agent_session:
        raise PermissionError(f"{who.label or who.name} is an Agent Session and can't {what} Agent Scopes")
