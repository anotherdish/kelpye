"""The language Requests (``runtime/provider.py``) and their answers, as
asked of language servers and other Providers.

Ranges and Positions: columns count code points. In the answer to a
``BufferRequest`` they are against the Buffer at ``request.version``;
anywhere else, against the file's open Buffer if it has one, else the file
on disk.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from typing import Any, ClassVar

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.events import Event
from kelpye.interfaces.runtime.provider import BufferRequest, Request
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.lang.interfaces.edits import EditReport, WorkspaceEdit


def _nonempty(what: str, value: str) -> None:
    if not value:
        raise ValueError(f"{what} must not be empty")


class Markup(StrEnum):
    PLAIN = "plain"
    MARKDOWN = "markdown"


@dataclass(frozen=True, slots=True)
class Doc:
    text: str
    markup: Markup = Markup.PLAIN


@dataclass(frozen=True, slots=True)
class CodeLocation:
    location: Location
    range: Range


# --- hover ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HoverDoc:
    """``range``: the text the hover is about, if the Provider says."""

    doc: Doc
    range: Range | None = None


@dataclass(frozen=True, kw_only=True)
class Hover(BufferRequest[HoverDoc]):
    name: ClassVar[str] = "hover"
    position: Position


# --- navigation -----------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class Navigation(BufferRequest[tuple[CodeLocation, ...]]):
    """Locations of what is at ``position``; asked as one of its subclasses."""

    position: Position


@dataclass(frozen=True, kw_only=True)
class Definition(Navigation):
    name: ClassVar[str] = "definition"


@dataclass(frozen=True, kw_only=True)
class Declaration(Navigation):
    name: ClassVar[str] = "declaration"


@dataclass(frozen=True, kw_only=True)
class TypeDefinition(Navigation):
    name: ClassVar[str] = "type-definition"


@dataclass(frozen=True, kw_only=True)
class Implementation(Navigation):
    name: ClassVar[str] = "implementation"


@dataclass(frozen=True, kw_only=True)
class References(Navigation):
    name: ClassVar[str] = "references"
    include_declaration: bool = True


# --- symbols --------------------------------------------------------------------------


class SymbolKind(StrEnum):
    FILE = "file"
    MODULE = "module"
    NAMESPACE = "namespace"
    PACKAGE = "package"
    CLASS = "class"
    METHOD = "method"
    PROPERTY = "property"
    FIELD = "field"
    CONSTRUCTOR = "constructor"
    ENUM = "enum"
    INTERFACE = "interface"
    FUNCTION = "function"
    VARIABLE = "variable"
    CONSTANT = "constant"
    STRING = "string"
    NUMBER = "number"
    BOOLEAN = "boolean"
    ARRAY = "array"
    OBJECT = "object"
    KEY = "key"
    NULL = "null"
    ENUM_MEMBER = "enum-member"
    STRUCT = "struct"
    EVENT = "event"
    OPERATOR = "operator"
    TYPE_PARAMETER = "type-parameter"


@dataclass(frozen=True, slots=True, kw_only=True)
class Symbol:
    """``range`` spans the whole definition; ``name_range``, within it, its name."""

    name: str
    kind: SymbolKind
    range: Range
    name_range: Range
    detail: str | None = None
    children: tuple[Symbol, ...] = ()


@dataclass(frozen=True, kw_only=True)
class Symbols(BufferRequest[tuple[Symbol, ...]]):
    name: ClassVar[str] = "symbols"


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkspaceSymbol:
    """``container``: the name of what holds it, such as its class."""

    name: str
    kind: SymbolKind
    at: CodeLocation
    container: str | None = None


@dataclass(frozen=True, kw_only=True)
class WorkspaceSymbols(Request[tuple[WorkspaceSymbol, ...]]):
    """Symbols matching ``query`` under the directory ``within``; asked
    ``at=within``."""

    name: ClassVar[str] = "workspace-symbols"
    query: str
    within: Location


# --- diagnostics ----------------------------------------------------------------------


class Severity(IntEnum):
    ERROR = 1
    WARNING = 2
    INFORMATION = 3
    HINT = 4


class DiagnosticTag(StrEnum):
    UNNECESSARY = "unnecessary"
    DEPRECATED = "deprecated"


@dataclass(frozen=True, slots=True, kw_only=True)
class Diagnostic:
    """``data``: the reporting Provider's own, given back to it with
    ``CodeActions``."""

    range: Range
    severity: Severity
    message: str
    source: str | None = None
    code: str | None = None
    tags: frozenset[DiagnosticTag] = frozenset()
    related: tuple[CodeLocation, ...] = ()
    data: object = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class DiagnosticReport:
    """A Buffer's diagnostics as of its ``version``."""

    version: int
    items: tuple[Diagnostic, ...]


@dataclass(frozen=True, kw_only=True)
class Diagnostics(BufferRequest[DiagnosticReport]):
    name: ClassVar[str] = "diagnostics"


@dataclass(frozen=True, slots=True)
class FileDiagnostics:
    """One file's diagnostics, ranges against its open Buffer if it has one,
    else the file on disk."""

    location: Location
    items: tuple[Diagnostic, ...]


@dataclass(frozen=True, kw_only=True)
class WorkspaceDiagnostics(Request[tuple[FileDiagnostics, ...]]):
    """Every file's diagnostics a Provider knows under the directory
    ``within``, opened or not; asked ``at=within``."""

    name: ClassVar[str] = "workspace-diagnostics"
    within: Location


@dataclass(frozen=True, kw_only=True)
class DiagnosticsChanged(Event):
    """A Provider has new diagnostics for ``locations``; None: for anything."""

    locations: frozenset[Location] | None


# --- formatting -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class FormatOptions:
    tab_size: int
    insert_spaces: bool

    def __post_init__(self) -> None:
        if isinstance(self.tab_size, bool) or not isinstance(self.tab_size, int) or self.tab_size < 1:
            raise ValueError(f"tab_size must be an int of at least 1, not {self.tab_size!r:.30}")


@dataclass(frozen=True, kw_only=True)
class Format(BufferRequest[tuple[TextEdit, ...]]):
    """Format ``range``, or the whole Buffer when None."""

    name: ClassVar[str] = "format"
    edits: ClassVar[bool] = True
    options: FormatOptions
    range: Range | None = None


# --- rename ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RenameTarget:
    """What a rename at a Position would rename, and its current name."""

    range: Range
    placeholder: str


@dataclass(frozen=True, kw_only=True)
class PrepareRename(BufferRequest[RenameTarget]):
    name: ClassVar[str] = "prepare-rename"
    position: Position


@dataclass(frozen=True, kw_only=True)
class Rename(BufferRequest[WorkspaceEdit]):
    name: ClassVar[str] = "rename"
    edits: ClassVar[bool] = True
    position: Position
    new_name: str

    def __post_init__(self) -> None:
        super().__post_init__()
        _nonempty("new_name", self.new_name)


@dataclass(frozen=True, kw_only=True)
class FileMoveEdits(Request[WorkspaceEdit]):
    """What moving the file or directory ``source`` to ``target`` calls for
    elsewhere, such as imports of it; asked before it moves. The edits are
    against the files as they are then, ``source`` still under its old
    Location. A Provider raises for a result it can't use, so None means
    there is nothing to change."""

    name: ClassVar[str] = "file-move-edits"
    edits: ClassVar[bool] = True
    asked_by_agents: ClassVar[bool] = False  # an agent runs the command that moves
    source: Location
    target: Location


# --- code actions ---------------------------------------------------------------------

_KIND = re.compile(r"[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*")


@dataclass(frozen=True, slots=True)
class CodeActionKind:
    """A dotted hierarchy, such as ``source.fixAll.ruff``."""

    value: str

    QUICKFIX: ClassVar[CodeActionKind]
    REFACTOR: ClassVar[CodeActionKind]
    REFACTOR_EXTRACT: ClassVar[CodeActionKind]
    SOURCE: ClassVar[CodeActionKind]
    SOURCE_ORGANIZE_IMPORTS: ClassVar[CodeActionKind]
    SOURCE_FIX_ALL: ClassVar[CodeActionKind]

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or not _KIND.fullmatch(self.value):
            raise ValueError(f"bad code action kind {self.value!r:.60}: expected {_KIND.pattern}")

    def within(self, other: CodeActionKind) -> bool:
        """``other`` is this kind or one of its ancestors."""
        return self.value == other.value or self.value.startswith(other.value + ".")


CodeActionKind.QUICKFIX = CodeActionKind("quickfix")
CodeActionKind.REFACTOR = CodeActionKind("refactor")
CodeActionKind.REFACTOR_EXTRACT = CodeActionKind("refactor.extract")
CodeActionKind.SOURCE = CodeActionKind("source")
CodeActionKind.SOURCE_ORGANIZE_IMPORTS = CodeActionKind("source.organizeImports")
CodeActionKind.SOURCE_FIX_ALL = CodeActionKind("source.fixAll")


@dataclass(frozen=True, slots=True, kw_only=True)
class CodeAction:
    """``disabled``: why it can't run now, for showing. ``data``: the
    offering Provider's own, for ``RunCodeAction``.
    """

    title: str
    kind: CodeActionKind | None = None
    diagnostics: tuple[Diagnostic, ...] = ()
    preferred: bool = False
    disabled: str | None = None
    data: object = field(default=None, compare=False)

    def __post_init__(self) -> None:
        _nonempty("title", self.title)


@dataclass(frozen=True, kw_only=True)
class CodeActions(BufferRequest[tuple[CodeAction, ...]]):
    """Actions for ``range``, given the ``diagnostics`` there; ``only``
    limits them to kinds ``within`` one of its kinds."""

    name: ClassVar[str] = "code-actions"
    edits: ClassVar[bool] = True
    range: Range
    diagnostics: tuple[Diagnostic, ...] = ()
    only: frozenset[CodeActionKind] | None = None


@dataclass(frozen=True, kw_only=True)
class RunCodeAction(Request[EditReport]):
    """Run ``action``, asked with ``ask_one`` of the Provider that offered
    it. The Provider applies its edit through ``WorkspaceEdits`` with its
    own root, confirming in ``view``, then runs any command it carries.
    """

    name: ClassVar[str] = "run-code-action"
    edits: ClassVar[bool] = True
    acts: ClassVar[bool] = True
    action: CodeAction
    view: View | None


# --- completion -----------------------------------------------------------------------


class TriggerKind(StrEnum):
    TYPED = "typed"  # a trigger character was typed
    INVOKED = "invoked"  # asked for
    INCOMPLETE = "incomplete"  # the input grew under an incomplete list


@dataclass(frozen=True, slots=True)
class Trigger:
    """``character``: the trigger character typed, exactly for TYPED."""

    kind: TriggerKind
    character: str | None = None

    def __post_init__(self) -> None:
        if (self.kind is TriggerKind.TYPED) != (self.character is not None):
            raise ValueError("a trigger character goes with TYPED, and only with it")
        if self.character is not None and len(self.character) != 1:
            raise ValueError(f"a trigger character is one code point, not {self.character!r:.30}")


class ItemKind(StrEnum):
    TEXT = "text"
    METHOD = "method"
    FUNCTION = "function"
    CONSTRUCTOR = "constructor"
    FIELD = "field"
    VARIABLE = "variable"
    CLASS = "class"
    INTERFACE = "interface"
    MODULE = "module"
    PROPERTY = "property"
    UNIT = "unit"
    VALUE = "value"
    ENUM = "enum"
    KEYWORD = "keyword"
    SNIPPET = "snippet"
    COLOR = "color"
    FILE = "file"
    REFERENCE = "reference"
    FOLDER = "folder"
    ENUM_MEMBER = "enum-member"
    CONSTANT = "constant"
    STRUCT = "struct"
    EVENT = "event"
    OPERATOR = "operator"
    TYPE_PARAMETER = "type-parameter"


@dataclass(frozen=True, slots=True, kw_only=True)
class CompletionItem:
    """``edit`` is against the Buffer at the asking request's version;
    ``extra_edits`` (such as an import) apply with it. ``data``: the
    Provider's own, for ``ResolveCompletion``.
    """

    label: str
    edit: TextEdit
    kind: ItemKind | None = None
    detail: str | None = None
    filter_text: str | None = None
    sort_text: str | None = None
    extra_edits: tuple[TextEdit, ...] = ()
    doc: Doc | None = None
    deprecated: bool = False
    data: object = field(default=None, compare=False)

    def __post_init__(self) -> None:
        _nonempty("label", self.label)


@dataclass(frozen=True, slots=True)
class CompletionList:
    """``incomplete``: typing more should ask again (``TriggerKind.INCOMPLETE``)."""

    items: tuple[CompletionItem, ...]
    incomplete: bool = False


@dataclass(frozen=True, kw_only=True)
class Completions(BufferRequest[CompletionList]):
    name: ClassVar[str] = "completion"
    edits: ClassVar[bool] = True
    rebased: ClassVar[bool] = True  # an agent may be writing the Buffer the user types in
    position: Position
    trigger: Trigger


@dataclass(frozen=True, kw_only=True)
class ResolveCompletion(Request[CompletionItem]):
    """Fill in ``item``'s details, asked with ``ask_one`` of its Provider."""

    name: ClassVar[str] = "resolve-completion"
    edits: ClassVar[bool] = True
    item: CompletionItem


# --- why nothing was found ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Gap:
    """Why ``provider`` can't answer: ``reason`` reads after its name
    (``isn't running for /ws: declined this session``); ``hints`` are
    commands that may close the gap. ``starting``: it closes by itself soon."""

    provider: str
    reason: str
    hints: tuple[str, ...] = ()
    starting: bool = False


@dataclass(frozen=True, kw_only=True)
class ProviderGaps(BufferRequest[tuple[Gap, ...]]):
    """Why Providers that might answer ``request`` about the Buffer aren't
    there to: asked when an explicit command finds nothing. A Provider
    answers for the ones it stands for (lsp: its servers)."""

    name: ClassVar[str] = "provider-gaps"
    request: type[Request[Any]]
