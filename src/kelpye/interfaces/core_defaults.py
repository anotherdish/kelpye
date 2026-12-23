"""The core Keyspaces, and the defaults
the core offers, as a Plugin offers its own (``Plugin.keys``,
``agent_permissions``): nothing here is bound or permitted until the user's
``init.py`` applies it (``UserApi.bind_keys``), as the starter does.

The Keyspaces are shared vocabulary: Plugins offer keys into them and
``init.py`` places them with ``KeyMount`` (the starter: ``LEADER`` under
``SPC`` and ``M-SPC``, ``FILE`` under ``f`` in ``LEADER``, ...).
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from kelpye.interfaces.commands import command_execute, workspace_favorite_list, workspace_list
from kelpye.interfaces.runtime.agent_permissions import ATTACH, Policy
from kelpye.interfaces.runtime.plugin import KeyOffer
from kelpye.interfaces.ui.keymap import KeyBind, Keyspace
from kelpye.interfaces.commands import (
    buffer_show,
    buffer_workspace_describe,
    buffer_workspace_set,
    config_open,
    config_reload,
    init_report_close,
    kelpye_exit,
    keys_recent,
    keys_show,
    notification_acknowledge,
    notification_open,
    notification_raise,
    notifications_acknowledge,
    notifications_list,
    notifications_show,
    plugins_show,
    providers_describe,
    session_log_show,
    session_stop,
    view_chrome_set,
    view_wrap_toggle,
    workspace_current_from_buffer,
    workspace_favorite_toggle,
    workspace_open,
    workspace_select,
    workspace_trust,
    workspace_untrust,
    workspaces_show,
)


LEADER = Keyspace("leader", "leader", "Everything else, by topic: the keys init.py places under SPC and M-SPC.")
FILE = Keyspace("file", "file", "Files: find, save, write, revert.")
BUFFER = Keyspace("buffer", "buffer", "Buffers: pick, kill, arrange.")
HELP = Keyspace("help", "help", "Describe keys, commands, Settings, faces and Plugins (Emacs's C-h).")
SEARCH = Keyspace("search", "search", "Search within Buffers.")
WINDOW = Keyspace("window", "window", "Views: split, focus, move, close (vim's C-w).")
LANG = Keyspace("lang", "lang", "Language features: rename, actions, format, symbols, servers.")
EVAL = Keyspace("eval", "eval", "Evaluate code.")
OPEN = Keyspace("open", "open", "Open a tool: a terminal, the Python Console.")
NOTIFY = Keyspace("notify", "notifications", "Notifications: open, acknowledge, history.")
AGENTS = Keyspace("agents", "agents", "Agent Threads and annotations.")
QUIT = Keyspace("quit", "quit", "Leave kelpye.")
TOGGLE = Keyspace("toggle", "toggle", "Toggle display options: wrap.")
LOCAL = Keyspace("local", "local", "Keys for this kind of Buffer, bound at its Buffer Type.")
CTL_C = Keyspace("ctl-c", "buffer actions", "C-c keys for this kind of Buffer: C-c C-c sends or commits, C-c C-k aborts.")
NEXT = Keyspace("next", "next", "Go to the next one: buffer, diagnostic, annotation, result.")
PREVIOUS = Keyspace("previous", "previous", "Go to the previous one: buffer, diagnostic, annotation, result.")
GOTO = Keyspace("goto", "go to", "vim's g keys: definitions, motions, case operators.")
VIEW = Keyspace("view", "scroll", "vim's z keys: where the View scrolls to.")
TYPING = Keyspace("typing", "typing", "Keys while typing text, such as C-n for completion: init.py includes it in "
                  "a typing Key State.")
PROJECT = Keyspace("project", "project", "Workspaces: open, list, select as Current, trust, describe.")
PLAIN = Keyspace("plain", "plain", "Single keys with no prefix, such as K (hover) and M-1 (first tab).")

CORE_KEYS: tuple[KeyOffer, ...] = (
    KeyOffer(None, KeyBind("M-x", command_execute)),
    KeyOffer(QUIT, KeyBind("q", kelpye_exit)),
    KeyOffer(FILE, KeyBind("p", config_open)),
    KeyOffer(HELP, KeyBind("p", plugins_show), KeyBind("P", providers_describe), KeyBind("e", notifications_show),
             KeyBind("r", config_reload), KeyBind("m", keys_show), KeyBind("l", keys_recent)),
    KeyOffer(TOGGLE, KeyBind("w", view_wrap_toggle)),
    KeyOffer(PROJECT, KeyBind("o", workspace_open), KeyBind("s", workspace_select), KeyBind(".", workspace_current_from_buffer),
             KeyBind("t", workspace_trust), KeyBind("T", workspace_untrust), KeyBind("i", workspaces_show),
             KeyBind("w", buffer_workspace_set), KeyBind("d", buffer_workspace_describe)),
)

# Prompt (unlisted): config-reload (its ask lists the changed config files), kelpye-exit,
# window-close (detaches or exits), files-visit (opens files), visit-done and visit-cancel
# (save or close a Buffer a Visit waits for), buffer-type-set.
CORE_AGENT_PERMISSIONS: Mapping[str, Policy] = MappingProxyType({
    ATTACH.name: "prompt",          # an agent attaching asks you yes or no
    session_stop.name: "allow",          # stops only the agent itself
    session_log_show.name: "allow",
    plugins_show.name: "allow",
    providers_describe.name: "allow",
    keys_show.name: "allow",
    command_execute.name: "allow",  # M-x: the Command picked is checked itself
    workspace_list.name: "allow",   # each action runs a core Command, checked itself
    workspace_favorite_list.name: "allow",
    init_report_close.name: "allow",
    view_chrome_set.name: "allow",       # padding, Outline and rounding of its own Views only
    view_wrap_toggle.name: "allow",      # wrapping of its own Views only
    buffer_show.name: "allow",
    workspace_trust.name: "prompt",      # lets the Workspace's config files and programs act for you
    workspace_untrust.name: "allow",     # only takes trust away
    workspace_select.name: "prompt",     # moves your Current Workspace
    workspace_open.name: "prompt",       # moves your Current Workspace and opens its file picker
    workspace_current_from_buffer.name: "prompt",  # moves your Current Workspace
    buffer_workspace_set.name: "prompt",  # changes which tooling serves a Buffer; an untrusted file's asks you itself
    workspace_favorite_toggle.name: "allow",  # a mark that grants nothing
    workspaces_show.name: "allow",
    buffer_workspace_describe.name: "allow",
    # Always labelled with the agent and capped per owner; an agent can only acknowledge its own.
    notification_raise.name: "allow",
    notifications_list.name: "allow",
    notification_open.name: "allow",
    notification_acknowledge.name: "allow",
    notifications_acknowledge.name: "allow",
    notifications_show.name: "allow",
    # A launched agent's own tools (advisory: it runs as you). Others prompt.
    "acp-read": "allow",
    "acp-search": "allow",
    "acp-think": "allow",
})
