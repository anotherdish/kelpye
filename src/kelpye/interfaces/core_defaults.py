"""The core Key Bind Groups, and the defaults
the core offers, as a Plugin offers its own (``Plugin.keys``,
``agent_permissions``): nothing here is bound or permitted until the user's
``init.py`` applies it (``UserApi.bind_keys``), as the starter does.

The groups are shared vocabulary: Plugins offer keys into them and
``init.py`` places them (the starter: ``LEADER`` under
``SPC`` and ``M-SPC``, ``FILE`` under ``f`` in ``LEADER``, ...).
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from kelpye.interfaces.commands import (
    buffer_show,
    buffer_workspace_describe,
    buffer_workspace_set,
    command_execute,
    config_open,
    config_reload,
    init_report_close,
    kelpye_exit,
    key_history,
    keys_show,
    notification_acknowledge,
    notification_open,
    notification_raise,
    notifications_acknowledge,
    notifications_list,
    notifications_show,
    plugins_show,
    providers_describe,
    requirements_list,
    requirements_review,
    session_log_show,
    session_restart,
    session_stop,
    view_chrome_set,
    view_wrap_toggle,
    workspace_current_from_buffer,
    workspace_favorite_list,
    workspace_favorite_toggle,
    workspace_list,
    workspace_open,
    workspace_select,
    workspace_trust,
    workspace_untrust,
    workspaces_show,
)
from kelpye.interfaces.runtime.agent_permissions import ACP_PERMISSIONS, ATTACH, PermissionKey, Policy
from kelpye.interfaces.runtime.plugin import KeyOffer
from kelpye.interfaces.ui.keymap import KeyBind, KeyBindGroup

LEADER = KeyBindGroup("leader", "leader", "Everything else, by topic: the keys init.py places under SPC and M-SPC.")
FILE = KeyBindGroup("file", "file", "Files: find, save, write, revert.")
BUFFER = KeyBindGroup("buffer", "buffer", "Buffers: pick, kill, arrange.")
HELP = KeyBindGroup("help", "help", "Describe keys, commands, Settings, faces and Plugins (Emacs's C-h).")
SEARCH = KeyBindGroup("search", "search", "Search within Buffers.")
WINDOW = KeyBindGroup("window", "window", "Views: split, focus, move, close (vim's C-w).")
LANG = KeyBindGroup("lang", "lang", "Language features: rename, actions, format, symbols, servers.")
EVAL = KeyBindGroup("eval", "eval", "Evaluate code.")
OPEN = KeyBindGroup("open", "open", "Open a tool: a terminal, the Python Console.")
NOTIFY = KeyBindGroup("notify", "notifications", "Notifications: open, acknowledge, history.")
AGENTS = KeyBindGroup("agents", "agents", "Agent Sessions and annotations.")
QUIT = KeyBindGroup("quit", "quit", "Leave kelpye.")
TOGGLE = KeyBindGroup("toggle", "toggle", "Toggle display options: wrap.")
LOCAL = KeyBindGroup("local", "local", "Keys for this kind of Buffer, bound at its Buffer Type.")
CTL_C = KeyBindGroup("ctl-c", "buffer actions", "C-c keys for this kind of Buffer: C-c C-c sends or commits, C-c C-k aborts.")
NEXT = KeyBindGroup("next", "next", "Go to the next one: buffer, diagnostic, annotation, result.")
PREVIOUS = KeyBindGroup("previous", "previous", "Go to the previous one: buffer, diagnostic, annotation, result.")
GOTO = KeyBindGroup("goto", "go to", "vim's g keys: definitions, motions, case operators.")
VIEW = KeyBindGroup("view", "scroll", "vim's z keys: where the View scrolls to.")
TYPING = KeyBindGroup("typing", "typing", "Keys while typing text, such as C-n for completion: init.py includes it in "
                  "a typing View Type.")
PROJECT = KeyBindGroup("project", "project", "Workspaces: open, list, select as Current, trust, describe.")
PLAIN = KeyBindGroup("plain", "plain", "Single keys with no prefix, such as K (hover) and M-1 (first tab).")

CORE_KEYS: tuple[KeyOffer, ...] = (
    KeyOffer(None, KeyBind("M-x", command_execute)),
    KeyOffer(QUIT, KeyBind("q", kelpye_exit)),
    KeyOffer(FILE, KeyBind("p", config_open)),
    KeyOffer(HELP, KeyBind("p", plugins_show), KeyBind("P", providers_describe), KeyBind("e", notifications_show),
             KeyBind("r", config_reload), KeyBind("m", keys_show), KeyBind("l", key_history)),
    KeyOffer(TOGGLE, KeyBind("w", view_wrap_toggle)),
    KeyOffer(PROJECT, KeyBind("o", workspace_open), KeyBind("s", workspace_select), KeyBind(".", workspace_current_from_buffer),
             KeyBind("t", workspace_trust), KeyBind("T", workspace_untrust), KeyBind("i", workspaces_show),
             KeyBind("w", buffer_workspace_set), KeyBind("d", buffer_workspace_describe)),
)

# Prompt (unlisted): config-reload (its ask lists the changed config files), kelpye-exit,
# window-close (detaches or exits), files-visit (opens files), visit-done and visit-cancel
# (save or close a Buffer a Visit waits for), buffer-type-set.
CORE_AGENT_PERMISSIONS: Mapping[PermissionKey, Policy] = MappingProxyType({
    ATTACH: "prompt",          # an agent attaching asks you yes or no
    session_stop: "allow",          # stops only the agent itself
    session_restart: "deny",        # hands agents the MCP servers you turned on
    session_log_show: "allow",
    plugins_show: "allow",
    requirements_list: "allow",
    requirements_review: "deny",    # approving what runs as you is yours alone
    providers_describe: "allow",
    keys_show: "allow",
    command_execute: "allow",  # M-x: the Command picked is checked itself
    workspace_list: "allow",   # each action runs a core Command, checked itself
    workspace_favorite_list: "allow",
    init_report_close: "allow",
    view_chrome_set: "allow",       # padding, Outline and rounding of its own Views only
    view_wrap_toggle: "allow",      # wrapping of its own Views only
    buffer_show: "allow",
    workspace_trust: "prompt",      # lets the Workspace's config files and programs act for you
    workspace_untrust: "allow",     # only takes trust away
    workspace_select: "prompt",     # moves your Current Workspace
    workspace_open: "prompt",       # moves your Current Workspace and opens its file picker
    workspace_current_from_buffer: "prompt",  # moves your Current Workspace
    buffer_workspace_set: "prompt",  # changes which tooling serves a Buffer; an untrusted file's asks you itself
    workspace_favorite_toggle: "allow",  # a mark that grants nothing
    workspaces_show: "allow",
    buffer_workspace_describe: "allow",
    # Always labelled with the agent and capped per owner; an agent can only acknowledge its own.
    notification_raise: "allow",
    notifications_list: "allow",
    notification_open: "allow",
    notification_acknowledge: "allow",
    notifications_acknowledge: "allow",
    notifications_show: "allow",
    # A launched agent's own tools (advisory: it runs as you). Others prompt.
    **{p: "allow" for p in ACP_PERMISSIONS if p.name in ("acp-read", "acp-search", "acp-think")},
})
