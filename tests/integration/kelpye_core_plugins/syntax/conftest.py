"""Real tree-sitter-language-pack releases, fetched once per test session.

Each xdist worker is its own session, so the fetches are serialized with a
file lock in the directory every worker shares, and a worker that finds them
done reuses them. Offline, every test that needs them is skipped.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import platform
import re
import socket
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from kelpye_core_plugins.syntax.interfaces.highlight import BASE_QUERIES

LOCK = Path(__file__).resolve().parents[4] / "native" / "Cargo.lock"
# Every Grammar with a vendored query, so each is checked against it.
WANTED = tuple(sorted(json.loads((BASE_QUERIES / "provenance.json").read_text())["languages"]))


def pack_version() -> str:
    m = re.search(r'name = "tree-sitter-language-pack"\nversion = "([^"]+)"', LOCK.read_text())
    assert m is not None, "tree-sitter-language-pack isn't in native/Cargo.lock"
    return m.group(1)


def release_url() -> str:
    return f"https://github.com/xberg-io/tree-sitter-language-pack/releases/download/v{pack_version()}/"


def platform_key() -> str:
    os_name = {"Darwin": "macos", "Windows": "windows"}.get(platform.system(), "linux")
    arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(platform.machine().lower(), platform.machine().lower())
    if os_name == "macos" and arch == "aarch64":
        arch = "arm64"
    return f"{os_name}-{arch}"


def online() -> bool:
    try:
        socket.create_connection(("github.com", 443), timeout=3).close()
    except OSError:
        return False
    return True


def private(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def write_atomically(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


@contextmanager
def locked(shared: Path) -> Iterator[None]:
    with open(shared / ".lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


@pytest.fixture(scope="session")
def shared(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A private directory every xdist worker shares, one per pack version.
    It outlives the run (pytest keeps ``pytest-of-<user>``), so later runs
    reuse what was fetched; every file in it is written atomically."""
    return private(tmp_path_factory.getbasetemp().parent / f"syntax-grammars-{pack_version()}")


@pytest.fixture(scope="session")
def release_dir(shared: Path) -> Path:
    """The release's ``parsers.json`` and this platform's bundle, as a local
    release directory (``syntax.install_from``), checked against the
    manifest."""
    if not online():
        pytest.skip("offline: tree-sitter-language-pack releases can't be fetched")
    release = private(shared / "release")
    with locked(shared):
        manifest_path = release / "parsers.json"
        if not manifest_path.exists():
            with urllib.request.urlopen(release_url() + "parsers.json", timeout=60) as r:
                data = r.read((1 << 20) + 1)
            assert len(data) <= 1 << 20, "the release manifest is over 1 MiB"
            write_atomically(manifest_path, data)
        bundle = json.loads(manifest_path.read_text())["platforms"][platform_key()]
        path = release / bundle["url"].rsplit("/", 1)[-1]
        if not path.exists():
            with urllib.request.urlopen(release_url() + path.name, timeout=300) as r:
                data = r.read(bundle["size"] + 1)
            assert hashlib.sha256(data).hexdigest() == bundle["sha256"], "the release bundle doesn't match its manifest"
            write_atomically(path, data)
    return release


@pytest.fixture(scope="session")
def pack_root(shared: Path) -> Path:
    """The pack's default cache root for these tests (``grammar_env``), in
    which ``released`` installs."""
    return private(shared / "pack-root")


# Set before a core starts: once one runs, a worker thread may read the environment.
@pytest.fixture
def grammar_env(monkeypatch: pytest.MonkeyPatch, pack_root: Path) -> Path:
    monkeypatch.setenv("TREE_SITTER_LANGUAGE_PACK_CACHE_DIR", str(pack_root))
    monkeypatch.delenv("TREE_SITTER_LANGUAGE_PACK_MANIFEST_URL", raising=False)
    return pack_root


@pytest.fixture(scope="session")
def released(shared: Path, pack_root: Path) -> Path:
    """``WANTED`` installed by kelpye's own store from the release host into
    the default cache root, once per run. Returns that root."""
    if not online():
        pytest.skip("offline: tree-sitter-language-pack releases can't be fetched")
    from kelpye._native import GrammarStore

    with pytest.MonkeyPatch.context() as mp, locked(shared):
        mp.setenv("TREE_SITTER_LANGUAGE_PACK_CACHE_DIR", str(pack_root))
        mp.delenv("TREE_SITTER_LANGUAGE_PACK_MANIFEST_URL", raising=False)
        GrammarStore().install(list(WANTED))
    assert os.listdir(pack_root)
    return pack_root
