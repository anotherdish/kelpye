"""The core's Workspace Commands (``core_defaults``), registered under the
owner ``core`` like ``builtins``. Each that changes state is an ordinary
Agent Permission (``CORE_AGENT_PERMISSIONS``); each that describes returns
data for an unattended run and shows a read-only Buffer for a person.

- ``workspace-select``: opens a directory as a Workspace, offers to trust it
  once if it is untrusted (only the user answers; "not now" leaves each
  program's own ask), makes it the Client's Current Workspace (CHOSEN) and
  saves the visit.
- ``workspace-open``: the same, then runs ``workspace.open_command`` (a file
  picker rooted there) as a chosen run.
- ``workspace-current-from-buffer``: the same as select, for this Buffer's
  effective Workspace.
- ``workspace-trust`` and ``workspace-untrust``: by default the Buffer's
  effective Workspace (``Buffer.workspace_binding``), so an adopted file's
  is the project it was reached from. Both say what they changed, if
  anything.
- ``workspace-favorite-toggle``: a mark for ``workspace-list``; grants nothing.
- ``buffer-workspace-set``: a CHOSEN binding, or "" to clear it. When the
  file's own Workspace is untrusted only the user's answer allows it, as
  the chosen Workspace's tooling would then read that file. A CHOSEN
  binding is kept when its Workspace's trust is revoked: the tooling
  itself declines to run untrusted.
- ``buffer-workspace-describe`` and ``workspaces-show``: bindings, trust
  records and the tools serving them (``WorkspaceTooling``).
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Annotated, Any

from kelpye.implementations.core.scopes import provider_path
from kelpye.implementations.core.workspaces import where
from kelpye.interfaces import core_settings
from kelpye.interfaces.core_defaults import (
    CURRENT_FROM_BUFFER,
    DESCRIBE_BUFFER_WORKSPACE,
    OPEN_WORKSPACE,
    SELECT_WORKSPACE,
    SET_BUFFER_WORKSPACE,
    SHOW_WORKSPACES,
    TOGGLE_FAVORITE_WORKSPACE,
    TRUST_WORKSPACE,
    UNTRUST_WORKSPACE,
)
from kelpye.interfaces.hosts.host import FileKind
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.workspace import (
    TrustOffer,
    TrustRecord,
    TrustSource,
    Workspace,
    WorkspaceBinding,
    WorkspaceReasonKind,
)
from kelpye.interfaces.hosts.workspace_tooling import ToolStatus, WorkspaceTooling
from kelpye.interfaces.runtime.command import Ask, CommandContext, command
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.prompt import USER, Candidate

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core

WORKSPACES_BUFFER = "*workspaces*"
BUFFER_WORKSPACE_BUFFER = "*buffer-workspace*"
TOOLING_SECONDS = 1.0
CLEAR = ""
"""``buffer-workspace-set root=""``: drop the choice."""

_HOST_FORM = re.compile(r"[^/~:]+:/")


def ago(when: datetime, now: datetime | None = None) -> str:
    """``just now``, ``5m ago``, ``3h ago``, ``2d ago``."""
    seconds = max(0, int(((now or datetime.now(UTC)) - when).total_seconds()))
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{seconds // size}{unit} ago"
    return "just now"


def _trust(record: TrustRecord | None, root: Location) -> dict[str, Any] | None:
    if record is None:
        return None
    return {"root": record.root.uri(), "since": record.since.isoformat(), "source": record.source.value,
            "inherited": record.root != root}


def _trust_text(record: TrustRecord | None, root: Location) -> str:
    if record is None:
        return "untrusted"
    through = f" through {where(record.root)}" if record.root != root else ""
    return f"trusted{through} ({record.source.value}, {record.since:%Y-%m-%d})"


def _binding(binding: WorkspaceBinding | None) -> dict[str, Any] | None:
    if binding is None:
        return None
    return {"kind": binding.kind.value, "workspace": binding.workspace.root.uri(), "via": binding.via.uri(),
            "referrer": binding.referrer.uri() if binding.referrer is not None else None}


def _binding_text(binding: WorkspaceBinding | None) -> str:
    if binding is None:
        return "none"
    text = f"{binding.kind.value} {where(binding.workspace.root)}"
    if binding.referrer is not None:
        text += f", from {where(binding.referrer)}"
    if binding.via != binding.workspace.root:
        text += f", tooling rooted via {where(binding.via)}"
    return text


def _tool(t: ToolStatus) -> dict[str, Any]:
    return {"name": t.name, "root": t.root.uri() if t.root is not None else None, "state": t.state,
            "serves": t.serves}


def _tool_text(t: ToolStatus) -> str:
    at = f" at {where(t.root)}" if t.root is not None else ""
    return f"{t.name}{at}: {t.state}" + (f" ({t.serves})" if t.serves else "")


def register(core: Core) -> None:
    workspaces = core.workspaces

    # --- helpers ------------------------------------------------------------------

    def known() -> list[Location]:
        """Saved roots (favorites first, then most recently visited) and open Workspaces."""
        records = workspaces.records()
        epoch = datetime.min.replace(tzinfo=UTC)
        saved = sorted(records, key=lambda r: (not records[r].favorite, -(records[r].last_visited or epoch).timestamp()))
        return list(dict.fromkeys([*saved, *(w.root for w in workspaces.all())]))

    async def ask_root(ctx: CommandContext, label: str) -> str:
        roots = known()
        return await ctx.prompt.choose(label, [Candidate(where(r), r.uri()) for r in roots], require_match=False)

    async def directory(ctx: CommandContext, text: str) -> Location:
        """``text`` as a directory: a Location (``/p``, ``file:///p``,
        ``host:/p``), ``~`` for the Host's home, or relative to the working root."""
        text = text.strip()
        if not text:
            raise ValueError("no directory given")
        if "://" in text or _HOST_FORM.match(text):
            location = Location.parse(text)
        else:
            client = ctx if ctx.has_client else None
            base, _ = await workspaces.working_root(client)
            host = await core.hosts.get(base.host)
            if text == "~" or text.startswith("~/"):
                text = str(host.home) + text[1:]
            location = Location(base.host, PurePosixPath(posixpath.normpath(posixpath.join(str(base.path), text))))
        host = await core.hosts.get(location.host)
        if (await host.stat(location.path)).kind is not FileKind.DIRECTORY:
            raise NotADirectoryError(f"{where(location)} isn't a directory")
        return location

    async def binding_now(buffer: Buffer) -> WorkspaceBinding | None:
        """Its effective Workspace, by the markers on disk now."""
        await workspaces.look_again(buffer.directory)
        return buffer.workspace_binding

    async def default_root(ctx: CommandContext, root: str | None) -> Location:
        if root is not None:
            return Location.parse(root)
        binding = await binding_now(ctx.view.buffer)
        if binding is None:
            raise ValueError("this Buffer has no Workspace: name the root")
        return binding.workspace.root

    def note(ctx: CommandContext, text: str, level: Level = Level.INFO) -> None:
        if ctx.has_client:
            ctx.notify(text, level)

    async def tooling(root: Location, buffer: Buffer | None) -> tuple[list[ToolStatus], bool]:
        """What ``WorkspaceTooling`` Providers say, and whether any was asked."""
        request = WorkspaceTooling(root=root, buffer=buffer)
        async with core.providers.ask(request, provider_path(buffer), TOOLING_SECONDS) as asking:
            answers = await asking.collect()
            asked = bool(asking.providers)
        return [t for a in answers for t in a.value], asked

    def show(ctx: CommandContext, name: str, text: str) -> None:
        if not ctx.has_client or ctx.unattended:
            return
        existing = core.buffers.named(name)
        if existing is not None:
            core.buffers.close(existing)
        ctx.layout.show_buffer(core.buffers.create_unowned(name, text=text, read_only=True), view=ctx.view)

    def buffer_named(ctx: CommandContext, name: str | None) -> Buffer:
        if name is None:
            return ctx.view.buffer
        buffer = core.buffers.named(name)
        if buffer is None:
            raise ValueError(f"no buffer named {name!r:.80}")
        return buffer

    # --- changing state -----------------------------------------------------------

    async def make_current(ctx: CommandContext, ws: Workspace) -> str:
        """Offer trust once if ``ws`` is untrusted, make it this Client's
        Current Workspace, save the visit and say so. Returns its root."""
        trusted = False
        if not ctx.unattended:
            try:
                trusted = await workspaces.offer_trust(ctx.prompt, ws) is TrustOffer.TRUST
            except OSError as e:
                ctx.notify(f"Couldn't trust {where(ws.root)}: {e}", Level.ERROR)
        ctx.set_workspace(ws)
        try:
            await workspaces.visited(ws.root)
        except OSError as e:
            ctx.notify(f"Couldn't save the visit to {where(ws.root)}: {e}", Level.WARNING)
        ctx.notify(f"Current Workspace: {where(ws.root)}" + (", now trusted" if trusted else ""))
        return ws.root.uri()

    @command(SELECT_WORKSPACE, label="select workspace", consequence="makes a directory your Current Workspace")
    async def select_workspace(ctx: CommandContext,
                               root: Annotated[str, Ask("Select Workspace: ", using=ask_root)]) -> str:
        """Make the directory ``root`` this Client's Current Workspace,
        leaving what its Views show alone. If it is untrusted, ask once
        whether to trust it ("not now" leaves each language server to ask
        when it would start); a Host's root or a directory holding home is
        never offered. Returns the root."""
        if not ctx.has_client:
            raise ValueError("no Client is attached to make a Workspace Current in")
        return await make_current(ctx, await workspaces.open(await directory(ctx, root)))

    @command(OPEN_WORKSPACE, label="open workspace",
             consequence="makes a directory your Current Workspace and opens its file picker")
    async def open_workspace(ctx: CommandContext, root: Annotated[str, Ask("Open Workspace: ", using=ask_root)]) -> str:
        """``workspace-select``, then run ``workspace.open_command`` (by
        default the files picker), at the new root if it takes one
        (``RootArg``). Returns the root."""
        uri = await select_workspace(ctx, root)
        then = core.settings.get(core_settings.WORKSPACE_OPEN_COMMAND)
        spec = core.commands.get(then) if then else None
        if spec is not None and not ctx.unattended:
            at: dict[str, Any] = {p.name: str(Location.parse(uri).path) for p in spec.params if p.root}
            await core.commands.run(spec.name, view=ctx.view, chosen=True, **at)
        return uri

    @command(CURRENT_FROM_BUFFER, label="current from buffer", consequence="moves your Current Workspace")
    async def current_from_buffer(ctx: CommandContext) -> str:
        """Make this Buffer's effective Workspace this Client's Current
        Workspace, asking about trust as ``workspace-select`` does. Returns
        its root."""
        binding = await binding_now(ctx.view.buffer)
        if binding is None:
            raise ValueError(f"{ctx.view.buffer.name} has no Workspace")
        return await make_current(ctx, binding.workspace)

    @command(TRUST_WORKSPACE, label="trust workspace",
             consequence="lets a Workspace's config files and programs act for you")
    async def trust_workspace(ctx: CommandContext, root: str | None = None) -> dict[str, Any]:
        """Trust the Workspace at ``root`` (a Location; default: this
        Buffer's effective Workspace, so an adopted file's is the one it was
        reached from) and everything beneath it, across restarts: its config
        files' values apply, and its programs run without asking. Returns
        ``root``, ``already_trusted`` (nothing changed) and
        ``covers_buffer``: whether this Buffer's directory lies beneath it."""
        location = await default_root(ctx, root)
        already = workspaces.trust_of(location) is not None
        await workspaces.trust(location, TrustSource.COMMAND)
        buffer = ctx.view.buffer
        covers = buffer.directory.is_within(location)
        text, level = f"{where(location)} was already trusted" if already else f"Trusted {where(location)}", Level.INFO
        if root is None and not covers and workspaces.trust_of(buffer.directory) is None:
            text += f"; it serves {buffer.name}, whose own folder {where(buffer.directory)} isn't trusted"
            level = Level.WARNING
        note(ctx, text, level)
        return {"root": location.uri(), "already_trusted": already, "covers_buffer": covers}

    @command(UNTRUST_WORKSPACE, label="untrust workspace")
    async def untrust_workspace(ctx: CommandContext, root: str | None = None) -> dict[str, Any]:
        """Remove the saved trust of ``root`` (a Location; default: this
        Buffer's effective Workspace). Language servers started under it stop. A root
        trusted through an ancestor stays trusted: untrust that one. Returns
        ``root``, ``was_trusted`` and ``trusted_through``, that ancestor or
        None."""
        location = await default_root(ctx, root)
        was = workspaces.trust_of(location) is not None
        covering = await workspaces.untrust(location)
        if covering is not None:
            note(ctx, f"{where(location)} is still trusted through {where(covering.root)}; untrust that", Level.WARNING)
        else:
            note(ctx, f"{where(location)} {'is no longer' if was else 'was not'} trusted")
        return {"root": location.uri(), "was_trusted": was,
                "trusted_through": covering.root.uri() if covering is not None else None}

    @command(TOGGLE_FAVORITE_WORKSPACE, label="favorite workspace")
    async def toggle_favorite(ctx: CommandContext, root: str | None = None) -> bool:
        """Mark or unmark ``root`` (a Location; default: the Current
        Workspace) as a favorite, listed first by workspace-list and alone by
        workspace-favorite-list. Returns whether it is one now."""
        if root is not None:
            location = Location.parse(root)
        elif ctx.has_client and ctx.workspace is not None:
            location = ctx.workspace.root
        else:
            raise ValueError("there is no Current Workspace: name the root")
        record = workspaces.records().get(location)
        favorite = not (record is not None and record.favorite)
        await workspaces.set_favorite(location, favorite)
        note(ctx, f"{where(location)} is {'now' if favorite else 'no longer'} a favorite")
        return favorite

    async def ask_buffer_workspace(ctx: CommandContext, label: str) -> str:
        candidates = [Candidate(where(r), r.uri()) for r in known()]
        if ctx.view.buffer.workspace_binding is not None:
            candidates.append(Candidate("(none: derive it again)", CLEAR))
        return await ctx.prompt.choose(label, candidates, require_match=False)

    @command(SET_BUFFER_WORKSPACE, label="set buffer workspace",
             consequence="changes which Workspace's tooling serves a Buffer")
    async def set_buffer_workspace(ctx: CommandContext,
                                   root: Annotated[str, Ask("Buffer's Workspace: ", using=ask_buffer_workspace)]) -> str:
        """Choose the Workspace whose tooling (language servers, Providers)
        serves this Buffer, kept until cleared even if that Workspace's trust is
        revoked; ``""`` drops the choice. When the file's own Workspace is
        untrusted only you can allow it, as that tooling would then read the
        file. Returns the effective Workspace's root, or "" for none."""
        buffer = ctx.view.buffer
        await workspaces.look_again(buffer.directory)
        if root == CLEAR:
            core.buffers.set_workspace(buffer, None)
        else:
            ws = await workspaces.open(await directory(ctx, root))
            own = workspaces.workspace_of(buffer.directory)
            if own is not None and own != ws and not workspaces.is_trusted(own):
                allowed = await ctx.prompt.confirm(
                    f"{buffer.name} lies in the untrusted {where(own.root)}. Serve it with the tooling of "
                    f"{where(ws.root)}? ", answerer=USER)
                if not allowed:
                    raise PermissionError(f"{buffer.name}'s Workspace wasn't changed")
            core.buffers.set_workspace(buffer, ws)
        binding = buffer.workspace_binding
        note(ctx, f"{buffer.name}: {_binding_text(binding)}")
        return binding.workspace.root.uri() if binding is not None else ""

    # --- describing ---------------------------------------------------------------

    @command(DESCRIBE_BUFFER_WORKSPACE, label="describe buffer workspace")
    async def describe_buffer_workspace(ctx: CommandContext, buffer: str | None = None) -> dict[str, Any]:
        """Which Workspace serves the Buffer named ``buffer`` (default: this
        one) and why (chosen, own, adopted, with where it was reached from),
        the Workspace its file lies in and the trust covering it, and the tools
        serving it. Shown in a read-only Buffer; returned as data."""
        b = buffer_named(ctx, buffer)
        binding = await binding_now(b)
        own = workspaces.workspace_of(b.directory)
        trust = workspaces.trust_of(b.directory)
        served = workspaces.trust_of(binding.workspace.root) if binding is not None else None
        tools, asked = await tooling(binding.workspace.root if binding is not None else b.directory, b)
        data: dict[str, Any] = {
            "buffer": b.name, "location": b.location.uri() if b.location is not None else None,
            "binding": _binding(binding),
            "binding_trust": _trust(served, binding.workspace.root) if binding is not None else None,
            "own_workspace": own.root.uri() if own is not None else None,
            "own_trust": _trust(trust, own.root if own is not None else b.directory),
            "tools": [_tool(t) for t in tools], "tools_asked": asked,
        }
        lines = [f"{b.name}" + (f"  {where(b.location)}" if b.location is not None else ""), "",
                 f"Effective Workspace: {_binding_text(binding)}"]
        if binding is not None:
            lines.append(f"  {_trust_text(served, binding.workspace.root)}")
        lines += [f"Its file lies in: {where(own.root) if own is not None else 'no Workspace'}",
                  f"  {_trust_text(trust, own.root if own is not None else b.directory)}", "", "Tools serving it:"]
        lines += [f"  {_tool_text(t)}" for t in tools] or [
            "  none" if asked else "  no Provider answers workspace-tooling (is the lsp Plugin enabled?)"]
        show(ctx, BUFFER_WORKSPACE_BUFFER, "\n".join([*lines, ""]))
        return data

    @command(SHOW_WORKSPACES, label="show workspaces")
    async def show_workspaces(ctx: CommandContext) -> dict[str, Any]:
        """Each Client's Current Workspace and why; every saved record (trust
        with when and how it was given, favorites, visits); the open Workspaces
        with their trust, the tools running for them and their Buffers (own,
        adopted with where from, or chosen); and where the records are saved.
        Shown in a read-only Buffer; returned as data."""
        now = datetime.now(UTC)
        clients = [{"client": c.id, "name": c.hello.client_name,
                    "current": c.current.root.uri() if c.current is not None else None,
                    "reason": c.current_reason.value if c.current_reason is not None else None}
                   for c in core.clients.in_attach_order()]
        records = workspaces.records()
        by_workspace: dict[Workspace, list[Buffer]] = {}
        loose: list[Buffer] = []
        for b in core.buffers.all():
            if b.workspace_binding is None:
                loose.append(b)
            else:
                by_workspace.setdefault(b.workspace_binding.workspace, []).append(b)
        listed = list(dict.fromkeys([*workspaces.all(), *by_workspace]))
        rows: list[dict[str, Any]] = []
        lines = ["Workspaces", "", "Current Workspace per Client:"]
        lines += [f"  {c['client']} ({c['name']}): "
                  + (f"{where(Location.parse(c['current']))} ({c['reason']})" if c["current"] else "none")
                  for c in clients] or ["  no Client attached"]
        lines += ["", "Open Workspaces:"]
        for ws in listed:
            trust = workspaces.trust_of(ws.root)
            record = records.get(ws.root)
            tools, asked = await tooling(ws.root, None)
            buffers = by_workspace.get(ws, [])
            rows.append({"root": ws.root.uri(), "open": ws in workspaces.all(), "trust": _trust(trust, ws.root),
                         "favorite": record is not None and record.favorite,
                         "tools": [_tool(t) for t in tools], "tools_asked": asked,
                         "buffers": [{"name": b.name, **(_binding(b.workspace_binding) or {})} for b in buffers]})
            star = " ★" if record is not None and record.favorite else ""
            lines.append(f"  {where(ws.root)}{star}  {_trust_text(trust, ws.root)}")
            lines += [f"    tool {_tool_text(t)}" for t in tools]
            if not asked:
                lines.append("    tools: no Provider answers workspace-tooling")
            for b in buffers:
                binding = b.workspace_binding
                assert binding is not None
                how = binding.kind.value
                if binding.kind is WorkspaceReasonKind.ADOPTED and binding.referrer is not None:
                    how += f" from {where(binding.referrer)}"
                lines.append(f"    {b.name}  {how}")
        if not listed:
            lines.append("  none")
        if loose:
            lines += ["", "Buffers in no Workspace: " + ", ".join(b.name for b in loose)]
        lines += ["", "Saved records:"]
        saved = []
        for root, r in sorted(records.items(), key=lambda kv: kv[0].uri()):
            saved.append({"root": root.uri(), "trust": _trust(r.trust, root), "favorite": r.favorite,
                          "last_visited": r.last_visited.isoformat() if r.last_visited is not None else None})
            parts = [_trust_text(r.trust, root) if r.trust is not None else "not trusted"]
            if r.favorite:
                parts.insert(0, "★")
            if r.last_visited is not None:
                parts.append(f"visited {ago(r.last_visited, now)}")
            lines.append(f"  {where(root)}  " + " · ".join(parts))
        if not records:
            lines.append("  none")
        file = workspaces.records_file
        stored = f"Saved in {file}" if file is not None else "Kept in memory only (no state directory)"
        notice = ("Another kelpye process's changes to it show here after a restart or config-reload."
                  if file is not None else "")
        lines += ["", f"{stored}. {notice}".rstrip(), ""]
        show(ctx, WORKSPACES_BUFFER, "\n".join(lines))
        return {"clients": clients, "workspaces": rows, "records": saved,
                "loose_buffers": [b.name for b in loose],
                "records_file": str(file) if file is not None else None, "note": notice}

    fns: Sequence[Any] = (select_workspace, open_workspace, current_from_buffer, trust_workspace, untrust_workspace,
                          toggle_favorite, set_buffer_workspace, describe_buffer_workspace, show_workspaces)
    for fn in fns:
        core.commands.register(fn, core.owner)
