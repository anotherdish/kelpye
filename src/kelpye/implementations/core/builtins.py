"""The core's own Commands, registered under the owner ``core`` at start.
A Plugin can shadow any of them by name, as with any Command.

- ``close-window``: the default ``input.close_command``. It detaches the
  Client, or, for the last Client of a core started to exit with its last
  Client, runs ``exit-kelpye``.
- ``exit-kelpye``: offers to save modified Buffers (save all, discard,
  cancel), then asks the core to exit. Close-guard reasons, such as a
  running terminal job, are asked about in the same question. A failed save
  stops the exit. In an unattended run with anything to ask it raises
  ``Unattended``.
- ``visit-files``: opens the files a Client named in ``Hello.visit``. The
  session runs it as the Client's first input, from the user, so
  ``CommandInvoked`` records why those Buffers exist.
- ``describe-plugins``: lists installed Plugins, whether each is enabled,
  and where it comes from. Installed isn't enabled.
- ``reload-config``: loads the configuration again (Reload, see
  ``plugins.PluginManager``) and shows the Init Report. For an Agent
  Session it is an ordinary Agent Permission; the core's ask for it lists the
  config files changed since the last load. Returns the report's text.
- ``close-init-report``: closes the Init Report's Floating View (``q`` and
  C-g in that View).
- ``set-buffer-type``: gives this View's Buffer a registered file type by
  name until set again (``Buffers.set_type``), or, with ``auto``, goes back
  to choosing it by rules. It asks which type when none is given. Owned
  types are refused, as ``set_type`` refuses them. Runtime, so Agent
  Sessions may run it under their Agent Permissions.
- ``show-buffer``: goes to the Buffer with a given name: focuses a View of
  this Client's Layout already showing it, else shows it in this View
  (``Layout.show_buffer``).
- ``agent-stop`` and ``show-agent-log``: end an Agent Session and show its
  Agent Log (runtime/agent.py). Each takes the session's label, and asks
  which one only when there is more than one to choose from.
"""

from __future__ import annotations

import asyncio
import posixpath
from pathlib import PurePosixPath
from collections.abc import Sequence
from typing import TYPE_CHECKING

from kelpye.implementations.core.agent_permissions import approval
from kelpye.implementations.core.owners import actor
from kelpye.interfaces.hosts.host import HostError
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.runtime.agent import LOG_COMMAND, STOP_COMMAND
from kelpye.interfaces.runtime.command import CommandContext, command
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.ui.prompt import Candidate

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core

CLOSE_WINDOW = "close-window"
EXIT_KELPYE = "exit-kelpye"
VISIT_FILES = "visit-files"
DESCRIBE_PLUGINS = "describe-plugins"
PLUGINS_BUFFER = "*plugins*"
RELOAD_CONFIG = "reload-config"
CLOSE_INIT_REPORT = "close-init-report"
SET_BUFFER_TYPE = "set-buffer-type"
AUTO_TYPE = "auto"
SHOW_BUFFER = "show-buffer"

_SAVE, _DISCARD, _CANCEL = "save", "discard", "cancel"


def register(core: Core) -> None:
    @command(CLOSE_WINDOW)
    async def close_window(ctx: CommandContext) -> None:
        """Close this Client's window. Closing the last window of a core
        that exits with its last Client exits kelpye, as ``exit-kelpye``.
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
    async def visit_files(ctx: CommandContext, paths: list[str], cwd: str) -> None:
        """Open ``paths`` on the local Host, each absolute or relative to
        ``cwd``. The first is shown in this View; the others are opened and
        listed. A missing file gives an empty Buffer. Errors go to the Echo
        Area.
        """
        shown: Buffer | None = None
        errors: list[str] = []
        for path in paths:
            try:
                location = Location(LOCAL, PurePosixPath(posixpath.normpath(posixpath.join(cwd, path))))
                buffer = await core.buffers.open(location)
            except (ValueError, OSError, HostError) as e:
                errors.append(f"{path}: {e}")
                continue
            if shown is None:
                shown = buffer
        if shown is not None:
            ctx.view.show(shown)
        if errors:
            ctx.message("; ".join(errors))

    @command(DESCRIBE_PLUGINS)
    def describe_plugins(ctx: CommandContext) -> str:
        """List installed Plugins, which are enabled, and where each comes from."""
        manager = core.plugins
        enabled = set(manager.enabled())
        rows = [f"{'enabled ' if n in enabled else 'disabled'}  {n:16}  {manager.describe(n)}"
                for n in sorted({*manager.installed(), *enabled})]
        init = "system-init.py ran" if manager.system_init_ran else "system-init.py didn't run (bare core)"
        body = f"Plugins ({init})\n\n" + "\n".join(rows) + "\n"
        existing = next((b for b in core.buffers.all() if b.name == PLUGINS_BUFFER), None)
        if existing is not None:
            core.buffers.close(existing)
        buffer = core.buffers.create_unowned(PLUGINS_BUFFER, text=body, read_only=True)
        ctx.view.show(buffer)
        return body

    @command(RELOAD_CONFIG)
    async def reload_config(ctx: CommandContext) -> str:
        """Load the configuration again: import the Plugins' packages and
        the config directory's modules again and re-run init.py. File
        Buffers, Views and the layout stay; what Plugins own and Settings or
        bindings changed since startup go. If the new configuration fails,
        the previous one is restored. Shows and returns the Init Report.
        """
        if core.plugins.reloading:
            raise RuntimeError("reload-config is already running")
        who = actor()  # the run's source, else the core itself for a run from code with no actor
        asked_by = who.name if who is not None and who is not core.owner else "user"
        approved_by = approval.get() if who is not None and who.agent_session else None
        client = core.clients.client_of(ctx.view.id) if ctx.has_client else None
        task = core.plugins.start_reload(asked_by=asked_by, approved_by=approved_by, client=client)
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
        chosen.end("stopped")
        return chosen.label

    @command(LOG_COMMAND)
    async def show_agent_log(ctx: CommandContext, session: str | None = None) -> None:
        """Show an Agent Session's Agent Log, chosen by its label; ended
        sessions' logs stay until closed."""
        logs = {g.label: g for g in core.agents.logs()}
        label = await _choose(ctx, "Agent Log: ", list(logs), session)
        ctx.view.show(logs[label].open())

    for fn in (close_window, exit_kelpye, visit_files, describe_plugins, reload_config, close_init_report,
               set_buffer_type, show_buffer, agent_stop, show_agent_log):
        core.commands.register(fn, core.owner)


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
            ctx.message("exit cancelled")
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
