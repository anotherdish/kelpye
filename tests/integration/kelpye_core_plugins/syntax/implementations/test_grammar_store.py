"""The ``syntax`` Plugin's store against real tree-sitter-language-pack
releases (the dependency contract in native/src/implementations/grammar):
bundles verified against the digests built into kelpye, libraries verified
before every load, and the cache left as it was by every failure.

The release host is reached once per run (conftest.py); everything else
installs from the downloaded release as a local directory, into a private
cache per test.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from kelpye.interfaces.runtime.plugin import UserApi
from kelpye_core_plugins.syntax.interfaces import (
    GrammarError,
    GrammarInstallEnded,
    GrammarInstallStarted,
    Grammars,
    GrammarStatus,
)
from kelpye_core_plugins.syntax.interfaces.commands import syntax_grammars_clean, syntax_grammars_install
from tests.integration.kelpye_core_plugins.syntax.conftest import WANTED, platform_key, private
from tests.unit.interfaces.harness import async_test, core, logged


def syntax(**config: Any) -> Callable[[UserApi], None]:
    def step(api: UserApi) -> None:
        from kelpye_core_plugins.syntax import SyntaxPlugin

        api.enable(SyntaxPlugin, **config)

    return step


def status(api: UserApi, name: str) -> GrammarStatus:
    return next(g for g in api.service(Grammars).inventory().grammars if g.name == name)


def library(api: UserApi, name: str) -> Path:
    """The installed library of ``name``: the file in the cache with the digest the store recorded."""
    sha = status(api, name).library_sha256
    cache = api.service(Grammars).inventory().cache_dir
    [path] = [p for p in cache.iterdir() if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == sha]
    return path


def manifest_bundle(release: Path) -> dict[str, Any]:
    return json.loads((release / "parsers.json").read_text())["platforms"][platform_key()]


@pytest.mark.security
@async_test
async def test_a_release_install_is_verified_against_the_digest_built_into_kelpye(
    released: Path, release_dir: Path, grammar_env: Path
) -> None:
    async with core(syntax(install="never"), attach=False) as (api, _):
        for name in WANTED:
            g = status(api, name)
            assert g.installed and g.library_sha256 is not None and len(g.library_sha256) == 64
            assert g.origin is not None
            assert (g.origin.source, g.origin.trust, g.origin.bundle_sha256) == (
                "release", "embedded", manifest_bundle(release_dir)["sha256"])
            assert g.license and g.repo and g.rev
        assert 13 <= api.service(Grammars).loader.load("python") <= 15


@async_test
async def test_install_from_a_local_release(release_dir: Path, grammar_env: Path, tmp_path: Path) -> None:
    cache = private(tmp_path / "cache")
    async with core(syntax(install="never", install_from=str(release_dir), cache_dir=str(cache)),
                    attach=False) as (api, _):
        await api.commands.run(syntax_grammars_install.with_args(names=("python",)))
        [started] = logged(api, GrammarInstallStarted)
        [ended] = logged(api, GrammarInstallEnded)
        assert (started.event.source, started.event.trust) == (str(release_dir), "embedded")
        assert ended.event.failure is None and [i.name for i in ended.event.installed] == ["python"]
        assert ended.event.trust == "embedded"
        assert ended.event.bundle_sha256 == manifest_bundle(release_dir)["sha256"]
        g = status(api, "python")
        assert g.origin is not None and g.origin.source == str(release_dir)
        assert g.library_sha256 == ended.event.installed[0].library_sha256
        assert api.service(Grammars).loader.load("python") >= 13


@async_test
async def test_auto_installs_when_a_load_ends_and_trust_is_embedded(
    release_dir: Path, grammar_env: Path, tmp_path: Path
) -> None:
    cache = private(tmp_path / "cache")
    async with core(syntax(languages=["python"], install="auto", install_from=str(release_dir),
                           cache_dir=str(cache)), attach=False) as (api, _):
        async def ended() -> None:
            while not logged(api, GrammarInstallEnded):
                await asyncio.sleep(0.01)

        await asyncio.wait_for(ended(), 60)
        [started] = logged(api, GrammarInstallStarted)
        assert started.event.reason == "auto" and status(api, "python").installed


@pytest.mark.security
@async_test
async def test_a_tampered_library_is_never_loaded(release_dir: Path, grammar_env: Path, tmp_path: Path) -> None:
    cache = private(tmp_path / "cache")
    async with core(syntax(install="never", install_from=str(release_dir), cache_dir=str(cache)),
                    attach=False) as (api, _):
        await api.commands.run(syntax_grammars_install.with_args(names=("python",)))
        lib = library(api, "python")
        data = bytearray(lib.read_bytes())
        data[len(data) // 2] ^= 0xFF
        lib.write_bytes(bytes(data))
        with pytest.raises(GrammarError) as raised:
            api.service(Grammars).loader.load("python")
        assert raised.value.kind == "integrity"
        assert not status(api, "python").installed


@pytest.mark.security
@async_test
async def test_a_library_swapped_for_a_symlink_is_never_loaded(
    release_dir: Path, grammar_env: Path, tmp_path: Path
) -> None:
    cache = private(tmp_path / "cache")
    async with core(syntax(install="never", install_from=str(release_dir), cache_dir=str(cache)),
                    attach=False) as (api, _):
        await api.commands.run(syntax_grammars_install.with_args(names=("python", "rust")))
        lib, other = library(api, "python"), library(api, "rust")
        lib.unlink()
        lib.symlink_to(other)
        with pytest.raises(GrammarError) as raised:
            api.service(Grammars).loader.load("python")
        assert raised.value.kind == "integrity"


@pytest.mark.security
@async_test
async def test_a_release_rewritten_to_match_its_manifest_is_refused(release_dir: Path, grammar_env: Path, tmp_path: Path) -> None:
    """A release whose bundle and manifest were both rewritten to agree is
    still refused: the digest built into kelpye is the anchor."""
    mirror = private(tmp_path / "mirror")
    bundle = manifest_bundle(release_dir)
    name = bundle["url"].rsplit("/", 1)[-1]
    data = bytearray((release_dir / name).read_bytes())
    data[-1] ^= 0xFF
    (mirror / name).write_bytes(bytes(data))
    manifest = json.loads((release_dir / "parsers.json").read_text())
    manifest["platforms"][platform_key()]["sha256"] = hashlib.sha256(data).hexdigest()
    (mirror / "parsers.json").write_text(json.dumps(manifest))
    cache = private(tmp_path / "cache")
    async with core(syntax(install="never", install_from=str(mirror), cache_dir=str(cache)),
                    attach=False) as (api, _):
        with pytest.raises(GrammarError) as raised:
            await api.commands.run(syntax_grammars_install.with_args(names=("python",)))
        assert raised.value.kind == "integrity"
        assert not status(api, "python").installed


@async_test
async def test_installed_grammars_need_no_network(release_dir: Path, grammar_env: Path, tmp_path: Path) -> None:
    cache = private(tmp_path / "cache")
    async with core(syntax(install="never", install_from=str(release_dir), cache_dir=str(cache)),
                    attach=False) as (api, _):
        await api.commands.run(syntax_grammars_install.with_args(names=("python",)))
    unreachable = "https://127.0.0.1:9/release/"
    async with core(syntax(install="never", install_from=unreachable, cache_dir=str(cache)),
                    attach=False) as (api, _):
        await api.commands.run(syntax_grammars_install.with_args(names=("python",)))
        [ended] = logged(api, GrammarInstallEnded)
        assert ended.event.failure is None and ended.event.bundle_sha256 is None


@async_test
async def test_an_unreachable_source_fails_as_network_and_changes_nothing(
    grammar_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("KELPYE_OFFLINE")  # so the fetch is tried
    cache = private(tmp_path / "cache")
    async with core(syntax(install="never", install_from="https://127.0.0.1:9/release/", cache_dir=str(cache)),
                    attach=False) as (api, _):
        with pytest.raises(GrammarError) as raised:
            await api.commands.run(syntax_grammars_install.with_args(names=("python",)))
        assert raised.value.kind == "network"
        assert [p for p in cache.rglob("*") if p.is_file() and p.name != ".download.lock"] == []


@async_test
async def test_clean_removes_installed_grammars(release_dir: Path, grammar_env: Path, tmp_path: Path) -> None:
    cache = private(tmp_path / "cache")
    async with core(syntax(install="never", install_from=str(release_dir), cache_dir=str(cache)),
                    attach=False) as (api, _):
        await api.commands.run(syntax_grammars_install.with_args(names=("python",)))
        assert await api.commands.run(syntax_grammars_clean) == ("python",)
        with pytest.raises(GrammarError) as raised:
            api.service(Grammars).loader.load("python")
        assert raised.value.kind == "not-installed"
