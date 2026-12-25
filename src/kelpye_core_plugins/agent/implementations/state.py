"""The JSON the tools return about Clients, Views, prompts, Buffers,
sessions and Events. Lines and columns are 1-based; display text passes
``client.safe_text``. A secret prompt's input and another session's Peer
are never included.
"""

from __future__ import annotations

import dataclasses
import enum
from collections.abc import Sequence
from typing import Any

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.workspace import WorkspaceBinding
from kelpye.interfaces.runtime.agent import AgentSessionInfo
from kelpye.interfaces.runtime.command import ClientContext
from kelpye.interfaces.runtime.events import Event, EventRecord
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.agent import Json
from kelpye.interfaces.ui.client import Frame, safe_text
from kelpye.interfaces.ui.embed import Browser, Embed, EmbedKind, Image, Page
from kelpye.interfaces.ui.prompt import ActivePrompt
from kelpye.interfaces.ui.view import Container, Layout, LayoutNode, View

MAX_CANDIDATES = 50
"""A prompt's candidates listed; ``total`` says how many there are."""
MAX_SUMMARY = 300
"""An Event's summary, in characters."""


def position(p: Position) -> list[Json]:
    return [p.line + 1, p.col + 1]


def selections(s: SelectionSet) -> Json:
    return {"primary": s.primary,
            "selections": [{"anchor": position(x.anchor), "head": position(x.head)} for x in s.selections]}


def embed_kind(embed: Embed[Any]) -> str:
    content = embed.content
    if isinstance(content, Image):
        return EmbedKind.IMAGE.value
    if isinstance(content, Page):
        return EmbedKind.PAGE.value
    if isinstance(content, Browser):
        return EmbedKind.BROWSER.value
    return EmbedKind.SCREENCAST.value


def view(v: View, layout: Layout) -> Json:
    region = layout.region_of(v)
    out: dict[str, Json] = {
        "id": v.id, "region": region.value if region is not None else None, "buffer": v.buffer.id, "buffer_name": safe_text(v.buffer.name), "view_types": [t.name for t in v.types],
        "selections": selections(v.selections),
        "scroll": {"top_line": v.top_line + 1, "left_col": v.left_col, "height": v.height, "width": v.width},
    }
    if v.embed is not None:
        out["embed"] = {"id": v.embed.id, "kind": embed_kind(v.embed)}
    return out


def tree(node: LayoutNode) -> Json:
    if isinstance(node, Container):
        return {"mode": node.mode.value, "focused": node.focused, "zoomed": node.zoomed, "children": [tree(c) for c in node.children],
                "flex": [{"grow": f.grow, "shrink": f.shrink, "basis": {"cells": f.basis.n}} for f in node.flex]}
    return {"view": node.view}


def regions(layout: Layout) -> Json:
    """MAIN's tree and each dock, with its Setting's size and whether it is shown."""
    return {"main": tree(layout.root),
            "docks": [{"region": d.region.value, "size": d.size.n, "shown": d.shown, "tree": tree(d.root)}
                      for d in layout.docks()]}


def prompt(p: ActivePrompt | None) -> Json:
    """The active prompt; its input only when it isn't secret."""
    if p is None:
        return None
    out: dict[str, Json] = {
        "view": p.view.id, "label": safe_text(p.label), "owner_label": p.owner_label,
        "answerer": p.answerer, "secret": p.secret,
        "candidates": [{"label": safe_text(c.label), "detail": safe_text(c.detail)}
                       for c in p.candidates[:MAX_CANDIDATES]],
        "total": p.total, "selected": p.selected, "marked": [m for m in sorted(p.marked)], "multi": p.multi,
        "require_match": p.require_match, "loading": p.loading,
    }
    if not p.secret:
        out["input"] = safe_text(str(p.view.buffer.text))
    return out


def echo(frame: Frame) -> str:
    return safe_text("\n".join("".join(r.text for r in line.runs) for line in frame.echo.lines).rstrip())


def current(api: PluginApi, c: ClientContext) -> Json:
    """The Client's Current Workspace, and the saved trust covering it."""
    w = c.workspace
    if w is None:
        return None
    trust = api.workspaces.trust_of(w.root)
    return {"root": safe_text(w.root.uri()), "trusted": trust is not None,
            "trust_root": safe_text(trust.root.uri()) if trust is not None else None}


def client(api: PluginApi, c: ClientContext, active: bool) -> Json:
    frame = c.frame
    out: dict[str, Json] = {
        "id": c.client_id, "name": safe_text(c.client_name), "active": active, "current": current(api, c),
        "focus": c.layout.active.id,
        "size": None, "layout": regions(c.layout), "floats": [v.id for v in c.layout.floats()],
        "views": [view(v, c.layout) for v in (*c.layout.views(), *c.layout.floats())],
        "prompt": prompt(c.prompt.active), "echo": echo(frame) if frame is not None else "",
        "pass_through": None,
    }
    if frame is not None:
        a = frame.echo.area
        out["size"] = {"width": a.left + a.width, "height": a.top + a.height}
    passing = c.keyboard.passing_through
    if passing is not None:
        out["pass_through"] = {"embed": passing.embed, "view": passing.view}
    return out


def buffer(b: Buffer) -> Json:
    return {"id": b.id, "name": safe_text(b.name), "location": safe_text(b.location.uri()) if b.location else None,
            "type": b.type.name, "modified": b.modified, "read_only": b.read_only, "lines": b.text.line_count,
            "workspace": workspace_binding(b.workspace_binding)}


def workspace_binding(w: WorkspaceBinding | None) -> Json:
    """A Buffer's effective Workspace and why."""
    if w is None:
        return None
    return {"kind": w.kind.value, "root": safe_text(w.workspace.root.uri()), "via": safe_text(w.via.uri()),
            "referrer": safe_text(w.referrer.uri()) if w.referrer is not None else None}


def session(s: AgentSessionInfo, own: bool) -> Json:
    """``directory`` and ``peer`` only for the calling session's own."""
    out: dict[str, Json] = {"label": s.label, "name": s.name, "version": s.version,
                            "attached_at": s.need_live().attached_at, "you": own}
    if own:
        out["directory"] = safe_text(s.directory.uri())
    if own and (p := s.need_live().peer) is not None:
        out["peer"] = {"pid": p.pid, "cwd": p.cwd, "parent_pid": p.parent_pid, "parent_command": list(p.parent_command)}
    return out


def state(api: PluginApi, me: AgentSessionInfo) -> dict[str, Json]:
    active = api.active_client()
    active_id = active.client_id if active is not None else None
    return {
        "clients": [client(api, c, c.client_id == active_id) for c in api.clients()],
        "buffers": [buffer(b) for b in api.buffers.all()],
        "agent_sessions": [session(s, s.id == me.id) for s in api.agent_sessions.live()],
    }


# --- Events -------------------------------------------------------------------------


def events(records: Sequence[EventRecord[Event]]) -> list[Json]:
    return [{"id": r.id, "type": type(r.event).__name__, "source": r.source, "cause": r.cause,
             "summary": summary(r.event)} for r in records]


def summary(event: Event) -> str:
    """The Event's fields but its Scope, each shortened."""
    parts = [f"{f.name}={_short(getattr(event, f.name), 2)}" for f in dataclasses.fields(event) if f.name != "scope"]
    text = " ".join(parts)
    return safe_text(text if len(text) <= MAX_SUMMARY else text[: MAX_SUMMARY - 3] + "...")


def _short(value: object, depth: int) -> str:
    if isinstance(value, enum.Enum):
        return str(value.value)
    if value is None or isinstance(value, (bool, int, float)):
        return repr(value)
    if isinstance(value, str):
        return repr(value if len(value) <= 80 else value[:77] + "...")
    if isinstance(value, SelectionSet):
        return ",".join(f"{s.head.line + 1}:{s.head.col + 1}" for s in value.selections)
    if isinstance(value, Setting):
        return value.name
    if isinstance(value, Location):
        return value.uri()
    if isinstance(value, tuple):
        if depth <= 0 or len(value) > 4:
            return f"[{len(value)} items]"
        return "(" + ", ".join(_short(v, depth - 1) for v in value) + ")"
    return type(value).__name__
