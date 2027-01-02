"""Language Buffer Types: the file types the ``lang`` Plugin registers, each a
child of ``TEXT`` chosen by its file globs (``FILES``).

Config binds keys and sets values at one with ``api.in_scope(PYTHON)``, such as
``lsp.language_servers``. A type's name is the LSP ``languageId`` its
Buffers are sent with unless the server's spec maps it
(``ServerSpec.language_ids``); ``jsx`` and ``tsx`` are children of
``javascript`` and ``typescript``, so what is set at those applies to them
too.

A name another owner registered first is left to it; lang's globs then
choose that owner's type if it is a file type.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from kelpye.interfaces.text.buffer_type import TEXT, BufferType

PYTHON = BufferType("python", "Python", parent=TEXT)
GO = BufferType("go", "Go", parent=TEXT)
RUST = BufferType("rust", "Rust", parent=TEXT)
C = BufferType("c", "C", parent=TEXT)
CPP = BufferType("cpp", "C++", parent=TEXT)
JAVASCRIPT = BufferType("javascript", "JavaScript", parent=TEXT)
JSX = BufferType("jsx", "JSX", parent=JAVASCRIPT)
TYPESCRIPT = BufferType("typescript", "TypeScript", parent=TEXT)
TSX = BufferType("tsx", "TSX", parent=TYPESCRIPT)
JSON = BufferType("json", "JSON", parent=TEXT)
TOML = BufferType("toml", "TOML", parent=TEXT)
YAML = BufferType("yaml", "YAML", parent=TEXT)
MARKDOWN = BufferType("markdown", "Markdown", parent=TEXT)
BASH = BufferType("bash", "Bash", parent=TEXT)
PROTO = BufferType("proto", "Protocol Buffers", parent=TEXT)

FILES: Mapping[BufferType, tuple[str, ...]] = MappingProxyType({
    PYTHON: ("*.py", "*.pyi"),
    GO: ("*.go",),
    RUST: ("*.rs",),
    C: ("*.c", "*.h"),
    CPP: ("*.cc", "*.cpp", "*.cxx", "*.c++", "*.hh", "*.hpp", "*.hxx", "*.h++"),
    JAVASCRIPT: ("*.js", "*.mjs", "*.cjs"),
    JSX: ("*.jsx",),
    TYPESCRIPT: ("*.ts", "*.mts", "*.cts"),
    TSX: ("*.tsx",),
    JSON: ("*.json",),
    TOML: ("*.toml",),
    YAML: ("*.yaml", "*.yml"),
    MARKDOWN: ("*.md", "*.markdown"),
    BASH: ("*.sh", "*.bash"),
    PROTO: ("*.proto",),
})
"""Every language type, parents first, with the file names it is chosen for."""
