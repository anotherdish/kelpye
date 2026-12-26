"""Harnesses: the coding agent CLIs a user runs in kelpye's terminals, such as
Claude Code (``AgentSessions.launch``).

A ``Harness`` says how to run one. The base class runs any command; an adapter
for a CLI kelpye knows overrides ``command`` to hand it kelpye's tools. It
configures that one launch, by flags, environment and files in a private
directory, never the CLI's own configuration.

The core calls ``command`` once per launch and keeps nothing of the harness, so
an adapter may be a Plugin's.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from kelpye.interfaces.runtime.agent_sessions import BRIDGE_NAME, McpServer

HARNESS_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,31}")
"""It becomes the Owner Label ``agent:<name>#<n>``."""
HARNESS_SYNC = "agent-harness-sync"
"""The tool a ``linked`` adapter calls over and over from inside its harness, with
what the harness is doing. The core answers it with the user's next question,
which the adapter puts in the harness's own queue (``AgentSessions.ask``)."""
MAX_PROMPT = 32_000
"""Characters of a first question; Linux takes at most 128 KiB in one argument."""
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


@dataclass(frozen=True, slots=True)
class HarnessStart:
    """One launch, as the core prepared it.

    ``dir`` is private to it and removed with its Agent Session. ``servers``
    are the MCP servers to hand over: kelpye's MCP Bridge, unless this kelpye
    serves no socket, then those Plugins offer (``McpOffer``). Their ``env``
    holds secrets, so it never goes in an argument, which any user can read.
    ``prompt`` holds no control characters but newline and tab, and starts
    with a space, so it is never read as an option or a subcommand."""

    dir: Path
    servers: tuple[McpServer, ...] = ()
    prompt: str | None = None
    resume: bool = False


@dataclass(frozen=True, slots=True)
class HarnessCommand:
    """How to run it: the arguments after its program, which the core finds
    from ``Harness.argv[0]``. ``files`` are written to ``HarnessStart.dir``
    first, by their paths in it, readable by the user alone; ``servers`` names
    those it hands over. ``linked``: it also set the harness up to call
    ``HARNESS_SYNC`` through the MCP Bridge."""

    args: tuple[str, ...]
    env: Mapping[str, str] = field(default_factory=dict, repr=False)
    files: Mapping[str, bytes] = field(default_factory=dict, repr=False)
    servers: tuple[str, ...] = ()
    linked: bool = False


@dataclass(frozen=True, repr=False)
class Harness:
    """A command to run. ``argv[0]`` is a program looked up on ``PATH``, or an
    absolute path. ``env`` is added to its environment and never shown.
    ``takes_prompt``: it takes the first question as its last argument.
    ``resume`` are the arguments that open its own list of earlier
    conversations, None when it has none. Raises ValueError for an empty
    ``argv``, a NUL or an invalid variable name."""

    argv: tuple[str, ...]
    env: Mapping[str, str] = field(default_factory=dict)
    takes_prompt: bool = False
    resume: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        for given in (self.argv, self.resume or ("-",)):
            if isinstance(given, str) or not given or not all(isinstance(a, str) and a and "\0" not in a for a in given):
                raise ValueError("a Harness's arguments are a tuple of non-empty strings without NUL")
        for k, v in self.env.items():
            if not isinstance(k, str) or not _ENV_NAME.fullmatch(k) or not isinstance(v, str) or "\0" in v:
                raise ValueError(f"invalid environment variable {k!r:.40} for a Harness")
        object.__setattr__(self, "argv", tuple(self.argv))
        object.__setattr__(self, "env", MappingProxyType(dict(self.env)))

    def __repr__(self) -> str:
        return f"{type(self).__name__}(argv={self.argv!r}, env={dict.fromkeys(self.env, '<hidden>')!r})"

    def command(self, start: HarnessStart) -> HarnessCommand:
        """What to run for ``start``. An unknown CLI can't be told about MCP
        servers, but one set up to run ``kelpye-core mcp`` itself passes on
        the bridge's environment, which joins it to this Agent Session."""
        bridge = next((s for s in start.servers if s.name == BRIDGE_NAME), None)
        return HarnessCommand((*self.argv[1:], *self.ending(start)), dict(bridge.env) if bridge is not None else {})

    def ending(self, start: HarnessStart) -> tuple[str, ...]:
        """The arguments that resume or ask."""
        if start.resume:
            return self.resume or ()
        return (start.prompt,) if start.prompt is not None and self.takes_prompt else ()


__all__ = ["HARNESS_NAME", "HARNESS_SYNC", "MAX_PROMPT", "Harness", "HarnessCommand", "HarnessStart"]
