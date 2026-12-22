"""The bundled ``assistant`` Plugin's contract: one Buffer per agent Thread
(``runtime/agent_threads.py``), the Commands that start, prompt and manage
Threads, and the ``AssistantThreads`` Service.

An **Assistant Buffer** (``ASSISTANT``) is drawn from ``AgentThreads.watch``,
so a Reload rebuilds it: a read-only transcript of the Thread's entries above
an editable input region (``ui/transcript.py``). Everything the agent sends is
untrusted text in the transcript; who wrote what is drawn by the Plugin as
Virtual Text and gutter marks, which no agent text can produce.

Its Views start in ``TYPING``, where the cursor stays in the input, text
inserts and ``TYPING_KEYS`` apply. ESC (``BROWSE``) leaves for evil's
``NORMAL``, with ``BROWSE_KEYS``, to move through, search and copy the whole
Buffer. While no View of a Buffer is ``TYPING`` its input is read-only too
(``Transcript.lock``), so nothing browsing runs changes the draft.

A message, wherever it is asked from, may mention files (``@src/app.py``,
``@"a b.md"``, ``@app.py#L10-20``), relative to the asking Client's Current
Workspace. Those that exist are sent as links to their absolute paths, with
their text when the agent can't read it from disk; typing ``@`` in the input
completes them, and RET on one in the transcript opens it.

A message that is one of the agent's commands (``/compact``) is sent as it
is, without an LLM Context; ``/clear`` starts a new Thread instead, unless
the agent has its own. Typing ``/`` first in the input completes them.

A message sent while a turn runs waits below the transcript until the turn
ends (``AgentThreads.submit``); ``<up>`` in an empty input takes the last
one back to edit it.

A Thread's Turns are a tree. Going back to one (``REWIND``, ``TURN_GOTO``)
drops nothing: the next message starts a branch there, and what followed
stays one, to go forward to again. A **Branches Buffer** (``BRANCHES``)
shows the tree, and each Turn's conversation unfolded. The files go too, if
the user wants: those the Turns in between changed are put back, with the
user's own changes since merged in or, where they overlap, reviewed
(file-sync's ``DiskReviews``). What was done is told in the transcript.

The current Thread of a View is the Thread of the assistant (or Branches) Buffer it shows,
else the most recently updated Thread whose working directory is the View's
Workspace root (else its directory).

Annotations a Thread's session places are its Thread's (``Origin.key``),
and the Plugin provides ``FollowUps`` for them: a follow-up is asked in that
Thread, resuming it if it ended.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.core_settings import face
from kelpye.interfaces.runtime.agent_threads import ThreadId
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.buffer_type import SPECIAL, BufferType
from kelpye.interfaces.ui.keymap import KeyBind, KeyState
from kelpye.interfaces.ui.style import Style
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.llmcontext.interfaces.models import Entry, ItemRef

PLUGIN = "assistant"

ASSISTANT = BufferType("assistant", "Assistant", parent=SPECIAL,
                       doc="An agent Thread: its transcript and an input region for the next prompt.")

BRANCHES = BufferType("assistant-branches", "Assistant branches", parent=SPECIAL,
                      doc="An agent Thread's Turns as a tree, one line each; RET continues from one.")

TYPING = KeyState("assistant")

# --- commands (thread: a ThreadId; default the current Thread) -------------------------

NEW = "assistant-new"  # (agent?) a new Thread in the View's Workspace, shown in its ui.region
ASK = "assistant-ask"  # (question) the current Thread, with the LLM Context of the asking View
EXPLAIN = "assistant-explain-at-point"  # ask the current Thread about the selection or word at point; annotate it
SUBMIT = "assistant-submit"  # the input region of an assistant Buffer; it waits while a turn runs
SUBMIT_NOW = "assistant-submit-now"  # the input, else the next message queued, without waiting for the turn
CONTEXT = "assistant-context-pick"  # what the next message is sent with: the picker (and its command) to remove some
RECALL = "assistant-input-recall"  # (delta: int) -1 an earlier message of the Thread, +1 a later one
BROWSE = "assistant-browse"  # TYPING -> evil's NORMAL
TYPE = "assistant-type"  # (at: "here" | "after" | "end") back to TYPING
MOUSE = "assistant--mouse"  # (action) in TYPING
OPEN = "assistant"  # (thread?) show the current Thread's Buffer
OPEN_ENTRY = "assistant-entry-open"  # the location or fold at point
TOGGLE_ENTRY = "assistant-entry-toggle"  # fold or unfold the entry at point
CANCEL = "assistant-cancel"  # (thread?) the running turn
CLOSE = "assistant-stop"  # (thread?) end its Agent Session; the Buffer stays
RESUME = "assistant-resume"  # (thread?) open an ended Thread again
DELETE = "assistant-delete"  # (thread?) after asking: forget it and its record
SET_OPTION = "assistant-option-set"  # (option?, value?) e.g. the agent's mode
REWIND = "assistant-rewind-pick"  # your messages: the picker (and its command) to go back to before one and edit it
BRANCHES_SHOW = "assistant-branches-show"  # (thread?) the tree of its Turns
TURN_GOTO = "assistant-turn-goto"  # (turn?, before?, restore?, thread?) go to after (or before) a Turn; default: at point
TURN_DIFF = "assistant-turn-diff"  # (turn?, thread?) what a Turn changed in the files; default: at point
FILES_UNDO = "assistant-files-undo"  # (thread?) put the files back as before the last restore
TURN_TOGGLE = "assistant-turn-toggle"  # in BRANCHES: fold or unfold the conversation of the Turn at point
TURNS = "assistant-turns-list"  # (thread?) every Turn of the tree, as data
THREADS = "assistant-threads-pick"  # the Threads picker (and its command)


TYPING_KEYS = (  # offered for TYPING with editing's LINE_KEYS; typed text inserts (the Keymap's default)
    KeyBind("RET", SUBMIT), KeyBind("M-RET", SUBMIT_NOW),
    *(KeyBind(k, "newline-insert") for k in ("S-RET", "C-j")),
    *(KeyBind(k, RECALL, {"delta": -1}) for k in ("<up>", "C-p")),
    *(KeyBind(k, RECALL, {"delta": 1}) for k in ("<down>", "C-n")),
    KeyBind("ESC", BROWSE),
    KeyBind("<mouse-1>", MOUSE, {"action": "click"}), KeyBind("<mouse-1-drag>", MOUSE, {"action": "drag"}),
    KeyBind("<wheel-up>", MOUSE, {"action": "wheel-up"}), KeyBind("<wheel-down>", MOUSE, {"action": "wheel-down"}),
)
BRANCHES_KEYS = (KeyBind("RET", TURN_GOTO), KeyBind("TAB", TURN_TOGGLE), KeyBind("d", TURN_DIFF), KeyBind("u", FILES_UNDO))
BROWSE_KEYS = (  # offered for evil's NORMAL
    KeyBind("RET", OPEN_ENTRY), KeyBind("TAB", TOGGLE_ENTRY),
    *(KeyBind(k, TYPE, {"at": "here"}) for k in ("i", "I", "<insert>")),
    KeyBind("a", TYPE, {"at": "after"}),
    *(KeyBind(k, TYPE, {"at": "end"}) for k in ("A", "o", "O", "q")),
)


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

    @abstractmethod
    async def context(self, view: View) -> Sequence[Entry]:
        """What the input of ``view``'s current Thread would be sent with now,
        what was left out included. Raises ValueError without a Thread, or
        when it isn't open: its Agent Session's Permissions decide."""

    @abstractmethod
    async def leave_out(self, view: View, item: ItemRef, out: bool = True) -> None:
        """Take ``item`` out of that Thread's next message, or put it back."""


# --- settings --------------------------------------------------------------------------


DEFAULT_AGENT: Setting[str] = Setting(
    f"{PLUGIN}.default_agent", str, "",
    "The agent.servers name assistant-new and assistant-ask start; empty: the only one, else ask.",
    read_at="global")
SETTINGS = (DEFAULT_AGENT,)

# --- faces -----------------------------------------------------------------------------

YOU = "assistant-you"
AGENT = "assistant-agent"
FOLDED = "assistant-folded"
TOOL = "assistant-tool"
WAITING = "assistant-waiting"
PROMPT = "assistant-prompt"
HERE = "assistant-here"
MENTION = "assistant-mention"

FACES = (
    face(YOU, Style(inherit=("accent",), reverse=True, bold=True), "The You header of your messages."),
    face(AGENT, Style(reverse=True, bold=True),
         "The agent's header before each of its entries, and the gutter mark on every line it wrote."),
    face(FOLDED, Style(inherit=("muted",), italic=True), "Thoughts, and the context line of your messages."),
    face(TOOL, Style(inherit=("info",)), "An agent's tool call line."),
    face(WAITING, Style(inherit=("warning",), bold=True), "A Permission ask waiting for you."),
    face(HERE, Style(inherit=("accent",), bold=True), "The Turn the conversation stands after, among its branches."),
    face(MENTION, Style(inherit=("accent",), underline=True), "A file mentioned in your message (@path)."),
    face(PROMPT, Style(inherit=("accent",), bold=True), "The input region's prompt."),
)

__all__ = [
    "AGENT",
    "ASK",
    "ASSISTANT",
    "BRANCHES",
    "BRANCHES_KEYS",
    "BRANCHES_SHOW",
    "BROWSE",
    "BROWSE_KEYS",
    "CANCEL",
    "CLOSE",
    "CONTEXT",
    "DEFAULT_AGENT",
    "DELETE",
    "EXPLAIN",
    "FACES",
    "FILES_UNDO",
    "FOLDED",
    "HERE",
    "MENTION",
    "MOUSE",
    "NEW",
    "OPEN",
    "OPEN_ENTRY",
    "PLUGIN",
    "PROMPT",
    "RECALL",
    "RESUME",
    "REWIND",
    "SETTINGS",
    "SET_OPTION",
    "SUBMIT",
    "SUBMIT_NOW",
    "THREADS",
    "TOGGLE_ENTRY",
    "TOOL",
    "TURNS",
    "TURN_DIFF",
    "TURN_GOTO",
    "TURN_TOGGLE",
    "TYPE",
    "TYPING",
    "TYPING_KEYS",
    "WAITING",
    "YOU",
    "AssistantThreads",
]
