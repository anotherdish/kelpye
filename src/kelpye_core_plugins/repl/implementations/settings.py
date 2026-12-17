"""The ``repl.<field>`` Settings, one per ``ReplConfig`` field."""

from __future__ import annotations

from typing import Any

from kelpye.interfaces import core_settings
from kelpye.interfaces.config.settings import Setting
from kelpye_core_plugins.repl.interfaces import PLUGIN, ReplConfig
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.ui.style import Style


def _positive(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("must be a positive int")
    return value


MAX_OUTPUT: Setting[int] = Setting(
    f"{PLUGIN}.max_output", int, ReplConfig.max_output,
    "Characters of printed text an agent-python-eval result keeps; the rest is cut from the front.",
    read_at="global", validate=_positive)

PROMPT = "repl-prompt"
PROMPT_FACE = core_settings.face(PROMPT, Style(inherit=("accent",), bold=True),
                                 "The Console's input prompt, In [n]: and its ...: lines.")

SETTINGS = (MAX_OUTPUT, PROMPT_FACE)


def config(api: PluginApi) -> ReplConfig:
    return ReplConfig(max_output=api.settings.get(MAX_OUTPUT))
