# Text model: code-point Positions, normalized newlines, multiple cursors in the core

A Position's column counts code points, matching Python's `str`. Tree-sitter (bytes), LSP (UTF-16) and Clients convert at their own edges. When a file loads, a Codec detects the encoding and line-ending style and records both on the Buffer (`Buffer.codec`). Text inside a Buffer always uses `\n`, and saving writes back the original encoding and line endings. Files that aren't valid UTF-8 or look binary open read-only rather than being mangled.

Every View has a Selection Set, and a single cursor is just a Selection Set with one Selection. Commands act on every Selection by default. Adding multiple cursors later would mean rewriting every editing Command, so they're in the core from the start.

Text storage is a rope in Rust behind a core-internal interface (ADR 0008), because `Buffer.text` promises a cheap immutable snapshot on every edit, which a list of lines can't give. A list-of-lines implementation in Python exists only as the reference the contract tests compare against. Whatever stores the text must treat `\n` as the only line break: U+2028, U+0085 and a lone `\r` are ordinary characters, so the Python side splits with `split("\n")`, never `splitlines()`, and a rope library must have its Unicode line-break handling switched off.
