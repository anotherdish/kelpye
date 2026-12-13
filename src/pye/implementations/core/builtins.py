"""The core's own Commands, registered under the owner ``core`` at start
(ADR 0014). A Plugin can shadow any of them by name, as with any Command.

- ``close-window``: the default ``input.close_command``. It detaches the
  Client, or, for the last Client of a core started to exit with its last
  Client, runs ``exit-pye``.
- ``exit-pye``: offers to save modified Buffers (save all, discard,
  cancel), then asks the core to exit. A failed save stops the exit. In an
  unattended run with modified Buffers it raises ``Unattended``.
- ``visit-files``: opens the files a Client named in ``Hello.visit``. The
  session runs it as the Client's first input, from the user, so
  ``CommandInvoked`` records why those Buffers exist.
- ``describe-plugins``: lists installed Plugins, whether each is enabled,
  and where it comes from (ADR 0017). Installed isn't enabled.
- ``reload-config``: loads the configuration again (Reload, see
  ``plugins.PluginManager``) and shows the Init Report. An Agent Session's
  run asks the user first, with a prompt only keys typed at the Client can
  answer, naming the config files changed since the last load; an
  unattended one is refused. Returns the report's text.
- ``close-init-report``: closes the Init Report's Floating View (``q`` and
  C-g in that View).
- ``agent-stop`` and ``show-agent-log``: end an Agent Session and show its
  Agent Log (runtime/agent.py). Each takes the session's label, and asks
  which one only when there is more than one to choose from.
"""

from __future__ import annotations

import asyncio
import posixpath
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from pye.implementations.core.owners import Owner, actor, is_unattended, run_as
from pye.interfaces.config.settings import ConfigurationRefused
from pye.interfaces.hosts.host import HostError
from pye.interfaces.hosts.location import LOCAL, Location
from pye.interfaces.runtime.agent import LOG_COMMAND, STOP_COMMAND
from pye.interfaces.runtime.command import CommandContext, command
from pye.interfaces.text.buffer import Buffer
from pye.interfaces.ui.prompt import Candidate, PromptCancelled

if TYPE_CHECKING:
    from pye.implementations.core.core import Core

CLOSE_WINDOW = "close-window"
EXIT_PYE = "exit-pye"
VISIT_FILES = "visit-files"
DESCRIBE_PLUGINS = "describe-plugins"
PLUGINS_BUFFER = "*plugins*"
RELOAD_CONFIG = "reload-config"
CLOSE_INIT_REPORT = "close-init-report"

MAX_SHOWN_FILES = 5
"""Changed config files a Reload approval names; the rest are counted."""

_SAVE, _DISCARD, _CANCEL = "save", "discard", "cancel"


def register(core: Core) -> None:
    @command(CLOSE_WINDOW)
    async def close_window(ctx: CommandContext) -> None:
        """Close this Client's window. Closing the last window of a core
        that exits with its last Client exits pye, as ``exit-pye``.
        """
        client = core.clients.client_of(ctx.view.id)
        if core.exit_with_last_client and client is not None and core.clients.all() == [client]:
            await _exit(core, ctx)
        else:
            ctx.detach("window closed")

    @command(EXIT_PYE)
    async def exit_pye(ctx: CommandContext) -> None:
        """Exit pye: offer to save modified Buffers, then close every Client and stop the core."""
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
        approved_by = await _approve(core, ctx, who) if who is not None and who.agent_session else None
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

    for fn in (close_window, exit_pye, visit_files, describe_plugins, reload_config, close_init_report,
               agent_stop, show_agent_log):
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


async def _approve(core: Core, ctx: CommandContext, agent: Owner) -> str:
    """Ask the user whether an Agent Session may Reload; the approver's name.
    Raises ConfigurationRefused if the run can't ask or the user says no."""
    label = agent.label or agent.name
    if ctx.unattended or is_unattended():
        raise ConfigurationRefused(f"{label} can't reload the configuration without asking the user")
    client = core.clients.client_of(ctx.view.id) if ctx.has_client else None
    if client is None:
        raise ConfigurationRefused(f"{label} can't reload the configuration: no Client to ask the user")
    changed = core.plugins.changed_since_load()
    shown = ", ".join(changed[:MAX_SHOWN_FILES]) + (f" and {len(changed) - MAX_SHOWN_FILES} more"
                                                   if len(changed) > MAX_SHOWN_FILES else "")
    files = f" (changed: {shown})" if changed else " (no config file changed)"
    try:
        with run_as(core.owner):  # the core's own question, not the agent's
            allowed = await client.prompt.confirm_typed(f"{label} wants to reload pye's config{files}. Allow? ")
    except PromptCancelled:
        allowed = False
    if not allowed:
        raise ConfigurationRefused(f"the user didn't allow {label} to reload the configuration")
    return core.user.name


async def _exit(core: Core, ctx: CommandContext) -> None:
    modified = [b for b in core.buffers.all() if b.modified and b.location is not None]
    if modified:
        n = len(modified)
        choice = await ctx.prompt.choose(
            f"{n} modified buffer{'' if n == 1 else 's'}: ",
            [Candidate("save all and exit", _SAVE), Candidate("exit without saving", _DISCARD),
             Candidate("cancel", _CANCEL)],
        )
        if choice not in (_SAVE, _DISCARD):
            ctx.message("exit cancelled")
            return
        if choice == _SAVE:
            for b in modified:
                await core.buffers.save(b)  # a failure stops the exit and is shown
    core.request_exit("pye exited")
