"""The core's Command declarations (CONTEXT.md). Plugins implement those the core doesn't."""

from __future__ import annotations

from typing import Annotated, Any

from kelpye.interfaces.runtime.command import RootArg
from kelpye.interfaces.runtime.declaration import ASKED, abstract_command
from kelpye.interfaces.ui.notification import Level


@abstract_command("command-execute", label="run command")
def command_execute(name: str = ASKED) -> None:
    """Run the command ``name``; its own arguments are asked for as it runs."""


@abstract_command("workspace-list", label="find workspaces")
def workspace_list(query: str = "", cwd: Annotated[str, RootArg()] = "", limit: int = 50) -> Any:
    """Pick a Workspace to open: known ones first, then those found beneath ``workspace.search_roots``.
    Unattended, returns up to ``limit`` ranked entries."""


@abstract_command("workspace-favorite-list", label="find favorite workspaces")
def workspace_favorite_list(query: str = "", cwd: Annotated[str, RootArg()] = "", limit: int = 50) -> Any:
    """Pick a favorite Workspace to open. Unattended, returns up to ``limit`` ranked entries."""


@abstract_command("window-close")
def window_close() -> None:
    """Close this Client's window. Closing the last window of a core
    that exits with its last Client exits kelpye, as ``kelpye-exit``."""


@abstract_command("kelpye-exit")
def kelpye_exit() -> None:
    """Exit kelpye: offer to save modified Buffers and confirm close-guard reasons (such as a running terminal job), then close every Client and stop the core."""


@abstract_command("files-visit")
def files_visit(paths: list[str], cwd: str, placement: str = "replace", origin: str = "") -> dict[str, Any]:
    """Open ``paths`` on the local Host, each absolute or relative to
    ``cwd``. The first is shown by ``Layout.place`` beside this View
    (``placement``); the others are opened and listed. A missing file
    gives an empty Buffer; one lying in no Workspace adopts the Client's
    Current one. Errors go to the Echo Area. ``origin`` says
    where the request came from, for provenance. Returns the Buffers
    opened and the View it created, if any."""
    ...


@abstract_command("visit-done")
def visit_done(save: bool = True) -> None:
    """Finish this Buffer for the Visit waiting for it (kelpye --wait): save it unless ``save`` is false, then close it."""


@abstract_command("visit-cancel")
def visit_cancel() -> None:
    """Abort this Buffer for the Visit waiting for it (kelpye --wait exits 1): close it without saving."""


@abstract_command("providers-describe")
def providers_describe(request: str = ASKED) -> str:
    """Show the Providers of the Request type ``request`` here: rank, owner, Scope, and why any is excluded."""
    ...


@abstract_command("plugins-show")
def plugins_show() -> str:
    """List installed Plugins, which are enabled, and where each comes from."""
    ...


@abstract_command("requirements-list")
def requirements_list() -> list[dict[str, Any]]:
    """What enabled Plugins need on this machine: each Requirement's
    status, versions, and which Plugin wants it and why."""
    ...


@abstract_command("requirements-review")
def requirements_review() -> str:
    """Approve or deny the packages Plugins want to install or update.
    Only the user can answer. Returns what was decided."""
    ...


@abstract_command("config-reload")
def config_reload() -> str:
    """Load the configuration again: import the Plugins' packages and
    the config directory's modules again and re-run init.py. File
    Buffers, Views and the layout stay; what Plugins own and Settings or
    bindings changed since startup go. If the new configuration fails,
    the previous one is restored. Shows and returns the Init Report."""
    ...


@abstract_command("init-report-close")
def init_report_close() -> None:
    """Close the Init Report (*init*)."""


@abstract_command("buffer-type-set")
def buffer_type_set(name: str | None = None) -> str:
    """Give this Buffer the file type ``name`` until set again, or
    ``auto`` to let rules choose it. Returns the type's name."""
    ...


@abstract_command("buffer-show", label="show buffer")
def buffer_show(name: str) -> None:
    """Go to the Buffer named ``name``: focus a View already showing it,
    else show it in this View."""


@abstract_command("view-chrome-set", consequence="changes the padding, Outline and rounding of this View")
def view_chrome_set(padding_columns: int | None = None, padding_rows: int | None = None, border: int | None = None,
                    radius: int | None = None, clear: bool = False) -> None:
    """Set this View's padding (columns and rows, 0 to 4 each), Outline
    width (0 to 4) and corner radius (0 to 24); None leaves one as it is.
    ``clear`` first removes the values this writer set here. An Agent
    Session may style only Views it opened or whose Buffer or Embed it
    made; the user's values outrank its own."""


@abstract_command("view-wrap-toggle", consequence="changes how this View wraps long lines")
def view_wrap_toggle(mode: str | None = None) -> str:
    """Set this View's ``ui.wrap``: ``mode`` (off, word or char), or
    else the next of off, word, char after its value now. Writes as
    ``view-chrome-set`` does: an Agent Session only at its own Views,
    the user outranking it. Returns the mode."""
    ...


@abstract_command("session-stop")
def session_stop(session: str | None = None) -> str:
    """Stop a live Agent Session, chosen by its label or named by label or id:
    its Permissions held end, and so does the program of one kelpye launched;
    one from outside is disconnected, its process going on. An Agent Session
    may stop only itself. Returns the label."""
    ...


@abstract_command("session-log-show")
def session_log_show(session: str | None = None) -> None:
    """Show an Agent Session's Agent Log, chosen by its label or named by label or
    id (the newest of its logs); a shown log stays after its session stops, until closed."""


@abstract_command("notification-raise")
def notification_raise(body: str, level: str = Level.INFO.value, title: str | None = None, key: str | None = None,
                       ack: str | None = None) -> int:
    """Raise a notification as the running actor: ``level`` is info,
    success, warning or error; ``ack`` is transient, timed or manual, or
    None to pick by level. Returns its id."""
    ...


@abstract_command("notifications-list")
def notifications_list(live: bool = True) -> list[dict[str, Any]]:
    """Notifications oldest first, only live ones unless ``live`` is
    false, each with who raised it (source, label) and the Event it was
    raised for (cause)."""
    ...


@abstract_command("notification-open")
def notification_open(id: int | None = None) -> int:
    """Show a notification's full text in a read-only Buffer and
    acknowledge it; without ``id``, the newest live one this actor may
    acknowledge. Returns its id."""
    ...


@abstract_command("notification-acknowledge")
def notification_acknowledge(id: int | None = None) -> int:
    """Acknowledge a live notification; without ``id``, the newest live
    one this actor may acknowledge. Returns its id."""
    ...


@abstract_command("notifications-acknowledge")
def notifications_acknowledge() -> int:
    """Acknowledge every live notification this actor may acknowledge. Returns how many."""
    ...


@abstract_command("notifications-show")
def notifications_show() -> None:
    """Show every kept notification, oldest first, with who raised it and why."""


@abstract_command("keys-show", label="keys here")
def keys_show(prefix: str = "") -> str:
    """List the keys that can follow ``prefix`` (all keys when empty) in this View,
    and how each reached its binding: the groups it crossed, and where each was placed."""
    ...


@abstract_command("key-history", label="key history")
def key_history() -> str:
    """Show the last inputs, newest first: the View Types the View was in, what each ran, and what that
    shadowed and why. Text you typed shows as (text), since an agent can read the Buffer: ask key-describe
    about such a key. Keys typed in a secret prompt are never kept."""
    ...


@abstract_command("config-open", label="open init.py")
def config_open() -> None:
    """Open init.py, the configuration kelpye runs at startup, from the config directory.
    If there is none, the starter configuration runs: starter-config-save writes an init.py that runs it."""


@abstract_command("starter-config-save", label="save starter config",
                  consequence="writes init.py, which kelpye runs as you from its next load")
def starter_config_save() -> str:
    """Write an init.py in the config directory that runs the starter configuration,
    to add your own lines to. Refuses if there is an init.py already. Returns its path."""
    ...


@abstract_command("workspace-select", label="select workspace", consequence="makes a directory your Current Workspace")
def workspace_select(root: str = ASKED) -> str:
    """Make the directory ``root`` this Client's Current Workspace,
    leaving what its Views show alone. If it is untrusted, ask once
    whether to trust it ("not now" leaves each language server to ask
    when it would start); a Host's root or a directory holding home is
    never offered. Returns the root."""
    ...


@abstract_command("workspace-open", label="open workspace",
                  consequence="makes a directory your Current Workspace and opens its file picker")
def workspace_open(root: str = ASKED) -> str:
    """``workspace-select``, then run ``workspace.open_command`` (by
    default the files picker), at the new root if it takes one
    (``RootArg``). Returns the root."""
    ...


@abstract_command("workspace-current-from-buffer", label="current from buffer",
                  consequence="moves your Current Workspace")
def workspace_current_from_buffer() -> str:
    """Make this Buffer's effective Workspace this Client's Current
    Workspace, asking about trust as ``workspace-select`` does. Returns
    its root."""
    ...


@abstract_command("workspace-trust", label="trust workspace",
                  consequence="lets a Workspace's config files and programs act for you")
def workspace_trust(root: str | None = None) -> dict[str, Any]:
    """Trust the Workspace at ``root`` (a Location; default: this
    Buffer's effective Workspace, so an adopted file's is the one it was
    reached from) and everything beneath it, across restarts: its config
    files' values apply, and its programs run without asking. Returns
    ``root``, ``already_trusted`` (nothing changed) and
    ``covers_buffer``: whether this Buffer's directory lies beneath it."""
    ...


@abstract_command("workspace-untrust", label="untrust workspace")
def workspace_untrust(root: str | None = None) -> dict[str, Any]:
    """Remove the saved trust of ``root`` (a Location; default: this
    Buffer's effective Workspace). Language servers started under it stop. A root
    trusted through an ancestor stays trusted: untrust that one. Returns
    ``root``, ``was_trusted`` and ``trusted_through``, that ancestor or
    None."""
    ...


@abstract_command("workspace-favorite-toggle", label="favorite workspace")
def workspace_favorite_toggle(root: str | None = None) -> bool:
    """Mark or unmark ``root`` (a Location; default: the Current
    Workspace) as a favorite, listed first by workspace-list and alone by
    workspace-favorite-list. Returns whether it is one now."""
    ...


@abstract_command("buffer-workspace-set", label="set buffer workspace",
                  consequence="changes which Workspace's tooling serves a Buffer")
def buffer_workspace_set(root: str = ASKED) -> str:
    """Choose the Workspace whose tooling (language servers, Providers)
    serves this Buffer, kept until cleared even if that Workspace's trust is
    revoked; ``""`` drops the choice. When the file's own Workspace is
    untrusted only you can allow it, as that tooling would then read the
    file. Returns the effective Workspace's root, or "" for none."""
    ...


@abstract_command("buffer-workspace-describe", label="describe buffer workspace")
def buffer_workspace_describe(buffer: str | None = None) -> dict[str, Any]:
    """Which Workspace serves the Buffer named ``buffer`` (default: this
    one) and why (chosen, own, adopted, with where it was reached from),
    the Workspace its file lies in and the trust covering it, and the tools
    serving it. Shown in a read-only Buffer; returned as data."""
    ...


@abstract_command("workspaces-show", label="show workspaces")
def workspaces_show() -> dict[str, Any]:
    """Each Client's Current Workspace and why; every saved record (trust
    with when and how it was given, favorites, visits); the open Workspaces
    with their trust, the tools running for them and their Buffers (own,
    adopted with where from, or chosen); and where the records are saved.
    Shown in a read-only Buffer; returned as data."""
    ...
