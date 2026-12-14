"""A Page's message channel (ui/embed.py ``Page``, ``PageEmbed.post``): a
scripted Page has one only when its owner gave a ``PageHandler``.
"""

from __future__ import annotations

import pytest

from kelpye.interfaces.ui.embed import Asset, Page, PageHandler
from tests.unit.interfaces.harness import async_test, core


def page(*, scripts: bool) -> Page:
    return Page(files={"index.html": Asset(b"<p>hi</p>", "text/html")}, alt="a page", scripts=scripts)


@pytest.mark.security
@async_test
async def test_post_to_a_scripted_page_without_a_handler_raises_type_error() -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(TypeError):
            api.embed(page(scripts=True)).post({"a": 1})


@async_test
async def test_post_to_a_page_without_scripts_raises_type_error() -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(TypeError):
            api.embed(page(scripts=False), PageHandler()).post({"a": 1})


@async_test
async def test_post_to_a_scripted_page_with_a_handler_is_accepted() -> None:
    async with core(attach=False) as (api, _):
        api.embed(page(scripts=True), PageHandler()).post({"a": 1})
