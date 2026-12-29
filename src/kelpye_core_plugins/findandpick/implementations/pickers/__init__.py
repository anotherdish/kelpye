"""The Pickers findandpick registers."""

from __future__ import annotations

from typing import Any

from kelpye_core_plugins.findandpick.implementations.pickers.agents import AgentPermissionsPicker
from kelpye_core_plugins.findandpick.implementations.pickers.buffers import (
    BuffersPicker,
    LinesPicker,
    WorkspaceBuffersPicker,
)
from kelpye_core_plugins.findandpick.implementations.pickers.evil import MarksPicker, RegistersPicker
from kelpye_core_plugins.findandpick.implementations.pickers.help import CommandsPicker, KeymapsPicker, SettingsPicker
from kelpye_core_plugins.findandpick.implementations.pickers.search import FilesPicker, GrepWordPicker, LiveGrepPicker
from kelpye_core_plugins.findandpick.implementations.pickers.workspaces import (
    FavoriteWorkspacesPicker,
    WorkspacesPicker,
)
from kelpye_core_plugins.findandpick.interfaces import Picker

PICKERS: tuple[type[Picker[Any]], ...] = (
    FilesPicker, LiveGrepPicker, GrepWordPicker, BuffersPicker, WorkspaceBuffersPicker, LinesPicker,
    CommandsPicker, KeymapsPicker, SettingsPicker, MarksPicker, RegistersPicker, AgentPermissionsPicker, WorkspacesPicker,
    FavoriteWorkspacesPicker,
)

__all__ = [
    "PICKERS",
    "AgentPermissionsPicker",
    "BuffersPicker",
    "CommandsPicker",
    "FavoriteWorkspacesPicker",
    "FilesPicker",
    "GrepWordPicker",
    "KeymapsPicker",
    "LinesPicker",
    "LiveGrepPicker",
    "MarksPicker",
    "RegistersPicker",
    "SettingsPicker",
    "WorkspaceBuffersPicker",
    "WorkspacesPicker",
]
