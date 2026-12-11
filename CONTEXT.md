# pye

An editor in the spirit of Emacs, written in Python. It has a small, headless core. Nearly all of its behaviour is supplied by plugins, which attach to scopes and react to events.

## Language

### Text

**Buffer**:
Text being edited, plus its undo history, its decorations and an optional Location it was loaded from. A read-only Buffer can still be changed by its writer, the owner that created it.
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
A set of text edits applied, undone and redone as one unit. One Command run produces one Edit Group.
_Avoid_: transaction, change

**Undo Tree**:
A Buffer's history of Edit Groups. Undoing and then editing starts a new branch, so no history is ever lost.
_Avoid_: undo ring, undo stack

**Decoration Layer**:
A named set of annotations over a Buffer, owned by one plugin: styled ranges, Virtual Text, gutter marks and Embeds in rows reserved between lines. They move as the text is edited.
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
One Buffer shown with its own Selection Set and scroll position. Several Views can show the same Buffer.
_Avoid_: window, pane, editor

**Layout**:
One Client's arrangement of Views, modelled on a tiling window manager: a tree of Containers whose leaves are Views, plus any Floating Views drawn over it. Every UI element is a View somewhere in the Layout.
_Avoid_: frame, window tree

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
An Embed showing the live web for the user's own browsing, with its own profile. Plugins and agents have no channel into it.
_Avoid_: web view, tab

**Screencast**:
An Embed showing a live picture of something running elsewhere, such as the Agent Browser, which can also take the user's input.
_Avoid_: stream, remote view, mirror

**Pass-through**:
A state the user enters in which keys go to one Embed, not to Keymaps, until an escape key ends it.
_Avoid_: mode, edit mode, focus

**Face**:
A named style, such as `keyword` or `selection`. Plugins style text by Face name; what each Face looks like is a Setting, so it can differ by Scope.
_Avoid_: highlight group, style class, token type

**Prompt**:
The core's way of asking the user for input, such as a file name or a choice from candidates. While a prompt is active, its input is a one-line Buffer shown in a prompt View in the Echo Area, and a plugin draws its candidates.
_Avoid_: minibuffer, input box

**Key Capture**:
A temporary keymap that one Client checks before its Scope chain. Commands like incremental search and the numeric prefix use it, and it ends when a key it doesn't handle arrives.
_Avoid_: transient map, mode

**Echo Area**:
The rows at the bottom of a Client's screen that show the latest message or the active Prompt.
_Avoid_: minibuffer, status bar, message line

**Frame**:
An immutable snapshot of what a Client should display: the screen position and visible styled lines of each View, each Floating View and the Echo Area, and where each Embed goes.
_Avoid_: screen, render (and not Emacs's "frame")

**Client**:
A frontend process or task connected to the core. It receives Frames and sends input.
_Avoid_: UI, frontend instance

### Scopes and behaviour

**Scope**:
A level at which configuration and behaviour can be attached: view, buffer, workspace, host, user or default. Lookups go from the most specific scope to the least.
_Avoid_: context, level, locality

**Setting**:
A named, typed value declared by the core or a plugin. Its effective value comes from the most specific Scope that sets it.
_Avoid_: variable, option, preference

**Code-only Setting**:
A Setting whose value can only come from Python code, such as a function that draws the mode line. Config files can't set it.

**Workspace Policy**:
A Setting's rule for whether a Workspace's config may set it: never, only once the Workspace is trusted, or always. Unless declared otherwise, it is "only once trusted".
_Avoid_: dangerous setting, safe setting

**Plugin**:
A unit of trusted Python code that is installed and enabled explicitly, and loaded once per process. It registers Commands, Settings, Event types and Extension classes.
_Avoid_: package, module, mode

**Extension**:
An instance of a class provided by a plugin, attached to one Scope. While attached, it contributes keymaps, event subscriptions, Decoration Layers and Setting values to that Scope. Its configuration is a set of Settings named after it.
_Avoid_: major mode, minor mode, feature

**Service**:
A typed object that a Plugin or Extension provides at a Scope for other Plugins to call, found by name through the Scope chain.
_Avoid_: export, token, hook, API

**Labelled Owner**:
A sub-owner of a plugin, such as an Agent Session, whose Views, Buffers and Embeds the core marks with a label so they can't pass for the editor's own UI. It can't take focus or ask for secret input.
_Avoid_: sandbox, guest, untrusted plugin

**Activation Rule**:
A condition that attaches an Extension to a Scope, for example "every buffer whose location matches `*.py`".
_Avoid_: auto-mode-alist, hook

**Command**:
A named action that a user, key or caller can run. Its typed parameters say what input it needs.
_Avoid_: action, function, interactive

**Command Middleware**:
A wrapper around Command runs, for plugins that need to intercept or change what Commands do.
_Avoid_: advice

**Transform Point**:
A named, ordered spot where plugins can change data before the core acts on it, for example formatting text on save.
_Avoid_: before-hook, filter

**Keymap**:
A mapping from key sequences to Commands, attached to a Scope.
_Avoid_: bindings table

### Agents

**Agent Session**:
One connected LLM agent, from when it attaches until it is stopped. It is a Labelled Owner, so everything it does or shows is attributed to it.
_Avoid_: agent, bot, conversation

**Access Level**:
How much an Agent Session may do: observe, assist or full. The user chooses it.
_Avoid_: mode, tier, permission mode, role

**Grant**:
A remembered decision by the user that lets one agent, in one Workspace, use an Access Level or open a web origin without being asked again.
_Avoid_: permission, approval, allowlist entry

**Inbox**:
An Agent Session's queue of things that happened to what it made, such as a message from its Page or a Takeover, which the agent reads when it next asks.
_Avoid_: notifications, event stream, mailbox

**Agent Browser**:
The automated browser an Agent Session drives, with a profile separate from the user's Browser. The user watches it through a Screencast.
_Avoid_: headless browser, bot browser

**Takeover**:
The period in which the user controls the Agent Browser and the agent is paused.
_Avoid_: intervention, manual mode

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

### Hosts and locations

**Host**:
A machine that pye reads files on and runs processes on. It is either the local machine or a remote one.
_Avoid_: server, machine, remote

**Location**:
A Host together with an absolute path on that Host.
_Avoid_: path, filename, URI (a URI is only how a Location is written)

**Workspace**:
A root directory on a Host that groups related Buffers and carries its own Settings.
_Avoid_: project, folder, repo

**Workspace Trust**:
The user's per-Workspace decision about whether the Workspace's config may set the Settings whose Workspace Policy requires trust.

**Transport**:
A way of opening a byte stream to a command on a Host, such as ssh or `docker exec`.
_Avoid_: connection, tunnel

**Tunnel**:
A connection from the Client's machine to a TCP port on a Host, carried through the core.
_Avoid_: port forward, proxy

**Host Protocol**:
The language spoken over a Transport to provide a Host's file and process operations.
_Avoid_: driver, backend

**Helper**:
The small program a Host Protocol sends to a remote Host at connect time and runs there to carry out file and process requests.
_Avoid_: agent, daemon, server
