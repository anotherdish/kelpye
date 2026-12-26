"""kelpye's mod for Claude Code, by Claude Code's own checker and test runner."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from kelpye_core_plugins.assistant.interfaces.harnesses import claude_mod

CLAUDE = shutil.which("claude")
pytestmark = pytest.mark.skipif(CLAUDE is None, reason="Claude Code isn't installed")


@pytest.mark.parametrize("command", ["validate", "test"])
def test_it_passes(command: str, tmp_path: Path) -> None:
    mod = tmp_path / "mod"
    for name, data in claude_mod().items():
        (mod / name).parent.mkdir(parents=True, exist_ok=True)
        (mod / name).write_bytes(data)
    if command == "test":
        shutil.copy(Path(__file__).with_name("register.test.ts"), mod / "hooks")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "KELPYE"))}
    env["CLAUDE_CONFIG_DIR"] = str(tmp_path / "claude")  # never the user's
    assert CLAUDE is not None
    done = subprocess.run([CLAUDE, "plugin", command, str(mod)], env=env, cwd=tmp_path, capture_output=True,
                          text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
