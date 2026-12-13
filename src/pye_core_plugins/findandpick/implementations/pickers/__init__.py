"""The Pickers findandpick registers."""

from __future__ import annotations

from typing import Any

from pye.interfaces.plugins.findandpick import Picker
from pye_core_plugins.findandpick.implementations.pickers.agents import AgentScopesPicker
from pye_core_plugins.findandpick.implementations.pickers.buffers import BuffersPicker, LinesPicker
from pye_core_plugins.findandpick.implementations.pickers.evil import MarksPicker, RegistersPicker
from pye_core_plugins.findandpick.implementations.pickers.help import CommandsPicker, KeymapsPicker, SettingsPicker
from pye_core_plugins.findandpick.implementations.pickers.search import FilesPicker, GrepWordPicker, LiveGrepPicker

PICKERS: tuple[type[Picker[Any]], ...] = (
    FilesPicker, LiveGrepPicker, GrepWordPicker, BuffersPicker, LinesPicker, CommandsPicker, KeymapsPicker,
    SettingsPicker, MarksPicker, RegistersPicker, AgentScopesPicker,
)

__all__ = [
    "PICKERS",
    "AgentScopesPicker",
    "BuffersPicker",
    "CommandsPicker",
    "FilesPicker",
    "GrepWordPicker",
    "KeymapsPicker",
    "LinesPicker",
    "LiveGrepPicker",
    "MarksPicker",
    "RegistersPicker",
    "SettingsPicker",
]
