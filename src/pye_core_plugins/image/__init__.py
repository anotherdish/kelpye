"""The ``image`` Plugin: ``show-image`` opens a PNG, JPEG or WebP file in a
View of its own, so closing that View dismisses only the image.

- ``show-image(path, where=None, side=None)``. ``where`` is ``float``
  (centred, 80% of the screen) or ``split`` (beside the current View, on
  ``side``: left, right, up or down). An argument left out comes from the
  ``image.where`` / ``image.side`` Settings; ``side`` passed with a float
  is an error. The new View takes focus.
- Each call opens a new View showing an unlisted, read-only Buffer
  ``*image: <file>*`` whose text is the file's path: the Image Embed's text
  alternative, for agents and Clients that can't draw images.
- ``q`` in that Buffer, or ``close-view``, closes the View; the Buffer and
  Embed close with it.
- The file is read through its Host, capped at ``MAX_EMBED_BYTES``, so a
  huge file or a device fails fast instead of blocking.
"""

from __future__ import annotations

import os
import posixpath
from collections.abc import Callable
from pathlib import PurePosixPath
from typing import Annotated, Any, ClassVar

from pye.interfaces.config.settings import Setting
from pye.interfaces.hosts.location import LOCAL, Location
from pye.interfaces.runtime.command import Ask, CommandContext, command
from pye.interfaces.runtime.events import EventRecord, ViewClosed
from pye.interfaces.runtime.plugin import Plugin, PluginApi
from pye.interfaces.text.buffer import Buffer
from pye.interfaces.ui.embed import MAX_EMBED_BYTES, Embed, Image
from pye.interfaces.ui.keymap import KeyBind
from pye.interfaces.ui.view import AtCenter, Direction, ViewId
from pye_core_plugins.editing import EditingPlugin

PLUGIN = "image"
SHOW_IMAGE = "show-image"
WHERES = ("float", "split")
SIDES = ("left", "right", "up", "down")
MEDIA_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
FLOAT_SIZE = 0.8


def _one_of(allowed: tuple[str, ...]) -> Callable[[Any], str]:
    def check(value: Any) -> str:
        if value not in allowed:
            raise ValueError(f"must be one of {', '.join(allowed)}, not {value!r}")
        return value

    return check


WHERE: Setting[str] = Setting(
    f"{PLUGIN}.where", str, "float",
    "Where show-image opens an image: float (centred over the screen) or split (beside the current View).",
    workspace="always", validate=_one_of(WHERES))
SIDE: Setting[str] = Setting(
    f"{PLUGIN}.side", str, "right",
    "The side a split image opens on: left, right, up or down.",
    workspace="always", validate=_one_of(SIDES))


class ImagePlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    requires: ClassVar[tuple[type[Plugin], ...]] = (EditingPlugin,)  # q runs editing's close-view

    def activate(self, api: PluginApi) -> None:
        api.declare_setting(WHERE)
        api.declare_setting(SIDE)
        # The q bind is the Plugin's own fixed key, made as the Plugin: a
        # Command's run acts as its caller, and an Agent Session caller may
        # not change the configuration.
        keys = api.child("keys")
        shown: dict[ViewId, tuple[Buffer, Embed[Image]]] = {}

        def resolve(buffer: Buffer, path: str) -> Location:
            """``path`` relative to ``buffer``'s directory and Host, else the cwd."""
            path = path.strip()
            if not path:
                raise ValueError("no file name")
            if buffer.location is not None:
                host, base = buffer.location.host, str(buffer.location.path.parent)
            else:
                host, base = LOCAL, os.getcwd()
            if host == LOCAL and path.startswith("~"):
                path = os.path.expanduser(path)
            return Location(host, PurePosixPath(posixpath.normpath(posixpath.join(base, path))))

        @command(SHOW_IMAGE, label="show image")
        async def show_image(
            ctx: CommandContext,
            path: Annotated[str, Ask("Show image: ")],
            where: str | None = None,
            side: str | None = None,
        ) -> None:
            """Show the PNG, JPEG or WebP image at ``path`` in a new View: a
            centred float or a split beside this View (``where``, default the
            ``image.where`` Setting), on ``side`` for a split (default
            ``image.side``). q or close-view closes it."""
            scope = ctx.view.scope
            where = _one_of(WHERES)(where if where is not None else api.settings.get(WHERE, scope))
            if where == "float" and side is not None:
                raise ValueError("side applies only to where=split")
            side = _one_of(SIDES)(side if side is not None else api.settings.get(SIDE, scope))
            loc = resolve(ctx.view.buffer, path)
            media_type = MEDIA_TYPES.get(loc.path.suffix.lower())
            if media_type is None:
                raise ValueError(f"{loc.path.name}: not a PNG, JPEG or WebP image")
            with api.span("image.load") as span:
                data, _ = await (await api.host(loc.host)).read(loc.path, max_bytes=MAX_EMBED_BYTES)
                span.set("bytes", len(data))
                embed = api.embed(Image(data, media_type, alt=loc.path.name))
            buf = api.buffers.create(f"*image: {loc.path.name}*", text=str(loc.path), listed=False, read_only=True)
            try:
                if where == "float":
                    view = ctx.layout.float(buf, AtCenter(), width=FLOAT_SIZE, height=FLOAT_SIZE, focus=True)
                else:
                    tiled = any(v.id == ctx.view.id for v in ctx.layout.views())
                    view = ctx.layout.open(buf, beside=ctx.view if tiled else None, side=Direction(side), focus=True)
            except BaseException:
                embed.close()
                api.buffers.close(buf)
                raise
            view.set_embed(embed)
            with keys.acting():
                keys.at(buf.scope[0]).keymap.bind(KeyBind("q", "close-view"))
            shown[view.id] = (buf, embed)

        def on_closed(r: EventRecord[ViewClosed]) -> None:
            entry = shown.pop(r.event.view, None)
            if entry is None:
                return
            buf, embed = entry
            embed.close()  # a removed Embed still counts against the owner's budget until closed
            if api.buffers.get(buf.id) is buf:
                api.buffers.close(buf)

        api.register_command(show_image)
        api.subscribe(ViewClosed, on_closed)
