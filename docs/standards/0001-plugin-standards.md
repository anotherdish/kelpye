---
id: 1
state: approved
created: 2026-12-20
---

# KS-1: Plugin standards

The kelpye standards (KS) are short, numbered guidance documents for people
writing kelpye Plugins, whether bundled with kelpye or third-party. Each
document covers one topic so that reviews, docs and agents can cite it by
number ("see KS-101").

## Guidance

### Requirement keywords

The keywords "MUST", "MUST NOT", "SHOULD", "SHOULD NOT" and "MAY" are used
as described in [RFC 2119](https://www.rfc-editor.org/rfc/rfc2119).

- Bundled Plugins (`kelpye_core_plugins`) **must** follow every approved
  standard. A deviation **must** be explained where it is made (a comment
  next to the name or binding).
- Third-party Plugins **should** follow them. Users discover all Plugins'
  commands, keys and settings in the same places, so following the
  standards keeps a Plugin consistent with the rest of kelpye.
- A standard is guidance. Where a rule must hold for correctness or
  security, it is enforced by an interface (a type, a validated
  constructor, a registration check), and the standard names that check
  instead of restating it.

### Document format

Each standard is one Markdown file in `docs/standards/`, named
`NNNN-slug.md`, with:

- Front matter: `id`, `state` (`draft`, `approved` or `replaced`) and
  `created`.
- A title `# KS-N: Title` and a short introduction: what it covers and why
  it exists.
- `## Guidance`: the rules, using the requirement keywords, each with an
  example.
- `## Rationale`: why the rules are what they are, including the
  alternatives that were rejected.
- `## Changelog`: dated entries for changes that alter guidance.

A standard **should** be short enough to read in a few minutes. When one
grows past that, split it.

### Numbering

| Range | Topic |
|---|---|
| 1–99 | Meta: these documents themselves |
| 100–199 | Names: commands, Agent Tools, settings, faces |
| 200–299 | Keys and bindings |
| 300–399 | Plugin structure, Extensions, Services |

Numbers are never reused. A replaced standard keeps its number, with
`state: replaced` and a link to the one that replaces it.

### Index

| KS | Title | State |
|---|---|---|
| [1](0001-plugin-standards.md) | Plugin standards | approved |
| [101](0101-command-names.md) | Command and Agent Tool names | approved |

## Rationale

Small numbered documents in the style of Google's [AIPs](https://google.aip.dev)
can be cited, reviewed and replaced one at a time, and they grow without
becoming one large authoring guide that nobody rereads. Treating
standards as guidance, with checks living in code, follows the
codebase's rule that documentation explains and does not constrain.

## Changelog

- **2026-12-20**: Initial version.
