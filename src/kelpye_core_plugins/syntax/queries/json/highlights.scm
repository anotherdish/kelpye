; Vendored from tree-sitter-language-pack 2.2.0 by scripts/vendor_highlight_queries.py, which
; renamed legacy captures and dropped unsupported predicates (provenance.json).
; Edits here are overwritten: add patterns through a user or Plugin query instead.

(pair
  key: (_) @string.special.key)

(string) @string

(number) @number

[
  (null)
  (true)
  (false)
] @constant.builtin

(escape_sequence) @string.escape

(comment) @comment
