"""The ``completion`` Plugin (``completion/interfaces``): a prompt's
candidates in a list under it, and completion popups in Buffers.

Prompt candidates are ranked by a fuzzy matcher set as ``prompt.rank``
(``implementations/fuzzy.py``: fzy scoring with fzf's extended syntax,
e.g. ``foo 'bar ^src py$ !test``); matched characters are drawn with the
face ``completion-match``.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.core_defaults import TYPING
from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.runtime.plugin import KeyOffer, Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.completion.interfaces import PLUGIN
from kelpye_core_plugins.completion.interfaces.commands import (
    completion,
    completion_accept,
    completion_close,
    completion_enter,
    completion_select,
)


class CompletionPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    keys: ClassVar[tuple[KeyOffer, ...]] = (KeyOffer(TYPING, KeyBind("C-n", completion)),)
    agent_permissions: ClassVar[Mapping[str, Policy]] = MappingProxyType(dict.fromkeys((
        completion.name, completion_select.name, completion_accept.name, completion_enter.name,
        completion_close.name,
    ), "allow"))

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces import core_settings
        from kelpye.interfaces.ui.style import Style
        from kelpye_core_plugins.completion.implementations import menu, prompt
        from kelpye_core_plugins.completion.implementations.fuzzy import Ranker
        from kelpye_core_plugins.completion.interfaces import SETTINGS

        api.declare_setting(core_settings.face("completion", Style(inherit=("surface",)),
                                               "The candidate list and the completion popup."))
        api.declare_setting(core_settings.face("completion-selected", Style(inherit=("highlight",)),
                                               "The selected candidate."))
        api.declare_setting(core_settings.face("completion-match", Style(inherit=("match",)),
                                               "The characters of a candidate that the input matched."))
        for setting in SETTINGS:
            api.declare_setting(setting)
        api.values.set(core_settings.PROMPT_RANK, Ranker())
        prompt.register(api)
        menu.register(api)
