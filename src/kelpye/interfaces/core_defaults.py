"""The core's own Commands' names, the core Keyspaces, and the defaults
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

from kelpye.interfaces.runtime.agent import LOG_COMMAND, STOP_COMMAND
from kelpye.interfaces.runtime.agent_permissions import ATTACH, Policy
from kelpye.interfaces.ui.chrome import SET_VIEW_CHROME
from kelpye.interfaces.runtime.plugin import KeyOffer
from kelpye.interfaces.ui.keymap import KeyBind, Keyspace

CLOSE_WINDOW = "window-close"
EXIT_KELPYE = "kelpye-exit"
DESCRIBE_PLUGINS = "plugins-show"
DESCRIBE_PROVIDERS = "providers-describe"  # (request: Request name) ranked and excluded Providers at the View
RELOAD_CONFIG = "config-reload"
CLOSE_INIT_REPORT = "init-report-close"
SET_BUFFER_TYPE = "buffer-type-set"
SHOW_BUFFER = "buffer-show"
SHOW_KEYS = "keys-show"  # (prefix="") the keys under a prefix here, and where each came from
RECENT_KEYS = "keys-recent"  # the last keys typed
OPEN_CONFIG = "config-open"  # init.py in the config directory
EXECUTE_COMMAND = "command-execute"  # M-x; registered by the editing Plugin
TOGGLE_VIEW_WRAP = "view-wrap-toggle"  # (mode=None: the next of off, word, char) ui.wrap at this View

# Workspaces (hosts/workspace.py; implementations/core/workspace_commands.py).
TRUST_WORKSPACE = "workspace-trust"  # (root=None: this Buffer's effective Workspace) trusts it and everything beneath
UNTRUST_WORKSPACE = "workspace-untrust"  # (root=None: this Buffer's effective Workspace) removes its saved trust
SELECT_WORKSPACE = "workspace-select"  # (root) offers trust once, makes it Current
OPEN_WORKSPACE = "workspace-open"  # (root) workspace-select, then runs workspace.open_command
CURRENT_FROM_BUFFER = "workspace-current-from-buffer"  # workspace-select for this Buffer's effective Workspace
TOGGLE_FAVORITE_WORKSPACE = "workspace-favorite-toggle"  # (root=None: the Current Workspace)
SHOW_WORKSPACES = "workspaces-show"  # Current per Client, records, open Workspaces, their tools and Buffers
SET_BUFFER_WORKSPACE = "buffer-workspace-set"  # (root; "" clears) this Buffer's CHOSEN effective Workspace
DESCRIBE_BUFFER_WORKSPACE = "buffer-workspace-describe"  # (buffer=None) its binding, own Workspace, trust, tools
LIST_WORKSPACES = "workspace-list"  # the findandpick Plugin's Workspace picker
LIST_FAVORITE_WORKSPACES = "workspace-favorite-list"  # the same, favorites only

# Notifications (ui/notification.py), each acting as the running actor.
RAISE_NOTIFICATION = "notification-raise"  # (body, level="info", title=None, key=None, ack=None)
LIST_NOTIFICATIONS = "notifications-list"  # (live=True) as data, with source, label and cause
OPEN_NOTIFICATION = "notification-open"  # (id=None: newest live) full body in a read-only Buffer; acknowledges
ACKNOWLEDGE_NOTIFICATION = "notification-acknowledge"  # (id=None: newest live)
ACKNOWLEDGE_ALL_NOTIFICATIONS = "notifications-acknowledge"  # every live one the actor may acknowledge
SHOW_NOTIFICATIONS = "notifications-show"  # history, with source and cause, in a read-only Buffer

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
    KeyOffer(None, KeyBind("M-x", EXECUTE_COMMAND)),
    KeyOffer(QUIT, KeyBind("q", EXIT_KELPYE)),
    KeyOffer(FILE, KeyBind("p", OPEN_CONFIG)),
    KeyOffer(HELP, KeyBind("p", DESCRIBE_PLUGINS), KeyBind("P", DESCRIBE_PROVIDERS), KeyBind("e", SHOW_NOTIFICATIONS),
             KeyBind("r", RELOAD_CONFIG), KeyBind("m", SHOW_KEYS), KeyBind("l", RECENT_KEYS)),
    KeyOffer(TOGGLE, KeyBind("w", TOGGLE_VIEW_WRAP)),
    KeyOffer(PROJECT, KeyBind("o", OPEN_WORKSPACE), KeyBind("s", SELECT_WORKSPACE), KeyBind(".", CURRENT_FROM_BUFFER),
             KeyBind("t", TRUST_WORKSPACE), KeyBind("T", UNTRUST_WORKSPACE), KeyBind("i", SHOW_WORKSPACES),
             KeyBind("w", SET_BUFFER_WORKSPACE), KeyBind("d", DESCRIBE_BUFFER_WORKSPACE)),
)

# Prompt (unlisted): config-reload (its ask lists the changed config files), kelpye-exit,
# window-close (detaches or exits), files-visit (opens files), visit-done and visit-cancel
# (save or close a Buffer a Visit waits for), buffer-type-set.
CORE_AGENT_PERMISSIONS: Mapping[str, Policy] = MappingProxyType({
    ATTACH.name: "prompt",          # an agent attaching asks you yes or no
    STOP_COMMAND: "allow",          # stops only the agent itself
    LOG_COMMAND: "allow",
    DESCRIBE_PLUGINS: "allow",
    DESCRIBE_PROVIDERS: "allow",
    SHOW_KEYS: "allow",
    CLOSE_INIT_REPORT: "allow",
    SET_VIEW_CHROME: "allow",       # padding, Outline and rounding of its own Views only
    TOGGLE_VIEW_WRAP: "allow",      # wrapping of its own Views only
    SHOW_BUFFER: "allow",
    TRUST_WORKSPACE: "prompt",      # lets the Workspace's config files and programs act for you
    UNTRUST_WORKSPACE: "allow",     # only takes trust away
    SELECT_WORKSPACE: "prompt",     # moves your Current Workspace
    OPEN_WORKSPACE: "prompt",       # moves your Current Workspace and opens its file picker
    CURRENT_FROM_BUFFER: "prompt",  # moves your Current Workspace
    SET_BUFFER_WORKSPACE: "prompt",  # changes which tooling serves a Buffer; an untrusted file's asks you itself
    TOGGLE_FAVORITE_WORKSPACE: "allow",  # a mark that grants nothing
    SHOW_WORKSPACES: "allow",
    DESCRIBE_BUFFER_WORKSPACE: "allow",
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
