# Events report facts: queued, scoped and causally linked

The goal for Events was a record of what happened that people and agents can follow, from an action through everything it set off. Emacs's `before-*` hooks and advice were set aside because they scatter control flow across every subscriber and break that causal chain. Events are typed, immutable notifications published after an action's Edit Group commits, queued in order and drained before the next Frame. Each carries its Scope path, Cause and source, and an Extension hears only Events inside its own Scope. Changing or cancelling an action was kept to Command Middleware and a few named Transform Points, such as transforming text on save.

Event sourcing was considered and set aside. Making the log the source of truth would complicate memory, undo and Client reconnects, when Buffer text already lives in the Undo Tree and other state in ordinary objects.

## Consequences

- A failing subscriber is logged against its Plugin without stopping the others, and one that keeps failing is detached.
- Recent Events stay in a ring buffer for `describe-event-log`, and Causes map onto OpenTelemetry spans.
- Granularity is deliberate: `BufferChanged` fires once per Edit Group, not per keystroke.
