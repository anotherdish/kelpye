"""filedial-file-move with a real pyrefly: the files importing a moved
module are updated on disk. Skipped when pyrefly isn't installed."""

from __future__ import annotations

import asyncio
import shutil
import sys
from pathlib import Path, PurePosixPath

import pytest

from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.hosts.workspace import TrustSource
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye_core_plugins import starter
from kelpye_core_plugins.filedial.interfaces.commands import filedial_file_move
from kelpye_core_plugins.lang.interfaces.buffer_types import PYTHON
from kelpye_core_plugins.lang.interfaces.requests import FileMoveEdits
from kelpye_core_plugins.lsp.interfaces import LANGUAGE_SERVERS, SERVERS, ServerSpec
from tests.unit.fakes.lsp import ask
from tests.unit.interfaces.harness import async_test, core
from tests.unit.interfaces.ui.ui_helpers import client, until

PYREFLY = shutil.which("pyrefly", path=str(Path(sys.executable).parent)) or shutil.which("pyrefly")


@pytest.mark.skipif(PYREFLY is None, reason="pyrefly isn't installed")
@async_test
async def test_a_moved_modules_importers_are_updated(tmp_path: Path) -> None:
    assert PYREFLY is not None
    files = {"pyrefly.toml": "", "pkg/__init__.py": "", "pkg/old.py": "def f() -> int:\n    return 1\n",
             "pkg/near.py": "from pkg.old import f\n\nf()\n", "far.py": "import pkg.old\n\npkg.old.f()\n"}
    (tmp_path / ".git").mkdir()  # a Workspace root
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text)
    root = Location(LOCAL, PurePosixPath(tmp_path))
    spec = ServerSpec((PYREFLY, "lsp"), ("pyrefly.toml",))

    async def setup(api: UserApi) -> None:
        starter.activate(api)
        api.values.set(SERVERS, {"pyrefly": spec})
        api.in_scope(PYTHON).values.set(LANGUAGE_SERVERS, ("pyrefly",))
        await api.workspaces.trust(root, TrustSource.COMMAND)

    async with core(setup) as (api, _):
        b = await api.buffers.open(Location(LOCAL, root.path / "pkg/old.py"))
        client(api).view.show(b)
        await until(lambda: bool(api.describe_providers(FileMoveEdits, b)))
        move = FileMoveEdits(source=Location(LOCAL, root.path / "pkg/old.py"),
                             target=Location(LOCAL, root.path / "pkg/sub/new.py"))
        while await ask(api, move, b) is None:  # it says nothing changes until it has indexed the project
            await asyncio.sleep(0.05)
        row = await api.commands.run(filedial_file_move.with_args(to="sub/new.py", create_dirs=True), unattended=True)
        assert row["problem"] is None
        assert (tmp_path / "pkg/near.py").read_text() == "from pkg.sub.new import f\n\nf()\n"
        assert "import pkg.sub.new" in (tmp_path / "far.py").read_text()
        assert (tmp_path / "pkg/sub/new.py").read_text() == files["pkg/old.py"]
        assert not (tmp_path / "pkg/old.py").exists()
