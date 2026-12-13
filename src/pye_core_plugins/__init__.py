"""pye's bundled Plugins. This package exports their classes, for
``init.py`` to pass to ``UserApi.enable`` (ADR 0017), and the classes
``UserApi.configure`` takes: findandpick's Pickers and the ``Picker``
contract for writing new ones. Importing one only defines the class;
nothing runs until it is enabled. Like any installed Plugin's package,
``reload-config`` imports it again.
"""

from pye.interfaces.plugins.findandpick import Entry, FindContext, Picker, PickerConfig, Preview, keys_field
from pye_core_plugins.agent import AgentPlugin
from pye_core_plugins.completion import CompletionPlugin
from pye_core_plugins.editing import EditingPlugin
from pye_core_plugins.evil import EvilPlugin
from pye_core_plugins.findandpick import (
    BuffersPicker,
    CommandsPicker,
    ExportKeys,
    FilesPicker,
    FindAndPickPlugin,
    GrepWordPicker,
    KeymapsPicker,
    LinesPicker,
    LiveGrepPicker,
    MarksPicker,
    RegistersPicker,
    SettingsPicker,
)
from pye_core_plugins.which_key import WhichKeyPlugin

__all__ = [
    "AgentPlugin",
    "BuffersPicker",
    "CommandsPicker",
    "CompletionPlugin",
    "EditingPlugin",
    "Entry",
    "EvilPlugin",
    "ExportKeys",
    "FilesPicker",
    "FindAndPickPlugin",
    "FindContext",
    "GrepWordPicker",
    "KeymapsPicker",
    "LinesPicker",
    "LiveGrepPicker",
    "MarksPicker",
    "Picker",
    "PickerConfig",
    "Preview",
    "RegistersPicker",
    "SettingsPicker",
    "WhichKeyPlugin",
    "keys_field",
]
