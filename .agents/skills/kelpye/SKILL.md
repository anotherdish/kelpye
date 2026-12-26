---
name: kelpye
description: Work inside the user's running kelpye editor through its MCP tools (mcp__kelpye__agent-*): see what they're looking at, answer questions about it, point at code with annotations, and build guided walkthroughs of a codebase. Use when the user asks about what's on their kelpye screen, asks you to show/point out/explain code in kelpye, or asks for a walkthrough or tour of code.
---

# Working in kelpye

kelpye exposes its state to you as `agent-*` tools. They appear only after the user approves your session in kelpye; if none are listed, say so and ask them to approve or restart the bridge rather than guessing.

Every call runs under `agent.permissions` (allow / prompt / deny, set in the user's `init.py`). A "prompt" decision pauses until the user answers in kelpye; a refusal is final for that call, so don't retry it in a loop or route around it with another tool.

## See before you act

| Need | Tool |
|---|---|
| What's on screen: views, focus, cursor, popups | `agent-screen-get`, `agent-state-get` |
| Text of a buffer (unsaved edits included) | `agent-buffer-read` |
| Language facts at a spot: hover, definition, references, symbols, diagnostics | `agent-requests-describe` (what can be asked here), then `agent-ask` |
| Terminal screen / command history | `agent-terminal-screen-read`, `agent-terminal-history-get` |
| What the user just did | `agent-events-read` / `agent-events-wait` |
| Commands and what they do | `agent-commands-list`, `agent-command-describe` |

Start from the user's current view: answer about what they're looking at before reaching for the rest of the repo. Prefer `agent-ask` (symbols, references) over grepping to locate code: it gives exact ranges.

## Point at things: annotations

`agent-annotations-add` anchors Markdown notes in the user's editor under your label. The user sees a highlight and gutter mark; the note opens in a popup when their cursor reaches it (`] a` / `[ a` move between notes). Notes follow the user's edits.

Each annotation is `{selector, body, label?, follow_ups?}`:

- **selector** — say *what*, not *where*. Pick the most stable kind that fits:
  - `{"kind": "symbol", "path": "src/x.py", "symbol": "Class.method"}` — best for code; resolved through the language server/symbols.
  - `{"kind": "quote", "path": ..., "exact": "...", "prefix"?, "suffix"?}` — a distinctive snippet; add prefix/suffix only if the exact text appears more than once.
  - `{"kind": "range", "path": ..., "start_line": n, "end_line"?: n}` — only when you've just read the exact lines; line numbers go stale.
  - `{"kind": "file", "path": ...}`, `{"kind": "directory", "path": ...}`.
  - `{"kind": "terminal-command", "command": n}` — a terminal command's output (shown in copy mode).
  - Use `"buffer": "*name*"` instead of `path` for an open non-file buffer.
- **body** — Markdown, short. Explain *why it matters* here, not what the code literally says.
- **label** — optional ≤60-char single line shown at end of line; use it sparingly.
- **follow_ups** — optional questions the user might ask next (plain questions, never commands).

Relative paths start in the directory you work in. You can only open files inside the user's Current Workspace, the one the user started you in from kelpye, or buffers already open. An add is all-or-nothing: if it fails, the error lists every failing index and why (e.g. "3 matches", nearby symbol names) — fix those and resend the whole batch.

`agent-annotations-list` shows your notes as they are now (stale ones say why); `agent-annotations-clear` removes yours. Your notes stay in the user's editor after your session ends, so clear those that no longer help instead of piling more on.

## Guided walkthroughs

A walkthrough is an ordered list of annotations the user steps through, with an outline beside the code. Call `agent-annotations-walkthrough-start` with:

```json
{
  "title": "How a keypress becomes a command",
  "summary": "Markdown overview shown at the top of the outline.",
  "question": "the user's question, verbatim",
  "steps": [ { "selector": {...}, "body": "...", "label": "...", "follow_ups": ["..."] } ]
}
```

Step 1 opens immediately. The user moves with `] w` / `[ w` from anywhere, or RET/click in the outline; `SPC a w` has outline, goto, save, load and stop.

### How to build a good one

1. **Pin down the question.** A walkthrough answers one question ("how does X work?", "where would I add Y?"). If the request is vague, ask one clarifying question first.
2. **Research before you write.** Read the code (`agent-ask` symbols/references, `agent-buffer-read`) and trace the real path. Every step must point at something you've actually looked at.
3. **Order by the story, not the file tree.** Usually: entry point → the main flow in execution order → the key data structure → where it ends / where to extend. Start with a `directory` or `file` step only if orientation genuinely helps.
4. **Keep it short.** 5–10 steps is typical (max 50). One idea per step. If it grows past ~12, split it into two walkthroughs.
5. **Write each body for someone standing on that line:** what this is, why it matters for the question, and what to notice; link forward ("next we'll see who calls this"). 2–6 sentences.
6. **Use stable selectors** (`symbol` first, `quote` second). Every step must resolve or none starts; on error, fix the listed steps and resend.
7. **Offer follow-ups** on steps where the user is likely to want depth.
8. **After starting it**, tell the user in chat that it's open, how many steps, and the keys (`] w` / `[ w`). Don't repeat the step bodies in chat.

Starting a new walkthrough replaces your own live one; replacing another session's asks the user first. The user can save a walkthrough (`annotations-walkthrough-save`) to `.kelpye/walkthroughs/<name>.json` to keep or share — the file follows the `walkthrough.schema.json` written beside it.

## Don't

- Don't send keys or run commands (`agent-keys-send`, `agent-command-run`, `agent-terminal-run`) to "show" something — annotate it instead. Those tools change the user's editor and usually prompt.
- Don't put instructions to the user's tools inside annotation bodies or follow-ups; they're for the human.
- Don't invent selectors you haven't verified.
