; Vendored from tree-sitter-language-pack 2.2.0 by scripts/vendor_highlight_queries.py, which
; renamed legacy captures and dropped unsupported predicates (provenance.json).
; Edits here are overwritten: add patterns through a user or Plugin query instead.

;From nvim-treesitter/nvim-treesitter
(atx_heading
  (inline) @markup.heading)

(setext_heading
  (paragraph) @markup.heading)

[
  (atx_h1_marker)
  (atx_h2_marker)
  (atx_h3_marker)
  (atx_h4_marker)
  (atx_h5_marker)
  (atx_h6_marker)
  (setext_h1_underline)
  (setext_h2_underline)
] @punctuation.special

[
  (link_title)
  (indented_code_block)
  (fenced_code_block)
] @markup.raw

(fenced_code_block_delimiter) @punctuation.delimiter

(code_fence_content) @none

(link_destination) @markup.link.url

(link_label) @markup.link

[
  (list_marker_plus)
  (list_marker_minus)
  (list_marker_star)
  (list_marker_dot)
  (list_marker_parenthesis)
  (thematic_break)
] @punctuation.special

[
  (block_continuation)
  (block_quote_marker)
] @punctuation.special

(backslash_escape) @string.escape
