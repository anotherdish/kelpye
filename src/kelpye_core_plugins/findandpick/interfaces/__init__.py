"""The public contract of the bundled ``findandpick`` Plugin: Pickers.

A **Picker** finds **Entries** (files, lines, Buffers, commands ...) and acts
on the ones the user picks. Each Picker is an ``Extension`` subclass that a
Plugin registers with ``PluginApi.register_extension``; findandpick finds
every registered one (``PluginApi.extension_types(Picker)``), so a Picker
from any Plugin shows up in ``findandpick`` with no further wiring.

Its Config Settings are named after it (``findandpick-buffers.keys``) and
set by class with ``UserApi.configure``. ``keys`` lists the keys the Picker
adds while it is open, ``{state: {key: action}}``: findandpick attaches the
Picker to the prompt View for as long as it is open, and ``Picker.attach``
binds each key to ``findandpick--action action=<action>``, so key-describe
and which-key show where every key came from. The keys every Picker shares
(mark, export, split, preview scroll ...) are the Setting
``findandpick.keys``; a Picker's own keys are bound after them and win.

Picker Config is read globally (``Picker.read_at``), so a Picker's keys are
the same wherever it opens and no directory's config sets them. Options
that depend on where the search runs (hidden files, ``rg`` arguments ...)
are findandpick's own Settings, declared ``read_at="directory"`` and read at
the search root, and reach ``find`` as ``FindContext.options``.

A Picker never asks the user anything and never binds keys outside
``attach``: ``find`` streams Entries for a query and ``act`` does what an
action asks, so an agent runs the same Picker unattended
(``findandpick picker=files query=main limit=20``) and gets ranked Entries.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, ClassVar

from kelpye.interfaces.config.scope import AnyOf, GlobalScope
from kelpye.interfaces.config.settings import ReadAt
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.activity import Activity
from kelpye.interfaces.runtime.declaration import AbstractCommand
from kelpye.interfaces.runtime.extension import Extension, Registrar, ScopeTarget
from kelpye.interfaces.text.text import Range
from kelpye.interfaces.ui.keymap import C_G, KeyBind, parse_keys
from kelpye.interfaces.ui.prompt import ANYONE, Answerer
from kelpye.interfaces.ui.view_type import ViewType

if TYPE_CHECKING:
    from kelpye.interfaces.hosts.host import Host
    from kelpye.interfaces.hosts.workspace import Workspace
    from kelpye.interfaces.runtime.command import CommandContext
    from kelpye.interfaces.runtime.plugin import PluginApi
    from kelpye.interfaces.text.buffer import Buffer
    from kelpye.interfaces.ui.view import View


NAVIGATION = frozenset({"next", "previous", "mark", "preview-up", "preview-down"})
"""Actions ``findandpick--action`` handles itself while the picker stays
open. Every other action ends the pick and goes to ``Picker.act`` (or to
findandpick for ``export`` and ``refine``)."""

OPEN_ACTIONS = frozenset({"default", "split", "vsplit"})
"""What ``Picker.act`` does for any Entry with a ``location``. ``default``
is a plain accept (RET)."""

MAX_KEYS = 64
"""Keys per View Type in one ``KeyTable``."""

SOURCE = "source"
"""``Picker.answerer`` for a dispatcher: the ``findandpick`` run's source."""

type KeyTable = Mapping[ViewType | GlobalScope, Mapping[str, str]]
"""``{type: {key: action}}``: a ``ViewType`` (e.g. evil's ``NORMAL``) or
``GLOBAL`` for any, keys in ``parse_keys`` notation, action names
``[a-z0-9][a-z0-9-]*``."""

_ACTION = re.compile(r"[a-z0-9][a-z0-9-]*")


def check_keys(value: Any) -> KeyTable:
    """Validate a ``KeyTable`` and freeze it (read-only mappings). Raises
    ValueError for a type that isn't a ``ViewType`` or ``GLOBAL``, a key that
    doesn't parse or contains C-g, an action that isn't
    ``[a-z0-9][a-z0-9-]*`` (at most 64 characters), or more than
    ``MAX_KEYS`` keys in one type.
    """
    if not isinstance(value, Mapping):
        raise ValueError("keys must be a table of {type: {key: action}}")  # noqa: TRY004 (Setting validators raise ValueError)
    out: dict[ViewType | GlobalScope, Mapping[str, str]] = {}
    for type, table in value.items():
        if not isinstance(type, ViewType | GlobalScope):
            raise ValueError(f"keys: {type!r:.40} isn't a ViewType or GLOBAL")  # noqa: TRY004
        if not isinstance(table, Mapping):
            raise ValueError(f"keys.{type} must be a table of {{key: action}}")  # noqa: TRY004
        if len(table) > MAX_KEYS:
            raise ValueError(f"keys.{type} has more than {MAX_KEYS} keys")
        checked: dict[str, str] = {}
        for keys, action in table.items():
            if not isinstance(keys, str) or not isinstance(action, str):
                raise ValueError(f"keys.{type}: keys and actions are strings")  # noqa: TRY004
            seq = parse_keys(keys)
            if C_G in seq:
                raise ValueError("C-g can't be bound")
            if len(action) > 64 or not _ACTION.fullmatch(action):
                raise ValueError(f"invalid action name: {action!r:.70}")
            checked[keys] = action
        out[type] = MappingProxyType(checked)
    return MappingProxyType(out)


def keys_field(default: KeyTable | None = None) -> Any:
    """The ``keys`` field of a Picker's Config, with its default, e.g.
    ``keys: KeyTable = keys_field({NORMAL: {"d d": "kill"}})``."""
    table = check_keys(default or {})
    return field(default_factory=lambda: table, metadata={
        "validate": check_keys,
        "doc": "Keys bound while this picker is open, {type: {key: action}}; GLOBAL means in any View Type.",
    })


def bind_keys(registrar: Registrar, keys: KeyTable, command: AbstractCommand[..., None] | None = None) -> None:
    """Bind ``keys`` at ``registrar``'s Scope as ``command`` (default ``findandpick--action``) with ``action=<action>``,
    each table where its View Type holds too. At a prompt View's Scope that
    beats every Keymap at ``PROMPT`` and wider, whatever its View Type."""
    from kelpye_core_plugins.findandpick.interfaces.commands import findandpick__action  # imports this module

    run = command or findandpick__action
    for type, table in keys.items():
        at = AnyOf.of(*(s & type for s in registrar.scopes))
        registrar.in_scope(at).keymap.bind(*(KeyBind(spec, run.with_args(action=action)) for spec, action in table.items()))


@dataclass(frozen=True)
class PickerConfig:
    """The base of every Picker's Config. Subclasses add fields and may
    give ``keys`` another default with ``keys_field``."""

    keys: KeyTable = keys_field()


@dataclass(frozen=True, slots=True)
class Entry[T]:
    """One thing a Picker found.

    ``label`` is what is shown and matched, and with ``match_detail`` so is
    ``detail``, below label matches; ``positions`` are code-point
    indices into it to highlight, for a live Picker whose finder already
    matched (``rg`` submatches); a non-live Picker's Entries are ranked by
    the prompt, which finds its own. ``location`` with ``line`` and ``col``
    (0-based, ``col`` in code points) is where the Entry is: the default
    actions open it there, and export writes ``path:line:col: text``, where
    ``text`` (default: ``label``) is e.g. the matching line.
    """

    label: str
    value: T
    detail: str = ""
    location: Location | None = None
    line: int | None = None
    col: int | None = None
    positions: tuple[int, ...] = ()
    text: str = ""
    match_detail: bool = False


@dataclass(frozen=True, slots=True)
class Preview:
    """What the preview pane shows for an Entry: one of

    - ``location``: the file, read through its Host (up to
      ``findandpick.preview_max_bytes``, ``[binary]`` for binary files);
    - ``buffer``: an open Buffer, live (``View.peek``): its text with its
      highlighting, or a terminal's screen and scrollback unless ``line`` is given;
    - ``text``: text such as a command's documentation.

    ``line`` is centred and drawn in ``findandpick-preview-line``;
    ``matches`` are drawn in ``findandpick-match``.
    """

    location: Location | None = None
    buffer: Buffer | None = None
    text: str | None = None
    line: int | None = None
    matches: tuple[Range, ...] = ()


@dataclass(frozen=True, slots=True)
class FindOptions:
    """findandpick's search Settings (``read_at="directory"``), read at the
    search root: ``at=Location(ctx.host.id, ctx.root)``. ``rg_args`` are
    already checked; ``trusted`` says whether saved trust covers the
    root (``Workspaces.trust_of``), which allows running ``git``."""

    hidden: bool = False
    follow_symlinks: bool = False
    max_results: int = 10_000
    rg_args: tuple[str, ...] = ()
    debounce: float = 0.05
    trusted: bool = False


class SearchStart(StrEnum):
    """Where a search opened by a person without ``cwd=`` starts: the values of
    ``findandpick.search_start``."""

    CURRENT = "current"  # Workspaces.working_root: the Current Workspace, else home
    EFFECTIVE = "effective"  # the Effective Workspace of the Buffer it was opened from, else CURRENT


@dataclass(frozen=True, slots=True)
class FindContext:
    """Where a Picker runs. ``api`` is findandpick's, for Buffers, commands,
    keys, Settings and Services. ``view`` is the View the picker was opened
    from: None in an unattended run with no Client attached (an agent
    over MCP), where a Picker that needs a View says so from
    ``available``. Pass ``view`` as ``at`` to resolve Settings, keys and
    Services (``at=None``, globally, without one).
    ``host`` and ``root`` are where searches run: the ``cwd=`` given, else
    where the Picker starts (``Picker.uses_search_start``).
    ``workspace`` is the Client's Current Workspace (None without a
    Client), which the default ``open_context`` gives; ``effective`` is the
    Effective Workspace of ``view``'s Buffer. Both are as the picker opened.
    ``command`` is the ``findandpick`` run, for actions that open Views or
    ask; None in an unattended run, which never acts. ``report`` names the search
    backend used (``"rg"``, ``"git"`` ...), recorded on the
    ``findandpick.find`` span.
    """

    api: PluginApi
    view: View | None
    host: Host
    root: PurePosixPath
    options: FindOptions = FindOptions()
    workspace: Workspace | None = None
    effective: Workspace | None = None
    command: CommandContext | None = None
    report: Callable[[str], None] = lambda backend: None

    def need_view(self) -> View:
        """``view``, or ValueError in a run without one."""
        if self.view is None:
            raise ValueError("this needs a View; no Client is attached")
        return self.view


@dataclass(frozen=True, slots=True)
class Reroot:
    """What ``Picker.act`` returns to keep the picker open at another
    ``root``, whose search options and trust are read again. ``query``
    replaces the query; None keeps it. Marks go."""

    root: Location
    query: str | None = None


class Picker[T](Extension):
    """A source of Entries and the actions on them (see the module docstring).

    ``name`` is the Extension name and its command's: ``findandpick-<what>``
    for findandpick's own, ``<plugin>-<what>-pick`` for another Plugin's
    (``lang-references-pick``), or a core name it stands for
    (``workspace_list``). ``short`` names it in ``findandpick
    picker=<short>`` and in prompts: ``[a-z0-9][a-z0-9-]*``, not ``resume``,
    unique among registered Pickers. ``description`` is listed when choosing a picker.
    ``live`` Pickers search again for each query (``find`` gets the query
    and its Entries keep their order); the others find once and the prompt
    ranks their Entries as the user types. ``answerer`` is who may answer
    its prompt (``Prompt``): ``USER`` for a Picker whose actions only the
    user may take, such as revoking Agent Permissions, so an Agent Session
    can't pick in it; ``SOURCE`` for a Picker whose picking runs a Command
    (a dispatcher, ``runtime/agent_permissions.py``): the ``findandpick`` run's
    source (``AgentPermissions.answerer``). ``show_root`` draws the search root in
    a row above the results, for a Picker that moves it (``Reroot``).
    ``uses_search_start`` starts one a person opens without ``cwd=`` where
    ``findandpick.search_start`` says; the others start at ``SearchStart.CURRENT``.
    """

    name: ClassVar[str]
    command: ClassVar[AbstractCommand[..., Any] | None] = None
    """The declaration its command implements, which gives ``name`` and
    ``description`` (its doc's first paragraph) unless set; None: a command
    is made from them."""
    short: ClassVar[str]
    description: ClassVar[str] = ""
    live: ClassVar[bool] = False
    answerer: ClassVar[Answerer] = ANYONE
    show_root: ClassVar[bool] = False
    uses_search_start: ClassVar[bool] = False
    Config: ClassVar[type[PickerConfig]] = PickerConfig
    read_at: ClassVar[ReadAt] = "global"
    config: PickerConfig

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        command = cls.__dict__.get("command")
        if isinstance(command, AbstractCommand):
            if "name" not in cls.__dict__:
                cls.name = command.name
            if "description" not in cls.__dict__:
                cls.description = " ".join(command.mark.doc.split("\n\n")[0].split()).removesuffix(".")
        short = cls.__dict__.get("short")
        if short is not None and (not isinstance(short, str) or not _ACTION.fullmatch(short) or short == "resume"):
            raise ValueError(f"{cls.__name__}.short is [a-z0-9][a-z0-9-]* and not 'resume', not {short!r:.40}")

    def available(self, ctx: FindContext) -> bool:
        """Whether this Picker can run here; unavailable ones aren't listed."""
        return True

    @abstractmethod
    def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[T]]:
        """Stream Entries, typically as an ``async def`` generator. Closing it
        early (a new query, the picker closing) must stop the work, e.g. kill
        a process. A non-live Picker gets ``query=""``. May raise after its
        Entries; the error is shown and logged to ``*Messages*``.
        """
        ...

    def preview(self, entry: Entry[T], ctx: FindContext) -> Preview | None:
        """What to preview for ``entry``: by default its file at its line."""
        if entry.location is None:
            return None
        return Preview(location=entry.location, line=entry.line)

    def start(self, ctx: FindContext, *, given: bool) -> Location | None:
        """The root it opens at instead of ``ctx.root``, or None to keep that.
        ``given``: a ``cwd=`` was passed, which gave ``ctx.root``. Called once
        as it opens, not on resume, so what it does later can't move it.
        Raises ValueError, saying what to do, when it can't open here."""
        return None

    def open_context(self, ctx: FindContext) -> Buffer | Workspace | None:
        """What the default open actions and the preview pass as
        ``Buffers.open(context=)``, whose Workspace a picked file lying in
        none adopts: by default the Client's Current Workspace
        (``ctx.workspace``). A Picker of what a Buffer refers to (its
        definitions) gives that Buffer."""
        return ctx.workspace

    async def act(self, action: str, entries: Sequence[Entry[T]], ctx: FindContext) -> bool | Reroot:
        """Do ``action`` on ``entries`` (the marked ones in mark order, else the
        selected one; none when nothing matches, except for ``OPEN_ACTIONS``,
        which then do nothing). Returns True to keep the picker open: it is
        reopened with the same query and the finder runs again; or a
        ``Reroot``, the same at another root.

        The default handles ``OPEN_ACTIONS`` for Entries with a ``location``:
        each is opened at its line and column in ``ctx.view`` (``default``),
        or in a new View below (``split``) or beside it (``vsplit``), with
        ``open_context``. Raises ValueError for any other action.
        """
        from kelpye.interfaces.ui.view import Direction

        if action not in OPEN_ACTIONS or not entries or any(e.location is None for e in entries):
            raise ValueError(f"{self.name} can't {action}")
        view = ctx.need_view()
        context = self.open_context(ctx)
        for entry in entries:
            assert entry.location is not None
            buffer = await ctx.api.buffers.open(entry.location, context=context)
            if action != "default" and ctx.command is not None:
                side = Direction.DOWN if action == "split" else Direction.RIGHT
                view = ctx.command.layout.open(buffer, beside=view, side=side)
            else:
                view.show(buffer)
            go_to(view, entry.line, entry.col)
        return False

    async def act_on_query(self, query: str, ctx: FindContext) -> bool:
        """Accepting with no Entry to act on: do something with the query
        itself and return True, or return False (the default) to keep the
        picker open."""
        return False

    def attach(self, registrar: Registrar, target: ScopeTarget) -> None:
        """Bind ``config.keys`` (see ``bind_keys``)."""
        bind_keys(registrar, self.config.keys)


DEFAULT_LIMIT = 50
"""Entries an unattended run returns unless it asks for another ``limit``."""


class Pickers(ABC):
    """The Service (at GLOBAL) through which a Plugin's own command opens
    its Picker, as ``findandpick picker=<name>`` would: interactive with a
    Client, ranked Entries (``entry_row``) unattended or without one. So a
    Plugin names its Picker's command after it (``Picker.name``) and
    ``findandpick picker=<short>`` dispatches to that command.
    """

    @abstractmethod
    async def run(self, ctx: CommandContext, picker: type[Picker[Any]], *, query: str = "",
                  cwd: str | Location = "", limit: int = DEFAULT_LIMIT) -> Any:
        """``cwd`` is the search root: a directory's Location, or its path
        on the working root's Host. Raises ValueError when ``picker`` isn't registered or isn't available here."""


RESULTS = Activity("results", "results", "Stepping through exported picker results (C-q in a picker) from any "
                   "View: one run per export, ended by closing its Buffer.")
"""The Activity each live Export Buffer is a run of."""


class ResultMove(StrEnum):
    """How ``findandpick-result-goto`` moves through an export."""

    GOTO = "goto"
    """To the entry at the cursor of the export's own Buffer."""
    NEXT = "next"
    PREVIOUS = "previous"


class Results(ABC):
    """One Export Buffer's results, a Service at ``RESULTS``'s Scope (the
    newest export answers) and at the Export Buffer's own Scope (it answers
    there, whichever is newest)."""

    @property
    @abstractmethod
    def buffer(self) -> Buffer: ...

    @abstractmethod
    def go(self, ctx: CommandContext, move: ResultMove) -> Entry[Any]:
        """Move to an entry, with the cursor of each of ``ctx``'s Views
        showing ``buffer`` following it, and return it. ``GOTO`` reads the
        cursor of ``ctx.view``. Raises ValueError past either end, and for
        ``GOTO`` outside ``buffer``."""


def go_to(view: View, line: int | None, col: int | None) -> None:
    """Put ``view``'s cursor at ``line``:``col`` (clamped) and scroll to it."""
    from kelpye.interfaces.text.selection import SelectionSet
    from kelpye.interfaces.text.text import Position

    if line is None:
        return
    text = view.buffer.text
    line = min(max(line, 0), text.line_count - 1)
    pos = Position(line, min(max(col or 0, 0), len(text.line(line))))
    view.select(SelectionSet.cursor(pos))
    view.reveal(pos)


def entry_row(entry: Entry[Any], positions: Sequence[int] | None = None) -> dict[str, Any]:
    """An Entry as unattended ``findandpick`` returns it: 1-based ``line`` and
    ``col`` as in ``path:line:col``, None when unknown; ``positions`` (default
    ``entry.positions``) are the label's matched code points; ``detail`` is
    what the picker shows beside it, such as where it came from."""
    return {
        "label": entry.label,
        "detail": entry.detail,
        "path": str(entry.location.path) if entry.location is not None else None,
        "line": entry.line + 1 if entry.line is not None else None,
        "col": entry.col + 1 if entry.col is not None else None,
        "positions": list(entry.positions if positions is None else positions),
    }


__all__ = [
    "DEFAULT_LIMIT", "NAVIGATION", "OPEN_ACTIONS", "SOURCE", "Entry", "FindContext",
    "FindOptions", "KeyTable", "Picker", "PickerConfig", "Pickers", "Preview", "Reroot", "SearchStart",
    "bind_keys", "check_keys", "entry_row", "go_to", "keys_field",
]

