"""The bundled ``assistant`` Plugin's contract: one Buffer per Agent Session
with a conversation (``runtime/agent_sessions.py``), the Commands that start, prompt and
manage them, and the ``AssistantSessions`` Service.

An **Assistant Buffer** (``ASSISTANT``) is drawn from ``AgentSessions.watch``,
so a Reload rebuilds it: a read-only transcript of the session's entries above
an editable input region (``InputConsole``). Everything the agent sends is
untrusted text in the transcript; who wrote what is drawn by the Plugin as
Virtual Text and gutter marks, which no agent text can produce.

It is a ``CONSOLE``: you type in it or browse it as in any other
(``console/interfaces``), with ``TYPING_KEYS`` and ``BROWSE_KEYS`` besides.

A message, wherever it is asked from, may mention files (``@src/app.py``,
``@"a b.md"``, ``@app.py#L10-20``), relative to the directory the session
works in. Those that exist are sent as links to their absolute paths, with
their text when the agent can't read it from disk; typing ``@`` in the input
completes them, and RET on one in the transcript opens it.

A message that is one of the agent's commands (``/compact``) is sent as it
is, without an LLM Context; ``/clear`` starts a new session instead, unless
the agent has its own. Typing ``/`` first in the input completes them.

A message sent while a turn runs waits below the transcript until the turn
ends (``AgentSessions.submit``); ``<up>`` in an empty input takes the last
one back to edit it.

A session's Turns are a tree. Going back to one (``assistant-rewind-pick``, ``assistant-turn-goto``)
drops nothing: the next message starts a branch there, and what followed
stays one, to go forward to again. A **Branches Buffer** (``BRANCHES``)
shows the tree, and each Turn's conversation unfolded. The files go too, if
the user wants: those the Turns in between changed are put back, with the
user's own changes since merged in or, where they overlap, reviewed
(file-sync's ``DiskReviews``). What was done is told in the transcript.

The current session of a View is that of the assistant (or Branches) Buffer it shows,
else the most recently updated one, with a conversation, that works where a new one
from that View would start (``ConsoleStart``, ``console/interfaces``).

The Plugin provides ``FollowUps`` for the annotations a session places: one is
asked in that session, resuming it if it was stopped.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.core_settings import face
from kelpye.interfaces.runtime.agent_sessions import SessionId
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.buffer_type import CONSOLE, SPECIAL, BufferType
from kelpye.interfaces.ui.style import Style
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.llmcontext.interfaces.models import Entry, ItemRef

PLUGIN = "assistant"

ASSISTANT = BufferType("assistant", "Assistant", parent=CONSOLE,
                       doc="An agent session: its transcript and an input region for the next prompt.")

BRANCHES = BufferType("assistant-branches", "Assistant branches", parent=SPECIAL,
                      doc="An agent session's Turns as a tree, one line each; RET continues from one.")


class AssistantSessions(ABC):
    """A Service at GLOBAL: which session a View's questions go to."""

    @abstractmethod
    async def current(self, view: View) -> SessionId | None:
        """The session of the assistant Buffer ``view`` shows, else the most
        recently updated one with a conversation, live or kept, that works
        where a new one from ``view`` starts (``ConsoleStart.root``)."""

    @abstractmethod
    def buffer_of(self, session: SessionId) -> Buffer | None:
        """``session``'s assistant Buffer, if it is open."""

    @abstractmethod
    async def context(self, view: View) -> Sequence[Entry]:
        """What the input of ``view``'s current session would be sent with now,
        what was left out included, by the Permissions it holds: none while
        it isn't live. Raises ValueError without one."""

    @abstractmethod
    async def leave_out(self, view: View, item: ItemRef, out: bool = True) -> None:
        """Take ``item`` out of that session's next message, or put it back."""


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
    "HERE", "MENTION", "PLUGIN", "PROMPT", "SETTINGS", "TOOL", "WAITING", "YOU",
    "AssistantSessions",
]
