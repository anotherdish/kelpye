"""The ``syntax`` Plugin's behaviour (``syntax/interfaces``)."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from kelpye import _native
from kelpye.interfaces.config.scope import GLOBAL_PATH
from kelpye.interfaces.runtime.agent import AgentTool, ToolContext
from kelpye.interfaces.runtime.command import CommandContext, command
from kelpye.interfaces.runtime.events import ClientAttached, EventRecord, LoadEnded
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.agent import Json, JsonObject, ToolResult
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.prompt import USER, PromptCancelled
from kelpye.interfaces.ui.view import Direction
from kelpye_core_plugins.syntax.interfaces import (
    AGENT_LIST,
    BUFFER_NAME,
    CACHE_DIR,
    CLEAN,
    ENABLED,
    GRAMMAR_NAME,
    INSTALL,
    INSTALL_COMMAND,
    INSTALL_FROM,
    LANGUAGES,
    LIST,
    GrammarError,
    GrammarInstallEnded,
    GrammarInstallStarted,
    Grammars,
    GrammarsCleaned,
    GrammarStatus,
    Installed,
    Inventory,
    Origin,
    Trust,
)

if TYPE_CHECKING:
    from kelpye._native import GrammarLoader, NativeInventory, NativeTrust

OFFLINE_ENV = "KELPYE_OFFLINE"  # the syntax interface says what it does

type Reason = Literal["command", "auto", "ask"]

_TRUST_TEXT: dict[str, str] = {
    "embedded": "embedded (a digest built into kelpye, and the release manifest's)",
    "stale-table": "stale-table (only the release manifest's digest: kelpye's built-in digests are for another release)",
    "custom-manifest": "custom-manifest (only the manifest's digest: TREE_SITTER_LANGUAGE_PACK_MANIFEST_URL is set)",
}


def _offline() -> bool:
    return os.environ.get(OFFLINE_ENV, "") not in ("", "0")


def _trust(native: NativeTrust) -> Trust:
    return native[0]


def _origin(native: Any) -> Origin | None:
    if native is None:
        return None
    source, trust, bundle = native
    return Origin(source, _trust(trust), bundle)


def _status_json(g: GrammarStatus) -> dict[str, Json]:
    origin: Json = None
    if g.origin is not None:
        origin = {"source": g.origin.source, "trust": g.origin.trust, "bundle_sha256": g.origin.bundle_sha256}
    return {"name": g.name, "library_sha256": g.library_sha256, "origin": origin, "wanted": g.wanted,
            "license": g.license, "repo": g.repo, "rev": g.rev}


class SyntaxGrammars:
    """The Plugin's state: its grammar store, what it declined since the
    last load, and the install running now."""

    def __init__(self, api: PluginApi) -> None:
        self._api = api
        self._store: _native.GrammarStore | None = None
        self._store_dir: str | None = None
        self._store_error: GrammarError | None = None
        self._lock = asyncio.Lock()
        self._installs = 0
        self._declined: dict[str, str] = {}  # name: why, since the last load
        self._asking: tuple[str, ...] = ()  # missing Grammars to ask about once a Client attaches
        self._buffers: dict[str, Buffer] = {}
        self._loaded: dict[str, str | None] = {}  # Grammar: library SHA-256 when first loaded in this process
        self._restart: set[str] = set()  # loaded Grammars reinstalled since: a restart uses the new library

    # --- the store ---------------------------------------------------------------------------

    def store(self) -> _native.GrammarStore:
        """The store over ``syntax.cache_dir``, made again when it changed.
        Raises the GrammarError that refused the cache."""
        cache_dir = self._api.settings.get(CACHE_DIR)
        if self._store is None or cache_dir != self._store_dir:
            self._store, self._store_dir, self._store_error = None, cache_dir, None
            try:
                self._store = _native.GrammarStore(cache_dir)
            except GrammarError as e:
                self._store_error = e
        if self._store is None:
            assert self._store_error is not None
            raise self._store_error
        return self._store

    def wanted(self) -> tuple[str, ...]:
        return tuple(e.name for e in self._api.settings.get(LANGUAGES))

    def inventory(self) -> Inventory:
        return self._inventory(self.store().inventory())

    def _inventory(self, native: NativeInventory) -> Inventory:
        version, trust, cache_dir, grammars = native
        wanted = set(self.wanted())
        return Inventory(version, _trust(trust), Path(cache_dir), tuple(
            GrammarStatus(name, sha, _origin(origin), name in wanted, license, repo, rev)
            for name, sha, origin, license, repo, rev in grammars))

    def missing(self) -> tuple[str, ...]:
        """The Grammars ``syntax.languages`` names that aren't installed. Raises GrammarError."""
        installed = {g.name for g in self.inventory().grammars if g.installed}
        return tuple(n for n in self.wanted() if n not in installed)

    def _source(self) -> str | None:
        return self._api.settings.get(INSTALL_FROM)

    def _offline(self) -> bool:
        """Whether ``KELPYE_OFFLINE`` keeps installs from the source off the network."""
        source = self._source()
        return _offline() and (source is None or source.startswith("https://"))

    def _refuse_offline(self, names: tuple[str, ...]) -> None:
        """Raise GrammarError ``network`` when installing ``names`` would download while offline."""
        if not self._offline():
            return
        installed = {g.name for g in self.inventory().grammars if g.installed}
        if any(n not in installed for n in names):
            raise GrammarError("network", f"{OFFLINE_ENV} is set, so kelpye downloads no grammars: unset it, or set "
                                          f"{INSTALL_FROM.name} to a local release directory")

    def note_loaded(self, name: str) -> None:
        """``name`` is loaded in this process; tree-sitter-language-pack never
        unloads it, so a later reinstall takes effect only after a restart."""
        if name in self._loaded:
            return
        try:
            shas = {g.name: g.library_sha256 for g in self.inventory().grammars}
        except GrammarError:
            shas = {}
        self._loaded[name] = shas.get(name)

    def _reinstalled(self, installed: tuple[Installed, ...]) -> tuple[str, ...]:
        """The loaded Grammars ``installed`` replaced with another library; warns about them."""
        stale = tuple(i.name for i in installed if i.name in self._loaded and self._loaded[i.name] != i.library_sha256)
        if stale:
            self._restart.update(stale)
            self._api.notifications.notify(f"restart kelpye to use the newly installed {', '.join(stale)} grammar"
                                           f"{'s' if len(stale) > 1 else ''}: a loaded grammar stays in use until then", Level.WARNING)
        return stale

    # --- installing --------------------------------------------------------------------------

    async def check_names(self, names: tuple[str, ...]) -> None:
        """Raise GrammarError (``invalid-name``, ``unknown``) for a name that
        can't be installed, before anything else happens."""
        for name in names:
            if not isinstance(name, str) or not GRAMMAR_NAME.match(name):
                raise GrammarError("invalid-name", f"not a grammar name: {name!r:.60}")
        known = {g.name for g in self.inventory().grammars}
        store = self.store()
        for name in names:
            if name not in known:  # an alias, or unknown: loading tells which, and never downloads
                try:
                    await asyncio.to_thread(store.load, name)
                except GrammarError as e:
                    if e.kind == "unknown":
                        raise

    async def install(self, names: tuple[str, ...], reason: Reason) -> tuple[Installed, ...]:
        """Install ``names`` on a worker thread, one install at a time, with
        the Started and Ended Events. Raises GrammarError."""
        async with self._lock:
            self._refuse_offline(names)
            store = self.store()
            trust = _trust(store.trust())
            source = self._source()
            self._installs += 1
            install = self._installs
            self._api.emit(GrammarInstallStarted(scope=GLOBAL_PATH, install=install, names=names,
                                                 source=source or "release", trust=trust, reason=reason))
            try:
                with self._api.span("syntax.install", grammars=len(names)):
                    report = await asyncio.to_thread(store.install, names, source,
                                                     require_embedded=reason == "auto")
            except GrammarError as e:
                self._api.emit(GrammarInstallEnded(
                    scope=GLOBAL_PATH, install=install, installed=(), bundle_sha256=None, failure=e.kind,
                    trust=trust if e.kind == "integrity" else None, message=e.reason))
                raise
            installed = tuple(Installed(n, sha) for n, sha in report[3])
            self._api.emit(GrammarInstallEnded(scope=GLOBAL_PATH, install=install, installed=installed,
                                               trust=_trust(report[1]), bundle_sha256=report[2], failure=None))
            self._reinstalled(installed)
            return installed

    async def install_in_background(self, names: tuple[str, ...], reason: Reason) -> None:
        try:
            await self.install(names, reason)
        except GrammarError as e:
            self._api.notifications.notify(f"couldn't install the grammars {', '.join(names)}: {e}", Level.WARNING)

    def _install_label(self, names: tuple[str, ...], trust: Trust) -> str:
        source = self._source() or "the tree-sitter-language-pack release on GitHub"
        check = "a digest built into kelpye" if trust == "embedded" else f"only its manifest ({trust})"
        return f"Install the tree-sitter grammars {', '.join(names)} from {source}, checked against {check}? "

    async def ask(self) -> None:
        """Ask the active Client's user about the Grammars waiting to be asked about."""
        names, client = self._asking, self._api.active_client()
        if not names or client is None:
            return
        self._asking = ()
        try:
            trust = _trust(self.store().trust())
            yes = await client.prompt.confirm(self._install_label(names, trust), answerer=USER)
        except PromptCancelled:
            yes = False
        if yes:
            await self.install_in_background(names, "ask")
        else:
            self._declined.update(dict.fromkeys(names, "you said no"))

    def load_ended(self, r: EventRecord[LoadEnded]) -> None:
        """Install the missing ``syntax.languages`` as ``syntax.install`` says."""
        self._declined.clear()
        self._asking = ()
        try:
            missing = self.missing()
        except GrammarError as e:
            self._api.notifications.notify(f"the grammar cache can't be used: {e}", Level.WARNING)
            return
        if not missing:
            return
        policy = self._api.settings.get(INSTALL)
        if not self._api.settings.get(ENABLED):
            self._declined.update(dict.fromkeys(missing, "syntax.enabled is false"))
        elif policy == "never":
            self._declined.update(dict.fromkeys(missing, "syntax.install is never"))
        elif self._offline():
            self._declined.update(dict.fromkeys(missing, f"{OFFLINE_ENV} is set"))
        elif policy == "auto" and _trust(self.store().trust()) == "embedded":
            self._api.spawn_task(self.install_in_background(missing, "auto"), name="syntax-install")
        else:
            self._asking = missing
            if self._api.active_client() is not None:
                self._api.spawn_task(self.ask(), name="syntax-ask")

    def client_attached(self, r: EventRecord[ClientAttached]) -> None:
        if self._asking:
            self._api.spawn_task(self.ask(), name="syntax-ask")

    # --- listing -----------------------------------------------------------------------------

    def listing(self, inv: Inventory, *, all: bool = False) -> str:
        policy = self._api.settings.get(INSTALL)
        source = self._source() or "release (tree-sitter-language-pack on GitHub)"
        declined = ", ".join(f"{n} ({why})" for n, why in self._declined.items()) or "none"
        restart = (f"Restart kelpye to use the reinstalled {', '.join(sorted(self._restart))}: "
                   "a grammar loaded in this process stays in use until then" if self._restart else None)
        lines = [
            f"tree-sitter-language-pack {inv.pack_version}",
            f"Bundles are checked against: {_TRUST_TEXT.get(inv.trust, inv.trust)}",
            f"Cache: {inv.cache_dir}",
            f"Installing: syntax.install = {policy}, from {source}",
            f"Grammars declined since the last load: {declined}",
            *([restart] if restart else []),
            "",
        ]
        for g in inv.grammars:
            if not (all or g.wanted or g.installed):
                continue
            state = f"installed, library sha256 {g.library_sha256}" if g.installed else "not installed"
            lines.append(f"{g.name}: {state}{', wanted' if g.wanted else ''}"
                         f"{', restart needed' if g.name in self._restart else ''}")
            if g.installed:
                if g.origin is None:
                    lines.append("  origin: installed outside kelpye")
                else:
                    lines.append(f"  origin: {g.origin.source}, checked against {g.origin.trust}, "
                                 f"bundle sha256 {g.origin.bundle_sha256}")
            lines.append(f"  source: {g.license or 'licence unknown'}, {g.repo or 'repository unknown'}"
                         f"{f' at {g.rev}' if g.rev else ''}")
        return "\n".join(lines) + "\n"

    def show(self, ctx: CommandContext, text: str, name: str = BUFFER_NAME) -> None:
        """Put ``text`` in the read-only Buffer ``name`` and show it beside the run's View."""
        b = self._buffers.get(name)
        if b is None or self._api.buffers.get(b.id) is not b:
            b = self._buffers[name] = self._api.buffers.create(name, text=text, read_only=True)
        else:
            last = b.text.line_count - 1
            b.apply([TextEdit(Range(Position(0, 0), Position(last, len(b.text.line(last)))), text)])
        if not ctx.has_client or ctx.view.prompt or any(v.buffer is b for v in ctx.layout.views()):
            return
        ctx.layout.open(b, beside=ctx.view, side=Direction.DOWN, focus=False)

    # --- registration ------------------------------------------------------------------------

    def register(self) -> None:
        api = self._api

        @command(INSTALL_COMMAND, label="install grammars",
                 consequence="Downloads tree-sitter grammars, native code kelpye later loads")
        async def install_grammars(ctx: CommandContext, names: tuple[str, ...] = ()) -> str:
            """Install tree-sitter grammars by name, or the missing ones of syntax.languages."""
            names = tuple(names)
            await self.check_names(names)  # and a refused cache fails here, before anything starts
            if not names:
                names = self.missing()
                if not names:
                    return "Every grammar in syntax.languages is installed."
            self._refuse_offline(names)  # before asking to confirm
            trust = _trust(self.store().trust())
            if trust != "embedded" and not await ctx.prompt.confirm(self._install_label(names, trust),
                                                                     answerer=USER):
                return "Nothing installed."
            installed = await self.install(names, "command")
            restart = [n for n in self._restart if n in {i.name for i in installed}]
            note = f" Restart kelpye to use the new {', '.join(sorted(restart))}." if restart else ""
            return f"Installed: {', '.join(i.name for i in installed)}.{note}"

        @command(LIST, label="list grammars")
        def list_grammars(ctx: CommandContext, all: bool = False) -> str:
            """Show the tree-sitter grammars wanted or installed (every known one with all), and where each came from."""
            text = self.listing(self.inventory(), all=all)
            self.show(ctx, text)
            return text

        @command(CLEAN, label="clean grammars")
        async def clean_grammars() -> tuple[str, ...]:
            """Remove every installed tree-sitter grammar from the cache."""
            store = self.store()
            async with self._lock:
                removed = tuple(await asyncio.to_thread(store.clean))
            api.emit(GrammarsCleaned(scope=GLOBAL_PATH, removed=removed, cache_dir=self.inventory().cache_dir))
            return removed

        for fn in (install_grammars, list_grammars, clean_grammars):
            api.register_command(fn)

        state = self

        class ListGrammars(AgentTool):
            name: ClassVar[str] = AGENT_LIST
            description: ClassVar[str] = (
                "The tree-sitter grammar cache as {pack_version, trust, cache_dir, grammars: [{name, "
                "library_sha256, origin: {source, trust, bundle_sha256} or null, wanted, license, repo, rev}]}: "
                "the Grammars syntax.languages wants or that are installed, every known one with all. "
                "library_sha256 null: not installed; origin null: installed outside kelpye.")
            input_schema: ClassVar[JsonObject] = {
                "type": "object",
                "properties": {"all": {"type": "boolean", "description": "List every Grammar the build knows."}},
                "additionalProperties": False,
            }
            read_only: ClassVar[bool] = True
            targets: ClassVar[bool] = False

            async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
                inv = state.inventory()
                every = bool(args.get("all", False))
                return ToolResult.json({
                    "pack_version": inv.pack_version, "trust": inv.trust, "cache_dir": str(inv.cache_dir),
                    "grammars": [_status_json(g) for g in inv.grammars if every or g.wanted or g.installed],
                })

        api.register_extension(ListGrammars)


class GrammarsService(Grammars):
    def __init__(self, state: SyntaxGrammars) -> None:
        self._state = state

    @property
    def loader(self) -> GrammarLoader:
        return self._state.store().loader()

    def inventory(self) -> Inventory:
        return self._state.inventory()


def activate(api: PluginApi) -> SyntaxGrammars:
    state = SyntaxGrammars(api)
    state.register()
    api.provide(Grammars, GrammarsService(state))
    api.subscribe(LoadEnded, state.load_ended)
    api.subscribe(ClientAttached, state.client_attached)
    return state

