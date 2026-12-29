"""kelpye's bundled Plugins. This package exports their classes, for
``init.py`` to pass to ``UserApi.enable``, and the classes
``UserApi.configure`` takes: findandpick's Pickers and the ``Picker``
contract for writing new ones. Importing one only defines the class;
nothing runs until it is enabled. Like any installed Plugin's package,
``config-reload`` imports it again.
"""

from kelpye_core_plugins.findandpick.interfaces import Entry, FindContext, Picker, PickerConfig, Preview, keys_field
from kelpye_core_plugins.agent import AgentPlugin
from kelpye_core_plugins.annotations import AnnotationsPlugin
from kelpye_core_plugins.assistant import AssistantPlugin
from kelpye_core_plugins.browser import BrowserPlugin
from kelpye_core_plugins.bufferline import BufferlinePlugin
from kelpye_core_plugins.completion import CompletionPlugin
from kelpye_core_plugins.console import ConsolePlugin
from kelpye_core_plugins.editing import EditingPlugin
from kelpye_core_plugins.evil import EvilPlugin
from kelpye_core_plugins.file_sync import FileSyncPlugin
from kelpye_core_plugins.filedial import FiledialPlugin
from kelpye_core_plugins.findandpick import (
    AgentPermissionsPicker,
    BuffersPicker,
    CommandsPicker,
    ExportKeys,
    FavoriteWorkspacesPicker,
    FilesPicker,
    FindAndPickPlugin,
    GrepWordPicker,
    KeymapsPicker,
    LinesPicker,
    LiveGrepPicker,
    MarksPicker,
    RegistersPicker,
    SettingsPicker,
    WorkspaceBuffersPicker,
    WorkspacesPicker,
)
from kelpye_core_plugins.image import ImagePlugin
from kelpye_core_plugins.lang import LangPlugin
from kelpye_core_plugins.llmcontext import LLMContextPlugin
from kelpye_core_plugins.lsp import LspPlugin
from kelpye_core_plugins.notify import NotifyPlugin
from kelpye_core_plugins.prettyview import PrettyviewPlugin
from kelpye_core_plugins.repl import ReplPlugin
from kelpye_core_plugins.syntax import SyntaxPlugin
from kelpye_core_plugins.terminal import TerminalPlugin
from kelpye_core_plugins.theme import ThemePlugin
from kelpye_core_plugins.which_key import WhichKeyPlugin

__all__ = [
    "AgentPermissionsPicker",
    "AgentPlugin",
    "AnnotationsPlugin",
    "AssistantPlugin",
    "BrowserPlugin",
    "BufferlinePlugin",
    "BuffersPicker",
    "CommandsPicker",
    "CompletionPlugin",
    "ConsolePlugin",
    "EditingPlugin",
    "Entry",
    "EvilPlugin",
    "ExportKeys",
    "FavoriteWorkspacesPicker",
    "FileSyncPlugin",
    "FiledialPlugin",
    "FilesPicker",
    "FindAndPickPlugin",
    "FindContext",
    "GrepWordPicker",
    "ImagePlugin",
    "KeymapsPicker",
    "LLMContextPlugin",
    "LangPlugin",
    "LinesPicker",
    "LspPlugin",
    "LiveGrepPicker",
    "MarksPicker",
    "NotifyPlugin",
    "Picker",
    "PickerConfig",
    "PrettyviewPlugin",
    "Preview",
    "RegistersPicker",
    "ReplPlugin",
    "SettingsPicker",
    "SyntaxPlugin",
    "TerminalPlugin",
    "ThemePlugin",
    "WhichKeyPlugin",
    "WorkspaceBuffersPicker",
    "WorkspacesPicker",
    "keys_field",
]
