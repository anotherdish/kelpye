"""The bundled ``image`` Plugin: ``image-show`` opens an image in a View of
its own (a centred float or a split), and closing that View, with q or
view-close, closes its Buffer and Embed too.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.embed import MAX_EMBED_BYTES, EmbedKind
from kelpye_core_plugins.image.interfaces import IMAGE
from kelpye.interfaces.text.buffer_type import SPECIAL
from kelpye.interfaces.ui.keymap import Bound, KeyBind, parse_keys
from kelpye.interfaces.ui.view import Direction, View
from kelpye_core_plugins import ImagePlugin
from kelpye_core_plugins.editing.interfaces.commands import view_close
from tests.unit.interfaces.harness import HELLO, async_test, core, isolate_state
from tests.unit.interfaces.ui.test_read_embed import PNG
from tests.unit.interfaces.ui.ui_helpers import client, until

EMBEDS = dataclasses.replace(HELLO, embeds=frozenset(EmbedKind) - {EmbedKind.TERMINAL})  # the core draws Terminals


@pytest.fixture(autouse=True)
def state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    return isolate_state(monkeypatch, tmp_path)


def png(tmp_path: Path, name: str = "plot.png", data: bytes = PNG) -> str:
    p = tmp_path / name
    p.write_bytes(data)
    return str(p)


def enable(**config: str) -> Callable[[UserApi], None]:
    def init(api: UserApi) -> None:
        api.enable(ImagePlugin, **config)
        api.in_scope(SPECIAL).keymap.bind(KeyBind("q", view_close))  # the Plugin binds no keys; config does

    return init


@async_test
async def test_default_is_a_focused_centred_float_showing_the_image(tmp_path: Path) -> None:
    path = png(tmp_path)
    async with core(enable(), hello=EMBEDS) as (api, _):
        await api.commands.run("image-show", path=path)
        layout = client(api).layout
        f = layout.floats()[-1]
        assert client(api).view.id == f.id
        assert f.embed is not None
        assert f.buffer.name == "*image: plot.png*"
        assert str(f.buffer.text) == path
        assert f.buffer.read_only
        assert all(b is not f.buffer for b in api.buffers.all())  # unlisted


@async_test
async def test_split_opens_beside_the_current_view_on_the_given_side(tmp_path: Path) -> None:
    path = png(tmp_path)
    async with core(enable(), hello=EMBEDS) as (api, _):
        before = client(api).view
        await api.commands.run("image-show", path=path, where="split", side="left")
        layout = client(api).layout
        v = client(api).view
        assert v.id != before.id and any(t.id == v.id for t in layout.views())
        assert v.embed is not None
        right = layout.neighbor(v, Direction.RIGHT)
        assert right is not None and right.id == before.id


@async_test
async def test_settings_supply_omitted_args(tmp_path: Path) -> None:
    path = png(tmp_path)
    async with core(enable(where="split", side="down"), hello=EMBEDS) as (api, _):
        before = client(api).view
        await api.commands.run("image-show", path=path)
        v = client(api).view
        assert not client(api).layout.floats()
        up = client(api).layout.neighbor(v, Direction.UP)
        assert up is not None and up.id == before.id


@async_test
async def test_q_closes_the_view_its_buffer_and_embed(tmp_path: Path) -> None:
    path = png(tmp_path)
    async with core(enable(), hello=EMBEDS) as (api, d):
        assert d is not None
        await api.commands.run("image-show", path=path)
        f: View = client(api).layout.floats()[-1]
        buf = f.buffer
        assert f.buffer.type == IMAGE and f.key_state is None  # an owned type: no evil
        bound = api.keys.resolve(parse_keys("q"), f, f.key_state)
        assert isinstance(bound, Bound) and bound.command == "view-close"
        await d.press("q")
        await until(lambda: not client(api).layout.floats())
        await until(lambda: api.buffers.get(buf.id) is None)


@async_test
async def test_closing_after_showing_another_buffer_still_closes_the_image_buffer(tmp_path: Path) -> None:
    path = png(tmp_path)
    async with core(enable(), hello=EMBEDS) as (api, _):
        await api.commands.run("image-show", path=path, where="split")
        v = client(api).view
        buf = v.buffer
        other = api.buffers.create("other")
        v.show(other)
        client(api).layout.close(v)
        await until(lambda: api.buffers.get(buf.id) is None)


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({"where": "float", "side": "left"}, "side applies only"),
        ({"where": "tab"}, "must be one of"),
        ({"where": "split", "side": "middle"}, "must be one of"),
    ],
)
@async_test
async def test_invalid_args_raise_and_open_nothing(tmp_path: Path, args: dict[str, Any], message: str) -> None:
    path = png(tmp_path)
    async with core(enable(), hello=EMBEDS) as (api, _):
        views = len(client(api).layout.views())
        with pytest.raises(ValueError, match=message):
            await api.commands.run("image-show", path=path, **args)
        assert not client(api).layout.floats() and len(client(api).layout.views()) == views


@async_test
async def test_an_unsupported_suffix_raises(tmp_path: Path) -> None:
    path = png(tmp_path, "notes.txt")
    async with core(enable(), hello=EMBEDS) as (api, _):
        with pytest.raises(ValueError, match="not a PNG"):
            await api.commands.run("image-show", path=path)


@async_test
async def test_data_that_is_not_an_image_raises_and_opens_nothing(tmp_path: Path) -> None:
    path = png(tmp_path, data=b"not a png")
    async with core(enable(), hello=EMBEDS) as (api, _):
        with pytest.raises(Exception):
            await api.commands.run("image-show", path=path)
        assert not client(api).layout.floats()


@pytest.mark.security
@async_test
async def test_a_file_over_the_embed_limit_is_refused_without_opening_anything(tmp_path: Path) -> None:
    p = tmp_path / "huge.png"
    with p.open("wb") as fh:
        fh.truncate(MAX_EMBED_BYTES + 1)  # sparse
    async with core(enable(), hello=EMBEDS) as (api, _):
        with pytest.raises(Exception):
            await api.commands.run("image-show", path=str(p))
        assert not client(api).layout.floats()


def test_invalid_setting_values_are_rejected() -> None:
    from kelpye_core_plugins.image import SIDE, WHERE

    assert WHERE.validate is not None and SIDE.validate is not None
    with pytest.raises(ValueError):
        WHERE.validate("tab")
    with pytest.raises(ValueError):
        SIDE.validate("middle")


def test_settings_are_read_per_view() -> None:
    from kelpye_core_plugins.image.interfaces import SIDE, WHERE

    assert WHERE.read_at == SIDE.read_at == "view"
