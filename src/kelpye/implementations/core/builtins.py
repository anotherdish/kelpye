"""The core's own Commands, registered under the owner ``core`` at start.
A Plugin can shadow any of them by name, as with any Command.

- ``window-close``: the default ``input.close_command``. It detaches the
  Client, or, for the last Client of a core started to exit with its last
  Client, runs ``kelpye-exit``.
- ``kelpye-exit``: offers to save modified Buffers (save all, discard,
  cancel), then asks the core to exit. Close-guard reasons, such as a
  running terminal job, are asked about in the same question. A failed save
  stops the exit. In an unattended run with anything to ask it raises
  ``Unattended``.
- ``files-visit``: opens the files of ``Hello.visit`` or a Visit
  (``ui/visit.py``). The core runs it as the Client's input, from the user,
  with ``cwd``, the paths and the Visit's ``origin`` as args, so
  ``CommandInvoked`` records why those Buffers exist.
- ``visit-done`` and ``visit-cancel``: finish or abort this View's Buffer
  for the Visit waiting for it, and close it; ``visit-done`` saves it first
  unless ``save`` is false. Bound by ``visit.keys`` while a Visit waits.
- ``plugins-show``: lists installed Plugins, whether each is enabled,
  and where it comes from (installed isn't enabled); then the keys and
  Agent Permission rules the core and each enabled Plugin offer, with
  where each key is bound and what each rule is now, and each Plugin's
  Settings and Buffer Types.
- ``config-reload``: loads the configuration again (Reload, see
  ``plugins.PluginManager``) and shows the Init Report. For an Agent
  Session it is an ordinary Agent Permission; the core's ask for it lists the
  config files changed since the last load. Returns the report's text.
- ``init-report-close``: closes the Init Report's Floating View (``q`` and
  C-g in that View).
- ``buffer-type-set``: gives this View's Buffer a registered file type by
  name until set again (``Buffers.set_type``), or, with ``auto``, goes back
  to choosing it by rules. It asks which type when none is given. Owned
  types are refused, as ``set_type`` refuses them. Runtime, so Agent
  Sessions may run it under their Agent Permissions.
- ``buffer-show``: goes to the Buffer with a given name: focuses a View of
  this Client's Layout already showing it, else shows it in this View
  (``Layout.show_buffer``).
- ``workspace-trust`` and ``workspace-untrust``: save or remove the
  trust of a Workspace root (``hosts/workspace.py``), by default this
  Buffer's Workspace. Ordinary Agent Permissions: trusting prompts.
- ``view-chrome-set``: sets ``ui/chrome.py``'s ``AGENT_SETTINGS`` at this
  View's own Scope, as the Agent Session running it (only at a View it is
  a sub-owner of: the agent exception) or else as the ``user`` Owner.
- ``view-wrap-toggle``: sets ``ui.wrap`` at this View, to ``mode`` or the
  next of off, word, char, written as ``view-chrome-set`` writes.
- the notification Commands (``core_defaults``, ``ui/notification.py``):
  each acts as the run's source, the ``user`` Owner for a run from code.
- ``session-stop`` and ``session-log-show``: end an Agent Session and show its
  Agent Log (runtime/agent.py). Each takes the session's label, and asks
  which one only when there is more than one to choose from.
"""

from __future__ import annotations

import asyncio
import posixpath
from pathlib import PurePosixPath
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core.agent_permissions import approval
from kelpye.implementations.core.geometry import owners_of
from kelpye.implementations.core.owners import Owner, actor, session_of
from kelpye.implementations.core.scopes import provider_path
from kelpye.implementations.core.settings import validate
from kelpye.interfaces import core_settings
from kelpye.interfaces.config.scope import Provenance, ScopeKind, ScopeRef
from kelpye.interfaces.core_defaults import (
    ACKNOWLEDGE_ALL_NOTIFICATIONS,
    ACKNOWLEDGE_NOTIFICATION,
    CLOSE_INIT_REPORT,
    CLOSE_WINDOW,
    CORE_AGENT_PERMISSIONS,
    CORE_KEYS,
    DESCRIBE_PLUGINS,
    DESCRIBE_PROVIDERS,
    EXIT_KELPYE,
    LIST_NOTIFICATIONS,
    OPEN_CONFIG,
    OPEN_NOTIFICATION,
    RAISE_NOTIFICATION,
    RECENT_KEYS,
    RELOAD_CONFIG,
    SET_BUFFER_TYPE,
    SHOW_BUFFER,
    SHOW_KEYS,
    SHOW_NOTIFICATIONS,
    TOGGLE_VIEW_WRAP,
    TRUST_WORKSPACE,
    UNTRUST_WORKSPACE,
)
from kelpye.interfaces.hosts.host import HostError
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.hosts.workspace import TrustSource
from kelpye.interfaces.runtime.agent import LOG_COMMAND, STOP_COMMAND, DetachReason
from kelpye.interfaces.runtime.agent_permissions import PermissionDenied, Policy
from kelpye.interfaces.runtime.command import CommandContext, command
from kelpye.interfaces.runtime.events import CommandInvoked, KeyInput
from kelpye.interfaces.runtime.plugin import KeyOffer
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.ui.chrome import SET_VIEW_CHROME
from kelpye.interfaces.ui.keymap import KeyBind, KeyDescription, format_keys, mount_trail, parse_keys
from kelpye.interfaces.ui.notification import Ack, Level, Notification, NotificationId
from kelpye.interfaces.ui.prompt import Candidate
from kelpye.interfaces.ui.view import PLACEMENTS, Wrap
from kelpye.interfaces.ui.visit import VISIT_ABORT, VISIT_DONE, VISIT_FILES

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core
    from kelpye.implementations.core.view import ViewImpl

PLUGINS_BUFFER = "*plugins*"
PROVIDERS_BUFFER = "*providers*"
NOTIFICATIONS_BUFFER = "*notifications*"
KEYS_BUFFER = "*keys*"
RECENT_KEYS_BUFFER = "*recent-keys*"
AUTO_TYPE = "auto"

_SAVE, _DISCARD, _CANCEL = "save", "discard", "cancel"


def _where(p: Provenance) -> str:
    at = f" at {p.scope.kind.name.lower()}{':' + p.scope.key if p.scope.key else ''}" if p.scope is not None else " (default)"
    return p.source + at + (f" ({p.file}:{p.line})" if p.file else "")


def _waited(core: Core, ctx: CommandContext) -> Buffer:
    buffer = ctx.view.buffer
    if not core.visits.waiting(buffer):
        raise ValueError(f"no Visit is waiting for {buffer.name}")
    return buffer


def register(core: Core) -> None:
    @command(CLOSE_WINDOW)
    async def close_window(ctx: CommandContext) -> None:
        """Close this Client's window. Closing the last window of a core
        that exits with its last Client exits kelpye, as ``kelpye-exit``.
        """
        client = core.clients.client_of(ctx.view.id)
        if core.exit_with_last_client and client is not None and core.clients.all() == [client]:
            await _exit(core, ctx)
        else:
            ctx.detach("window closed")

    @command(EXIT_KELPYE)
    async def exit_kelpye(ctx: CommandContext) -> None:
        """Exit kelpye: offer to save modified Buffers and confirm close-guard reasons (such as a running terminal job), then close every Client and stop the core."""
        await _exit(core, ctx)

    @command(VISIT_FILES)
    async def visit_files(ctx: CommandContext, paths: list[str], cwd: str, placement: str = "replace",
                          origin: str = "") -> dict[str, Any]:
        """Open ``paths`` on the local Host, each absolute or relative to
        ``cwd``. The first is shown by ``Layout.place`` beside this View
        (``placement``); the others are opened and listed. A missing file
        gives an empty Buffer; one lying in no Workspace adopts the Client's
        Current one. Errors go to the Echo Area. ``origin`` says
        where the request came from, for provenance. Returns the Buffers
        opened and the View it created, if any.
        """
        if placement not in PLACEMENTS:
            raise ValueError(f"placement must be one of {', '.join(PLACEMENTS)}")
        opened: list[Buffer] = []
        errors: list[str] = []
        for path in paths:
            try:
                location = Location(LOCAL, PurePosixPath(posixpath.normpath(posixpath.join(cwd, path))))
                buffer = await core.buffers.open(location, context=ctx.workspace if ctx.has_client else None)
            except (ValueError, OSError, HostError) as e:
                errors.append(f"{path}: {e}")
                continue
            if buffer not in opened:
                opened.append(buffer)
        created = None
        if opened:
            layout = ctx.layout
            before = set(layout.views())
            shown = layout.place(opened[0], placement, beside=ctx.view)
            created = shown.id if shown not in before else None
        if errors:
            ctx.notify("; ".join(errors), Level.ERROR)
        return {"buffers": [b.id for b in opened], "view": created}

    @command(VISIT_DONE)
    async def visit_done(ctx: CommandContext, save: bool = True) -> None:
        """Finish this Buffer for the Visit waiting for it (kelpye --wait): save it unless ``save`` is false, then close it."""
        buffer = _waited(core, ctx)
        if save and buffer.modified:
            await core.buffers.save(buffer)
        core.visits.finish(buffer, True)
        core.buffers.close(buffer)

    @command(VISIT_ABORT)
    def visit_abort(ctx: CommandContext) -> None:
        """Abort this Buffer for the Visit waiting for it (kelpye --wait exits 1): close it without saving."""
        buffer = _waited(core, ctx)
        core.visits.finish(buffer, False)
        core.buffers.close(buffer)

    @command(DESCRIBE_PROVIDERS)
    def describe_providers(ctx: CommandContext, request: str) -> str:
        """Show the Providers of the Request type ``request`` here: rank, owner, Scope, and why any is excluded."""
        kinds = core.providers.request_types(request)
        if not kinds:
            raise ValueError(f"no Provider answers a Request named {request!r:.60}")
        rows: list[str] = []
        for kind in kinds:
            rows.append(f"{kind.name} ({kind.__module__}.{kind.__qualname__}{', edits' if kind.edits else ''})")
            for info in core.providers.describe(kind, provider_path(ctx.view)):
                p = info.provider
                place = f"{info.rank:>4}" if info.rank is not None else "   -"
                why = "" if info.excluded is None else (
                    f"  {info.excluded}" + (f" by {_where(info.by)}" if info.by is not None else ""))
                rows.append(f"{place}  {p.name:24} {_where(p.provenance)}{why}")
            rows.append("")
        body = "\n".join(rows)
        existing = next((b for b in core.buffers.all() if b.name == PROVIDERS_BUFFER), None)
        if existing is not None:
            core.buffers.close(existing)
        ctx.view.show(core.buffers.create_unowned(PROVIDERS_BUFFER, text=body, read_only=True))
        return body

    @command(DESCRIBE_PLUGINS)
    def describe_plugins(ctx: CommandContext) -> str:
        """List installed Plugins, which are enabled, and where each comes from."""
        manager = core.plugins
        enabled = set(manager.enabled())
        rows = [f"{'enabled ' if n in enabled else 'disabled'}  {n:16}  {manager.describe(n)}"
                for n in sorted({*manager.installed(), *enabled})]
        init = "init.py" if manager.starter is None else f"the starter configuration: {manager.starter}"
        offers = [_offers("core", CORE_KEYS, CORE_AGENT_PERMISSIONS)]
        for name in manager.enabled():
            cls = manager.plugin_class(name)
            offers.append(_offers(name, cls.keys, cls.agent_permissions))
        body = (f"Plugins (running {init})\n\n" + "\n".join(rows) + "\n\n"
                "What each offers for init.py to bind or allow, and what is bound or set now:\n"
                + "".join(o for o in offers if o))
        existing = next((b for b in core.buffers.all() if b.name == PLUGINS_BUFFER), None)
        if existing is not None:
            core.buffers.close(existing)
        buffer = core.buffers.create_unowned(PLUGINS_BUFFER, text=body, read_only=True)
        ctx.view.show(buffer)
        return body

    def _offers(name: str, keys: Sequence[KeyOffer], permissions: Mapping[str, Policy]) -> str:
        """``name``'s offered keys and Agent Permission rules, each with what holds now."""
        lines: list[str] = []
        for offer in keys:
            where = offer.keyspace.name if offer.keyspace is not None else (
                offer.state.name if offer.state is not None else "every state")
            if offer.at is not None:
                where += f" at {offer.at.name}"
            infos = [i for i in core.keys.keymaps(offer.scope) if i.keyspace == offer.keyspace and i.state == offer.state]
            for e in offer.entries:
                if not isinstance(e, KeyBind):
                    lines.append(f"  {where:24} {'default':8} {e.command}")
                    continue
                now = [f"{i.owner}{', ' + file if file else ''}" for i in infos
                       for kb, file in i.bindings if kb == e]
                lines.append(f"  {where:24} {format_keys(e.keys):8} {e.command:30} "
                             f"{'bound (' + '; '.join(now) + ')' if now else 'not bound'}")
        if permissions:
            resolved = core.settings.resolve(core_settings.AGENT_PERMISSIONS)
            for key, policy in permissions.items():
                live = resolved.value.get(key)
                if live is None:
                    now = "not set" + ("" if key.endswith("*") else
                                       f" (decided {core.agent_permissions.decide(key).policy})")
                else:
                    where = (resolved.keys or {}).get(key)
                    now = f"{live}" + (f" ({where.file or where.source})" if where is not None else "")
                lines.append(f"  {key:47} offers {policy:6}  now {now}")
        settings = sorted(s.name for s in core.settings.declared_by(name)) if name != "core" else []
        if settings:
            lines.append(f"  settings (setting-describe): {', '.join(settings)}")
        types = [t.name for t in core.buffer_types.all()
                 if (p := core.buffer_types.provenance(t)) is not None and p.source == name]
        if types:
            lines.append(f"  buffer types (buffer-type-describe): {', '.join(types)}")
        return f"\n{name}:\n" + "\n".join(lines) + "\n" if lines else ""

    @command(RELOAD_CONFIG)
    async def reload_config(ctx: CommandContext) -> str:
        """Load the configuration again: import the Plugins' packages and
        the config directory's modules again and re-run init.py. File
        Buffers, Views and the layout stay; what Plugins own and Settings or
        bindings changed since startup go. If the new configuration fails,
        the previous one is restored. Shows and returns the Init Report.
        """
        if core.plugins.reloading:
            raise RuntimeError("config-reload is already running")
        who = actor()  # the run's source, else the core itself for a run from code with no actor
        asked_by = who.name if who is not None and who is not core.owner else "user"
        approved_by = approval.get() if who is not None and who.agent_session else None
        client = core.clients.client_of(ctx.view.id) if ctx.has_client else None
        task = core.plugins.start_reload(asked_by=asked_by, approved_by=approved_by, client=client,
                                         cause=ctx.invocation)
        report = await asyncio.shield(task)  # C-g stops the wait, not the Reload
        return report.render()

    @command(CLOSE_INIT_REPORT)
    def close_init_report(ctx: CommandContext) -> None:
        """Close the Init Report (*init*)."""
        client = core.clients.client_of(ctx.view.id)
        if client is not None:
            core.plugins.close_report(client)

    @command(SET_BUFFER_TYPE)
    async def set_buffer_type(ctx: CommandContext, name: str | None = None) -> str:
        """Give this Buffer the file type ``name`` until set again, or
        ``auto`` to let rules choose it. Returns the type's name."""
        buffer = ctx.view.buffer
        if name is None:
            names = [t.name for t in core.buffer_types.all() if not t.owned]
            name = await ctx.prompt.choose(f"Buffer Type ({buffer.type.name}): ",
                                           [Candidate(n, n) for n in (AUTO_TYPE, *names)])
        if name == AUTO_TYPE:
            core.buffers.set_type(buffer, None)
        else:
            t = core.buffer_types.get(name)
            if t is None:
                raise ValueError(f"no Buffer Type {name!r:.40}")
            core.buffers.set_type(buffer, t)
        return buffer.type.name

    @command(SHOW_BUFFER, label="show buffer")
    def show_buffer(ctx: CommandContext, name: str) -> None:
        """Go to the Buffer named ``name``: focus a View already showing it,
        else show it in this View."""
        buffer = core.buffers.named(name)
        if buffer is None:
            raise ValueError(f"no buffer named {name!r:.80}")
        ctx.layout.show_buffer(buffer, view=ctx.view)

    def workspace_root(ctx: CommandContext, root: str | None) -> Location:
        if root is not None:
            return Location.parse(root)
        ws = core.workspaces.workspace_of(ctx.view.buffer.directory)
        if ws is None:
            raise ValueError("this Buffer isn't in a Workspace: name the root")
        return ws.root

    @command(TRUST_WORKSPACE, label="trust workspace",
             consequence="lets a Workspace's config files and programs act for you")
    async def trust_workspace(ctx: CommandContext, root: str | None = None) -> str:
        """Trust the Workspace at ``root`` (a Location; default: this
        Buffer's Workspace) and everything beneath it, across restarts: its
        config files' values apply, and its programs run without asking.
        Returns the trusted root."""
        record = await core.workspaces.trust(workspace_root(ctx, root), TrustSource.COMMAND)
        if ctx.has_client:
            ctx.notify(f"Trusted {record.root.uri()}")
        return record.root.uri()

    @command(UNTRUST_WORKSPACE, label="untrust workspace")
    async def untrust_workspace(ctx: CommandContext, root: str | None = None) -> str:
        """Remove the saved trust of ``root`` (a Location; default: this
        Buffer's Workspace). Language servers started under it stop. A root
        trusted through an ancestor stays trusted: untrust that one."""
        location = workspace_root(ctx, root)
        covering = await core.workspaces.untrust(location)
        if covering is not None:
            message, level = f"{location.uri()} is trusted through {covering.root.uri()}; untrust that", Level.WARNING
        else:
            message, level = f"{location.uri()} isn't trusted", Level.INFO
        if ctx.has_client:
            ctx.notify(message, level)
        return message

    @command(SET_VIEW_CHROME, consequence="changes the padding, Outline and rounding of this View")
    def set_view_chrome(ctx: CommandContext, padding_columns: int | None = None, padding_rows: int | None = None,
                        border: int | None = None, radius: int | None = None, clear: bool = False) -> None:
        """Set this View's padding (columns and rows, 0 to 4 each), Outline
        width (0 to 4) and corner radius (0 to 24); None leaves one as it is.
        ``clear`` first removes the values this writer set here. An Agent
        Session may style only Views it opened or whose Buffer or Embed it
        made; the user's values outrank its own."""
        view, writer = view_writer(ctx, SET_VIEW_CHROME)
        at = ScopeRef(ScopeKind.VIEW, view.id)
        settings = core.settings
        padding = None
        if padding_columns is not None or padding_rows is not None:
            cols, rows = settings.get(core_settings.VIEW_PADDING, view)
            padding = (cols if padding_columns is None else padding_columns,
                       rows if padding_rows is None else padding_rows)
        values = ((core_settings.VIEW_PADDING, padding), (core_settings.VIEW_BORDER, border),
                  (core_settings.VIEW_RADIUS, radius))
        for setting, value in values:  # all valid before any changes
            if value is not None:
                validate(setting, value)
        if clear:
            for setting, _ in values:
                settings.unset_value(writer, setting, at)
        for setting, value in values:
            if value is not None:
                settings.set_value(writer, setting, value, at)

    @command(TOGGLE_VIEW_WRAP, consequence="changes how this View wraps long lines")
    def toggle_view_wrap(ctx: CommandContext, mode: str | None = None) -> str:
        """Set this View's ``ui.wrap``: ``mode`` (off, word or char), or
        else the next of off, word, char after its value now. Writes as
        ``view-chrome-set`` does: an Agent Session only at its own Views,
        the user outranking it. Returns the mode."""
        view, writer = view_writer(ctx, TOGGLE_VIEW_WRAP)
        if mode is None:
            order = tuple(Wrap)
            new = order[(order.index(core.settings.get(core_settings.WRAP, view)) + 1) % len(order)]
        else:
            new = Wrap(mode)
        core.settings.set_value(writer, core_settings.WRAP, new, ScopeRef(ScopeKind.VIEW, view.id))
        return new.value

    def view_writer(ctx: CommandContext, name: str) -> tuple[ViewImpl, Owner]:
        """The View a chrome Command writes at, and who writes: the running
        Agent Session, allowed only at a View it is a sub-owner of, or else
        the ``user`` Owner."""
        view = core.clients.view(ctx.view.id)
        if view is None:
            raise ValueError(f"{ctx.view.id} isn't open")
        who = actor()
        session = session_of(who) if who is not None else None
        if session is not None and not any(o.within(session) for o in owners_of(view)):
            raise PermissionDenied(name, f"{session.name} may change only its own Views")
        return view, session if session is not None else core.user

    @command(STOP_COMMAND)
    async def agent_stop(ctx: CommandContext, session: str | None = None) -> str:
        """End an Agent Session, chosen from those attached by its label. An
        Agent Session may stop only itself. Returns the label.
        """
        agents = core.agents
        own = agents.session_of(actor())
        if own is not None:
            if session not in (None, own.label):
                raise PermissionError(f"{own.label} may stop only itself")
            chosen = own
        else:
            choices = {s.label: s for s in agents.sessions}
            chosen = choices[await _choose(ctx, "Stop Agent Session: ", list(choices), session)]
        chosen.end(DetachReason.STOPPED)
        return chosen.label

    @command(LOG_COMMAND)
    async def show_agent_log(ctx: CommandContext, session: str | None = None) -> None:
        """Show an Agent Session's Agent Log, chosen by its label; a shown
        log stays after its session ends, until closed."""
        logs = {g.label: g for g in core.agents.logs()}
        label = await _choose(ctx, "Agent Log: ", list(logs), session)
        ctx.view.show(logs[label].show())

    def _actor() -> Owner:
        """The run's source; the ``user`` Owner for a run from code with no actor."""
        who = actor()
        return who if who is not None and who is not core.owner else core.user

    def _newest(who: Owner) -> Notification:
        notifications = core.notifications
        for n in reversed(notifications.history(live=True)):
            if notifications.may_acknowledge(who, n):
                return n
        raise ValueError("no live notification to acknowledge")

    def _read_only(ctx: CommandContext, name: str, text: str) -> Buffer:
        existing = core.buffers.named(name)
        if existing is not None:
            core.buffers.close(existing)
        buffer = core.buffers.create_unowned(name, text=text, read_only=True)
        ctx.layout.show_buffer(buffer, view=ctx.view)
        return buffer

    @command(RAISE_NOTIFICATION)
    def raise_notification(body: str, level: str = Level.INFO.value, title: str | None = None,
                           key: str | None = None, ack: str | None = None) -> int:
        """Raise a notification as the running actor: ``level`` is info,
        success, warning or error; ``ack`` is transient, timed or manual, or
        None to pick by level. Returns its id."""
        n = core.notifications.notify(_actor(), body, Level(level), title=title, key=key,
                                      ack=Ack(ack) if ack is not None else None)
        return n.id

    @command(LIST_NOTIFICATIONS)
    def list_notifications(live: bool = True) -> list[dict[str, Any]]:
        """Notifications oldest first, only live ones unless ``live`` is
        false, each with who raised it (source, label) and the Event it was
        raised for (cause)."""
        return [_row(n) for n in core.notifications.history(live=live)]

    @command(OPEN_NOTIFICATION)
    def open_notification(ctx: CommandContext, id: int | None = None) -> int:
        """Show a notification's full text in a read-only Buffer and
        acknowledge it; without ``id``, the newest live one this actor may
        acknowledge. Returns its id."""
        who = _actor()
        n = core.notifications.get(NotificationId(id)) if id is not None else _newest(who)
        if n is None:
            raise ValueError(f"no notification {id}")
        _read_only(ctx, f"*notification {n.id}*", _describe(core, n) + "\n\n" + n.text)
        core.notifications.acknowledge(who, n.id)
        return n.id

    @command(ACKNOWLEDGE_NOTIFICATION)
    def acknowledge_notification(id: int | None = None) -> int:
        """Acknowledge a live notification; without ``id``, the newest live
        one this actor may acknowledge. Returns its id."""
        who = _actor()
        target = NotificationId(id) if id is not None else _newest(who).id
        core.notifications.acknowledge(who, target)
        return target

    @command(ACKNOWLEDGE_ALL_NOTIFICATIONS)
    def acknowledge_all_notifications() -> int:
        """Acknowledge every live notification this actor may acknowledge. Returns how many."""
        who = _actor()
        notifications = core.notifications
        mine = [n for n in notifications.history(live=True) if notifications.may_acknowledge(who, n)]
        return sum(notifications.acknowledge(who, n.id) for n in mine)

    @command(SHOW_NOTIFICATIONS)
    def show_notifications(ctx: CommandContext) -> None:
        """Show every kept notification, oldest first, with who raised it and why."""
        entries = [_describe(core, n) + "\n" + "\n".join(f"  {line}" for line in n.text.splitlines())
                   for n in core.notifications.history()]
        _read_only(ctx, NOTIFICATIONS_BUFFER, "\n\n".join(entries) if entries else "No notifications")

    def _show_beside(ctx: CommandContext, name: str, text: str) -> None:
        """``text`` in the read-only Buffer ``name``, shown beside this View unless a View shows it."""
        existing = core.buffers.named(name)
        if existing is not None:
            core.buffers.close(existing)
        buffer = core.buffers.create_unowned(name, text=text, read_only=True)
        if not ctx.has_client or ctx.view.prompt:
            return
        from kelpye.interfaces.ui.view import Direction

        ctx.layout.open(buffer, beside=ctx.view, side=Direction.DOWN, focus=False)

    @command(SHOW_KEYS, label="keys here")
    def show_keys(ctx: CommandContext, prefix: str = "") -> str:
        """List the keys that can follow ``prefix`` (all keys when empty) in this View and its Key State,
        and how each reached its binding: the Keyspaces and mounts it crossed, and where each was bound."""
        seq = parse_keys(prefix) if prefix else ()
        if ctx.has_client:
            desc: KeyDescription | None = ctx.keyboard.describe(seq)
            choices = desc.choices if desc is not None else ()
        else:
            choices = tuple(core.keys.describe(seq, ctx.view, ctx.view.key_state))
            desc = None
        state = ctx.view.key_state
        head = f"Keys after {prefix}" if prefix else "Keys"
        lines = [f"{head} in {ctx.view.buffer.name} ({ctx.view.buffer.type.name}"
                 + (f", {state.name} state)" if state is not None else ")"), ""]
        for c in sorted(choices, key=lambda c: format_keys((c.chord,))):
            keys = (*seq, c.chord)
            if c.bound is None:
                what = f"+{c.label}" if c.label else f"+{c.under} keys"
                if c.keyspace is not None:
                    what += f" ({c.keyspace.name} Keyspace)"
                lines.append(f"  {format_keys(keys):12} {what}")
            else:
                lines.append(f"  {format_keys(keys):12} {c.bound.label or c.bound.command}  "
                             f"{mount_trail(c.bound, keys)}")
        if desc is not None and desc.default is not None and not seq:
            lines.append(f"  {'(typing)':12} {desc.default.command}")
        body = "\n".join([*lines, ""])
        _show_beside(ctx, KEYS_BUFFER, body)
        return body

    @command(RECENT_KEYS, label="recent keys")
    def recent_keys(ctx: CommandContext) -> str:
        """Show the last keys typed or fed, oldest first (keys typed in a secret prompt are never kept)."""
        chords = [r.event.chord for r in core.bus.recent(1000) if isinstance(r.event, KeyInput)][-300:]
        body = format_keys(tuple(chords)) + "\n" if chords else "No keys yet\n"
        _show_beside(ctx, RECENT_KEYS_BUFFER, body)
        return body

    @command(OPEN_CONFIG, label="open init.py")
    async def open_config(ctx: CommandContext) -> None:
        """Open init.py, the configuration kelpye runs at startup, from the config directory."""
        config_dir = core.config_dir
        if config_dir is None:
            raise ValueError("kelpye is running without a config directory (--no-init)")
        buffer = await core.buffers.open(Location(LOCAL, PurePosixPath(config_dir / "init.py")))
        ctx.layout.show_buffer(buffer, view=ctx.view)

    for fn in (show_keys, recent_keys, open_config, close_window, exit_kelpye, visit_files, visit_done, visit_abort, describe_plugins, describe_providers,
               reload_config, close_init_report, set_buffer_type, show_buffer, trust_workspace, untrust_workspace,
               set_view_chrome, toggle_view_wrap, agent_stop, show_agent_log,
               raise_notification, list_notifications, open_notification, acknowledge_notification,
               acknowledge_all_notifications, show_notifications):
        core.commands.register(fn, core.owner)


def _row(n: Notification) -> dict[str, Any]:
    return {"id": n.id, "level": n.level.value, "text": n.text, "title": n.title, "source": n.source,
            "label": n.label, "origin": n.origin, "ack": n.ack.value,
            "acknowledged": n.acknowledged.value if n.acknowledged is not None else None, "cause": n.cause}


def _describe(core: Core, n: Notification) -> str:
    """One header line: id, level, title, who raised it, why, and whether it is live."""
    title = f" {n.title}" if n.title is not None else ""
    label = f" [{n.label}]" if n.label is not None else ""
    cause = ""
    if n.cause is not None:
        record = core.bus.get(n.cause)
        event = record.event if record is not None else None
        what = (f"{type(event).__name__} {event.command}" if isinstance(event, CommandInvoked)
                else type(event).__name__ if event is not None else "event")
        cause = f", for {what} #{n.cause}"
    state = f"acknowledged ({n.acknowledged.value})" if n.acknowledged is not None else "live"
    return f"#{n.id} {n.level.value}{title} from {n.source}{label}{cause}; {state}"


async def _choose(ctx: CommandContext, label: str, labels: list[str], given: str | None) -> str:
    """``given`` if it is one of ``labels``; else the only one, or the user's choice."""
    if given is not None:
        if given not in labels:
            raise ValueError(f"no Agent Session {given!r:.80}")
        return given
    if not labels:
        raise ValueError("no Agent Session")
    if len(labels) == 1:
        return labels[0]
    return await ctx.prompt.choose(label, [Candidate(n, n) for n in labels])


async def _exit(core: Core, ctx: CommandContext) -> None:
    buffers = core.buffers.all()
    modified = [b for b in buffers if b.modified and b.location is not None]
    others = await _guard_reasons(core, buffers)
    if modified or others:
        parts = [f"{len(modified)} modified buffer{'' if len(modified) == 1 else 's'}"] if modified else []
        choices = [Candidate("save all and exit", _SAVE), Candidate("exit without saving", _DISCARD)] if modified \
            else [Candidate("exit anyway", _DISCARD)]
        choice = await ctx.prompt.choose("; ".join(parts + others) + ": ", [*choices, Candidate("cancel", _CANCEL)])
        if choice not in (_SAVE, _DISCARD):
            ctx.notify("exit cancelled")
            return
        if choice == _SAVE:
            for b in modified:
                await core.buffers.save(b)  # a failure stops the exit and is shown
    core.request_exit("kelpye exited")


async def _guard_reasons(core: Core, buffers: Sequence[Buffer]) -> list[str]:
    """Every open Buffer's close-guard reasons, such as a running terminal
    job, asked together. A modified Buffer's first reason is its unsaved
    changes, which the save question already covers.
    """
    asked = await asyncio.gather(*(core.buffers.close_reasons(b) for b in buffers))
    return [r for b, reasons in zip(buffers, asked, strict=True) for r in reasons[1 if b.modified else 0:]]
