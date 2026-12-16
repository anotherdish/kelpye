"""``interfaces.screen.Screen``: the newest Frame, what changed since the
last paint, and the Image Embed lifecycle (declared Embeds, instances,
asset assembly and decode results).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from kelpye.desktop.interfaces.screen import Damage, Decode
from kelpye.interfaces.ui.client import (
    MAX_COLS,
    MAX_ROWS,
    AssetChunk,
    AssetError,
    AssetRef,
    AssetRequest,
    ClientReport,
    EmbedClose,
    EmbedGone,
    EmbedOpen,
    EmbedReady,
    Frame,
    OpenImage,
    Rect,
    ServerOutput,
    ViewFrame,
)
from kelpye.interfaces.ui.embed import IMAGE_TYPES, MAX_ASSET_BYTES, MAX_EMBED_BYTES, EmbedId
from kelpye.interfaces.ui.view import ViewId

_SHA256 = re.compile(r"[0-9a-f]{64}")


def _is_type(data: bytes | bytearray, media_type: str) -> bool:
    """The data starts with the signature of ``media_type``."""
    if media_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if media_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    return media_type == "image/webp" and data[:4] == b"RIFF" and data[8:12] == b"WEBP"


@dataclass(slots=True)
class _Embed:
    revision: int
    alt: str
    ref: AssetRef | None  # the image, when valid
    refused: str | None  # why every instance is refused


@dataclass(slots=True)
class _Asset:
    ref: AssetRef
    data: bytearray = field(default_factory=bytearray)
    complete: bool = False  # every chunk arrived and checked
    done: bool = False  # decoded, successfully or not
    result: str | None = None  # the decode error, once done


def _check(content: object) -> tuple[AssetRef | None, str | None]:
    if not isinstance(content, OpenImage):
        return None, "unsupported"
    ref = content.image
    if ref.path.startswith("/") or ".." in ref.path.split("/"):
        return None, "asset path is absolute or has '..'"
    if ref.size > MAX_ASSET_BYTES or ref.size > MAX_EMBED_BYTES:
        return None, "asset is too large"
    if ref.media_type not in IMAGE_TYPES:
        return None, "unsupported image type"
    if not _SHA256.fullmatch(ref.sha256):
        return None, "invalid sha256"
    return ref, None


def _clamp(r: Rect) -> Rect | None:
    top, left = max(r.top, 0), max(r.left, 0)
    bottom, right = min(r.top + r.height, MAX_ROWS), min(r.left + r.width, MAX_COLS)
    if bottom <= top or right <= left:
        return None
    return Rect(top, left, right - left, bottom - top)


def _placed(frame: Frame | None) -> dict[tuple[EmbedId, ViewId], Rect]:
    if frame is None:
        return {}
    return {(p.embed, v.view): p.clip for v in (*frame.views, *frame.floats) for p in v.embeds}


class ScreenImpl:
    """Implements ``Screen``."""

    def __init__(self) -> None:
        self._frame: Frame | None = None
        self._rects: list[Rect] = []
        self._full = False
        self._embeds: dict[EmbedId, _Embed] = {}
        self._instances: dict[tuple[EmbedId, ViewId], int | None] = {}  # the revision ready, or None
        self._assets: dict[str, _Asset] = {}
        self._decodes: list[Decode] = []

    @property
    def frame(self) -> Frame | None:
        return self._frame

    # --- messages ------------------------------------------------------------------

    def apply(self, msg: ServerOutput) -> Sequence[ClientReport]:
        if isinstance(msg, Frame):
            return self._apply_frame(msg)
        if isinstance(msg, EmbedOpen):
            return self._open(msg)
        if isinstance(msg, EmbedClose):
            self._close(msg)
        elif isinstance(msg, AssetChunk):
            return self._chunk(msg)
        elif isinstance(msg, AssetError):
            return self._failed(msg.sha256, msg.reason or "asset refused")
        return ()

    def _apply_frame(self, frame: Frame) -> list[ClientReport]:
        old, self._frame = self._frame, frame
        self._damage_between(old, frame)
        out: list[ClientReport] = []
        for key in _placed(frame):
            if key not in self._instances and key[0] in self._embeds:
                self._instances[key] = None
                out.extend(self._start(key))
        return out

    def _open(self, msg: EmbedOpen) -> list[ClientReport]:
        known = self._embeds.get(msg.embed)
        if known is not None and msg.revision <= known.revision:
            return []
        ref, refused = _check(msg.content)
        self._embeds[msg.embed] = _Embed(msg.revision, msg.alt, ref, refused)
        self._drop_unused_assets()
        out: list[ClientReport] = []
        for key in [k for k in self._instances if k[0] == msg.embed]:
            self._instances[key] = None
            out.extend(self._start(key))
        self._damage_embed(msg.embed)
        return out

    def _close(self, msg: EmbedClose) -> None:
        if msg.view is None:
            self._embeds.pop(msg.embed, None)
            for key in [k for k in self._instances if k[0] == msg.embed]:
                del self._instances[key]
        else:
            self._instances.pop((msg.embed, msg.view), None)
        self._damage_embed(msg.embed)
        self._drop_unused_assets()

    def _chunk(self, msg: AssetChunk) -> list[ClientReport]:
        asset = self._assets.get(msg.sha256)
        if asset is None or asset.complete:
            return []  # bulk data for an asset no longer wanted
        asset.data += msg.data
        if len(asset.data) > asset.ref.size:
            return self._failed(msg.sha256, "asset is larger than its size")
        if len(asset.data) < asset.ref.size:
            return []
        if hashlib.sha256(asset.data).hexdigest() != asset.ref.sha256:
            return self._failed(msg.sha256, "asset hash mismatch")
        if not _is_type(asset.data, asset.ref.media_type):
            return self._failed(msg.sha256, "asset isn't its declared type")
        self._decodes.append(Decode(msg.sha256, asset.ref.media_type, bytes(asset.data)))
        asset.data, asset.complete = bytearray(), True
        return []

    # --- instances -------------------------------------------------------------------

    def _start(self, key: tuple[EmbedId, ViewId]) -> list[ClientReport]:
        """Bring a new or re-declared instance as far as it can go now."""
        embed = self._embeds[key[0]]
        if embed.ref is None:
            del self._instances[key]
            return [EmbedGone(key[0], key[1], embed.refused or "unsupported")]
        asset = self._assets.get(embed.ref.sha256)
        if asset is None:
            self._assets[embed.ref.sha256] = _Asset(embed.ref)
            return [AssetRequest(embed.ref.sha256)]
        if not asset.done:
            return []
        if asset.result is not None:
            del self._instances[key]
            return [EmbedGone(key[0], key[1], asset.result)]
        self._instances[key] = embed.revision
        return [EmbedReady(key[0], key[1], embed.revision)]

    def _using(self, sha256: str) -> list[tuple[EmbedId, ViewId]]:
        return [k for k in self._instances
                if (e := self._embeds.get(k[0])) is not None and e.ref is not None and e.ref.sha256 == sha256]

    def _failed(self, sha256: str, reason: str) -> list[ClientReport]:
        asset = self._assets.get(sha256)
        if asset is None:
            return []
        return self.decoded(sha256, reason)

    def decoded(self, sha256: str, error: str | None) -> list[ClientReport]:
        asset = self._assets.get(sha256)
        if asset is None:
            return []
        asset.data, asset.complete, asset.done, asset.result = bytearray(), True, True, error
        out: list[ClientReport] = []
        for key in self._using(sha256):
            embed = self._embeds[key[0]]
            if error is None:
                self._instances[key] = embed.revision
                out.append(EmbedReady(key[0], key[1], embed.revision))
            else:
                del self._instances[key]
                out.append(EmbedGone(key[0], key[1], error))
            self._damage_embed(key[0])
        return out

    def _drop_unused_assets(self) -> None:
        wanted = {e.ref.sha256 for e in self._embeds.values() if e.ref is not None}
        for sha in [s for s in self._assets if s not in wanted]:
            del self._assets[sha]

    def images(self) -> Mapping[EmbedId, str]:
        out: dict[EmbedId, str] = {}
        for id, e in self._embeds.items():
            if e.ref is not None:
                asset = self._assets.get(e.ref.sha256)
                if asset is not None and asset.done and asset.result is None:
                    out[id] = e.ref.sha256
        return out

    # --- damage ----------------------------------------------------------------------

    def take_damage(self) -> Damage:
        damage = Damage(tuple(self._rects), self._full)
        self._rects, self._full = [], False
        return damage

    def take_decodes(self) -> Sequence[Decode]:
        out, self._decodes = self._decodes, []
        return out

    def _add(self, rects: Iterable[Rect]) -> None:
        for r in rects:
            c = _clamp(r)
            if c is not None:
                self._rects.append(c)

    def _damage_embed(self, embed: EmbedId) -> None:
        self._add(clip for (e, _), clip in _placed(self._frame).items() if e == embed)

    def _damage_between(self, old: Frame | None, new: Frame) -> None:
        if old is None or old.styles != new.styles or old.font != new.font or old.backdrop != new.backdrop:
            self._full = True
            return
        old_views = {v.view: v for v in (*old.views, *old.floats, old.echo)}
        new_views = {v.view: v for v in (*new.views, *new.floats, new.echo)}
        for id in old_views.keys() | new_views.keys():
            a, b = old_views.get(id), new_views.get(id)
            if a == b:
                continue
            if a is None or b is None:
                self._add([(a or b).area])  # type: ignore[union-attr]
            else:
                self._add(_view_damage(a, b))
        if old.bars != new.bars:
            gone, came = set(old.bars) - set(new.bars), set(new.bars) - set(old.bars)
            self._add(b.area for b in (*gone, *came))
        if [f.view for f in old.floats] != [f.view for f in new.floats]:
            self._add(f.area for f in (*old.floats, *new.floats))  # the stacking order changed
        if old.cursor != new.cursor:
            self._add(Rect(c.row, c.col, 2, 1) for c in (old.cursor, new.cursor) if c is not None)


def _view_damage(a: ViewFrame, b: ViewFrame) -> list[Rect]:
    if (a.area, a.text, a.base, a.gutter_width, a.outline) != (b.area, b.text, b.base, b.gutter_width, b.outline):
        return [a.area, b.area]
    area, text = b.area, b.text
    out: list[Rect] = []
    old, new = {ln.row: ln for ln in a.lines}, {ln.row: ln for ln in b.lines}
    for row in old.keys() | new.keys():
        if old.get(row) != new.get(row):
            out.append(Rect(text.top + row, text.left, text.width, 1))
    if a.mode_line != b.mode_line and area.height > 0:
        out.append(Rect(area.top + area.height - 1, area.left, area.width, 1))
    if a.embeds != b.embeds:
        out.extend(p.clip for p in (*a.embeds, *b.embeds))
    return out
