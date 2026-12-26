# kelpye

An editor in the spirit of Emacs, written in Python. It has a small, headless core. Nearly all of its behaviour is supplied by plugins, which attach to scopes and react to events.

## Language

### Text

**Buffer**:
Text being edited, plus its undo history, its decorations and an optional Location it was loaded from. A read-only Buffer can still be changed by its owner, the code that created it; those changes aren't undo steps.
_Avoid_: document, file (a file is what a Location points to), special buffer, virtual document

**Position**:
A point in a Buffer, given as a line and a column. The column counts code points.
_Avoid_: point (Emacs), byte offset

**Selection**:
A range in a Buffer with an anchor and a head. A cursor is a Selection whose anchor equals its head.
_Avoid_: region, point/mark

**Selection Set**:
The ordered Selections of one View. One of them is the primary Selection.
_Avoid_: cursors, multi-cursor

**Edit Group**:
A set of text edits applied, undone and redone as one unit. A Command run makes at most one Edit Group per Buffer it edits, and nested runs join it.
_Avoid_: transaction, change

**Undo Tree**:
A Buffer's history of Edit Groups. Undoing and then editing starts a new branch, so no history is ever lost.
_Avoid_: undo ring, undo stack

**Undo Step**:
What one undo or redo moves over: an Edit Group, or a run of Edit Groups that one actor made in one View while an Undo Hold lasted, such as a vim insert session.
_Avoid_: open group, amalgamation

**Decoration Layer**:
A named set of decorations over a Buffer, owned by one plugin: styled ranges, Virtual Text, gutter marks and Embeds in rows reserved between lines. They move as the text is edited.
_Avoid_: text properties, overlays, highlights

**Virtual Text**:
Text a Decoration Layer draws inside a View that isn't part of the Buffer, such as an inline diagnostic. It can't be selected, searched or saved.
_Avoid_: inlay, ghost text, overlay string

**Codec**:
The rule for turning a file's bytes into Buffer text and back. It records the file's encoding and line-ending style.
_Avoid_: coding system

### Presentation

**Cell**:
The unit of all geometry: one character cell of a Client's base font.
_Avoid_: terminal cell, pixel, character

**View**:
One Buffer shown with its own Selection Set and scroll position. Several Views can show the same Buffer. Settings at its Scope can hide its mode line, make it unfocusable (a click acts on it without focusing it and keys never go to it, as for a tab bar; a click focuses any other View) or dedicate it to its Buffer (it can't show another and closes with it).
_Avoid_: window, pane, editor

**Layout**:
One Client's arrangement of Views, modelled on a tiling window manager: the main area's tree of Containers whose leaves are Views, the Docks around it, plus any Floating Views drawn over them. Every UI element is a View somewhere in the Layout.
_Avoid_: frame, window tree

**Region**:
Where a tree View sits: the main area (MAIN), freely tiled, or one of the Docks. A Buffer's `ui.region` Setting picks where its new Views open.
_Avoid_: area, zone

**Dock**:
A fixed-size Region beside (LEFT, RIGHT) or under (BOTTOM) the main area, sized by its Setting and holding a flat list of Views, such as Assistant Buffers. It exists while it holds a View and can be hidden.
_Avoid_: sidebar, panel, drawer

**Default terminal**:
The terminal every Client shares for one Workspace (or for home, without one), named by its root and reached by `terminal-default` from any Buffer of that Workspace; run by the user from the default terminal itself while its shell is live, `terminal-default` opens an ordinary terminal at its root instead (an ended one's shell starts again). It stays that Workspace's wherever its shell goes. Going to another Workspace's shows it in the same place, and the one replaced keeps running. It sits in the main area until text is shown there, then gives way to the bottom Dock. Other terminals open in the main area.
_Avoid_: main terminal, terminal panel

**Container**:
A node of the Layout that arranges its children side by side, one above the other, as tabs, or as a stack of titles. A child has a fixed size in cells or a share of the remaining space.
_Avoid_: split, pane group, window

**Floating View**:
A View drawn over the Container tree, anchored to a text position or a screen corner. Popups, overlays and panels are Floating Views showing ordinary Buffers.
_Avoid_: popup, overlay, child frame, tooltip

**Embed**:
Content that isn't Buffer text, drawn by the Client in a rectangle the core assigns: over a whole View, or in rows reserved between lines. Every Embed has a text alternative, and each View showing it has its own instance.
_Avoid_: widget, webview, xwidget, attachment

**Page**:
An Embed of HTML and its assets, with no network access. If its owner allows scripts, it can exchange messages with that owner.
_Avoid_: webview, iframe, panel

**Browser**:
An Embed showing the live web for the user's own browsing, with its own profile. Plugins can't drive it, but can read what it shows (address, title, text, a screenshot), and so can Agent Sessions, a risk the user accepted: the agent sees the user's signed-in pages, and any page's text can try to steer it.
_Avoid_: web view, tab

**Screencast**:
An Embed showing a live picture of something running elsewhere, such as the Agent Browser, which can also take the user's input.
_Avoid_: stream, remote view, mirror

**Pass-through**:
A state the user enters in which keys go to one Embed, not to Keymaps, until an escape key ends it or focus moves to another View.
_Avoid_: mode, edit mode, focus

**Face**:
A named style, such as `keyword` or `selection`. Plugins style text by Face name; what each Face looks like is a Setting, so it can differ by Scope. A Face's colours name Palette keys or hex. Plugins' Faces inherit the core's role Faces (`accent`, `muted` ...) so a Theme restyles them; they don't write hex Faces at Scopes narrower than GLOBAL, since those beat any Theme.
_Avoid_: highlight group, style class, token type

**Palette**:
The `ui.palette` Setting: named colours, such as `base-0` or `blue`, that Faces refer to by key. Read per View and merged key by key, so setting one key keeps the rest.
_Avoid_: colour scheme

**Theme**:
A TOML file of `[palette]` and `[faces.<face>]` tables, applied by the `theme` Plugin as a Preset in the `configured` Layer, so the user's own keys and Faces beat it.
_Avoid_: colorscheme

**Prompt**:
The core's way of asking the user for input, such as a file name or a choice from candidates, optionally several marked candidates and a named action. While a prompt is active, its input is a one-line Buffer shown in a prompt View in the Echo Area, and a plugin draws its candidates. The prompt View takes the View Types set at `prompt`, so with evil it opens in `insert` and has `normal` too.
_Avoid_: minibuffer, input box

**Transient Keymap**:
A temporary keymap that one Client checks before its Scope chain. Commands like incremental search, C-u and reading a single key use it. It ends when a key it doesn't handle arrives, on C-g, when focus moves, or after one use if it is one-shot.
_Avoid_: key capture, overriding map, mode

**Pending Arguments**:
Named values, such as a count or a register, that one command leaves for the next command run from input on the same View. They are kept with any keys typed so far, belong to the actor that left them, and are cleared by C-g, an unbound key, a focus change, a View Type change or input from a different actor.
_Avoid_: prefix argument, numeric argument, operator state

**Echo Area**:
The rows at the bottom of a Client's screen that show the latest message or the active Prompt.
_Avoid_: minibuffer, status bar, message line

**Frame**:
An immutable snapshot of what a Client should display: the screen position and visible styled lines of each View, each Floating View and the Echo Area, and where each Embed goes.
_Avoid_: screen, render (and not Emacs's "frame")

**Client**:
A frontend process or task connected to the core. It receives Frames and sends input.
_Avoid_: UI, frontend instance

**Wire**:
The user-only Unix socket that carries a Client's messages to and from a core in another process, as length-prefixed protobuf. One connection is one Client, one Agent Session or one Visit, chosen by its first message.
_Avoid_: transport (that is a Host's byte stream), RPC, gRPC

**Visit**:
Files opened in an attached Client from outside it, such as `kelpye FILE` in a kelpye terminal: beside that terminal, else in the most recently active Client, placed by `visit.placement`. With wait (`kelpye --wait`, the terminal's `EDITOR`), the opener blocks until each Buffer is finished (`visit-done`) or aborted (`visit-cancel`).
_Avoid_: open request, server-edit, emacsclient

### Scopes and behaviour

**Scope**:
Where configuration and behaviour apply: a View, Buffer or directory, a Buffer Type, Activity or View Type, or global. Each is a value, and two join: `PYTHON & NORMAL` holds where both do, and contributing at `NORMAL | VISUAL` contributes at each. Lookups go from the most specific Scope to the least: the View, its Buffer, the Buffer's directory and each ancestor directory (innermost first, up to the Host's root), the Buffer Type and then its parents, then, on a View's path only, each running Activity (newest first) and the View's View Types, then global. A joined Scope stands where its narrowest member does, before that member alone. A narrower Scope always beats a wider one, whatever the Layer. A declared default belongs to no Scope.
_Avoid_: context, level, locality

**Buffer Type**:
What a Buffer is, such as `python`, `repl` or `prompt`, as a Scope between directory and global. Every Buffer has exactly one; it may have one parent, whose Scope follows it. A Plugin declares one as a value and binds keys, sets Settings and writes Activation Rules for it. File types descend from `text`; types whose content and keys a Plugin owns descend from `special` or `prompt`. The `lang` Plugin registers the language types, such as `python`, `go` and `tsx` (a child of `typescript`), each chosen by file name; a type's name is, by default, the language id its language servers are sent.
_Avoid_: major mode, filetype, buffer kind, mode

**View Type**:
How a View is being used, such as evil's `normal` or the core's `live-input` (keys go to the content, as in a terminal), as a Scope between Activity and global. Types form families, each under one root, and a View is in at most one type of a family and in all its ancestors: entering `insert` leaves `normal`. evil's types and `live-input` share the `input` family, so a View typing into a terminal is out of evil. Between two families, the one entered most recently wins. A View takes the types `ui.initial_view_types` names when it is created, shows another Buffer or its Buffer's type changes; Commands change them from there. Keymaps, Settings, Subscriptions and View decorators work at one; Services, Providers and Extension Config don't.
_Avoid_: key state, evil state, editing mode, minor mode

**Activity**:
Something long-lived the user is doing that isn't tied to one View (a guided walkthrough, stepping through results). A Plugin declares it as a value; while a run of it is live its Scope is on every View's path, so Keymaps, Services, Providers and View decorators at that Scope apply wherever focus is. Only its Plugin begins a run, and what a run provides or creates goes when it ends. Settings aren't set at it.
_Avoid_: mode, sink, minor mode, context, session

**Setting**:
A named, typed value declared by the core or a plugin. Its declaration says where it is read (global, directory, buffer or view), which bounds the Scopes it may be set at. Its effective value is the first in its stack (see Layer), or, for a merged Setting such as `commands.disabled`, the whole stack folded key by key, where a value higher up can add a key or hide one below it.
_Avoid_: variable, option, preference

**Layer**:
Whose choice a Setting value or Keymap is, derived from the owner that wrote it, lowest to highest: `default` (declared defaults, the core's Keymaps), `plugin` (what Plugins and Extensions write; a child owner is in its parent's Layer, except the `user` Plugin's children, which are `plugin`), `configured` (written from the user's choices: Plugin presets such as themes), `workspace` (Directory Config) and `user` (`init.py`). Lookups read one stack: the narrower Scope first, then the higher Layer, then the Plugin enabled last. So `init.py` beats a preset whatever order they wrote in, and a Plugin's value for one Buffer still beats `init.py`'s global one.
_Avoid_: priority, level, precedence class

**Code-only Setting**:
A Setting whose value can only come from Python code, such as a function that draws the mode line. Config files can't set it.

**Directory Config**:
A directory's `.kelpye/settings.toml`: Setting values at that directory's Scope, in the `workspace` Layer, read as untrusted data when a file beneath it is opened or saved, and again when it changes. By default every ancestor's is read, but never a Host root's; `scope.config_files` can limit it to the nearest one. It only adds values: it can't remove a key or element of a merged Setting, so it can't re-enable a Command the user disabled. Only code removes.
_Avoid_: project settings, dir-locals, workspace config

**Workspace Policy**:
A Setting's rule for whether a directory's `.kelpye/settings.toml` may set it: never, only once the directory is trusted (Workspace Trust covers it), or always. Unless declared otherwise, it is "only once trusted". A Setting read only globally is never set by a directory's file.
_Avoid_: dangerous setting, safe setting

**Plugin**:
A unit of trusted Python code that is installed and enabled explicitly. It registers Commands, Settings, Event types and Extension classes. Configuration enables a Plugin by importing its class and passing it to `api.enable`; installed Plugins are listed by name through their entry points without being imported. Its `name` identifies it once enabled and prefixes its Settings. Importing its modules does nothing by itself; everything it registers happens in `activate`, so a Reload can import it again.
_Avoid_: package, module, mode

**Requirement**:
Something a Plugin says it needs on this machine: an npm package, which kelpye installs once the user approves its exact contents, or a program on PATH, which it only checks. Kelpye reconciles them in the background after each load and when a GLOBAL Setting changes. `requirements-list` shows them and `requirements-review` approves or denies.
_Avoid_: dependency (what a Plugin's own package needs), prerequisite

**Preset**:
A Plugin's child owner (`api.preset`) for values the user chose from that Plugin, such as a Theme or a prettyview preset: its Setting values and Keymaps are in the `configured` Layer, so they beat every Plugin's defaults and lose to the user's. Switching presets closes one and makes another.
_Avoid_: profile, variant

**Starter Configuration**:
`kelpye_core_plugins/starter.py`, an `init.py` shipped with kelpye: it enables the bundled Plugins, binds the keys they offer (`bind_keys`, a later Plugin winning a conflict), places the Key Bind Groups those keys are in (`SPC` and `M-SPC` to the leader, `C-h` to help, ...), and merges the Agent Permission rules they offer (`Plugin.agent_permissions`). Language servers stay off: it has one commented line per catalogued server to uncomment. A first run copies it as the user's `init.py`, which the user then owns; it also runs with `--no-init`, and in place of an `init.py` that fails with no earlier load to fall back to. Plugins never bind or permit their offers themselves, so `init.py` says everything that is bound and allowed.
_Avoid_: system init, default plugins, built-in config

**Reload**:
The `config-reload` Command bringing the running Configuration back in line with the files: it imports the installed Plugins' packages and the config directory's modules again and re-runs `init.py`. The new code is loaded before the old is torn down, and if anything fails the previous Configuration is restored. File Buffers, Views and layout survive; what Plugins owned, and Settings or bindings changed at runtime, don't. Changes to kelpye itself or to third-party libraries need a restart. An Agent Session's Reload is checked as the `config-reload` Agent Permission.
_Avoid_: hot reload, restart, refresh

**Init Report**:
The `*init*` Buffer, written at startup and after each Reload: what loaded, which files changed, who asked, any error, WARNING and ERROR notifications raised during the load, leftover objects from the previous load and what still needs a restart. It pops up in a Floating View after each Reload and when startup fails.
_Avoid_: init errors, reload log

**Extension**:
An instance of a class provided by a plugin, attached to one Scope. While attached, it contributes keymaps, event subscriptions, Decoration Layers and Setting values to that Scope. Its configuration is a set of Settings named after it.
_Avoid_: major mode, minor mode, feature

**Service**:
An object that a Plugin or Extension provides at a Scope for other Plugins to call, found by its interface (an abstract class it implements) through the Scope chain. The one closest provider answers; when many should, use Providers.
_Avoid_: export, token, hook, API, service key

**Provider**:
A named source of Answers that an owner adds at a Scope, with one handler per Request type it answers. Every Provider along a Scope path is asked at once, ranked like Setting values; a closer Provider hides a farther one with the same name, `providers.disabled` turns one off, and a labelled owner's, such as an Agent Session's, isn't asked Requests that edit unless `providers.labelled_edits` allows it.
_Avoid_: backend, contributor

**Request**:
A typed question asked of Providers, such as hover text at a Position. Its type has a name and says whether its Answers edit text or files, and whether asking runs something (such as a code action's command), which is never done for an agent; a Buffer Request belongs to one version of its Buffer, and an Answer finished after the Buffer changed is dropped.
_Avoid_: query, method, message

**Answer**:
One Provider's reply to a Request, with that Provider and its rank. A Provider with nothing to say gives none. The asker decides what to do with the Answers: take the best, or show them all.
_Avoid_: result, response

**Miss**:
Why an asked Provider gave no Answer: nothing to say, a timeout, an error, a stale Buffer, or the ask closed first. An asker can report misses, so a silent Provider can be told from a broken one.
_Avoid_: failure, empty answer

**Gap**:
Why a Provider that might answer a Request isn't there to ask, such as a language server that isn't running for this root because the user declined it, with the commands that may help. When an explicit `lang` command finds nothing it asks for Gaps (`ProviderGaps`) and says who was asked, who missed, and every Gap, to the user and to an agent alike.
_Avoid_: error, status

**Workspace Edit**:
Text edits and file creates, renames and deletes across many files, such as a rename's Answer, applied in order by the `lang` Plugin's `WorkspaceEdits` Service. It is refused whole if any operation leaves its root or Host, edits a stale Buffer, or deletes or overwrites a modified one; deletes and overwrites need one yes from the user, never an agent. Files that weren't open are opened, edited and saved; each Buffer gets one Edit Group.
_Avoid_: refactoring, changeset, patch

**Language Client**:
The `lsp` Plugin's connection to one running language server, one per Host, server and root. `lsp.language_servers`, set per Buffer Type, names the servers a Buffer is opened with. The root comes from the Buffer's Effective Workspace, so a file adopted from a project joins the project's client; a file adopted by an open or chosen whose own root markers name an untrusted root outside that Workspace runs at that root instead. The server is a program the user installed; unless its root is trusted the user is asked before it starts. Under an untrusted root its program is looked up skipping `PATH` entries inside the root's Workspace (else the root), but none for a Workspace opened at home or a Host's root, where `PATH` holds the user's own installs; the ask warns when the program still lies inside it. Revoking trust stops the clients beneath the root. What it shows carries the Owner Label `lsp:<server>`, and an edit it sends unasked is applied only after the user confirms it.
_Avoid_: LSP session, server instance, language server (that is the program)

**Feature**:
What the `lsp` Plugin registers each time a Language Client starts running, such as a Provider for hover or a diagnostics Subscription, withdrawn when that run ends. Its Providers are named after the server.
_Avoid_: capability (that is what the server says it supports)

**Diagnostic**:
A problem a Provider reports in a range of a Buffer, with a severity and message, such as a type error. The `lang` Plugin draws every Provider's latest report, mapped through edits since, and lists them in pickers; each names its Provider.
_Avoid_: lint, error, problem, marker

**Owner Label**:
A display name the core draws on everything a sub-owner shows, such as an Agent Session's Views, Embeds, messages and prompts, so it can't pass for the editor's own UI. Sub-owners inherit it. It is provenance, not a limit: a labelled owner can do whatever any other owner can.
_Avoid_: sandbox, guest, untrusted plugin, labelled owner

**Actor**:
Whose behalf code runs on: the innermost sub-owner acting, otherwise the owner whose code is running. The actor is the `source` of Events and Command runs. A Command's function runs as the Plugin that registered it, but its run's actor is whoever asked.
_Avoid_: caller, principal, user (unless it is the `user` Plugin)

**Attachment**:
An Extension attached to a Scope directly by an owner, without an Activation Rule, for as long as that owner needs it, such as a Picker's keys on the prompt View while the picker is open. It ends when closed, when the owner goes away or when the Scope closes.
_Avoid_: manual attach, temporary extension

**Activation Rule**:
A condition that attaches an Extension to a Scope, for example "every buffer whose location matches `*.py`".
_Avoid_: auto-mode-alist, hook

**Command**:
A named action that a user, key or caller can run. Its typed parameters say what input it needs. It is unavailable where it applies only to other Buffer Types, while none of the Activities it is for runs, or where the `commands.disabled` Setting names it: M-x, which-key and agents don't offer it at the View a run would target, and running it there fails, saying why.
_Avoid_: action, function, interactive

**Abstract Command**:
A Command's public declaration, apart from what it does: its name, documentation, arguments and result, as a function without behaviour in its owner's `interfaces/commands.py`. Key Binds and callers name the declaration, so it is what a bind leads to and what finds every bind. Any Plugin may implement it; the user's own implementation runs, else that of the Plugin enabled last. Its Agent Permission rules are its declarer's to offer, never an overriding Plugin's. A plain Command (`@command`) is declared and implemented in one function, is bound the same way, and can't be overridden.
_Avoid_: command interface, command stub, virtual command

**Command Middleware**:
A wrapper around Command runs, for plugins that need to intercept or change what Commands do.
_Avoid_: advice

**Transform Point**:
A named, ordered spot where plugins can change data before the core acts on it, for example formatting text on save.
_Avoid_: before-hook, filter

**Keymap**:
One owner's set of Key Binds, attached to a Scope and either to one Key Bind Group or to the root, in the owner's Layer. A root Keymap can also include a Key Bind Group, whose keys then work as if bound there, after its own. Its default Command handles printable keys and typed text that it doesn't bind. It can also hide keys, which makes them unbound for everything below it in the stack, other owners' bindings included. One at global applies in every View Type, unless a narrower Keymap takes the key first; bind at a View Type to limit a binding to it.
_Avoid_: bindings table

**Key Bind**:
A key sequence that runs a Command, optionally with fixed arguments, or that leads to a Key Bind Group, such as `SPC` → `leader` in evil's normal state. It holds the Command or group itself, never its name; which implementation of a Command runs is decided when the key is pressed. It has no label of its own: displays show the group's label, or the Command's, else the first line of its docstring.

**Key Bind Group**:
A named group of related Key Binds, such as `file` (the keys after `SPC f`). Only the user's config places one: under keys, as often as it likes, or included in a root Keymap. Its bindings belong to the group, not to a path that reaches it: they work wherever it is placed, resolved along the Scopes and Layers the keys were typed in. A group never leads back to itself. key-describe shows the groups a key crossed and where each was placed, and why each other binding of the key lost; key-history shows the same for the last keys typed.
_Avoid_: keyspace, key mount, prefix map, leader map

**Key Offer**:
Keys a Plugin offers (`Plugin.keys`), into a Key Bind Group or the root Keymap of its own Buffer Types, View Types and Activities. `init.py` binds them with `bind_keys`; Plugins bind no keys themselves.

### Finding and picking

**Picker**:
An Extension class that finds Entries for a query and acts on the ones the user picks, such as files, Buffers or commands. findandpick lists every registered Picker, from any Plugin. Its Config, including the keys it adds while open, is a set of Settings named after it.
_Avoid_: finder (that is its search), source, telescope, picker plugin

**Entry**:
One thing a Picker found: a label to show and match, a value, and optionally a Location with a line and column.
_Avoid_: result, item, candidate (a Candidate is what the Prompt shows for it)

**Finder**:
One run of a Picker's search, streaming Entries until it ends or is closed. Closing it stops its work, such as killing `rg`. A live Picker runs its finder again for each query; the others run it once and the Prompt ranks what it found.
_Avoid_: search job, query

**Refine**:
Freezing a picker's current results and filtering them again with a new fuzzy query, without running the finder.
_Avoid_: narrow, filter mode

**Export Buffer**:
A read-only Buffer holding a picker's marked Entries, or all its results, one `path:line:col: text` line each, that the user can step through from any View while it is open: each is a run of the `results` Activity.
_Avoid_: quickfix list, results buffer, location list

### Syntax

**Grammar**:
A tree-sitter parser for one language, such as `python`, named as tree-sitter-language-pack names it. Only the `syntax` Plugin installs Grammars, into a cache from a Grammar Bundle; other Plugins and engines only load them. A Grammar is loaded by name and only if its library still matches the digest recorded when it was installed. Loading never downloads, and with `KELPYE_OFFLINE` set in the environment installing doesn't either.
_Avoid_: parser (that is a running instance), language, language pack

**Grammar Bundle**:
The archive of every Grammar for one platform, published with each tree-sitter-language-pack release next to a manifest naming its digest. Its trust is what vouches for its bytes: `embedded` (a digest built into kelpye, required for installing without asking), else only the manifest's.
_Avoid_: parser bundle, grammar pack

**Syntax Document**:
A Buffer's text parsed with one Grammar, kept in Rust beside the text and following its edits. It reparses only when asked for Captures, moving a long parse to a background thread and showing the previous tree, shifted by the edits, until it lands. A masked Buffer, or one over `syntax.max_file_bytes`, has none.
_Avoid_: syntax tree (that is the parse result inside it), parser, document

**Capture**:
A node a Highlight Query names, such as `@keyword.control.import`. It is drawn with the longest declared Face of its dashed prefixes (`keyword-control-import`, `keyword-control`, `keyword`), or not at all. Where Captures overlap the innermost node wins, then the later pattern. Names are nvim-treesitter's current ones; older names such as `@conditional` are never translated, so they draw nothing and are listed as unknown.
_Avoid_: token, scope, highlight group

**Highlight Query**:
The tree-sitter patterns that make Captures for one Grammar, composed from parts: the shipped one (vendored from tree-sitter-language-pack with current Capture names), then Plugins' contributions, then the user's `queries/<grammar>/highlights.scm`. Each part extends the ones before it unless it replaces them. A part that doesn't compile is left out and reported.
_Avoid_: highlights file, query (alone)

### Configuration and Runtime

**Configuration**:
What decides which code loads and how it behaves: Setting values, Keymaps, enabled Plugins, `init.py` and the config files that hold them. Agent Sessions never change the running Configuration, not even from the Python Shell; config files they edit take effect only through a Reload, checked as the `config-reload` Agent Permission.
_Avoid_: settings layer, preferences

**Runtime**:
Everything a running core does with its Configuration: Buffers, edits and saves, Views, Commands, Services, prompts, Embeds, the Browser, processes on Hosts, Workspace Trust and profiling. Agent Sessions can do everything here that the user can.
_Avoid_: session state, live layer

### Agents

**Agent Session**:
One LLM agent working with kelpye, live or kept, in a directory. One kelpye launched from an Agent Server has a conversation: entries (messages, thoughts, tool calls, plans, Permission asks, notices) and Turns, kept under `$XDG_STATE_HOME/kelpye/sessions/` unless `agent.keep_sessions` is off. One that attached from outside through the MCP Bridge has none, and is gone once it is stopped or disconnects. While live it has an Owner Label, so everything it does or shows is attributed to it, and the Permissions the user let it hold. Stopping ends those for good: resuming keeps the session and its history, under a new label and holding nothing. Its bridges' connections and its process (restarted, or shut down when idle) come and go without ending it. The core owns it, so it survives a Reload. It acts on the user's own Clients through Agent Tools and has none of its own; each Command and Agent Tool it uses is checked against its Agent Permissions, and it never changes the running Configuration. Only the user starts, prompts, cancels or resumes one; an agent may stop only itself. A launched one works where the user started it (`console.start`, as a terminal does); starting in an untrusted Workspace that isn't the Current one asks first, and so does resuming where trust was revoked since. One from outside works in the directory its process was started in, else the Current Workspace. That directory is where its relative paths and its terminal start; it grants nothing.
_Avoid_: thread, agent, bot, chat, conversation (what one may have)

**Agent Server**:
An agent program the user names in `init.py` (`agent.servers`) for kelpye to launch over ACP. Its sessions are labelled with that name, never with what the agent says about itself, and launching it is the approval to attach; `deny` of `agent-attach` still refuses it.
_Avoid_: agent backend, provider

**Assistant Buffer**:
The `*assistant:<server>*` Buffer of one Agent Session with a conversation, drawn by the `assistant` Plugin: a read-only transcript of its entries above an input region for the next prompt, which is sent with the LLM Context of the View you asked from. You type in the input as in a shell; ESC browses the whole Buffer with evil's keys, read-only. `assistant-explain-at-point` asks it about the selection or word at point and places the answer there as an Annotation. Who wrote each entry is drawn as Virtual Text and gutter marks, never as Buffer text. Closing it stops the session, which is kept.
_Avoid_: chat buffer, chat window

**Console**:
A Buffer you type into and browse, of a Buffer Type under `console`: a terminal, the Python Console or an Assistant Buffer. Typing is the `live-input` View Type and browsing evil's `normal`; the `console` Plugin's keys for both apply in every Console, except that a terminal's typed keys go to its program first.
_Avoid_: shell, REPL, comint

**Mention**:
A file or directory named in a message to an Agent Session as `@path`, relative to the directory the session works in, optionally with lines (`@app.py#L10-20`). It is one only if the path exists. The agent gets a link to its absolute path, and its text too when it can't read that from disk: unsaved edits, or a file on another Host.
_Avoid_: attachment, reference, file link

**Queued Message**:
A message sent to an Agent Session while a Turn runs. It waits, with the LLM Context it was asked with, until that Turn ends normally; a Turn stopped any other way holds the queue until the user sends the next one. "Send now" puts one into the running Turn where the agent takes that, else cancels the Turn first. None outlives the session being live, whose Permissions chose its context: what wasn't sent is named in a notice.
_Avoid_: pending prompt, steering message

**Agent Command**:
A `/name` the agent offers, such as `/compact`, sent as a message of its own without an LLM Context. `/clear` is kelpye's: it starts a new Agent Session. Not a Command.
_Avoid_: slash command (in code), skill

**Turn**:
One prompt in an Agent Session and the agent's work answering it, until the agent stops, is cancelled or its process ends. A session runs one at a time; an Agent Tool called during it knows its Turn.
_Avoid_: exchange, request

**Branch**:
One path through a conversation's Turns, from the start to a Turn nothing follows. Going back to an earlier Turn and sending a message starts another; the old one is kept and can be gone forward to. The agent's own session is forked for it where the agent allows that. The files can go along, by their File Checkpoints, or stay.
_Avoid_: fork, checkpoint

**File Checkpoint**:
The files of an Agent Session's directory (its repository, if it lies in one) as a Turn started and as it ended, kept in a Git store of kelpye's own until the session is deleted or `agent.checkpoint_mb` is reached. It holds what Git would not ignore, so not nested repositories, nor untracked files over 2 MiB; the home directory and above have none. Restoring puts back only paths the Turns in between changed: the user's changes since are merged in, or left to review where they overlap.
_Avoid_: snapshot, backup

**Agent Connection**:
One running process of an Agent Server on one Host, shared by that server's live Agent Sessions there and stopped when none uses it or it has been idle for `agent.idle_seconds`.
_Avoid_: agent process, backend

**Launch Token**:
The secret a launched agent's MCP Bridge presents, through its environment, to bind to its Agent Session without the attach prompt. It is replaced for each process started, grants no Agent Permission, and on Linux only binds from a descendant of that process.
_Avoid_: API key, session key

**MCP Bridge**:
`kelpye-core mcp`, the process an agent host starts over stdio to reach the core. It only relays tool lists and calls; it knows no tool by name.
_Avoid_: MCP server, agent client

**Agent Tool**:
A named operation an Agent Session calls with JSON arguments, advertised by the core with a JSON Schema. Any Plugin can add one as an Extension class; each can be turned off with its `enabled` Setting.
_Avoid_: MCP tool, function

**Agent Permission**:
What an Agent Session may use, named by the Command or Agent Tool it guards (and `agent-attach`, for attaching, and `acp-<kind>` for a launched agent's own tools, which is advisory: the agent runs as the user, so deny is no sandbox). The user's `agent.permissions` Setting maps Commands, Agent Tools (`Tool`) and prefixes (`Glob`) to allow, prompt or deny; at prompt the user answers no, once, or for this session, and can revoke a session's grant. A Command an agent runs through another (a dispatcher such as `command-execute` or `:w`) is checked as itself. Not a configuration Scope.
_Avoid_: scope, capability, privilege

**Annotation**:
A Markdown note an agent anchors to code, a file, a directory or a terminal command's output by a Selector, drawn under its Origin's Owner Label and shown in a popup when the cursor reaches it. It follows edits; when its text is gone it goes stale rather than moving somewhere wrong. They belong to the Agent Session, so they outlast its process. They can be hidden, and are when it stops, staying re-showable; follow-ups about them are asked in it, if it has a conversation.
_Avoid_: comment, note, bookmark

**Selector**:
How an Annotation names what it is about: a symbol, a quoted piece of text, a line range, a file, a directory or a terminal command. Symbol and quote selectors are re-resolved as the text changes; an agent's relative paths start in the directory it works in, and must lie in the target View's Client's Current Workspace, in the Workspace the user started its session in, or be open.
_Avoid_: locator, query

**Walkthrough**:
An ordered set of Annotations (steps) the user steps through with an outline beside the code, as a run of the `walkthrough` Activity. One is live at a time; it can be saved to `.kelpye/walkthroughs/` and replayed, where steps that no longer resolve are marked stale.
_Avoid_: tour, guide, presentation

**Event Feed**:
An Agent Session's bounded record of the Events and Command runs since it attached, read from a cursor. When it is full the oldest go, and a reader is told how many it missed. Raw keys are never in it.
_Avoid_: inbox, notifications, event stream

**Agent Log**:
The read-only `*<label>*` Buffer (e.g. `*agent:claude-code#3*`) of one Agent Session's tool calls, arguments and results, and the Agent Permission asks and denials.
_Avoid_: transcript, audit log

**LLM Context**:
The editor state sent to an LLM with one question: Items that Providers of the LLM Context Request contribute along the target View's Scope path. Each is included, linked (title only) or excluded by the asking Agent Session's Permissions, then redacted and fit to a token budget. `llmcontext-show` shows what was sent and why.
_Avoid_: context (alone; that is Scope), prompt context, RAG

**Agent Browser**:
The automated browser an Agent Session drives, with a profile separate from the user's Browser. The user watches it through a Screencast.
_Avoid_: headless browser, bot browser

**Takeover**:
The period in which the user controls the Agent Browser and the agent is paused.
_Avoid_: intervention, manual mode

### Python

**Python Shell**:
The core's one in-process IPython, shared by the user, Plugins and Agent Sessions (through the `agent-repl-*` Agent Permissions). It keeps one namespace, survives a Reload, and runs one Evaluation at a time on the core's event loop.
_Avoid_: REPL, kernel, interpreter

**Evaluation**:
One piece of code the Python Shell runs, numbered as `In [n]`, attributed to its actor, and the Cause of everything it does.
_Avoid_: cell (a Cell is geometry), execution

**Python Console**:
The `*python*` Buffer, a Console: a transcript of every Evaluation, labelled by who ran it, above an editable input region. It gives way to text in the main area as the Default terminal does.
_Avoid_: REPL buffer, notebook, shell buffer

### Events

**Event**:
An immutable record of something that already happened. It carries the Scope path it happened in, its cause and its source.
_Avoid_: hook, signal, message

**Subscription**:
A callback registered for an Event type, owned by a Plugin or Extension. A Subscription made by an Extension receives only Events inside the Extension's Scope.
_Avoid_: listener, handler, hook function

**Cause**:
The Command run or Event that directly led to an Event. Following causes back gives an Event's provenance.
_Avoid_: parent, trigger

**Span**:
A timed piece of work attributed to the owner whose code ran, such as one Command run or one Event delivery. Spans are recorded only while profiling is on, carry names, counts, durations and Span Labels but never content, and link to Events by id.
_Avoid_: trace, timing, measurement

**Span Label**:
The only text a Span records from a Plugin or a Rust engine: a short name such as a theme's or a Grammar's, checked so no prose, path, URL or long token fits. Text that doesn't fit is refused, never shortened.
_Avoid_: tag, string attribute (an Owner Label is something else)

**Profile**:
The Spans recorded between starting and stopping profiling, and the questions asked of them: what cost the most, and which inputs were slowest.
_Avoid_: trace log, benchmark

### Hosts and locations

**Host**:
A machine that kelpye reads files on and runs processes on. It is either the local machine or a remote one.
_Avoid_: server, machine, remote

**Location**:
A Host together with an absolute path on that Host.
_Avoid_: path, filename, URI (a URI is only how a Location is written)

**Workspace**:
A project: a root directory on a Host, found by its markers (`workspace.markers`) or opened explicitly. One found by its markers stops being one when they go; markers are looked for again when a file is opened, on Reload and by the Commands acting on a Buffer's Workspace. A Host's root, or a directory holding the Host's home, is one only when opened explicitly. Not a Scope: its Directory Config sets values at its root directory.
_Avoid_: folder, repo

**Current Workspace**:
The Workspace one Client is working in, chosen by the user: the root of searches started without an explicit directory, and of terminals and Agent Sessions started from a Buffer with no Effective Workspace (else the Host's home), and what bounds the files agents may annotate. The files, live-grep and grep-word pickers can switch between it and the Buffer's Effective Workspace, and start in the latter if the user sets `findandpick.search_start` so. It starts as the Workspace the Client's working directory lies in; while it has none, the first file focused in that Client lying in a Workspace fills it. Otherwise only an explicit choice changes it (selecting a Workspace; opening one, which also runs a file picker there; or taking a Buffer's Effective Workspace): opening files, navigating, Visits and a terminal's `cd` never do. Choosing an untrusted Workspace asks once whether to trust it; "not now" leaves each language server to ask. It grants nothing, so it may be untrusted. Without a Client, the most recently active Client's counts. The default mode line names it beside the focused Buffer's Effective Workspace when the two differ.
_Avoid_: project root, cwd, active workspace

**Effective Workspace**:
The Workspace whose tooling, such as language servers, serves a Buffer, and why: chosen for it, the one it lies in (own), or, for a file lying in none, adopted from the Buffer it was navigated from or the Workspace it was opened from, on the same Host. Providers are found along the Buffer's own directories and then the Effective Workspace's, so a library file reached from a project is answered by the project's language server; so are the few Settings that choose tooling, such as `lsp.language_servers`. New terminals and Agent Sessions start at its root, unless the user sets `console.start` to `current`. The files, live-grep and grep-word pickers can switch to its root, or start there (`findandpick.search_start`). It never decides trust or other Directory Config: those go by where the file lies, and a language server's trust by the root it runs at. Choosing one for a file whose own Workspace is untrusted takes the user's yes, never an agent's, since that tooling then reads the file; a choice outlives trust changes, and an untrusted Workspace's tooling still asks before it runs.
_Avoid_: buffer project, active workspace

**Workspace Trust**:
The user's decision to trust a root directory on a Host and everything beneath it, nested Workspaces included: there the config files may set the Settings whose Workspace Policy requires trust, and language servers start without asking. Runtime state, not Configuration: saved per Host and root in kelpye's state directory, kept across restarts, read at start and on Reload. Never given to a Host's root or a directory holding its home. Changed by `workspace-trust` and `workspace-untrust`, by default for the Buffer's Effective Workspace (an agent's use of `workspace-trust` is checked as that Agent Permission, prompt by default, from a picker too); removing it from a root that an ancestor's trust still covers leaves it trusted. Saved with it, per root, are whether the root is a favorite and when it was last visited, which grant nothing; another kelpye process's changes show after a restart or Reload.

**Transport**:
A way of opening a byte stream to a command on a Host, such as ssh or `docker exec`.
_Avoid_: connection, tunnel

**Tunnel**:
A loopback port on the Client's machine whose connections lead to a TCP port on a Host's loopback interface, carried through the core under a per-connection window.
_Avoid_: port forward, proxy

**Host Protocol**:
The language spoken over a Transport to provide a Host's file and process operations.
_Avoid_: driver, backend

**Helper**:
The small program a Host Protocol sends to a remote Host at connect time and runs there to carry out file and process requests.
_Avoid_: agent, daemon, server
