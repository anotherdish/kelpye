"""The bundled ``assistant`` Plugin's contract: one Buffer per agent Thread
(``runtime/agent_threads.py``), the Commands that start, prompt and manage
Threads, and the ``AssistantThreads`` Service.

An **Assistant Buffer** (``ASSISTANT``) is drawn from ``AgentThreads.watch``,
so a Reload rebuilds it: a read-only transcript of the Thread's entries above
an editable input region (``ui/transcript.py``). Everything the agent sends is
untrusted text in the transcript; who wrote what is drawn by the Plugin as
Virtual Text and gutter marks, which no agent text can produce.

The current Thread of a View is the Thread of the assistant Buffer it shows,
else the most recently updated Thread whose working directory is the View's
Workspace root (else its directory).

Annotations a Thread's session places are its Thread's (``Origin.key``),
and the Plugin provides ``FollowUps`` for them: a follow-up is asked in that
Thread, resuming it if it ended.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.core_settings import face
from kelpye.interfaces.runtime.agent_threads import ThreadId
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.buffer_type import SPECIAL, BufferType
from kelpye.interfaces.ui.style import Style
from kelpye.interfaces.ui.view import Direction, View

PLUGIN = "assistant"

ASSISTANT = BufferType("assistant", "Assistant", parent=SPECIAL,
                       doc="An agent Thread: its transcript and an input region for the next prompt.")

# --- commands (thread: a ThreadId; default the current Thread) -------------------------

NEW = "assistant-new"  # (agent?) a new Thread in the View's Workspace, shown beside it
ASK = "assistant-ask"  # (question) the current Thread, with the LLM Context of the asking View
EXPLAIN = "assistant-explain-at-point"  # ask the current Thread about the selection or word at point; annotate it
SUBMIT = "assistant-submit"  # the input region of an assistant Buffer
RETURN = "assistant--return"  # RET: submit in the input; on an entry, open or fold it
OPEN = "assistant"  # (thread?) show the current Thread's Buffer
OPEN_ENTRY = "assistant-entry-open"  # the location or fold at point
TOGGLE_ENTRY = "assistant-entry-toggle"  # fold or unfold the entry at point
CANCEL = "assistant-cancel"  # (thread?) the running turn
CLOSE = "assistant-stop"  # (thread?) end its Agent Session; the Buffer stays
RESUME = "assistant-resume"  # (thread?) open an ended Thread again
DELETE = "assistant-delete"  # (thread?) after asking: forget it and its record
SET_OPTION = "assistant-option-set"  # (option?, value?) e.g. the agent's mode
THREADS = "assistant-threads-pick"  # the Threads picker (and its command)


class AssistantThreads(ABC):
    """A Service at GLOBAL: which Thread a View's questions go to."""

    @abstractmethod
    async def current(self, view: View) -> ThreadId | None:
        """The Thread of the assistant Buffer ``view`` shows, else the most
        recently updated Thread, open or kept, whose cwd is where a new one
        from ``view`` starts: ``Workspaces.working_root`` of its Client."""

    @abstractmethod
    def buffer_of(self, thread: ThreadId) -> Buffer | None:
        """``thread``'s assistant Buffer, if it is open."""


# --- settings --------------------------------------------------------------------------


def _width(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 20 <= value <= 400:
        raise ValueError("expected a width of 20 to 400 cells")
    return value


DEFAULT_AGENT: Setting[str] = Setting(
    f"{PLUGIN}.default_agent", str, "",
    "The agent.servers name assistant-new and assistant-ask start; empty: the only one, else ask.",
    read_at="global")
SIDE: Setting[Direction] = Setting(
    f"{PLUGIN}.side", Direction, Direction.RIGHT,
    "Which side of the View an assistant Buffer opens on: right, left, up or down.",
    read_at="global", validate=Direction)
WIDTH: Setting[int] = Setting(
    f"{PLUGIN}.width", int, 80, "About how many Cells across (or rows, opened up or down) an assistant Buffer takes when opened.",
    read_at="global", validate=_width)
SETTINGS = (DEFAULT_AGENT, SIDE, WIDTH)

# --- faces -----------------------------------------------------------------------------

YOU = "assistant-you"
AGENT = "assistant-agent"
FOLDED = "assistant-folded"
TOOL = "assistant-tool"
WAITING = "assistant-waiting"
PROMPT = "assistant-prompt"

FACES = (
    face(YOU, Style(inherit=("accent",), reverse=True, bold=True), "The You header of your messages."),
    face(AGENT, Style(reverse=True, bold=True),
         "The agent's header before each of its entries, and the gutter mark on every line it wrote."),
    face(FOLDED, Style(inherit=("muted",), italic=True), "Thoughts, and the context line of your messages."),
    face(TOOL, Style(inherit=("info",)), "An agent's tool call line."),
    face(WAITING, Style(inherit=("warning",), bold=True), "A Permission ask waiting for you."),
    face(PROMPT, Style(inherit=("accent",), bold=True), "The input region's prompt."),
)

__all__ = [
    "AGENT", "ASK", "ASSISTANT", "CANCEL", "CLOSE", "DEFAULT_AGENT", "DELETE", "EXPLAIN", "FACES", "FOLDED", "NEW", "OPEN",
    "OPEN_ENTRY", "PLUGIN", "PROMPT", "RESUME", "RETURN", "SETTINGS", "SET_OPTION", "SIDE", "SUBMIT", "THREADS",
    "TOGGLE_ENTRY", "TOOL", "WAITING", "WIDTH", "YOU", "AssistantThreads",
]
