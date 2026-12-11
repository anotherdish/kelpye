# Rust data engines under a Python core, with shared types in protobuf

Two goals pulled against each other: speed on large files, and the user being able to drive and replace every part of the editor from Python. The resolution was to keep every decision in Python (key resolution, Commands, Events, Settings, Layout, Frame building) and use Rust only for data engines that make no decisions and whose cost grows with the data. Text storage is the first. Search, position mapping and candidate ranking follow only when profiling shows the need.

Each engine sits behind a core-internal interface, so Plugins can't tell which implementation is loaded and the same contract tests cover both. Calls are coarse, per edit batch or search and never per character, and engines work on immutable snapshots so they can release the GIL while the asyncio loop stays the only writer. The Rust code is one crate, built by Maturin into the `pye` package.

Shared values are defined once in protobuf, generated for both languages with local plugins only, and checked in. Rust reads the Python dataclasses of the same name field by field, so nothing is serialized on an in-process call; protobuf bytes appear only on the Client wire. The dataclasses stay what Plugins see, and a test keeps their fields in step with the schema.

A Rust panic reaches Python as a `BaseException`, which would skip the error isolation around Commands and Event callbacks and take unsaved Buffers down with the core. Exposed functions catch panics and raise ordinary exceptions instead, and the crate never aborts on panic.

## Considered options

- **A Rust core embedding Python**, as Emacs embeds Lisp in C: anything in Rust would be out of the user's reach unless deliberately exposed, and every Plugin callback would cross languages on each keystroke.
- **Protobuf bytes across the in-process boundary**: one schema, but an encode and decode on every call, including tiny hot ones.
- **Hand-written PyO3 types**: every shape written twice, with nothing to catch drift.
- **An optional native package with a silent Python fallback**: it would hide performance regressions. The Python reference engine stays available behind an explicit switch, for tests and for `init.py`.

## Consequences

- Building from source needs a Rust toolchain. Builds use the lockfile and Python's stable ABI, so one build serves 3.13 and up, and code generators are pinned.
- If profiling shows Frame building or drawing dominates per-keystroke cost, that piece moves to Rust under the same rule. The core does not.
