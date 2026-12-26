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
- the Workspace Commands (``workspace-open``, ``workspace-trust`` ...):
  ``workspace_commands.py``.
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
from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Annotated, Any

from kelpye.implementations.core.agent_permissions import approval
from kelpye.implementations.core.geometry import owners_of
from kelpye.implementations.core.owners import Owner, actor, session_of
from kelpye.implementations.core.settings import validate
from kelpye.interfaces import commands as declared
from kelpye.interfaces import core_settings
from kelpye.interfaces.config.scope import GLOBAL, Provenance, ViewScope
from kelpye.interfaces.core_defaults import CORE_AGENT_PERMISSIONS, CORE_KEYS
from kelpye.interfaces.hosts.host import HostError
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.runtime.agent import DetachReason
from kelpye.interfaces.runtime.agent_permissions import Glob, PermissionDenied, PermissionKey, Policy, key_text
from kelpye.interfaces.runtime.agent_sessions import LaunchRefused, SessionBusy, SessionId
from kelpye.interfaces.runtime.command import Ask, CommandContext
from kelpye.interfaces.runtime.declaration import implements
from kelpye.interfaces.runtime.events import CommandInvoked
from kelpye.interfaces.runtime.plugin import KeyOffer
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.ui.keymap import (
    Bound,
    Hidden,
    KeyBind,
    KeyDescription,
    KeyRecord,
    format_keys,
    group_trail,
    parse_keys,
    scope_key,
)
from kelpye.interfaces.ui.notification import Ack, Level, Notification, NotificationId
from kelpye.interfaces.ui.prompt import Candidate
from kelpye.interfaces.ui.view import PLACEMENTS, Wrap
from kelpye.interfaces.ui.view_type import ViewType

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core
    from kelpye.implementations.core.view import ViewImpl

PLUGINS_BUFFER = "*plugins*"
PROVIDERS_BUFFER = "*providers*"
NOTIFICATIONS_BUFFER = "*notifications*"
KEYS_BUFFER = "*keys*"
KEY_HISTORY_BUFFER = "*key-history*"
AUTO_TYPE = "auto"

_SAVE, _DISCARD, _CANCEL = "save", "discard", "cancel"


def _where(p: Provenance) -> str:
    at = f" at {p.scope.kind}{':' + p.scope.key if p.scope.key else ''}" if p.scope is not None else " (default)"
    return p.source + at + (f" ({p.file}:{p.line})" if p.file else "")


def _at(b: Bound | Hidden) -> str:
    """Whose binding or tombstone it is, where."""
    by = b.offered_by if isinstance(b, Bound) and b.offered_by else b.owner
    layer = f", {b.layer} layer" if b.layer is not None else ""
    site = f", {b.file}:{b.line}" if b.file else ""
    return f" ({by} at {scope_key(b.scope) if b.scope is not None else 'transient'}{layer}{site})"


def _typed(r: KeyRecord) -> bool:
    """Whether ``r`` may be text the user typed. key-history leaves it out, bindings it would
    have reached included: an Agent Session can read the Buffer (runtime/agent.py). What ran
    a binding is no secret, its Event names the Command."""
    if not r.keys:
        return r.keys is not None
    bound = r.bound is not None and r.bound.via == "keymap"
    return r.keys[-1].printable and not bound and r.result != "prefix"


def _waited(core: Core, ctx: CommandContext) -> Buffer:
    buffer = ctx.view.buffer
    if not core.visits.waiting(buffer):
        raise ValueError(f"no Visit is waiting for {buffer.name}")
    return buffer


def register(core: Core) -> None:
    @implements(declared.window_close)
    async def close_window(ctx: CommandContext) -> None:
        client = core.clients.client_of(ctx.view.id)
        if core.exit_with_last_client and client is not None and core.clients.all() == [client]:
            await _exit(core, ctx)
        else:
            ctx.detach("window closed")

    @implements(declared.kelpye_exit)
    async def exit_kelpye(ctx: CommandContext) -> None:
        await _exit(core, ctx)

    @implements(declared.files_visit)
    async def visit_files(ctx: CommandContext, paths: list[str], cwd: str, placement: str,
                          origin: str) -> dict[str, Any]:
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

    @implements(declared.visit_done)
    async def visit_done(ctx: CommandContext, save: bool) -> None:
        buffer = _waited(core, ctx)
        if save and buffer.modified:
            await core.buffers.save(buffer)
        core.visits.finish(buffer, True)
        core.buffers.close(buffer)

    @implements(declared.visit_cancel)
    def visit_abort(ctx: CommandContext) -> None:
        buffer = _waited(core, ctx)
        core.visits.finish(buffer, False)
        core.buffers.close(buffer)

    @implements(declared.providers_describe)
    def describe_providers(ctx: CommandContext, request: Annotated[str, Ask("Describe Providers of Request: ")]) -> str:
        kinds = core.providers.request_types(request)
        if not kinds:
            raise ValueError(f"no Provider answers a Request named {request!r:.60}")
        rows: list[str] = []
        for kind in kinds:
            rows.append(f"{kind.name} ({kind.__module__}.{kind.__qualname__}{', edits' if kind.edits else ''})")
            for info in core.providers.describe(kind, core.scopes.provider_path(ctx.view)):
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

    @implements(declared.plugins_show)
    def describe_plugins(ctx: CommandContext) -> str:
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

    def _offers(name: str, keys: Sequence[KeyOffer], permissions: Mapping[PermissionKey, Policy]) -> str:
        """``name``'s offered keys and Agent Permission rules, each with what holds now."""
        lines: list[str] = []
        for offer in keys:
            where = offer.group.name if offer.group is not None else "root"
            if offer.scope != GLOBAL:
                where += f" at {' | '.join(scope_key(s) for s in offer.scopes)}"
            infos = [i for s in offer.scopes for i in core.keys.keymaps(s) if i.group == offer.group and i.scope == s]
            for e in offer.entries:
                if not isinstance(e, KeyBind):
                    lines.append(f"  {where:24} {'default':8} {e.command.name}")
                    continue
                now = [f"{i.owner}{', ' + file if file else ''}" for i in infos
                       for kb, file in i.bindings if kb == e]
                lines.append(f"  {where:24} {format_keys(e.keys):8} {e.target.command.name:30} "
                             f"{'bound (' + '; '.join(now) + ')' if now else 'not bound'}")
        if permissions:
            resolved = core.settings.resolve(core_settings.AGENT_PERMISSIONS)
            for key, policy in permissions.items():
                live = resolved.value.get(key)
                if live is None:
                    now = "not set" + ("" if isinstance(key, Glob) else
                                       f" (decided {core.agent_permissions.decide(key.name).policy})")
                else:
                    where = (resolved.keys or {}).get(key)
                    now = f"{live}" + (f" ({where.file or where.source})" if where is not None else "")
                lines.append(f"  {key_text(key):47} offers {policy:6}  now {now}")
        settings = sorted(s.name for s in core.settings.declared_by(name)) if name != "core" else []
        if settings:
            lines.append(f"  settings (setting-describe): {', '.join(settings)}")
        types = [t.name for t in core.buffer_types.all()
                 if (p := core.buffer_types.provenance(t)) is not None and p.source == name]
        if types:
            lines.append(f"  buffer types (buffer-type-describe): {', '.join(types)}")
        return f"\n{name}:\n" + "\n".join(lines) + "\n" if lines else ""

    @implements(declared.config_reload)
    async def reload_config(ctx: CommandContext) -> str:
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

    @implements(declared.init_report_close)
    def close_init_report(ctx: CommandContext) -> None:
        client = core.clients.client_of(ctx.view.id)
        if client is not None:
            core.plugins.close_report(client)

    @implements(declared.buffer_type_set)
    async def set_buffer_type(ctx: CommandContext, name: str | None) -> str:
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

    @implements(declared.buffer_show)
    def show_buffer(ctx: CommandContext, name: str) -> None:
        buffer = core.buffers.named(name)
        if buffer is None:
            raise ValueError(f"no buffer named {name!r:.80}")
        ctx.layout.show_buffer(buffer, view=ctx.view)

    @implements(declared.view_chrome_set)
    def set_view_chrome(ctx: CommandContext, padding_columns: int | None, padding_rows: int | None,
                        border: int | None, radius: int | None, clear: bool) -> None:
        view, writer = view_writer(ctx, declared.view_chrome_set.name)
        at = ViewScope(view.id)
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

    @implements(declared.view_wrap_toggle)
    def toggle_view_wrap(ctx: CommandContext, mode: str | None) -> str:
        view, writer = view_writer(ctx, declared.view_wrap_toggle.name)
        if mode is None:
            order = tuple(Wrap)
            new = order[(order.index(core.settings.get(core_settings.WRAP, view)) + 1) % len(order)]
        else:
            new = Wrap(mode)
        core.settings.set_value(writer, core_settings.WRAP, new, ViewScope(view.id))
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

    @implements(declared.session_stop)
    async def agent_stop(ctx: CommandContext, session: str | None) -> str:
        agents = core.agents
        own = agents.session_of(actor())
        if own is not None:
            if session not in (None, own.label, own.id):
                raise PermissionError(f"{own.label} may stop only itself")
            chosen = own
        else:
            choices = {s.label: s for s in agents.sessions}
            session = next((s.label for s in agents.sessions if s.id == session), session)
            chosen = choices[await _choose(ctx, "Stop Agent Session: ", list(choices), session)]
        chosen.end(DetachReason.STOPPED)
        return chosen.label

    @implements(declared.session_restart)
    async def restart_sessions(session: str | None) -> str:
        own = core.agents.session_of(actor())
        if own is not None:
            raise PermissionError(f"{own.label} is an Agent Session and can't restart Agent Sessions")
        sessions = core.agent_sessions
        if session is None:
            targets = sessions.outdated()
            if not targets:
                return "Every running agent is up to date."
        else:
            targets = [i for i in sessions.live() if session in (i.label, i.id)]
            if not targets:
                raise ValueError(f"no live Agent Session {session!r:.80}")
        done: dict[SessionId, str] = {}
        left: list[str] = []
        for i in targets:
            if i.id in done:
                continue  # it shared a process
            try:
                done |= {r.id: r.label for r in await sessions.restart(i.id)}
            except SessionBusy:
                left.append(f"{i.label} (still working)")
            except LaunchRefused as e:
                left.append(f"{i.label} ({e})")
        parts = [f"Restarted {', '.join(done.values())}."] if done else []
        return " ".join([*parts, f"Left {', '.join(left)}."] if left else parts)

    @implements(declared.session_log_show)
    async def show_agent_log(ctx: CommandContext, session: str | None) -> None:
        logs = {g.label: g for g in core.agents.logs()}
        session = next((g.label for g in reversed(logs.values()) if g.id == session), session)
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

    @implements(declared.notification_raise)
    def raise_notification(body: str, level: str, title: str | None,
                           key: str | None, ack: str | None) -> int:
        n = core.notifications.notify(_actor(), body, Level(level), title=title, key=key,
                                      ack=Ack(ack) if ack is not None else None)
        return n.id

    @implements(declared.notifications_list)
    def list_notifications(live: bool) -> list[dict[str, Any]]:
        return [_row(n) for n in core.notifications.history(live=live)]

    @implements(declared.notification_open)
    def open_notification(ctx: CommandContext, id: int | None) -> int:
        who = _actor()
        n = core.notifications.get(NotificationId(id)) if id is not None else _newest(who)
        if n is None:
            raise ValueError(f"no notification {id}")
        _read_only(ctx, f"*notification {n.id}*", _describe(core, n) + "\n\n" + n.text)
        core.notifications.acknowledge(who, n.id)
        return n.id

    @implements(declared.notification_acknowledge)
    def acknowledge_notification(id: int | None) -> int:
        who = _actor()
        target = NotificationId(id) if id is not None else _newest(who).id
        core.notifications.acknowledge(who, target)
        return target

    @implements(declared.notifications_acknowledge)
    def acknowledge_all_notifications() -> int:
        who = _actor()
        notifications = core.notifications
        mine = [n for n in notifications.history(live=True) if notifications.may_acknowledge(who, n)]
        return sum(notifications.acknowledge(who, n.id) for n in mine)

    @implements(declared.notifications_show)
    def show_notifications(ctx: CommandContext) -> None:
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

        beside = ctx.view if ctx.view in ctx.layout.views() else None  # a float has no beside
        ctx.layout.open(buffer, beside=beside, side=Direction.DOWN, focus=False)

    @implements(declared.keys_show)
    def show_keys(ctx: CommandContext, prefix: str) -> str:
        seq = parse_keys(prefix) if prefix else ()
        if ctx.has_client:
            desc: KeyDescription | None = ctx.keyboard.describe(seq)
            choices = desc.choices if desc is not None else ()
        else:
            choices = tuple(core.keys.describe(seq, ctx.view))
            desc = None
        head = f"Keys after {prefix}" if prefix else "Keys"
        lines = [f"{head} in {ctx.view.buffer.name} ({ctx.view.buffer.type.name}"
                 + "".join(f", {t.name}" for t in ctx.view.types) + ")", ""]
        for c in sorted(choices, key=lambda c: format_keys((c.chord,))):
            keys = (*seq, c.chord)
            if c.bound is None:
                what = f"+{c.group.label} ({c.group.name} group)" if c.group is not None else f"+{c.under} keys"
                lines.append(f"  {format_keys(keys):12} {what}")
            else:
                lines.append(f"  {format_keys(keys):12} {c.bound.label or c.bound.command}  "
                             f"{group_trail(c.bound, keys)}")
        if desc is not None and desc.default is not None and not seq:
            lines.append(f"  {'(typing)':12} {desc.default.command}")
        body = "\n".join([*lines, ""])
        _show_beside(ctx, KEYS_BUFFER, body)
        return body

    @implements(declared.key_history)
    def key_history(ctx: CommandContext) -> str:
        records = list(reversed(ctx.keyboard.history())) if ctx.has_client else []
        lines = ["Keys, newest first. Under each: what it also reached, and why that lost.", ""] if records else ["No keys yet"]
        for r in records:
            b = r.bound
            typed = _typed(r)
            keys = "(hidden)" if r.keys is None else "(text)" if typed else format_keys(r.keys)
            what = b.command if b is not None else r.result
            types = ", ".join(m.name for m in r.path if isinstance(m, ViewType) and m.label) or "-"
            path = " > ".join(dict.fromkeys(scope_key(m) for m in r.path))
            lines.append(f"  {keys:12} {what}{_at(b) if b is not None else ''}  [{types}]"
                         + ("" if r.source == "user" else f"  sent by {r.source}"))
            lines.append(f"  {'':12}   path: {path}")
            if typed:
                continue
            found = ctx.keyboard.explain(r)
            for c in found.candidates:
                if c.lost is not None:
                    was = "a tombstone" if isinstance(c.binding, Hidden) else c.binding.command
                    lines.append(f"  {'':12}   shadowed: {was}{_at(c.binding)}, {c.lost}")
            if found.stale and found.candidates:
                lines.append(f"  {'':12}   (bindings changed since: this is what the keys reach now)")
        body = "\n".join([*lines, ""])
        _show_beside(ctx, KEY_HISTORY_BUFFER, body)
        return body

    @implements(declared.config_open)
    async def open_config(ctx: CommandContext) -> None:
        config_dir = core.config_dir
        if config_dir is None:
            raise ValueError("kelpye is running without a config directory (--no-init)")
        buffer = await core.buffers.open(Location(LOCAL, PurePosixPath(config_dir / "init.py")))
        ctx.layout.show_buffer(buffer, view=ctx.view)

    for fn in (show_keys, key_history, open_config, close_window, exit_kelpye, visit_files, visit_done, visit_abort, describe_plugins, describe_providers,
               reload_config, close_init_report, set_buffer_type, show_buffer,
               set_view_chrome, toggle_view_wrap, agent_stop, restart_sessions, show_agent_log,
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
