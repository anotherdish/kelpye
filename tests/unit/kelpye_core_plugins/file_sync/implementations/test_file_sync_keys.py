"""With evil enabled, keys bound at the review Buffer run file-sync's
commands, in normal state as well as in no View Type.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.keymap import Bound, KeyBind, parse_keys
from kelpye_core_plugins.evil.interfaces import NORMAL
from kelpye_core_plugins.file_sync.interfaces import REVIEW_BUFFER
from kelpye_core_plugins.file_sync.interfaces.commands import file_sync_hunk_accept
from tests import own_init
from tests.unit.interfaces.harness import async_test, core, edit, file, within
from tests.unit.interfaces.ui.ui_helpers import client, until


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    from kelpye.implementations.core import hosts
    from kelpye_core_plugins.file_sync.implementations import controller

    monkeypatch.setattr(hosts, "POLL_INTERVAL", 0.01)
    monkeypatch.setattr(controller, "DEBOUNCE", 0.01)


def setup(api: UserApi) -> None:
    own_init.activate(api)
    api.in_scope(REVIEW_BUFFER).keymap.bind(KeyBind("d", file_sync_hunk_accept))  # an operator elsewhere


@async_test
async def test_review_keys_win_over_evil(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "one\ntwo\n")
    async with core(setup) as (api, _):
        b = await api.buffers.open(loc)
        client(api).view.show(b)
        edit(b, Position(1, 0), "my ")
        Path(loc.path).write_text("one\ntheir two\n", encoding="utf-8")
        await until(lambda: any(f.buffer.name.startswith("*disk changes:") for f in client(api).layout.floats()))
        review = next(f for f in client(api).layout.floats() if f.buffer.name.startswith("*disk changes:"))
        for types in ((NORMAL,), ()):
            got = api.keys.resolve(parse_keys("d"), within(api, review, *types))
            assert isinstance(got, Bound) and got.command == file_sync_hunk_accept.name, (types, got)
