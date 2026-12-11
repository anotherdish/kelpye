# Events report facts: queued, scoped and causally linked; no before-hooks, advice or event sourcing

Every action produces typed, immutable Events in a class hierarchy, published on an in-memory bus. Events are published after the action's Edit Group commits. They're queued in order and drained before the next Frame is built. Events that callbacks emit go onto the same queue, with a depth limit. Each Event carries its Scope path, Cause and source. An Extension's Subscriptions only receive Events inside the Extension's Scope.

Events can't cancel or change actions. Interception happens only through Command Middleware and a few named Transform Points, such as transforming text on save. We rejected `before-*` hooks and Emacs-style advice because they spread control flow across every subscriber and break the causal chain that provenance views rely on.

Events are notifications, not the source of truth. Buffer text lives in the Undo Tree, and other state lives in ordinary objects. Event sourcing was rejected because it would make the event log responsible for state, complicating memory use, undo and Client reconnects.

## Consequences

- If a subscriber raises an exception, it is caught, logged against the owning Plugin, and doesn't stop other subscribers. A subscriber that keeps failing is detached automatically.
- A ring buffer of recent Events backs `describe-event-log`. Causes map onto OpenTelemetry spans.
- Granularity is chosen on purpose. For example, `BufferChanged` fires once per Edit Group, not once per keystroke.
