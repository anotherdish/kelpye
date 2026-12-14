"""The ``image`` Plugin (``plugins/image.py``): ``show-image`` opens an
image in an ``IMAGE`` Buffer's View, and closing that View closes the
Buffer and its Embed.
"""

from __future__ import annotations

import os
import posixpath
from pathlib import PurePosixPath
from typing import Annotated, ClassVar

from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.plugins.image import IMAGE, PLUGIN, SHOW_IMAGE, SIDE, SIDES, WHERE, WHERES, one_of
from kelpye.interfaces.runtime.command import Ask, CommandContext, command
from kelpye.interfaces.runtime.events import EventRecord, ViewClosed
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.ui.embed import MAX_EMBED_BYTES, Embed, Image
from kelpye.interfaces.ui.view import AtCenter, Direction, ViewId
from kelpye_core_plugins.editing import EditingPlugin

MEDIA_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
FLOAT_SIZE = 0.8


class ImagePlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    requires: ClassVar[tuple[type[Plugin], ...]] = (EditingPlugin,)  # close-view closes an image

    def activate(self, api: PluginApi) -> None:
        api.declare_setting(WHERE)
        api.declare_setting(SIDE)
        api.register_buffer_type(IMAGE)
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
            ``image.side``). close-view closes it."""
            scope = ctx.view.scope
            where = one_of(WHERES)(where if where is not None else api.settings.get(WHERE, scope))
            if where == "float" and side is not None:
                raise ValueError("side applies only to where=split")
            side = one_of(SIDES)(side if side is not None else api.settings.get(SIDE, scope))
            loc = resolve(ctx.view.buffer, path)
            media_type = MEDIA_TYPES.get(loc.path.suffix.lower())
            if media_type is None:
                raise ValueError(f"{loc.path.name}: not a PNG, JPEG or WebP image")
            with api.span("image.load") as span:
                data, _ = await (await api.host(loc.host)).read(loc.path, max_bytes=MAX_EMBED_BYTES)
                span.set("bytes", len(data))
                embed = api.embed(Image(data, media_type, alt=loc.path.name))
            buf = api.buffers.create(f"*image: {loc.path.name}*", type=IMAGE, text=str(loc.path), listed=False,
                                     read_only=True)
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
