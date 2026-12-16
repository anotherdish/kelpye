"""``kelpye`` end to end: a window process, the core it starts, and a clean exit
(desktop implementations/cli.py). Runs on Qt's offscreen platform.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

TIMEOUT = 30


def env(tmp: Path) -> dict[str, str]:
    e = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_", "KELPYE_"))}
    runtime = tmp / "run"
    runtime.mkdir(mode=0o700, exist_ok=True)
    e.update(QT_QPA_PLATFORM="offscreen", XDG_CONFIG_HOME=str(tmp / "config"), XDG_STATE_HOME=str(tmp / "state"),
             XDG_RUNTIME_DIR=str(runtime))
    return e


def kelpye(tmp: Path, *args: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-m", "kelpye.desktop.implementations.cli", *args], cwd=tmp, env=env(tmp),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
    )


def spans(path: Path) -> list[dict[str, object]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def wait_for(pred, timeout: float = TIMEOUT) -> None:  # type: ignore[no-untyped-def]
    deadline = time.monotonic() + timeout
    while not pred():
        assert time.monotonic() < deadline
        time.sleep(0.1)


def test_opens_a_window_paints_a_frame_and_exits_with_its_core(tmp_path: Path) -> None:
    (tmp_path / "notes.txt").write_text("hello from a file\n")
    socket = tmp_path / "run" / "kelpye" / "core.sock"
    profile = tmp_path / "spans.jsonl"
    p = kelpye(tmp_path, "--socket", str(socket), "--profile", str(profile), "notes.txt")
    try:
        wait_for(lambda: any(s["name"] == "client.paint" for s in spans(profile)))
        paint = next(s for s in spans(profile) if s["name"] == "client.paint")
        assert paint["attributes"]["kelpye.owner"] == "desktop"  # type: ignore[index]
        assert paint["attributes"]["kelpye.frame"] >= 1  # type: ignore[index]
        assert any(s["name"] == "client.connect" for s in spans(profile))
        assert profile.stat().st_mode & 0o777 == 0o600
        assert socket.exists()
        p.send_signal(signal.SIGTERM)  # closes like the window manager: the core exits with its last window
        out, err = p.communicate(timeout=TIMEOUT)
        assert p.returncode == 0, err
        wait_for(lambda: not socket.exists())
        log = tmp_path / "state" / "kelpye" / "core.log"
        assert log.stat().st_mode & 0o777 == 0o600
    finally:
        if p.poll() is None:
            p.kill()


def test_files_go_to_the_open_window_without_a_second_one(tmp_path: Path) -> None:
    (tmp_path / "b.txt").write_text("second\n")
    socket = tmp_path / "run" / "kelpye" / "core.sock"
    profile = tmp_path / "spans.jsonl"
    p = kelpye(tmp_path, "--socket", str(socket), "--profile", str(profile))
    try:
        wait_for(lambda: any(s["name"] == "client.paint" for s in spans(profile)))
        second = kelpye(tmp_path, "--socket", str(socket), "b.txt")
        out, err = second.communicate(timeout=TIMEOUT)
        assert second.returncode == 0, err
        p.send_signal(signal.SIGTERM)
        p.communicate(timeout=TIMEOUT)
        assert p.returncode == 0
    finally:
        if p.poll() is None:
            p.kill()


def test_no_core_is_exit_status_1(tmp_path: Path) -> None:
    bad = tmp_path / "shared"
    bad.mkdir(mode=0o777)
    os.chmod(bad, 0o777)
    p = kelpye(tmp_path, "--socket", str(bad / "core.sock"))
    out, err = p.communicate(timeout=TIMEOUT)
    assert p.returncode == 1 and "kelpye:" in err


@pytest.mark.parametrize("args", [["--nope"], [f"f{i}" for i in range(65)], ["a" * 5000]])
def test_bad_arguments_are_exit_status_2(tmp_path: Path, args: list[str]) -> None:
    p = kelpye(tmp_path, *args)
    p.communicate(timeout=TIMEOUT)
    assert p.returncode == 2
