"""Agent Permissions: what an attached Agent Session may do (CONTEXT.md).

Every Command and every Agent Tool is a Permission named by its own name
(``delete-file``, ``agent-repl-eval``); attaching is ``ATTACH``
(``agent-attach``). A name is never both a Command and an Agent Tool:
registering one that the other registry holds raises ValueError.

The core also provides one Permission per ACP tool kind (``ACP_PERMISSIONS``,
``acp-read`` ... ``acp-other``), asked when an agent kelpye launched asks
to act through its own tools (ACP ``session/request_permission``). These
answers are advisory: the agent's process runs as the user, so ``deny``
only refuses what the agent asks about; it is not a sandbox.

The Setting ``agent.permissions`` (``core_settings.AGENT_PERMISSIONS``) maps keys to
a ``Policy`` and is the one place that decides what agents may do:

- A key is a ``PermissionKey``: a Command (``buffer_save``), a ``Tool``, one
  of the core's own Permissions (``ATTACH``, ``ACP_PERMISSIONS``), or a
  ``Glob`` (``Glob("evil-*")``, ``Glob("*")``). Anything else,
  two keys of one name, and a policy other than "allow", "prompt" or
  "deny" raise ValueError. A key naming one Permission beats
  every ``Glob``; among those the longest prefix wins, so two keys never
  tie. A Permission no key matches is ``"prompt"``.
- Nothing is allowed until the user's config says so: each Plugin offers
  rules for its own Permissions (``Plugin.agent_permissions``) and the core
  for its own (``core_defaults.CORE_AGENT_PERMISSIONS``), which ``init.py``
  merges with ``api.values.update``. To lock agents down, leave them out.
- Only the user's config code sets it (``Setting.user_only``): code running
  as the ``user`` Plugin while ``init.py`` loads (at startup or in a
  Reload). Never a Workspace, a config file, a Plugin, the user's children,
  or the user's later code (the Python Shell, commands ``init.py``
  registered). This keeps every policy readable in one file; it is not a
  boundary against Plugin code. The Setting merges (``Setting.merge``):
  later entries beat earlier ones key by key, ``SettingValues.remove``
  drops one and ``SettingValues.clear`` drops them all; ``Resolved.keys``
  records which file set each key. A key that names no Permission
  registered when a load ends is flagged in its Init Report.

Checks, only for actors that are Agent Sessions (or act for one,
``Registrar.child(agent_session=True)``); input the user types is never
checked:

- Each Agent Tool call, before it runs.
- Each Command run that isn't nested in another Command run
  (``agent-command-run``, keys an agent feeds, a tool calling ``commands.run``), and each nested run
  started with ``Commands.run(..., chosen=True)``: dispatchers (M-x, ex
  commands, command pickers, repeat) pass it for a Command they didn't
  hard-code. A prompt that picks a Command is asked with ``answerer`` set to
  the run's source (``AgentPermissions.answerer``), so an agent can't pick one in
  a dispatcher the user opened. This is a rule for dispatcher authors; the
  bundled ones follow it.
- Each attach, against ``agent-attach``, before the session exists: the
  candidates "no" then "yes", since there is no session to hold a grant.
  ``agent-attach`` can't be granted (``PluginApi.grant`` raises KeyError),
  and no Command or Agent Tool may take its name.

Policies:

- ``allow`` runs; ``deny`` raises ``PermissionDenied``, and denied Agent Tools are
  left out of the tool list (``ToolsChanged`` follows a policy change).
  ``deny`` beats a session grant.
- ``prompt``: unless the session holds the Permission, the call or run waits
  while the user is asked on the active Client, with the attach prompt's
  protections (only the user's typing answers, "no" selected first, an
  accept delay, ``ui_agent.ATTACH_SECONDS``). The ask shows the session,
  the Permission, its ``consequence``, who provides it, and the arguments. The
  candidates are "no", "once" (this call, with the arguments shown) and
  "for this session", in that order. "no" holds for this use only; the
  next use asks again. It is a denial without asking when no Client is
  attached, the run is unattended, or the active Client already has an
  active prompt (including another ask). A Reload withdraws open asks as
  denials, and a grant answered for a provider a Reload replaced (any
  re-registration counts) isn't held.
- A session grant is held until the session ends or ``PluginApi.revoke``;
  it belongs to the Permission's provider at grant time, so a Command shadowing
  it isn't held. Revoking stops later uses only; ``session-stop`` ends a
  session. Nothing makes a grant outlive its session: that is a config edit.
- ``agent-repl-eval`` is an ordinary Permission that reaches everything:
  Python can run any Command without a check. It still can't change the
  running Configuration; it can edit config files, which load through
  ``config-reload``.

Provenance: every check is a Span ``agent.permission`` with the text attributes
``kelpye.agent.permission``, ``kelpye.agent.policy``, ``kelpye.agent.key``,
``kelpye.agent.file`` and ``kelpye.agent.answer`` (``runtime/trace.py``). Each prompt or deny is an Agent Log entry; allowed
checks are summarised in their call's entry. Each answer, ``PluginApi.grant`` ("session") and revoke is an
``AgentPermissionChanged``.

Later: a policy value may become ``{"policy": ..., "when": ...}`` to
constrain arguments; plain strings stay valid.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal, Protocol

from kelpye.interfaces.config.scope import Provenance
from kelpye.interfaces.runtime.declaration import CommandRef
from kelpye.interfaces.ui.prompt import Answerer

type Policy = Literal["allow", "prompt", "deny"]


class PermissionDenied(PermissionError):
    """A run or call refused by its Permission's policy or by the user.
    ``str()`` names the Permission, the deciding key and file, and why;
    ``asked`` is True when the user answered no."""

    def __init__(self, permission: str, message: str, *, asked: bool = False) -> None:
        super().__init__(message)
        self.permission = permission
        self.asked = asked


class HasPermission(Protocol):
    """What a Permission is made from: a ``CommandSpec``, or an ``AgentTool``
    class. ``consequence`` is one line shown in the ask, at most
    ``MAX_CONSEQUENCE`` characters: ``@command(consequence=...)`` or
    ``AgentTool.consequence``, which raise ValueError past the limit or
    with a control character; else the doc's or description's first line,
    cut to the limit.
    """

    @property
    def name(self) -> str: ...

    @property
    def consequence(self) -> str: ...


MAX_CONSEQUENCE = 120


class PermissionKind(StrEnum):
    COMMAND = "command"
    TOOL = "tool"  # an Agent Tool
    ACP = "acp"  # an ACP tool kind a launched agent acts through (advisory)


@dataclass(frozen=True, slots=True)
class PermissionInfo:
    """One Permission. ``provenance`` is who provides it."""

    name: str
    consequence: str = field(repr=False)
    kind: PermissionKind
    provenance: Provenance = field(repr=False)


@dataclass(frozen=True, slots=True)
class Tool:
    """An Agent Tool's Permission, by the name agents call the tool by.
    Raises ValueError for a name that isn't an Agent Tool's."""

    name: str

    def __post_init__(self) -> None:
        if not re.fullmatch(r"agent-[a-z0-9.-]+", self.name):
            raise ValueError(f"not an Agent Tool's name: {self.name!r:.80}")


@dataclass(frozen=True, slots=True)
class Glob:
    """Every Permission whose name starts with what precedes the ``*`` that
    ends ``pattern``. Raises ValueError for any other pattern."""

    pattern: str

    def __post_init__(self) -> None:
        if not re.fullmatch(r"([a-z0-9][a-z0-9.-]*)?\*", self.pattern):
            raise ValueError(f"a Glob is a prefix ending in *, or *, not {self.pattern!r:.80}")

    def matches(self, permission: str) -> bool:
        return permission.startswith(self.pattern[:-1])


type PermissionKey = CommandRef[..., Any] | Tool | PermissionInfo | Glob
"""What an ``agent.permissions`` rule is for."""


def key_text(key: PermissionKey) -> str:
    """``key`` as displays show it: the Permission's name, or the pattern."""
    return key.pattern if isinstance(key, Glob) else key.name


_CORE = Provenance("core", None)

ATTACH = PermissionInfo(
    "agent-attach", "attach to kelpye and use the tools its Permissions allow", PermissionKind.COMMAND, _CORE
)
"""Attaching an Agent Session, provided by the core. Its ask is yes/no."""

_ADVISORY = " (advisory: the agent runs as you, so no is not a sandbox)"

ACP_PERMISSIONS: tuple[PermissionInfo, ...] = tuple(
    PermissionInfo(f"acp-{kind}", what + _ADVISORY, PermissionKind.ACP, _CORE)
    for kind, what in (
        ("read", "read files with its own tools"),
        ("edit", "edit files with its own tools"),
        ("delete", "delete files with its own tools"),
        ("move", "move or rename files with its own tools"),
        ("search", "search files with its own tools"),
        ("execute", "run commands or programs with its own tools"),
        ("think", "think or plan"),
        ("fetch", "fetch from the network with its own tools"),
        ("switch-mode", "switch its own mode, such as leaving plan mode"),
        ("other", "use one of its own tools of no listed kind"),
    )
)
"""One Permission per ACP ``ToolKind`` (``switch_mode`` is ``acp-switch-mode``),
provided by the core. Answers are advisory (see the module docstring)."""


@dataclass(frozen=True, slots=True)
class Decision:
    """The configured policy for a Permission, without session grants. ``key``
    is the text of the ``agent.permissions`` key that decided it, None when none matched;
    ``provenance`` is where that key was set."""

    permission: str
    policy: Policy
    key: str | None
    provenance: Provenance | None


class AgentPermissions(Protocol):
    """``PluginApi.agent_permissions``."""

    def all(self) -> Sequence[PermissionInfo]:
        """Every registered Command and Agent Tool, ``ATTACH`` and ``ACP_PERMISSIONS``."""
        ...

    def decide(self, permission: str) -> Decision:
        """The configured policy for ``permission``, which needn't be registered."""
        ...

    def answerer(self) -> Answerer:
        """The ``answerer`` for a dispatcher's prompt that picks a Command:
        the running Command's source (``USER`` for the user, the session
        for an Agent Session or one acting within it, ``USER`` for another
        agent-marked actor, else ``ANYONE``). Call it from the Command's
        body or an ``Ask``'s ``using``."""
        ...


__all__ = [
    "ACP_PERMISSIONS", "ATTACH", "MAX_CONSEQUENCE", "AgentPermissions", "Decision", "Glob", "HasPermission", "PermissionDenied",
    "PermissionInfo", "PermissionKey", "PermissionKind", "Policy", "Tool", "key_text",
]
