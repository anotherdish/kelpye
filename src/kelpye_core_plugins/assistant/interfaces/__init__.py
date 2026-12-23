"""The bundled ``assistant`` Plugin's contract: one Buffer per agent Thread
(``runtime/agent_threads.py``), the Commands that start, prompt and manage
Threads, and the ``AssistantThreads`` Service.

An **Assistant Buffer** (``ASSISTANT``) is drawn from ``AgentThreads.watch``,
so a Reload rebuilds it: a read-only transcript of the Thread's entries above
an editable input region (``ui/transcript.py``). Everything the agent sends is
untrusted text in the transcript; who wrote what is drawn by the Plugin as
Virtual Text and gutter marks, which no agent text can produce.

Its Views start in ``TYPING``, where the cursor stays in the input, text
inserts and ``TYPING_KEYS`` apply. ESC (``assistant-browse``) leaves for evil's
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

A Thread's Turns are a tree. Going back to one (``assistant-rewind-pick``, ``assistant-turn-goto``)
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
from kelpye.interfaces.ui.keymap import KeyState
from kelpye.interfaces.ui.style import Style
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.llmcontext.interfaces.models import Entry, ItemRef

PLUGIN = "assistant"

ASSISTANT = BufferType("assistant", "Assistant", parent=SPECIAL,
                       doc="An agent Thread: its transcript and an input region for the next prompt.")

BRANCHES = BufferType("assistant-branches", "Assistant branches", parent=SPECIAL,
                      doc="An agent Thread's Turns as a tree, one line each; RET continues from one.")

TYPING = KeyState("assistant")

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
    "AGENT", "ASSISTANT", "BRANCHES", "DEFAULT_AGENT", "FACES", "FOLDED",
    "HERE", "MENTION", "PLUGIN", "PROMPT", "SETTINGS", "TOOL", "TYPING", "WAITING", "YOU",
    "AssistantThreads",
]
