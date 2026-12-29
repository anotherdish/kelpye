"""The findandpick Plugin's Command declarations."""

from __future__ import annotations

from typing import Annotated, Any

from kelpye.interfaces.runtime.command import RootArg
from kelpye.interfaces.runtime.declaration import abstract_command
from kelpye_core_plugins.findandpick.interfaces import DEFAULT_LIMIT, RESULTS, ResultMove


@abstract_command("findandpick", label="find and pick")
def findandpick(picker: str = "", query: str = "", cwd: Annotated[str, RootArg()] = "",
                limit: int = DEFAULT_LIMIT) -> Any:
    """Find and pick with ``picker`` (files, live-grep, grep-word, buffers, lines, commands,
    keymaps, settings, marks, registers, or any Plugin's), starting with ``query``
    (at most 1024 characters).
    ``resume`` reopens this Client's last picker as it was; no picker asks which.
    ``cwd`` searches there; without it files, live-grep and grep-word start where
    ``findandpick.search_start`` says (by default the Current Workspace), and the others
    in the Current Workspace.

    Unattended (an agent), or with no Client attached, it opens nothing and returns up
    to ``limit`` ranked entries, ``[{label, path, line, col, positions}]`` with 1-based
    line and col; with no picker, ``[{name, description}]``. Without a Client it
    searches ``cwd``, else the most recently active Client's Current Workspace, else home."""


@abstract_command("findandpick-resume", label="resume picker")
def findandpick_resume() -> None:
    """Reopen this Client's last picker as it was."""


@abstract_command("findandpick-result-next", label="next result", during=RESULTS)
def findandpick_result_next(count: int = 1) -> None:
    """Jump to the next exported result."""


@abstract_command("findandpick-result-previous", label="previous result", during=RESULTS)
def findandpick_result_previous(count: int = 1) -> None:
    """Jump to the previous exported result."""


@abstract_command("findandpick--action", label="picker action", internal=True)
def findandpick__action(action: str) -> None:
    """Do ``action`` in the open picker: next, previous, mark, preview-up and
    preview-down keep it open; export, refine, default, split, vsplit and the
    picker's own actions (e.g. kill) act on the marked entries, else the selected one."""


@abstract_command("findandpick-result-goto", label="go to result", during=RESULTS)
def findandpick_result_goto(action: str = ResultMove.GOTO, count: int = 1) -> None:
    """Jump to an exported result: ``goto`` the one at the cursor in a results
    Buffer, or the ``next`` or ``previous`` one (``]q`` / ``[q``) of the export
    shown in this View, else of the newest."""


@abstract_command("findandpick-agent-permissions", label="find agent-permissions")
def findandpick_agent_permissions(query: str = "", cwd: Annotated[str, RootArg()] = "",
                                  limit: int = DEFAULT_LIMIT) -> Any:
    """Agent Permissions: policy, deciding key and file, holders; picking one revokes it.

    The agent-permissions picker: see ``findandpick``."""


@abstract_command("findandpick-marks", label="find marks")
def findandpick_marks(query: str = "", cwd: Annotated[str, RootArg()] = "", limit: int = DEFAULT_LIMIT) -> Any:
    """evil marks; dd (normal) deletes.

    The marks picker: see ``findandpick``."""


@abstract_command("findandpick-registers", label="find registers")
def findandpick_registers(query: str = "", cwd: Annotated[str, RootArg()] = "", limit: int = DEFAULT_LIMIT) -> Any:
    """evil registers; picking pastes, dd (normal) clears.

    The registers picker: see ``findandpick``."""


@abstract_command("findandpick-commands", label="find commands")
def findandpick_commands(query: str = "", cwd: Annotated[str, RootArg()] = "", limit: int = DEFAULT_LIMIT) -> Any:
    """Commands, searched by name, summary and keys; picking one runs it.

    The commands picker: see ``findandpick``."""


@abstract_command("findandpick-keymaps", label="find keymaps")
def findandpick_keymaps(query: str = "", cwd: Annotated[str, RootArg()] = "", limit: int = DEFAULT_LIMIT) -> Any:
    """Key bindings here, with where each came from; picking one runs it.

    The keymaps picker: see ``findandpick``."""


@abstract_command("findandpick-settings", label="find settings")
def findandpick_settings(query: str = "", cwd: Annotated[str, RootArg()] = "", limit: int = DEFAULT_LIMIT) -> Any:
    """Settings, with their values here and who set them.

    The settings picker: see ``findandpick``."""


@abstract_command("findandpick-files", label="find files")
def findandpick_files(query: str = "", cwd: Annotated[str, RootArg()] = "", limit: int = DEFAULT_LIMIT) -> Any:
    """Find files by name; M-w switches Workspace.

    The files picker: see ``findandpick``."""


@abstract_command("findandpick-live-grep", label="find live-grep")
def findandpick_live_grep(query: str = "", cwd: Annotated[str, RootArg()] = "", limit: int = DEFAULT_LIMIT) -> Any:
    """Search file contents as you type (rg regex); M-w switches Workspace.

    The live-grep picker: see ``findandpick``."""


@abstract_command("findandpick-grep-word", label="find grep-word")
def findandpick_grep_word(query: str = "", cwd: Annotated[str, RootArg()] = "", limit: int = DEFAULT_LIMIT) -> Any:
    """Search file contents for the word under the cursor; M-w switches Workspace.

    The grep-word picker: see ``findandpick``."""


@abstract_command("findandpick-buffers", label="find buffers")
def findandpick_buffers(query: str = "", cwd: Annotated[str, RootArg()] = "", limit: int = DEFAULT_LIMIT) -> Any:
    """Open Buffers; dd (normal) or M-d (insert) kills.

    The buffers picker: see ``findandpick``."""


@abstract_command("findandpick-workspace-buffers", label="find workspace buffers")
def findandpick_workspace_buffers(query: str = "", cwd: Annotated[str, RootArg()] = "",
                                  limit: int = DEFAULT_LIMIT) -> Any:
    """Open Buffers of this Buffer's Workspace, terminals and agents included; dd (normal) or M-d (insert) kills.

    A Buffer is listed under its Effective Workspace, a terminal or agent under the one it was
    started in, wherever it has gone since. Opened from a Buffer with none, it lists the Current
    Workspace's; ``cwd`` lists those of the Workspace holding that directory.

    The workspace-buffers picker: see ``findandpick``."""


@abstract_command("findandpick-lines", label="find lines")
def findandpick_lines(query: str = "", cwd: Annotated[str, RootArg()] = "", limit: int = DEFAULT_LIMIT) -> Any:
    """Lines of the current Buffer.

    The lines picker: see ``findandpick``."""
