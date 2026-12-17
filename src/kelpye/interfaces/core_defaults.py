"""The core's own Commands' names and the defaults it offers for them, as a
Plugin offers its own (``Plugin.leader_keybinds``, ``keybinds``,
``agent_permissions``): nothing here is bound or permitted until the
user's ``init.py`` applies it, as the starter does.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from kelpye.interfaces.runtime.agent import LOG_COMMAND, STOP_COMMAND
from kelpye.interfaces.runtime.agent_permissions import ATTACH, Policy
from kelpye.interfaces.ui.chrome import SET_VIEW_CHROME
from kelpye.interfaces.ui.keymap import KeyBind, KeyEntry, KeyPrefix

CLOSE_WINDOW = "close-window"
EXIT_KELPYE = "exit-kelpye"
DESCRIBE_PLUGINS = "describe-plugins"
RELOAD_CONFIG = "reload-config"
CLOSE_INIT_REPORT = "close-init-report"
SET_BUFFER_TYPE = "set-buffer-type"
SHOW_BUFFER = "show-buffer"

CORE_LEADER_KEYBINDS: tuple[KeyEntry, ...] = (
    KeyPrefix("q", "quit"),
    KeyBind("q q", EXIT_KELPYE),
    KeyPrefix("h", "help"),
    KeyBind("h p", DESCRIBE_PLUGINS),
)
CORE_KEYBINDS: tuple[KeyEntry, ...] = ()

# Prompt (unlisted): reload-config (its ask lists the changed config files), exit-kelpye,
# close-window (detaches or exits), visit-files (opens files), visit-done and visit-abort
# (save or close a Buffer a Visit waits for), set-buffer-type.
CORE_AGENT_PERMISSIONS: Mapping[str, Policy] = MappingProxyType({
    ATTACH.name: "prompt",          # an agent attaching asks you yes or no
    STOP_COMMAND: "allow",          # stops only the agent itself
    LOG_COMMAND: "allow",
    DESCRIBE_PLUGINS: "allow",
    CLOSE_INIT_REPORT: "allow",
    SET_VIEW_CHROME: "allow",       # padding, Outline and rounding of its own Views only
    SHOW_BUFFER: "allow",
})
