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

CLOSE_WINDOW = "window-close"
EXIT_KELPYE = "kelpye-exit"
DESCRIBE_PLUGINS = "plugins-show"
DESCRIBE_PROVIDERS = "providers-describe"  # (request: Request name) ranked and excluded Providers at the View
RELOAD_CONFIG = "config-reload"
CLOSE_INIT_REPORT = "init-report-close"
SET_BUFFER_TYPE = "buffer-type-set"
SHOW_BUFFER = "buffer-show"

# Notifications (ui/notification.py), each acting as the running actor.
RAISE_NOTIFICATION = "notification-raise"  # (body, level="info", title=None, key=None, ack=None)
LIST_NOTIFICATIONS = "notifications-list"  # (live=True) as data, with source, label and cause
OPEN_NOTIFICATION = "notification-open"  # (id=None: newest live) full body in a read-only Buffer; acknowledges
ACKNOWLEDGE_NOTIFICATION = "notification-acknowledge"  # (id=None: newest live)
ACKNOWLEDGE_ALL_NOTIFICATIONS = "notifications-acknowledge"  # every live one the actor may acknowledge
SHOW_NOTIFICATIONS = "notifications-show"  # history, with source and cause, in a read-only Buffer

CORE_LEADER_KEYBINDS: tuple[KeyEntry, ...] = (
    KeyPrefix("q", "quit"),
    KeyBind("q q", EXIT_KELPYE),
    KeyPrefix("h", "help"),
    KeyBind("h p", DESCRIBE_PLUGINS),
)
CORE_KEYBINDS: tuple[KeyEntry, ...] = ()

# Prompt (unlisted): config-reload (its ask lists the changed config files), kelpye-exit,
# window-close (detaches or exits), files-visit (opens files), visit-done and visit-cancel
# (save or close a Buffer a Visit waits for), buffer-type-set.
CORE_AGENT_PERMISSIONS: Mapping[str, Policy] = MappingProxyType({
    ATTACH.name: "prompt",          # an agent attaching asks you yes or no
    STOP_COMMAND: "allow",          # stops only the agent itself
    LOG_COMMAND: "allow",
    DESCRIBE_PLUGINS: "allow",
    DESCRIBE_PROVIDERS: "allow",
    CLOSE_INIT_REPORT: "allow",
    SET_VIEW_CHROME: "allow",       # padding, Outline and rounding of its own Views only
    SHOW_BUFFER: "allow",
    # Always labelled with the agent and capped per owner; an agent can only acknowledge its own.
    RAISE_NOTIFICATION: "allow",
    LIST_NOTIFICATIONS: "allow",
    OPEN_NOTIFICATION: "allow",
    ACKNOWLEDGE_NOTIFICATION: "allow",
    ACKNOWLEDGE_ALL_NOTIFICATIONS: "allow",
    SHOW_NOTIFICATIONS: "allow",
    # A launched agent's own tools (advisory: it runs as you). Others prompt.
    "acp-read": "allow",
    "acp-search": "allow",
    "acp-think": "allow",
})
