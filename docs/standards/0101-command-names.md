---
id: 101
state: approved
created: 2026-12-20
---

# KS-101: Command and Agent Tool names

Commands and Agent Tools share one namespace. Users reach commands through
M-x, which-key and key-describe, and agents reach both through
`agent-commands-list` and MCP. A predictable name tells either of them who
owns a command, what it acts on, and what it does, before they read its
documentation.

## Guidance

### Shape

A command name **must** have the shape `[prefix-][object-]verb`: lowercase
words joined by `-`, matching `[a-z0-9][a-z0-9.-]*` (checked by `@command`).

```
buffer-save          core: object buffer, verb save
lang-rename          plugin lang, object implied, verb rename
file-sync-hunk-next  plugin file_sync, object hunk, verb next
```

Bundled Plugins and the core **must** declare their commands in their
`interfaces/commands.py`, in a function named after the command with `-`
replaced by `_` (`lang_rename`, `bufferline__click`).

### Prefix

- A Plugin's commands **must** start with the Plugin's name, with `_`
  replaced by `-` (`file_sync` becomes `file-sync-`). This applies to every
  command the Plugin registers, including sub-features
  (`annotations-walkthrough-next`) and Pickers (`lang-references-pick`).
- Core commands (`builtins` and the `editing` Plugin) **must not** have a
  prefix. They are the shared vocabulary: `buffer-save`, `view-split`,
  `key-describe`.
- A Plugin **may** override another's Abstract Command by implementing its
  declaration (`@implements(buffer_next)`: bufferline's follows tab order).
  The name stays the declarer's. It **must** document the override in its
  interface module. Two declarations **must not** share a name;
  `register_command` raises ValueError.
- A Plugin **may** have one command named only by its prefix, as its main
  entry point (`findandpick`, `assistant`, `repl`, `completion`).

### Object

- The object **should** be singular when the command acts on one thing and
  plural when it acts on a collection: `notification-open`,
  `notifications-show`, `buffer-save`, `buffers-save`.
- A selection of a collection goes in the object: `view-others-close`,
  `bufferline-left-close`.
- The object **may** be omitted when the prefix already names it, or it is
  obvious from context: `lang-rename`, `completion-accept`, `undo`.
- A state's name alone **may** be the command that enters that state
  (`evil-insert`, `terminal-copy-mode`). Commands that toggle or set a state
  **must** say so (`evil-state-set`, `view-zoom-toggle`).

### Verb

Commands **should** use these verbs for these meanings:

| Verb | Meaning | Example |
|---|---|---|
| `describe` | introspect one named thing | `key-describe`, `command-describe` |
| `show` | display state or history read-only | `notifications-show`, `lsp-servers-show` |
| `list` | return data (for agents and scripts) | `notifications-list`, `theme-list` |
| `open` | bring up an existing thing to work with | `file-open`, `notification-open` |
| `new` | create one | `terminal-new`, `assistant-new` |
| `close` | remove a UI surface (popup, view, window, tab) | `view-close`, `completion-close` |
| `kill` | destroy a Buffer | `buffer-kill` |
| `stop` | end a process, session or Activity | `lsp-stop`, `activity-stop` |
| `cancel` | abort an in-flight request or prompt | `prompt-cancel`, `visit-cancel` |
| `goto` | move to a target | `line-goto`, `lang-definition-goto` |
| `next` / `previous` | step through a sequence | `buffer-next`, `lang-diagnostic-previous` |
| `toggle` | flip between two states | `annotations-toggle` |
| `set` | change a value or state | `buffer-type-set`, `evil-state-set` |
| `pick` | choose interactively | `lang-references-pick`, `bufferline-pick` |

They **should not** use synonyms for these meanings (`dismiss`, `abort`,
`end`, `view`). For text, `cut` removes text into a register, since `kill`
means destroying a Buffer: `evil-line-cut`.

Variants of one action that differ only in direction or mode **should** be
one command with an argument, not several commands: `view-move direction`,
`bufferline-move direction`.

### Internal commands

A command that exists only for a binding to run (a click or mouse handler,
a key dispatcher) is internal:

- It **must** be marked `@command(..., internal=True)`, and its name
  **must** have `--` right after its prefix: `bufferline--click`,
  `terminal--input`, `evil--mouse`. `@command` raises ValueError when the
  flag and the `--` disagree.
- Internal commands are left out of M-x, the commands picker, evil's `:`
  completion and `agent-commands-list` (unless `internal` is passed). They
  still run by name under the normal Agent Permissions, and still show in
  key-describe, which-key and `command-describe`.
- A command that a user would reasonably run by name (`prompt-accept`,
  `repl-console-submit`) is **not** internal, even though keys usually run
  it.

### Agent Tools

An Agent Tool's name **must** be `agent-` followed by a command-shaped name:
`agent-<plugin>-[object-]verb`. Tools of the core `agent` Plugin leave the
plugin segment out.

```
agent-terminal-screen-read   plugin terminal, object screen, verb read
agent-llmcontext-get         plugin llmcontext, object implied, verb get
agent-state-get              core
```

Commands **must not** start with `agent-`, so that a name alone tells a
command from a tool (`session-stop`, not `agent-stop`).

### Pickers

A Picker's `name` is also its command's name. findandpick's own Pickers are
`findandpick-<what>`, and another Plugin's are `<plugin>-<what>-pick`. Each
Picker **must** set `short`, the name `findandpick picker=<short>` uses
(`references`); `Picker` validates it.

## Rationale

- **Prefix for Plugins, none for core.** The prefix answers "who owns this
  and where do I configure it?" in M-x, which-key and an agent's permission
  prompt, and lets fuzzy matching narrow to one Plugin. Core commands are
  used everywhere, so they keep short names. This is the Emacs convention
  for packages versus core. The owner is also recorded in
  `CommandSpec.provenance`, so the prefix serves readability and never
  needs parsing.
- **`-` as the separator.** Dots would match setting names
  (`bufferline.filter`) and make the prefix machine-readable, but nearly
  every name already used dashes. Dashes are also quicker to type in M-x,
  and provenance already identifies the owner.
- **Object before verb.** Sorted lists (M-x, which-key, the commands
  picker) then group by what a command acts on: every `buffer-*` command
  sits together. Fuzzy matching still finds `key-describe` from "describe
  key". This gives up Emacs muscle memory (`describe-key`) for consistency.
- **A fixed verb vocabulary.** One word per meaning lets users and LLMs
  guess a name before they look it up, and stops near-duplicates
  (`dismiss`/`close`/`end`) from spreading.
- **`--` plus a flag for internal commands.** `--` is the Lisp convention
  for private names, so a reader can tell from the name alone. The flag
  keeps behavior from depending on parsing a string. The check in
  `@command` keeps the two from drifting apart.
- **Pickers name a `short` explicitly.** Deriving it by stripping
  `findandpick-` broke once other Plugins' Pickers carried their own
  prefix.

## Changelog

- **2026-12-22**: Commands are overridden through their declaration, not by
  registering the same name.
- **2026-12-20**: Initial version. All bundled commands and Agent Tools
  renamed to match.
