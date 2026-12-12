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
"""

from __future__ import annotations

import posixpath
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from pye.interfaces.hosts.host import HostError
from pye.interfaces.hosts.location import LOCAL, Location
from pye.interfaces.runtime.command import CommandContext, command
from pye.interfaces.text.buffer import Buffer
from pye.interfaces.ui.prompt import Candidate

if TYPE_CHECKING:
    from pye.implementations.core.core import Core

CLOSE_WINDOW = "close-window"
EXIT_PYE = "exit-pye"
VISIT_FILES = "visit-files"
DESCRIBE_PLUGINS = "describe-plugins"
PLUGINS_BUFFER = "*plugins*"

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

    for fn in (close_window, exit_pye, visit_files, describe_plugins):
        core.commands.register(fn, core.owner)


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
