"""The assistant Plugin's Command declarations."""

from __future__ import annotations

from typing import Any, Literal

from kelpye.interfaces.runtime.declaration import ASKED, abstract_command
from kelpye_core_plugins.assistant.interfaces import ASSISTANT, BRANCHES
from kelpye_core_plugins.findandpick.interfaces import DEFAULT_LIMIT


@abstract_command("assistant-new", label="new assistant thread")
def assistant_new(agent: str = "") -> str:
    """Start a Thread with ``agent`` (an agent.servers name; default: assistant.default_agent, the only
    one, else asks) in this View's Workspace, and show it (ui.region: the right dock by default). Returns its id."""
    ...


@abstract_command("assistant-ask", label="ask assistant")
def assistant_ask(question: str = ASKED, thread: str = "") -> None:
    """Ask the current Thread ``question``, sent with the LLM Context of this View; with no Thread here,
    offers to start one."""


@abstract_command("assistant-explain-at-point", label="explain at point")
def assistant_explain_at_point() -> None:
    """Ask the current Thread to explain the selection, else the word at point; its answer is placed as an
    annotation there once the turn ends. With no Thread here, offers to start one."""


@abstract_command("assistant-submit", applies_to=ASSISTANT, label="send")
def assistant_submit() -> None:
    """Send the input to this Buffer's Thread with the LLM Context of the View you came from. While a turn
    runs it is queued, and sent once the turn ends. With nothing typed, send the next message of a queue
    held by a stopped turn, or resume the Thread if it ended."""


@abstract_command("assistant-submit-now", applies_to=ASSISTANT, label="send now")
def assistant_submit_now() -> None:
    """Send the input, or with nothing typed the next message queued, without waiting for the running turn:
    the agent takes it into that turn if it can, else the turn is cancelled first."""


@abstract_command("assistant-input-recall", applies_to=ASSISTANT, label="recall message")
def assistant_input_recall(delta: int) -> None:
    """In the input, move a line up (``delta`` -1) or down (+1); past its first or last line, replace it
    with an earlier or later message you sent in this Thread, your draft being the latest. With nothing
    typed, up first takes back the last message still queued."""


@abstract_command("assistant-browse", applies_to=ASSISTANT, label="browse transcript")
def assistant_browse() -> None:
    """Stop typing: move through, search and copy the transcript with vim's keys. The input is kept as it is."""


@abstract_command("assistant-type", applies_to=ASSISTANT, label="type")
def assistant_type(at: Literal["here", "after", "end"] = "end") -> None:
    """Type in the input again: at or after the cursor if it is there, else at its end."""


@abstract_command("assistant-paste", applies_to=ASSISTANT, label="paste",
                  consequence="Put a register or your clipboard in the message you are writing")
def assistant_paste(after: bool = True, count: int | None = None, register: str | None = None) -> None:
    """Type in the input again and insert a register (default: evil's unnamed one) after the cursor, or at it."""


@abstract_command("assistant--mouse", applies_to=ASSISTANT, label="mouse", internal=True)
def assistant__mouse(action: Literal["click", "drag", "wheel-up", "wheel-down"]) -> None:
    """The mouse while typing: the wheel scrolls, a click or drag in the input places the cursor or
    selects, and a click in the transcript browses from there."""


@abstract_command("assistant-entry-open", applies_to=ASSISTANT, label="open entry", jump=True)
def assistant_entry_open() -> None:
    """Open the file mentioned at point, or the one the entry points at, or fold or unfold it."""


@abstract_command("assistant-entry-toggle", applies_to=ASSISTANT, label="fold entry")
def assistant_entry_toggle() -> None:
    """Fold or unfold the thought, tool call or context list at point."""


@abstract_command("assistant", label="open assistant")
def assistant(thread: str = "") -> None:
    """Show the current Thread's Buffer (``thread``: that one's); with no Thread here, offers to start one."""


@abstract_command("assistant-cancel", label="cancel turn")
def assistant_cancel(thread: str = "") -> None:
    """Stop the current Thread's running turn."""


@abstract_command("assistant-stop", label="close thread")
def assistant_stop(thread: str = "") -> None:
    """End the current Thread's Agent Session; its Buffer stays, and resuming continues it."""


@abstract_command("assistant-resume", label="resume thread")
def assistant_resume(thread: str = "") -> None:
    """Open an ended Thread again with a new Agent Session, and show it."""


@abstract_command("assistant-turn-goto", label="continue from turn",
                  consequence="Move the conversation to another point, and put files back as they were there")
def assistant_turn_goto(turn: str = "", before: bool = False,
                        restore: Literal["ask", "both", "conversation", "files"] = "ask", thread: str = "") -> None:
    """Continue the conversation after ``turn`` (default: the one at point among the branches), or with
    ``before`` from before it, with its message back in the input. The next message follows there; what
    followed until now stays as a branch. ``restore`` says what goes: the ``conversation``, the ``files`` its
    turns changed, or ``both``; by default it asks if any files would change. A running turn must end first."""


@abstract_command("assistant-files-undo", label="undo restored files",
                  consequence="Put the files back as they were before the last restore")
def assistant_files_undo(thread: str = "") -> None:
    """Put the files back as they were before the current Thread's last restore; again, to redo it."""


@abstract_command("assistant-turn-diff", label="show turn's changes")
def assistant_turn_diff(turn: str = "", thread: str = "") -> str:
    """Show what changed in the files during ``turn`` (default: the one at point among the branches), by
    whoever changed them, and return it as a unified diff."""
    ...


@abstract_command("assistant-branches-show", label="assistant branches")
def assistant_branches_show(thread: str = "") -> None:
    """Show every branch of the current Thread as a tree of its Turns: RET continues from the one at
    point, TAB shows its conversation."""


@abstract_command("assistant-turn-toggle", applies_to=BRANCHES, label="fold turn")
def assistant_turn_toggle() -> None:
    """Show or hide the conversation of the Turn at point."""


@abstract_command("assistant-turns-list", label="list turns")
def assistant_turns_list(thread: str = "") -> list[dict[str, Any]]:
    """Every Turn of the current Thread, on every branch, oldest first: its id, the ``parent`` it followed,
    what was asked and answered, the ``files`` that changed (null: no checkpoint), whether it is on the ``current`` branch and is its ``head``, and whether the
    conversation can continue after it."""
    ...


@abstract_command("assistant-delete", label="delete thread")
def assistant_delete(thread: str = "") -> None:
    """After asking, close the current Thread and forget it: kelpye's record, its Buffer, and the agent's
    own session where the agent can delete it."""


@abstract_command("assistant-option-set", label="set thread option")
def assistant_option_set(option: str = "", value: str = "", thread: str = "") -> None:
    """Set one of the options the agent offers for the current Thread, such as its mode; asks which and
    to what unless given (on/off options: ``true`` or ``false``)."""


@abstract_command("assistant-threads-pick", label="assistant threads")
def assistant_threads_pick(query: str = "", cwd: str = "", limit: int = DEFAULT_LIMIT) -> Any:
    """Assistant threads: RET opens, rr resumes, cc closes, dd deletes.
    The entry "more from an agent" lists its own sessions to adopt.

    The threads picker: see ``findandpick``."""


@abstract_command("assistant-rewind-pick", label="rewind assistant")
def assistant_rewind_pick(query: str = "", limit: int = DEFAULT_LIMIT) -> Any:
    """Go back to before one of your messages, to edit and send it again; what followed is kept as a branch.

    The assistant-rewind picker: see ``findandpick``."""


@abstract_command("assistant-context-pick", label="assistant context")
def assistant_context_pick(query: str = "", limit: int = DEFAULT_LIMIT) -> Any:
    """What your next message to the assistant is sent with; RET removes an item or puts it back.

    The assistant-context picker: see ``findandpick``."""
