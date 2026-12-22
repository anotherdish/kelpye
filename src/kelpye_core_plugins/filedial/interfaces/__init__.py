"""``filedial``'s names: moving the current file by editing its path, and
picking files from a directory that can be walked up and down."""

from __future__ import annotations

from kelpye.interfaces.text.buffer_type import PROMPT, BufferType

PLUGIN = "filedial"

FILE_MOVE = "filedial-file-move"
DIR_PICK = "filedial-dir-pick"
MOVE_FINISH = "filedial--move-finish"
"""Accepts or cancels the path being edited; bound in ``MOVE_PATH`` only."""

MOVE_PATH = BufferType("filedial-path", "Move to", parent=PROMPT,
                       doc="The path filedial-file-move edits: one line, with vim's motions and operators.")

SERVER_SECONDS = 5.0
"""How long a move waits for language servers to say what imports change."""

__all__ = ["DIR_PICK", "FILE_MOVE", "MOVE_FINISH", "MOVE_PATH", "PLUGIN", "SERVER_SECONDS"]
