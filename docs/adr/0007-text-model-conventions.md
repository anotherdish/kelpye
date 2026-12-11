# Text model: code-point Positions, normalized newlines, multiple cursors in the core

The wish was for text to behave the way Python's `str` does, for files to round-trip exactly, and for multiple cursors to work everywhere. A Position's column counts code points; tree-sitter (bytes), LSP (UTF-16) and Clients convert at their own edges. On load, the encoding and line-ending style are detected and recorded on the Buffer. Inside a Buffer text always uses `\n`, and saving restores the original form. Files that aren't valid UTF-8 or look binary open read-only rather than risk being mangled.

Every View has a Selection Set, and a single cursor is a set of one. Commands act on every Selection by default, since adding multiple cursors later would mean rewriting every editing Command.

`\n` is the only line break. U+2028, U+0085 and a lone `\r` are ordinary characters, so splitting never uses `splitlines()` and the rope's Unicode line-break handling is off. Text storage is a Rust rope (ADR 0008) because each edit promises a cheap immutable snapshot, which a list of lines can't give. A Python list-of-lines version stays as the reference for contract tests.
