"""The filedial Plugin's Command declarations."""

from __future__ import annotations

from typing import Any

from kelpye.interfaces.runtime.declaration import abstract_command
from kelpye_core_plugins.findandpick.interfaces import DEFAULT_LIMIT


@abstract_command("filedial-dir-pick", label="browse directory")
def filedial_dir_pick(query: str = "", cwd: str = "", limit: int = DEFAULT_LIMIT) -> Any:
    """Pick from the files and directories beside this file, or beneath ``cwd``. Without a file it
    starts at the working directory. Picking a directory enters it; ``M--`` goes to the parent."""


@abstract_command("filedial-file-move", label="move file")
def filedial_file_move(to: str | None = None, create_dirs: bool = False, imports: bool = True) -> Any:
    """Move or rename this Buffer's file, the Buffer with it, unsaved changes and undo history kept, and
    update the imports of it that its language servers know of. Without ``to``, edit the path in a float.
    ``to`` may be relative to the file's directory, start with ``~``, or name a directory to move into.
    Unattended, missing directories need ``create_dirs`` and nothing is overwritten; ``imports=false``
    only moves."""


@abstract_command("filedial--move-finish", label="finish path", internal=True)
def filedial__move_finish(accept: bool = True) -> None:
    """Move to the path edited here, or with ``accept=false`` don't."""
