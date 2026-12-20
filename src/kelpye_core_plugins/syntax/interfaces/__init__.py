"""The bundled ``syntax`` Plugin's contract: tree-sitter Grammars (CONTEXT.md),
installed at runtime from a Grammar Bundle, verified, and listed with where
each came from. This Plugin owns the grammar cache; highlighting with them
is ``highlight.py``.

A Grammar loaded in this process is never unloaded. After an install
replaces the library of one already loaded, the Plugin raises a
WARNING notification, ``syntax-grammars-install`` says so in its result and
``syntax-grammars-show`` lists it as needing a restart: the new library is used
only after kelpye restarts.

The store. The Plugin holds one native grammar store
(``kelpye._native.GrammarStore``, native/src/interfaces/grammar.rs) over
``syntax.cache_dir``, made when the Plugin activates and again after a load
changes that Setting. A store refuses a cache directory another user could
write, or under one (``"cache"``, naming it and the ``chmod`` that fixes
it; a group counts as another user unless it is the user's private group,
and a sticky directory such as ``/tmp`` is allowed above the cache), when it
is made (the Plugin then raises a WARNING notification, and every Command fails
with that ``GrammarError`` until the Setting changes) and at each operation
after. Loading a Grammar never downloads, and only a library matching the
digest recorded when it was installed is ever loaded: while a directory
tree-sitter-language-pack would load libraries from unverified
(``TREE_SITTER_LANGUAGE_PACK_LIBS_DIR``, or the one built into kelpye)
holds any file, loads and the inventory (so ``syntax-grammars-show``) fail as
``"integrity"``, naming it.

The ``Grammars`` Service, provided at GLOBAL, is load-only: other Plugins
and engines get the store's ``GrammarLoader`` and the inventory, never
installing or cleaning. Those stay with this Plugin: its Commands, and
installing when a load ends.

Installing when a load ends. When a load (startup or ``config-reload``)
ends (``LoadEnded``) with ``syntax.enabled`` true at GLOBAL, the Plugin
installs the missing ones of ``syntax.languages`` as ``syntax.install``
says:

- ``"auto"``: installs without asking while the store's trust is
  ``"embedded"`` (the bundle must match a digest built into kelpye), and
  the install itself refuses any other trust (``require_embedded``), so a
  change between checking and installing can't weaken it; otherwise it
  asks, as for ``"ask"``.
- ``"ask"``: asks the user in a Prompt naming the Grammars, the source and
  the trust: yes or no. "no" isn't asked again for those Grammars until the
  next load. With no Client to ask, nothing is installed and nothing is
  reported.
- ``"never"``: installs nothing on its own. ``syntax-grammars-install``
  still installs: running it is the consent ``syntax.install`` stands in
  for, and an Agent Session's run is still checked as its Agent
  Permissions.

``KELPYE_OFFLINE`` (set in kelpye's environment to anything but ``0``, for
air-gapped machines and CI) keeps installs from the release or a mirror off
the network: when a load ends, the missing Grammars are declined (listed as
``KELPYE_OFFLINE is set``) under ``auto`` and ``ask`` alike, and
``syntax-grammars-install`` fails with ``GrammarError`` ``"network"`` saying
so, before asking or any Event, unless every Grammar it names is installed.
A local directory source installs as usual.

An install runs on a worker thread, never on the event loop and never
holding the GIL, so the UI keeps going while it downloads; its progress is
the three Events below. At most one install runs at a time; another waits
for it. An install that fails changes nothing in the cache, is reported as
a WARNING notification and isn't retried until asked again.

Sources (``syntax.install_from``): None installs from the release of
tree-sitter-language-pack this kelpye was built with, on GitHub; an
``https://`` URL of a directory serving that release's assets installs from
a mirror; an absolute path of a directory holding them installs offline.
Every source is verified the same way, so a mirror is as trusted as the
release host. ``syntax.install``, ``syntax.install_from`` and
``syntax.cache_dir`` are read globally and set only by the user's config
code (``user_only``): no Directory Config, Plugin or Agent Session sets
them.

Commands:

- ``syntax-grammars-install(names=())``: install ``names``, or the missing
  ones of ``syntax.languages`` when empty. Asking for it is the user's
  consent, so ``syntax.install`` doesn't apply, even ``"never"``; while trust isn't
  ``"embedded"`` it asks to confirm first (``Unattended`` in an unattended
  run). Waits for the install and returns the text shown. Names are
  checked before anything else (``GrammarError`` ``"invalid-name"`` or
  ``"unknown"``, with no Event).
- ``syntax-grammars-show(all=False)``: show, in the read-only ``*grammars*``
  Buffer, the pack version, the trust, the cache directory, the install
  policy and the Grammars it declined (``never``, disabled, or a "no" to
  ``ask``) since the last load, and each Grammar
  in ``syntax.languages`` or installed (every known one with ``all``):
  installed or not, its library's SHA-256, its origin (source, trust,
  bundle SHA-256, or "installed outside kelpye") and its licence,
  repository and revision. Returns the text shown.
- ``syntax-grammars-clean()``: remove every installed Grammar from the
  cache; Grammars already loaded stay in use until kelpye restarts.
  Returns the names removed.

Agent Tool ``agent-syntax-grammars-list`` (read-only, ``{"all": bool}``): the
same inventory as JSON, ``Inventory`` with ``cache_dir`` as a string. The
Commands and Tool are configured only through ``agent.permissions``;
``SyntaxPlugin.agent_permissions`` allows listing and makes installing and
cleaning prompt.

Spans: the store's ``native.grammar.*`` spans hang under the Command or
Event delivery that called it, with download sizes and durations;
``native.grammar.load`` records the Grammar's name as the ``grammar``
Label. Never a path or URL.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from kelpye._native import GrammarError as GrammarError  # raised by the store and every Command
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.runtime.events import Event
from kelpye.interfaces.text.buffer import BufferId

if TYPE_CHECKING:
    from kelpye._native import FailureKind, GrammarLoader

PLUGIN = "syntax"
INSTALL_COMMAND = "syntax-grammars-install"  # (names: tuple[str, ...] = ())
LIST = "syntax-grammars-show"  # (all: bool = False)
CLEAN = "syntax-grammars-clean"
AGENT_LIST = "agent-syntax-grammars-list"
BUFFER_NAME = "*grammars*"

type GrammarName = str
"""A Grammar's name as tree-sitter-language-pack spells it, such as ``python``
or ``c_sharp``, or an alias of one (``shell``); matches ``GRAMMAR_NAME``."""

GRAMMAR_NAME = re.compile(r"[a-z0-9_]{1,32}\Z")

type InstallPolicy = Literal["auto", "ask", "never"]

type Trust = Literal["embedded", "stale-table", "custom-manifest"]
"""What vouches for a Grammar Bundle's bytes:

- ``"embedded"``: a digest built into kelpye, as well as the manifest's.
- ``"stale-table"``: only the manifest's, because the built-in digests are
  for another release (a development build).
- ``"custom-manifest"``: only the manifest's, because
  ``TREE_SITTER_LANGUAGE_PACK_MANIFEST_URL`` is set in kelpye's
  environment.
"""

MAX_LANGUAGES = 512

@dataclass(frozen=True, slots=True)
class LanguageEntry:
    """One entry of ``syntax.languages``. A bare name in config is
    ``LanguageEntry(name)``; a ``{name, files}`` table is how config
    overrides which files use a Grammar. Parsing reads it, installing
    doesn't."""

    name: GrammarName
    files: tuple[str, ...] | None = None
    """Glob patterns matched against a file's name. They replace the pack's
    own extensions for this Grammar, so ``{name = "javascript", files =
    ["*.mjs"]}`` is no longer used for ``.js`` files. None: the pack's
    extensions."""

    def matches(self, file_name: str, detected: GrammarName | None) -> bool:
        """Whether a file named ``file_name`` (no directory) uses this
        Grammar. ``detected`` is the pack's Grammar for that file name
        (``GrammarLoader.detect``)."""
        if self.files is not None:
            return any(fnmatchcase(file_name, pattern) for pattern in self.files)
        return detected == self.name


@dataclass(frozen=True, slots=True)
class Origin:
    """How a store installed a Grammar. ``source`` is ``"release"``, an
    ``https://`` URL or an absolute path."""

    source: str
    trust: Trust
    bundle_sha256: str


@dataclass(frozen=True, slots=True)
class GrammarStatus:
    """One Grammar the build knows. ``library_sha256`` is None when it isn't
    installed; ``origin`` is None when no kelpye store installed it (another
    program sharing the cache did). ``wanted``: ``syntax.languages`` names
    it."""

    name: GrammarName
    library_sha256: str | None
    origin: Origin | None
    wanted: bool
    license: str | None = None
    repo: str | None = None
    rev: str | None = None

    @property
    def installed(self) -> bool:
        return self.library_sha256 is not None


@dataclass(frozen=True, slots=True)
class Inventory:
    """The cache as it is now. ``trust`` is what an install would have;
    ``grammars`` are every Grammar the build knows, by name."""

    pack_version: str
    trust: Trust
    cache_dir: Path
    grammars: tuple[GrammarStatus, ...]


@dataclass(frozen=True, slots=True)
class Installed:
    name: GrammarName
    library_sha256: str


# --- Events: scope GLOBAL_PATH; ``install`` pairs a start with its end --------


@dataclass(frozen=True, kw_only=True)
class GrammarInstallStarted(Event):
    """An install began. ``reason``: a Command run, ``auto`` or a yes to
    ``ask``."""

    install: int
    names: tuple[GrammarName, ...]
    source: str
    trust: Trust
    reason: Literal["command", "auto", "ask"]


@dataclass(frozen=True, kw_only=True)
class GrammarInstallEnded(Event):
    """An install ended: ``installed`` holds every Grammar asked for, or
    ``failure`` and ``message`` say why none of the missing ones was
    installed. ``trust`` is what the bundle was verified with, None when
    nothing was verified; ``bundle_sha256`` is None when nothing was
    fetched."""

    install: int
    installed: tuple[Installed, ...]
    trust: Trust | None
    bundle_sha256: str | None
    failure: FailureKind | None
    message: str = ""


@dataclass(frozen=True, kw_only=True)
class GrammarsCleaned(Event):
    """``syntax-grammars-clean`` removed ``removed`` from ``cache_dir``."""

    removed: tuple[GrammarName, ...]
    cache_dir: Path


class Grammars(ABC):
    """The ``syntax`` Plugin's Service, provided at GLOBAL: loading Grammars,
    for other Plugins and engines. Load-only: installing and cleaning stay
    with the Plugin's Commands."""

    @property
    @abstractmethod
    def loader(self) -> GrammarLoader:
        """The store's load-only handle, for engines that load Grammars.
        Raises GrammarError when the cache was refused."""
        ...

    @abstractmethod
    def inventory(self) -> Inventory:
        """Reads the cache only. Raises GrammarError."""
        ...


def _list(value: Any, what: str) -> Sequence[Any]:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{what}: a list, not {type(value).__name__}")  # noqa: TRY004 (Setting validators raise ValueError)
    return value


def _entry(item: Any) -> LanguageEntry:
    if isinstance(item, LanguageEntry):
        item = {"name": item.name, "files": item.files}
    table = {"name": item} if isinstance(item, str) else item
    if not isinstance(table, Mapping) or set(table) - {"name", "files"}:
        raise ValueError(f"not a grammar name or {{name, files}} table: {item!r:.80}")
    name, files = table.get("name"), table.get("files")
    if not isinstance(name, str) or not GRAMMAR_NAME.match(name):
        raise ValueError(f"not a grammar name: {name!r:.60}")
    if files is not None:
        files = tuple(_list(files, "files"))
        if not files or not all(isinstance(f, str) and f and f.isprintable() for f in files):
            raise ValueError("files: a non-empty list of non-empty, printable glob patterns")
    return LanguageEntry(name, files)


def _languages(value: Any) -> tuple[LanguageEntry, ...]:
    items = _list(value, "languages")
    if len(items) > MAX_LANGUAGES:
        raise ValueError(f"at most {MAX_LANGUAGES} languages")
    entries = tuple(_entry(item) for item in items)
    names = [e.name for e in entries]
    if len(set(names)) != len(names):
        raise ValueError("a grammar is listed twice")
    return entries


def _policy(value: Any) -> InstallPolicy:
    if value not in ("auto", "ask", "never"):
        raise ValueError(f"must be auto, ask or never, not {value!r:.40}")
    return value


def _absolute(value: Any) -> str:
    if not isinstance(value, str) or not value.isprintable() or not Path(value).is_absolute():
        raise ValueError(f"not an absolute path: {value!r:.80}")
    return value


def _source(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str) and "://" in value:
        if not value.startswith("https://") or not value.isprintable() or len(value) > 2048:
            raise ValueError(f"a mirror must be an https:// URL: {value!r:.80}")
        return value
    return _absolute(value)


def _cache_dir(value: Any) -> str | None:
    return None if value is None else _absolute(value)


ENABLED: Setting[bool] = Setting(
    f"{PLUGIN}.enabled", bool, True,
    "Whether Grammars are used where this is read; false at GLOBAL also stops installs when a load ends.",
    read_at="buffer",
)
LANGUAGES: Setting[tuple[LanguageEntry, ...]] = Setting(
    f"{PLUGIN}.languages", tuple,
    tuple(LanguageEntry(n) for n in ("python", "rust", "javascript", "typescript", "json", "toml", "yaml",
                                     "markdown", "bash", "c")),
    "The Grammars to have installed: names such as python, or {name, files} tables whose files globs replace "
    "the pack's extensions for that Grammar.",
    read_at="global", validate=_languages,
)
INSTALL: Setting[InstallPolicy] = Setting(
    f"{PLUGIN}.install", str, "ask",
    "Installing missing syntax.languages when config loads: auto (without asking, only when verified against a "
    "digest built into kelpye; else asks), ask, or never. syntax-grammars-install installs even with never. "
    "With KELPYE_OFFLINE set in the environment, nothing is downloaded: install_from a local directory instead.",
    read_at="global", user_only=True, validate=_policy,
)
INSTALL_FROM: Setting[str | None] = Setting(
    f"{PLUGIN}.install_from", object, None,
    "Where Grammars are installed from: None for the tree-sitter-language-pack release on GitHub, an https:// URL "
    "of a mirror of it, or an absolute path of a directory holding its parsers.json and bundle. Always verified.",
    read_at="global", user_only=True, validate=_source,
)
CACHE_DIR: Setting[str | None] = Setting(
    f"{PLUGIN}.cache_dir", object, None,
    "The base directory of the grammar cache, which must be private to you: None for the pack's default "
    "(~/.cache/tree-sitter-language-pack).",
    read_at="global", user_only=True, validate=_cache_dir,
)



@dataclass(frozen=True, kw_only=True)
class SyntaxParsed(Event):
    """A parse past the budget landed on a native worker for ``buffer``, so
    its Views are drawn again with the new tree (highlight.py). Scope: the Buffer's."""

    buffer: BufferId
    grammar: GrammarName


SETTINGS = (ENABLED, LANGUAGES, INSTALL, INSTALL_FROM, CACHE_DIR)
EVENTS = (GrammarInstallStarted, GrammarInstallEnded, GrammarsCleaned, SyntaxParsed)
