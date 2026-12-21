"""The ``lsp`` Plugin's contract: language servers as Providers of the
``lang`` Requests.

A server is a ``ServerSpec`` under a name in ``lsp.servers`` (code only;
the ``CATALOGUE`` is its default). ``lsp.language_servers`` names, per Buffer
Type, the servers its Buffers are opened with. Servers are the user's own
programs on the Buffer's Host (``Host.which`` or an absolute path); kelpye
never downloads one.

One Language Client runs per (Host, server, root) (``interfaces/client.py``);
the root is the nearest directory holding one of the spec's
``root_markers``, else the Buffer's Workspace root, else, for a
``single_file`` server, the Buffer's directory. Unless the root is trusted
(``Workspaces.trust_of``) the user is asked first (``Workspaces.ask_trust``), once
per (Host, root, server) per session; the program is looked up skipping
``PATH`` entries inside an untrusted Workspace, and the ask warns when it
still lies inside one. Revoking trust stops the clients beneath it.

What a server sends is untrusted: its log is sanitized and bounded
(``MAX_LOG_BYTES``) and its messages and prompts carry the Owner Label
``lsp:<server>``.

Commands: ``lsp-servers-show`` lists the Buffer's servers and every client, with
resolved commands; ``lsp-start``, ``lsp-stop`` and ``lsp-restart`` act on
the current Buffer's servers. The ``agent-lsp-servers-list`` Agent Tool reads the
same listing.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import KW_ONLY, dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Any

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.runtime.provider import Request
from kelpye.interfaces.runtime.trace import LABEL
from kelpye.interfaces.text.buffer_type import BufferType
from kelpye_core_plugins.lsp.interfaces.jsonrpc import Json

PLUGIN = "lsp"

LSP_SERVERS = "lsp-servers-show"  # () -> the *lsp-servers* Buffer's name, shown in the current View
LSP_START = "lsp-start"  # (server: str | None) -> the current Buffer's servers; asks again if untrusted
LSP_STOP = "lsp-stop"  # (server: str | None)
LSP_RESTART = "lsp-restart"  # (server: str | None); resets the crash backoff
AGENT_LSP_SERVERS = "agent-lsp-servers-list"

MAX_LOG_BYTES = 1024 * 1024
"""A client's log Buffer keeps the last this many bytes (UTF-8)."""

LOG_BUFFER = "*lsp-log {server} {n}*"
"""The name of a client's log Buffer; kept across restarts of that client."""

LABEL_PREFIX = "lsp:"
"""Server-originated UI (messages, prompts, progress) is labelled ``lsp:<server>``."""


class Trace(StrEnum):
    OFF = "off"  # stderr and lifecycle only
    MESSAGES = "messages"  # plus every JSON-RPC message


def _no_nul(value: str) -> bool:
    return isinstance(value, str) and "\0" not in value


@dataclass(frozen=True)
class ServerSpec:
    """How to run one language server.

    - ``command``: argv; ``command[0]`` is a program name looked up on the
      Host's ``PATH`` or an absolute path.
    - ``root_markers``: file or directory names whose nearest holder is the
      root.
    - ``single_file``: without a root, run for the Buffer's directory with no
      workspace folders; else such Buffers aren't opened (``NO_ROOT``).
    - ``env``: added to the server's environment.
    - ``init_options``: ``initializationOptions``.
    - ``settings``: what ``workspace/configuration`` answers, overlaid by
      ``lsp.settings``.
    - ``language_ids``: Buffer Type name -> LSP ``languageId``; by default
      the type's name.
    - ``exclude``: ``lang`` Request types this server is never asked.

    Raises ValueError for an empty ``command`` or program, a NUL anywhere, an
    env name that is empty or holds ``=``, or a marker that is empty or holds
    ``/``.
    """

    command: tuple[str, ...]
    root_markers: tuple[str, ...] = ()
    _: KW_ONLY
    single_file: bool = False
    env: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    init_options: Json = field(default_factory=dict)
    settings: Json = field(default_factory=dict)
    language_ids: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    exclude: frozenset[type[Request[Any]]] = frozenset()

    def __post_init__(self) -> None:
        if not self.command or not self.command[0] or not all(_no_nul(a) for a in self.command):
            raise ValueError("command: a non-empty argv of strings without NUL")
        if not all(_no_nul(k) and k and "=" not in k and _no_nul(v) for k, v in self.env.items()):
            raise ValueError("env: NAME = value strings, without NUL or = in names")
        if not all(_no_nul(m) and m and "/" not in m for m in self.root_markers):
            raise ValueError("root_markers: names without / or NUL")
        object.__setattr__(self, "env", MappingProxyType(dict(self.env)))
        object.__setattr__(self, "language_ids", MappingProxyType(dict(self.language_ids)))

    def language_id(self, type: BufferType) -> str:
        return self.language_ids.get(type.name, type.name)


_PYTHON = ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt")

CATALOGUE: Mapping[str, ServerSpec] = MappingProxyType({
    "pyright": ServerSpec(("pyright-langserver", "--stdio"), (*_PYTHON, "pyrightconfig.json"), single_file=True),
    "ruff": ServerSpec(("ruff", "server"), (*_PYTHON, "ruff.toml", ".ruff.toml"), single_file=True),
    "rust-analyzer": ServerSpec(("rust-analyzer",), ("Cargo.toml",)),
    "gopls": ServerSpec(("gopls",), ("go.work", "go.mod"), single_file=True),
    "clangd": ServerSpec(("clangd",), ("compile_commands.json", "compile_flags.txt", ".clangd"), single_file=True),
    "typescript-language-server": ServerSpec(
        ("typescript-language-server", "--stdio"), ("tsconfig.json", "jsconfig.json", "package.json"),
        single_file=True, language_ids={"tsx": "typescriptreact", "jsx": "javascriptreact"}),
})
"""Specs for common servers, none used until ``lsp.language_servers`` names them."""


def _servers(value: object) -> Mapping[str, ServerSpec]:
    if not isinstance(value, Mapping) or not all(
        isinstance(k, str) and LABEL.fullmatch(k) and isinstance(v, ServerSpec) for k, v in value.items()
    ):
        raise ValueError(f"a table of server name ({LABEL.pattern}) -> ServerSpec")
    return dict(value)


def _names(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or not all(isinstance(n, str) and LABEL.fullmatch(n) for n in value):
        raise ValueError("a list of server names")
    return tuple(value)


def _settings(value: object) -> Mapping[str, Json]:
    if not isinstance(value, Mapping) or not all(isinstance(k, str) and isinstance(v, dict)
                                                 for k, v in value.items()):
        raise ValueError("a table of server name -> settings table")
    return dict(value)


def _trace(value: object) -> Trace:
    try:
        return Trace(value)
    except ValueError:
        raise ValueError(f"one of {', '.join(Trace)}") from None


def _positive_int(value: object) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError("a whole number above 0")
    return value


def _positive_seconds(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError("a number of seconds above 0")
    return float(value)


SERVERS: Setting[Mapping[str, ServerSpec]] = Setting(
    f"{PLUGIN}.servers", dict, CATALOGUE, "Language servers by name: how to run each (ServerSpec).",
    read_at="global", code_only=True, merge=True, validate=_servers)
LANGUAGE_SERVERS: Setting[tuple[str, ...]] = Setting(
    f"{PLUGIN}.language_servers", tuple, (),
    "The servers a Buffer is opened with, by name from lsp.servers; set per Buffer Type. A file adopted "
    "from a Workspace also reads that Workspace's directories.",
    read_at="buffer", validate=_names, tooling=True)
SETTINGS: Setting[Mapping[str, Json]] = Setting(
    f"{PLUGIN}.settings", dict, {},
    "Per server name, settings merged over its spec's for workspace/configuration.",
    read_at="directory", validate=_settings)
TRACE: Setting[Trace] = Setting(
    f"{PLUGIN}.trace", str, Trace.OFF, "What a server's log Buffer shows: off (stderr and lifecycle) or messages.",
    read_at="global", validate=_trace)
MAX_MESSAGE_BYTES: Setting[int] = Setting(
    f"{PLUGIN}.max_message_bytes", int, 64 * 1024 * 1024,
    "The largest message a server may send; a bigger one ends its connection.",
    read_at="global", validate=_positive_int)
IDLE_SECONDS: Setting[float] = Setting(
    f"{PLUGIN}.idle_seconds", float, 300.0, "Seconds a server keeps running after its last document closes.",
    read_at="global", validate=_positive_seconds)

ALL_SETTINGS = (SERVERS, LANGUAGE_SERVERS, SETTINGS, TRACE, MAX_MESSAGE_BYTES, IDLE_SECONDS)
