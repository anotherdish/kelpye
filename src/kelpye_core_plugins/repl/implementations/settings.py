"""The ``repl.<field>`` Settings, one per ``ReplConfig`` field."""

from __future__ import annotations

from typing import Any

from kelpye.interfaces.config.scope import DEFAULT, USER
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.plugins.repl import PLUGIN, ReplConfig
from kelpye.interfaces.runtime.plugin import PluginApi


def _positive(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("must be a positive int")
    return value


MAX_OUTPUT: Setting[int] = Setting(
    f"{PLUGIN}.max_output", int, ReplConfig.max_output,
    "Characters of printed text an agent-python-eval result keeps; the rest is cut from the front.",
    validate=_positive)

SETTINGS = (MAX_OUTPUT,)


def config(api: PluginApi) -> ReplConfig:
    return ReplConfig(max_output=api.settings.get(MAX_OUTPUT, (USER, DEFAULT)))
