"""The bundled ``annotations`` Plugin's contract: anchored notes on code and
guided Walkthroughs through them.

An **Annotation** is a Markdown note an agent (or a saved Walkthrough file)
anchors to a **Selector**: a symbol, a quoted piece of text, a line range,
a file, a directory or a terminal command's output (``models``). kelpye
resolves the Selector, draws the note over the Buffer and keeps it anchored
through edits (``service.Annotations``). A **Walkthrough** is an ordered
list of Annotations the user steps through; a live one is a run of the
``WALKTHROUGH`` Activity, so its keys work from any View while it lasts
(``service.WalkthroughControl``).

Everything drawn for one Origin (one Agent Session, or one replayed file)
is owned by a child carrying that Origin's Owner Label, so a note can never
pass for the editor's own UI. Agents reach the Plugin through the
``agent-annotations-*`` Agent Tools; the user through the Commands below.
Nothing is bound or permitted until ``init.py`` applies what the Plugin
offers (``AnnotationsPlugin.keys``).
"""

from __future__ import annotations

from enum import StrEnum

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.core_settings import face
from kelpye.interfaces.runtime.activity import Activity
from kelpye.interfaces.text.buffer_type import SPECIAL, BufferType
from kelpye.interfaces.ui.style import Style, UnderlineStyle
from kelpye.interfaces.ui.keymap import Keyspace
from kelpye.interfaces.ui.view import Direction

PLUGIN = "annotations"

WALKTHROUGH = Activity("walkthrough", "walkthrough",
                       "Stepping through an agent's Walkthrough: ] w / [ w move from any View until it stops.")
"""The Activity each live Walkthrough is a run of."""

OUTLINE = BufferType("walkthrough", "Walkthrough", parent=SPECIAL,
                     doc="A Walkthrough's numbered steps, the current one marked.")
"""The Buffer Type of a Walkthrough's outline."""

POPUP_BUFFER = "*annotation*.md"
"""The name of a Client's annotation popup Buffer: Markdown by its name."""

POPUP = BufferType("annotation", "Annotation", parent=SPECIAL, doc="A Client's popup showing one annotation.")
"""The Buffer Type of an annotation popup."""

ANNOTATIONS = Keyspace("annotations", "annotations", "The annotation at point: show, ask about it, hide, clear.")
WALKTHROUGH_KEYS = Keyspace("walkthrough", "walkthrough", "The running Walkthrough: outline, go, save, load, stop.")

# --- commands --------------------------------------------------------------------------

SHOW = "annotations-show"  # the popup for the annotation at point; again: focus it
NEXT = "annotations-next"  # (count) the next annotation in this Buffer, wrapping
PREVIOUS = "annotations-previous"
ASK = "annotations-ask"  # (question?) a follow-up about the annotation at point or in the popup
TOGGLE = "annotations-toggle"  # (origin?) hide or show one Origin's annotations
CLEAR = "annotations-clear"  # (origin?) remove one Origin's annotations
POPUP_CLOSE = "annotations-popup-close"

WALKTHROUGH_NEXT = "annotations-walkthrough-next"
WALKTHROUGH_PREVIOUS = "annotations-walkthrough-previous"
WALKTHROUGH_GOTO = "annotations-walkthrough-goto"  # (step?) None: the outline line at point, or the one clicked
WALKTHROUGH_OUTLINE = "annotations-walkthrough-outline-show"
WALKTHROUGH_ASK = "annotations-walkthrough-ask"  # (question?) about the current step
WALKTHROUGH_STOP = "annotations-walkthrough-stop"
WALKTHROUGH_SAVE = "annotations-walkthrough-save"  # (name) <workspace>/.kelpye/walkthroughs/<name>.json
WALKTHROUGH_LOAD = "annotations-walkthrough-load"  # (path) a saved file, replayed

# --- Agent Tools -----------------------------------------------------------------------

AGENT_ADD = "agent-annotations-add"
AGENT_CLEAR = "agent-annotations-clear"
AGENT_LIST = "agent-annotations-list"
AGENT_WALKTHROUGH = "agent-annotations-walkthrough-start"

MAX_PER_SESSION = 500
"""Live annotations one Origin may have, walkthrough steps included."""
MAX_ENDED = 8
"""Ended Origins (their Agent Session gone) kept for ``annotations-toggle``
to show again; the oldest is forgotten past this."""

WALKTHROUGHS_DIR = ".kelpye/walkthroughs"
"""Where ``annotations-walkthrough-save`` writes, under the Workspace root."""
SCHEMA_FILE = "walkthrough.schema.json"
"""The JSON Schema written beside saved Walkthroughs (``models.walkthrough_schema``)."""

# --- settings --------------------------------------------------------------------------


class FileScope(StrEnum):
    """Which files an annotation may open (``AGENT_FILES``)."""

    OPEN_BUFFERS = "open-buffers"  # only Buffers already open
    WORKSPACE = "workspace"  # also files inside the target View's Client's Current Workspace, on its Host


class LabelText(StrEnum):
    """Where an annotation's label is drawn at the end of its line."""

    ALL = "all"
    CURRENT_LINE = "current-line"  # only on the line of the View's cursor
    NONE = "none"


AGENT_FILES: Setting[FileScope] = Setting(
    f"{PLUGIN}.agent_files", FileScope, FileScope.WORKSPACE,
    "Which files annotations (from agents or replayed files) may open: open-buffers, or workspace (also files "
    "inside the Current Workspace of the target View's Client, on its Host). Anything else is refused before it is opened.",
    read_at="global", user_only=True, validate=FileScope)
LABEL_TEXT: Setting[LabelText] = Setting(
    f"{PLUGIN}.label_text", LabelText, LabelText.ALL,
    "Where an annotation's label shows at the end of its line: all, current-line or none.",
    read_at="buffer", workspace="always", validate=LabelText)
POPUP_ON_CURSOR: Setting[bool] = Setting(
    f"{PLUGIN}.popup_on_cursor", bool, True,
    "Open an annotation's popup when the cursor enters it; off, only annotations-show and stepping a "
    "Walkthrough open it.",
    read_at="global")
OUTLINE_PLACEMENT: Setting[Direction] = Setting(
    f"{PLUGIN}.outline_placement", Direction, Direction.RIGHT,
    "Which side of the View a Walkthrough's outline opens on: right, left, up or down.",
    read_at="global", validate=Direction)
SETTINGS = (AGENT_FILES, LABEL_TEXT, POPUP_ON_CURSOR, OUTLINE_PLACEMENT)

# --- faces -----------------------------------------------------------------------------

FACES = (
    face("annotation", Style(underline=True, underline_style=UnderlineStyle.STRAIGHT, underline_color="blue"),
         "Text an annotation is anchored to."),
    face("annotation-current", Style(inherit=("annotation", "highlight")), "The current Walkthrough step's text."),
    face("annotation-stale", Style(underline=True, underline_style=UnderlineStyle.CURLY, underline_color="base-3"),
         "An annotation whose text changed so its Selector no longer finds it."),
    face("annotation-gutter", Style(inherit=("accent",)), "An annotation's gutter mark."),
    face("annotation-label", Style(inherit=("info",), italic=True), "An annotation's label at the end of its line."),
    face("annotation-float", Style(inherit=("float",)), "The annotation popup."),
    face("walkthrough-current", Style(inherit=("highlight",), bold=True), "The current step in a Walkthrough's outline."),
)
