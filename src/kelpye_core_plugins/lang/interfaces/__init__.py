"""The ``lang`` Plugin's contracts: language Requests (``requests``),
Workspace Edits (``edits``), the diagnostics shown in Buffers
(``diagnostics``), and the names, Settings and Faces of its UI.

Everything the UI shows from a Provider names it (``[provider]``), so it is
always clear where a hover, a location or a diagnostic came from.
"""

from __future__ import annotations

from enum import StrEnum

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.core_settings import face
from kelpye.interfaces.runtime.provider import ProviderRef
from kelpye.interfaces.text.buffer_type import SPECIAL, BufferType
from kelpye.interfaces.ui.style import Style, UnderlineStyle

PLUGIN = "lang"

# --- commands (applies_to TEXT) --------------------------------------------------------

HOVER = "lang-hover-show"
DEFINITION = "lang-definition-goto"
DECLARATION = "lang-declaration-goto"
TYPE_DEFINITION = "lang-type-definition-goto"
IMPLEMENTATION = "lang-implementation-goto"
NEXT_DIAGNOSTIC = "lang-diagnostic-next"
PREVIOUS_DIAGNOSTIC = "lang-diagnostic-previous"
RENAME = "lang-rename"
ACTION = "lang-action-pick"
FORMAT = "lang-format"
HOVER_CLOSE = "lang-hover-close"

# --- pickers (findandpick Pickers, each with a command of its name) --------------------

DEFINITIONS_PICKER = "lang-definitions-pick"
DECLARATIONS_PICKER = "lang-declarations-pick"
TYPE_DEFINITIONS_PICKER = "lang-type-definitions-pick"
IMPLEMENTATIONS_PICKER = "lang-implementations-pick"
REFERENCES_PICKER = "lang-references-pick"
SYMBOLS_PICKER = "lang-symbols-pick"
WORKSPACE_SYMBOLS_PICKER = "lang-workspace-symbols-pick"
DIAGNOSTICS_PICKER = "lang-diagnostics-pick"
WORKSPACE_DIAGNOSTICS_PICKER = "lang-workspace-diagnostics-pick"

HOVER_BUFFER = "*hover*.md"
"""The hover float's Buffer: Markdown by its name, so the syntax Plugin highlights it."""

HOVER_TYPE = BufferType("hover", "Hover", parent=SPECIAL, doc="The float showing hover documentation for a symbol.")
"""The hover float Buffer's Buffer Type."""

# --- settings --------------------------------------------------------------------------


class DiagnosticText(StrEnum):
    """Where a diagnostic's message is drawn at the end of its line."""

    ALL = "all"
    CURRENT_LINE = "current-line"  # only on the line of the View's cursor
    NONE = "none"


DIAGNOSTIC_TEXT: Setting[DiagnosticText] = Setting(
    f"{PLUGIN}.diagnostic_text", DiagnosticText, DiagnosticText.CURRENT_LINE,
    "Where the worst diagnostic's message shows at the end of its line: all, current-line or none.",
    read_at="buffer", workspace="always", validate=DiagnosticText)
FORMAT_ON_SAVE: Setting[bool] = Setting(
    f"{PLUGIN}.format_on_save", bool, False,
    "Format a Buffer with its first Format Provider before saving it.",
    read_at="buffer", workspace="trusted")
SETTINGS = (DIAGNOSTIC_TEXT, FORMAT_ON_SAVE)

# --- faces -----------------------------------------------------------------------------

_SEVERITY_COLOUR = {"error": "red", "warning": "yellow", "info": "cyan", "hint": "base-3"}
_SEVERITY_FACE = {"error": "error", "warning": "warning", "info": "info", "hint": "muted"}

FACES = (
    *(face(f"diagnostic-{sev}", Style(underline=True, underline_style=UnderlineStyle.CURLY, underline_color=colour),
           f"Text a diagnostic of severity {sev} is about.")
      for sev, colour in _SEVERITY_COLOUR.items()),
    *(face(f"diagnostic-{sev}-text", Style(inherit=(base,), italic=True),
           f"A {sev} diagnostic's message at the end of its line, and its gutter mark.")
      for sev, base in _SEVERITY_FACE.items()),
    face("diagnostic-unnecessary", Style(inherit=("muted",)), "Code a diagnostic says is unused."),
    face("diagnostic-deprecated", Style(inherit=("muted",)), "Code a diagnostic says is deprecated."),
    face("lang-hover", Style(inherit=("float",)), "The hover float."),
    face("lang-hover-provider", Style(inherit=("accent",), bold=True), "A [provider] heading in the hover float."),
)


def provider_tag(provider: ProviderRef) -> str:
    """How the UI names where a result came from: ``[name]``, with the
    owner's Owner Label when it has one."""
    return f"[{provider.name}]" if provider.label is None else f"[{provider.name} ({provider.label})]"
