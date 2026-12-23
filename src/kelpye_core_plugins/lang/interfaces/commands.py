"""The lang Plugin's Command declarations."""

from __future__ import annotations

from typing import Any

from kelpye.interfaces.runtime.declaration import abstract_command
from kelpye.interfaces.text.buffer_type import TEXT
from kelpye_core_plugins.findandpick.interfaces import DEFAULT_LIMIT


@abstract_command("lang-hover-show", applies_to=TEXT, label="hover")
def lang_hover_show() -> Any:
    """Show every Provider's hover for what is at the cursor, and the diagnostics there, in a float.
    Again (K) focuses the float; q there, or any other key here, closes it. Unattended, returns
    [{provider, label, text}], or {found: [], why, asked, missed, gaps} when nothing answers."""


@abstract_command("lang-hover-close", label="close hover")
def lang_hover_close() -> None:
    """Close the hover float."""


@abstract_command("lang-rename", applies_to=TEXT, label="rename",
                  consequence="Rename a symbol across files, saving files that weren't open")
def lang_rename(new_name: str = "") -> Any:
    """Rename what is at the cursor everywhere, as a Provider works it out; without ``new_name``,
    asks for it, starting from the current name. Returns the edit's outcome; with no edit, says why
    (unattended: {found: [], why, asked, missed, gaps})."""


@abstract_command("lang-action-pick", applies_to=TEXT, label="code action",
                  consequence="Run a code action, which may edit files and run a command")
def lang_action_pick(title: str = "", kind: str = "") -> Any:
    """Choose a code action for the selection and run it; ``title`` or ``kind`` (e.g.
    quickfix, source.organizeImports) matching one action runs it without asking. None offered says why
    (unattended: {found: [], why, asked, missed, gaps})."""


@abstract_command("lang-format", applies_to=TEXT, label="format")
def lang_format() -> Any:
    """Format the selection (visual), else the whole Buffer, with the first Format Provider. None
    formatting it says why (unattended: {found: [], why, asked, missed, gaps})."""


@abstract_command("lang-definitions-pick", label="find definitions", applies_to=TEXT, jump=True)
def lang_definitions_pick(query: str = "", cwd: str = "", limit: int = DEFAULT_LIMIT) -> Any:
    """Definitions of what is at the cursor.

    The definitions picker: see ``findandpick``. Unattended and finding nothing, returns {found: [], why, asked,
    missed, gaps}."""


@abstract_command("lang-declarations-pick", label="find declarations", applies_to=TEXT, jump=True)
def lang_declarations_pick(query: str = "", cwd: str = "", limit: int = DEFAULT_LIMIT) -> Any:
    """Declarations of what is at the cursor.

    The declarations picker: see ``findandpick``. Unattended and finding nothing, returns {found: [], why, asked,
    missed, gaps}."""


@abstract_command("lang-type-definitions-pick", label="find type-definitions", applies_to=TEXT, jump=True)
def lang_type_definitions_pick(query: str = "", cwd: str = "", limit: int = DEFAULT_LIMIT) -> Any:
    """Type definitions of what is at the cursor.

    The type-definitions picker: see ``findandpick``. Unattended and finding nothing, returns {found: [], why, asked,
    missed, gaps}."""


@abstract_command("lang-implementations-pick", label="find implementations", applies_to=TEXT, jump=True)
def lang_implementations_pick(query: str = "", cwd: str = "", limit: int = DEFAULT_LIMIT) -> Any:
    """Implementations of what is at the cursor.

    The implementations picker: see ``findandpick``. Unattended and finding nothing, returns {found: [], why, asked,
    missed, gaps}."""


@abstract_command("lang-references-pick", label="find references", applies_to=TEXT, jump=True)
def lang_references_pick(query: str = "", cwd: str = "", limit: int = DEFAULT_LIMIT) -> Any:
    """References to what is at the cursor.

    The references picker: see ``findandpick``. Unattended and finding nothing, returns {found: [], why, asked,
    missed, gaps}."""


@abstract_command("lang-symbols-pick", label="find symbols", applies_to=TEXT, jump=True)
def lang_symbols_pick(query: str = "", cwd: str = "", limit: int = DEFAULT_LIMIT) -> Any:
    """Symbols of the current Buffer.

    The symbols picker: see ``findandpick``. Unattended and finding nothing, returns {found: [], why, asked, missed,
    gaps}."""


@abstract_command("lang-workspace-symbols-pick", label="find workspace-symbols")
def lang_workspace_symbols_pick(query: str = "", cwd: str = "", limit: int = DEFAULT_LIMIT) -> Any:
    """Symbols across the project, as you type.

    The workspace-symbols picker: see ``findandpick``. Unattended and finding nothing, returns {found: [], why,
    asked, missed, gaps}."""


@abstract_command("lang-diagnostics-pick", label="find diagnostics", applies_to=TEXT, jump=True)
def lang_diagnostics_pick(query: str = "", cwd: str = "", limit: int = DEFAULT_LIMIT) -> Any:
    """Diagnostics of the current Buffer.

    The diagnostics picker: see ``findandpick``. Unattended and finding nothing, returns {found: [], why, asked,
    missed, gaps}."""


@abstract_command("lang-workspace-diagnostics-pick", label="find workspace-diagnostics")
def lang_workspace_diagnostics_pick(query: str = "", cwd: str = "", limit: int = DEFAULT_LIMIT) -> Any:
    """Diagnostics across the project.

    The workspace-diagnostics picker: see ``findandpick``. Unattended and finding nothing, returns {found: [], why,
    asked, missed, gaps}."""


@abstract_command("lang-definition-goto", applies_to=TEXT, jump=True, label="definition")
def lang_definition_goto() -> Any:
    """Go to the definition of what is at the cursor: one is jumped to, several are picked from; none says why.
    Unattended, returns the locations as findandpick does, ``detail`` naming the Provider, or
    {found: [], why, asked, missed, gaps} when there are none."""


@abstract_command("lang-declaration-goto", applies_to=TEXT, jump=True, label="declaration")
def lang_declaration_goto() -> Any:
    """Go to the declaration of what is at the cursor: one is jumped to, several are picked from; none says why.
    Unattended, returns the locations as findandpick does, ``detail`` naming the Provider, or
    {found: [], why, asked, missed, gaps} when there are none."""


@abstract_command("lang-type-definition-goto", applies_to=TEXT, jump=True, label="type definition")
def lang_type_definition_goto() -> Any:
    """Go to the type definition of what is at the cursor: one is jumped to, several are picked from; none says why.
    Unattended, returns the locations as findandpick does, ``detail`` naming the Provider, or
    {found: [], why, asked, missed, gaps} when there are none."""


@abstract_command("lang-implementation-goto", applies_to=TEXT, jump=True, label="implementation")
def lang_implementation_goto() -> Any:
    """Go to the implementation of what is at the cursor: one is jumped to, several are picked from; none says why.
    Unattended, returns the locations as findandpick does, ``detail`` naming the Provider, or
    {found: [], why, asked, missed, gaps} when there are none."""


@abstract_command("lang-diagnostic-next", applies_to=TEXT, label="next diagnostic")
def lang_diagnostic_next(count: int = 1, severity: str = "") -> None:
    """Move to the next shown diagnostic, wrapping.
    ``count`` times; ``severity`` (error, warning, info, hint) skips less severe ones."""


@abstract_command("lang-diagnostic-previous", applies_to=TEXT, label="previous diagnostic")
def lang_diagnostic_previous(count: int = 1, severity: str = "") -> None:
    """Move to the previous shown diagnostic, wrapping.
    ``count`` times; ``severity`` (error, warning, info, hint) skips less severe ones."""
