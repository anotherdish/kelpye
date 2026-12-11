# Rust data engines under a Python core, with shared types in protobuf

pye must be fast on large files, and the user must be able to drive every part of it from Python. The core therefore stays in Python: every decision (key resolution, Commands, Events, Settings, Layout, Frame building) is Python code that user code can reach and replace. Rust is used only for data engines that make no decisions and whose cost grows with the size of the data. The MVP has one: text storage. Search, position and range mapping, and candidate ranking move to Rust only when profiling shows the need.

Each engine sits behind an interface in `pye.implementations.core.interfaces`, so Plugins can't tell which implementation is loaded, and the interface contract tests apply to every implementation. Calls across the boundary are coarse: one call per edit batch or per search, never one per character. Engines work on immutable text snapshots, so they can release the GIL and run on worker threads while the asyncio loop remains the only writer.

The Rust code is one crate, `native/`, built by Maturin as the `pye._native` module of the `pye` package. Installing from source needs a Rust toolchain.

Structured values that both languages use are defined once, in `proto/pye/v1`, and `buf generate` produces the bindings for both sides. Generated code is checked in, and generation uses local plugins only, so schemas never leave the machine.

Nothing is serialized on a call into Rust. The generated Rust types for text values also derive PyO3's `FromPyObject`, so Rust reads the Python dataclasses of the same names field by field. Those dataclasses in `pye.interfaces` remain what Plugins see, because they validate their invariants and are immutable and hashable. A test compares their fields with the protobuf descriptors so the two can't drift. Protobuf bytes are used only on the Client wire (ADR 0001).

A Rust panic reaches Python as PyO3's `PanicException`, which is a `BaseException` and would skip the error isolation promised for Commands and Event callbacks, taking the core and its unsaved Buffers down. Every function exposed to Python therefore catches panics and raises an ordinary exception, and the crate is never built with `panic = "abort"`.

## Considered options

- **A Rust core that embeds Python** (the Emacs C-and-Lisp shape). Rejected: whatever lives in Rust is out of reach of user code unless deliberately exposed, and every Plugin callback would cross the language boundary on the per-keystroke path.
- **Protobuf bytes across the in-process boundary.** One schema, but an encode and decode on every call, including small hot ones such as mapping a position. Rejected for the direct-read approach above, which keeps the single schema without the cost.
- **Hand-written PyO3 types with no schema.** Rejected: each shape would be written twice with nothing to catch drift.
- **A separate optional native package with a silent Python fallback.** Rejected: a fallback hides performance regressions. The Python reference implementation of each engine stays selectable by an explicit switch, for tests and for patching from `init.py`.

## Consequences

- The build is locked to `native/Cargo.lock`, the module uses Python's stable ABI so one build serves every Python from 3.13 up, and the code generators are pinned to exact versions.
- If profiling shows per-keystroke cost is dominated by Frame building or drawing, that piece moves to Rust (or the Client is rewritten in Rust) under this same rule; the core does not.
