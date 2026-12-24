"""The Pickers findandpick registers."""

from __future__ import annotations

from typing import Any

from kelpye_core_plugins.findandpick.interfaces import Picker
from kelpye_core_plugins.findandpick.implementations.pickers.agents import AgentPermissionsPicker, AgentsPicker
from kelpye_core_plugins.findandpick.implementations.pickers.buffers import BuffersPicker, LinesPicker
from kelpye_core_plugins.findandpick.implementations.pickers.evil import MarksPicker, RegistersPicker
from kelpye_core_plugins.findandpick.implementations.pickers.help import CommandsPicker, KeymapsPicker, SettingsPicker
from kelpye_core_plugins.findandpick.implementations.pickers.search import FilesPicker, GrepWordPicker, LiveGrepPicker
from kelpye_core_plugins.findandpick.implementations.pickers.workspaces import (
    FavoriteWorkspacesPicker,
    WorkspacesPicker,
)

PICKERS: tuple[type[Picker[Any]], ...] = (
    FilesPicker, LiveGrepPicker, GrepWordPicker, BuffersPicker, LinesPicker, CommandsPicker, KeymapsPicker,
    SettingsPicker, MarksPicker, RegistersPicker, AgentsPicker, AgentPermissionsPicker, WorkspacesPicker,
    FavoriteWorkspacesPicker,
)

__all__ = [
    "PICKERS",
    "AgentPermissionsPicker",
    "AgentsPicker",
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
    "WorkspacesPicker",
]
