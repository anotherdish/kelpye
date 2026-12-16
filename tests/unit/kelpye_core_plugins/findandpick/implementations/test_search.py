"""findandpick's search backend with a fake Host: argv, parsing, fallbacks,
process lifetime."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest

from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.hosts.workspace import Workspace
from kelpye_core_plugins.findandpick.implementations.search import (
    GIT_ENV,
    Hit,
    ProgramMissing,
    SearchError,
    SearchOptions,
    check_rg_args,
    clean,
    file_hit,
    files_argv,
    find_files,
    git_argv,
    grep,
    grep_argv,
    parse_rg_json,
    records,
    resolve_root,
)
from tests.unit.fakes.hosts import (
    FakeHost,
    FakeProcess,
    P,
)

ROOT = P("/r")


async def collect(it: AsyncIterator[Hit]) -> list[Hit]:
    return [h async for h in it]


def match(path: Any, line: Any, n: int = 1, subs: list[tuple[int, int]] | None = None) -> bytes:
    return json.dumps({"type": "match", "data": {
        "path": path, "lines": line, "line_number": n, "absolute_offset": 0,
        "submatches": [{"match": {"text": "x"}, "start": s, "end": e} for s, e in subs or []]}}).encode()


# -- rg_args -------------------------------------------------------------------


def test_rg_args_accepts_ordinary_flags() -> None:
    args = ["--smart-case", "-uu", "--glob=!*.min.js", "-tpy", "-tzig", "-g*.zip", "--max-filesize=1M", "-L"]
    assert check_rg_args(args) == tuple(args)


@pytest.mark.security
@pytest.mark.parametrize("arg", [
    "--pre=cat", "--pre", "--pre-glob=*", "--hostname-bin=/bin/sh", "-z", "--search-zip", "-uz", "-iz",
    "-e", "-efoo", "--regexp=x", "-f", "-f/etc/passwd", "--file=/etc/passwd", "--in=/tmp/list", "--in0=x",
    "--files", "--json", "--no-json", "--null", "-0", "-c", "-l", "-q", "--vimgrep", "-p", "--color=always",
    "--replace=x", "-rx", "--path-separator=\\", "--help", "-V", "--type-list", "--generate=man",
])
def test_rg_args_denies_flags_that_run_programs_or_break_parsing(arg: str) -> None:
    with pytest.raises(ValueError):
        check_rg_args([arg])


@pytest.mark.security
@pytest.mark.parametrize("value", [
    "--hidden", ["foo"], ["--"], ["-"], ["--glob", "*.py"], ["-x\n"], ["--a\x1b"], [3],
    ["-u"] * 33, ["--glob=" + "x" * 300],
])
def test_rg_args_shape(value: Any) -> None:
    with pytest.raises(ValueError):
        check_rg_args(value)


# -- argv ----------------------------------------------------------------------


@pytest.mark.security
def test_grep_argv_passes_the_query_as_one_element_and_never_reads_config_or_stdin() -> None:
    argv = grep_argv("-e --pre=sh x", SearchOptions(rg_args=("-S",)))
    assert argv == ["rg", "--no-config", "-S", "--json", "--regexp=-e --pre=sh x", "--", "."]


def test_hidden_and_follow_flags() -> None:
    argv = files_argv(SearchOptions(hidden=True, follow_symlinks=True))
    assert argv == ["rg", "--no-config", "--hidden", "--glob=!.git", "--follow", "--files", "--null", "--", "."]


@pytest.mark.parametrize("query", ["x" * 1025, "a\0b"])
def test_bad_queries_are_rejected(query: str) -> None:
    with pytest.raises(ValueError):
        grep_argv(query, SearchOptions())


@pytest.mark.security
def test_git_argv_disables_fsmonitor_and_uses_nul_separators() -> None:
    argv = git_argv()
    assert argv[0] == "git" and "core.fsmonitor=false" in argv and "-z" in argv
    assert argv.index("core.fsmonitor=false") < argv.index("ls-files")
    assert GIT_ENV["GIT_CONFIG_NOSYSTEM"] == "1" and GIT_ENV["GIT_OPTIONAL_LOCKS"] == "0"


# -- parsing ---------------------------------------------------------------------


def test_rg_json_byte_offsets_become_code_points() -> None:
    line = "é → x\n"
    start = len("é → ".encode())
    hit = parse_rg_json(ROOT, match({"text": "./src/a.py"}, {"text": line}, 3, [(start, start + 1)]))
    assert hit == Hit(P("/r/src/a.py"), "src/a.py", line=2, col=4, text="é → x", matches=((4, 5),))


def test_rg_json_undecodable_path_has_no_location() -> None:
    raw = base64.b64encode(b"bad\xff.txt").decode()
    hit = parse_rg_json(ROOT, match({"bytes": raw}, {"text": "x\r\n"}, 1, [(0, 1)]))
    assert hit is not None and hit.path is None and hit.label == "bad\ufffd.txt" and hit.text == "x"


@pytest.mark.parametrize("record", [
    b'{"type":"begin","data":{"path":{"text":"a"}}}', b"not json", b"[]", b'{"type":"match","data":{}}',
    match({"text": "../etc/passwd"}, {"text": "x"}), match({"text": "/etc/passwd"}, {"text": "x"}),
    match({"text": "a"}, {"text": "x"}, 0),
])
def test_rg_json_ignores_other_and_malformed_records(record: bytes) -> None:
    assert parse_rg_json(ROOT, record) is None


@pytest.mark.security
def test_control_and_bidi_characters_are_replaced_one_for_one() -> None:
    hit = parse_rg_json(ROOT, match({"text": "a\x1b[2J\u202e.py"}, {"text": "\tx\x07y"}, 1, [(1, 2)]))
    assert hit is not None and hit.label == "a\ufffd[2J\ufffd.py" and hit.text == " x\ufffdy"
    assert hit.matches == ((1, 2),)
    assert len(clean("a\0\x7f\x85b")) == 5


def test_long_lines_are_cut_and_their_far_matches_dropped() -> None:
    hit = parse_rg_json(ROOT, match({"text": "a"}, {"text": "x" * 5000}, 1, [(10, 11), (4000, 4001)]))
    assert hit is not None and len(hit.text) == 1000 and hit.matches == ((10, 11),)


def test_file_hit() -> None:
    assert file_hit(ROOT, b"./a/b") == Hit(P("/r/a/b"), "a/b")
    assert file_hit(ROOT, b"a/../../x") is None and file_hit(ROOT, b"") is None


# -- root ------------------------------------------------------------------------


def test_root_prefers_cwd_then_workspace_then_buffer_dir_then_home() -> None:
    home = P("/home/u")
    loc = Location(LOCAL, P("/w/src/a.py"))
    ws = Workspace(Location(LOCAL, P("/w")))
    assert resolve_root(home, directory=loc.path.parent, workspace=ws, cwd="~/p") == P("/home/u/p")
    assert resolve_root(home, directory=loc.path.parent, workspace=ws) == P("/w")
    assert resolve_root(home, directory=loc.path.parent) == P("/w/src")
    assert resolve_root(home) == home
    assert resolve_root(home, cwd="/x/") == P("/x")


@pytest.mark.parametrize("cwd", ["rel", "/a/../b", "/a/./b", "/a//b", "~x", "/a\0"])
def test_bad_cwd_is_rejected(cwd: str) -> None:
    with pytest.raises(ValueError):
        resolve_root(P("/home/u"), cwd=cwd)


# -- processes ---------------------------------------------------------------------


def test_records_split_across_chunks_and_drop_huge_records() -> None:
    big = b"y" * ((1 << 20) + 10)
    host = FakeHost({}, {"p": lambda: FakeProcess([b"a\0b", b"c\0", big, b"\0d"])})

    async def go() -> list[bytes]:
        return [r async for r in records(host, ["p"], cwd=ROOT, sep=b"\0")]

    assert asyncio.run(go()) == [b"a", b"bc", b"d"]
    assert host.processes[0].stdin_closed


def test_failure_raises_with_stderr_after_the_records() -> None:
    host = FakeHost({}, {"p": lambda: FakeProcess([b"a\n"], status=2, stderr_data=b"rg: bad\x1b regex")})
    got: list[bytes] = []

    async def go() -> None:
        async for r in records(host, ["p"], cwd=ROOT, sep=b"\n", ok=(0, 1)):
            got.append(r)

    with pytest.raises(SearchError) as e:
        asyncio.run(go())
    assert got == [b"a"] and e.value.status == 2 and "rg: bad" in e.value.stderr and "\x1b" not in e.value.stderr


@pytest.mark.parametrize("host", [
    FakeHost({}), FakeHost({}, {"p": lambda: FakeProcess(status=127)})])
def test_missing_program(host: FakeHost) -> None:
    async def go() -> None:
        async for _ in records(host, ["p"], cwd=ROOT, sep=b"\n"):
            pass

    with pytest.raises(ProgramMissing):
        asyncio.run(go())


@pytest.mark.security
def test_closing_early_kills_the_process() -> None:
    host = FakeHost({}, {"p": lambda: FakeProcess([b"a\nb\n"], hang=True)})

    async def go() -> None:
        async with contextlib.aclosing(records(host, ["p"], cwd=ROOT, sep=b"\n")) as it:
            async for _ in it:
                break

    asyncio.run(go())
    assert host.processes[0].killed


@pytest.mark.security
def test_cancelling_a_grep_kills_rg() -> None:
    host = FakeHost({"/r": None}, {"rg": lambda: FakeProcess(hang=True)})

    async def go() -> None:
        task = asyncio.create_task(collect(grep(host, ROOT, "x", SearchOptions())))
        while not host.processes:
            await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())
    assert host.processes[0].killed


# -- files ---------------------------------------------------------------------------

TREE = {"/r": None, "/r/.gitignore": b"*.log\n", "/r/a.py": b"x = 1\n", "/r/b.log": b"", "/r/.h": b""}


def test_files_from_rg() -> None:
    host = FakeHost(TREE, {"rg": lambda: FakeProcess([b"./a.py\0sub/n\nl.py\0"])})
    hits = asyncio.run(collect(find_files(host, ROOT, SearchOptions())))
    assert [h.path for h in hits] == [P("/r/a.py"), P("/r/sub/n\nl.py")]
    assert hits[1].label == "sub/n\ufffdl.py"
    assert host.spawned[0][1] == ROOT


def test_files_are_capped_and_rg_is_then_killed() -> None:
    host = FakeHost(TREE, {"rg": lambda: FakeProcess([b"a\0b\0c\0"], hang=True)})
    hits = asyncio.run(collect(find_files(host, ROOT, SearchOptions(max_results=2))))
    assert len(hits) == 2 and host.processes[0].killed


@pytest.mark.security
def test_untrusted_root_without_rg_walks_and_never_runs_git() -> None:
    host = FakeHost(TREE, {"git": lambda: FakeProcess([b"a.py\0"])})
    backends: list[str] = []
    hits = asyncio.run(collect(find_files(host, ROOT, SearchOptions(), report=backends.append)))
    assert [h.label for h in hits] == ["a.py"]
    assert [a[0][0] for a in host.spawned] == ["rg"] and backends == ["rg", "walk"]


def test_trusted_root_without_rg_uses_hardened_git() -> None:
    host = FakeHost(TREE, {"git": lambda: FakeProcess([b"a.py\0.h\0d/c\0"])})
    hits = asyncio.run(collect(find_files(host, ROOT, SearchOptions(trusted=True))))
    assert [h.label for h in hits] == ["a.py", "d/c"]  # hidden filtered
    argv, cwd, env = host.spawned[1]
    assert argv == git_argv() and cwd == ROOT and env == GIT_ENV


def test_git_failure_falls_back_to_the_walker() -> None:
    host = FakeHost(TREE, {"git": lambda: FakeProcess(status=128, stderr_data=b"not a git repository")})
    hits = asyncio.run(collect(find_files(host, ROOT, SearchOptions(trusted=True))))
    assert [h.label for h in hits] == ["a.py"]


def test_bad_root() -> None:
    host = FakeHost({"/r": b"file"})
    with pytest.raises(NotADirectoryError):
        asyncio.run(collect(find_files(host, ROOT, SearchOptions())))


# -- grep ------------------------------------------------------------------------------


def test_grep_from_rg_json_and_no_matches() -> None:
    lines = b'{"type":"begin","data":{}}\n' + match({"text": "a.py"}, {"text": "x = 1\n"}, 1, [(0, 1)]) + b"\n"
    host = FakeHost(TREE, {"rg": lambda: FakeProcess([lines])})
    hits = asyncio.run(collect(grep(host, ROOT, "x", SearchOptions())))
    assert hits == [Hit(P("/r/a.py"), "a.py", line=0, col=0, text="x = 1", matches=((0, 1),))]
    host = FakeHost(TREE, {"rg": lambda: FakeProcess(status=1)})
    assert asyncio.run(collect(grep(host, ROOT, "zzz", SearchOptions()))) == []


def test_empty_query_runs_nothing() -> None:
    host = FakeHost(TREE)
    assert asyncio.run(collect(grep(host, ROOT, "", SearchOptions()))) == []
    assert host.spawned == []


def test_regex_fallback_matches_lines_with_positions() -> None:
    tree = {**TREE, "/r/c.txt": b"one\nfoo foo\n", "/r/bin": b"foo\0", "/r/b.log": b"foo"}
    host = FakeHost(tree)
    hits = asyncio.run(collect(grep(host, ROOT, "fo+", SearchOptions())))
    assert hits == [Hit(P("/r/c.txt"), "c.txt", line=1, col=0, text="foo foo", matches=((0, 3), (4, 7)))]


def test_regex_fallback_honours_case_and_literal_flags() -> None:
    host = FakeHost({"/r": None, "/r/a": b"A.b\naxb\n"})
    smart = asyncio.run(collect(grep(host, ROOT, "a.b", SearchOptions(rg_args=("-S",)))))
    assert [h.line for h in smart] == [0, 1]
    fixed = asyncio.run(collect(grep(host, ROOT, "a.b", SearchOptions(rg_args=("-iF",)))))
    assert [h.line for h in fixed] == [0]
    assert asyncio.run(collect(grep(host, ROOT, "a.b", SearchOptions(rg_args=("-S", "-s"))))) == [
        Hit(P("/r/a"), "a", line=1, col=0, text="axb", matches=((0, 3),))]


@pytest.mark.security
def test_regex_fallback_times_out() -> None:
    host = FakeHost({"/r": None, "/r/a": b"a" * 40 + b"!\n"})
    with pytest.raises(SearchError, match="timed out"):
        asyncio.run(collect(grep(host, ROOT, "(a|aa)+$", SearchOptions(regex_timeout=0.05))))


def test_regex_fallback_bad_pattern() -> None:
    host = FakeHost({"/r": None, "/r/a": b"x"})
    with pytest.raises(SearchError, match="bad pattern"):
        asyncio.run(collect(grep(host, ROOT, "(", SearchOptions())))


def test_regex_fallback_cap() -> None:
    host = FakeHost({"/r": None, "/r/a": b"x\n" * 10, "/r/b": b"x\n"})
    assert len(asyncio.run(collect(grep(host, ROOT, "x", SearchOptions(max_results=3))))) == 3
