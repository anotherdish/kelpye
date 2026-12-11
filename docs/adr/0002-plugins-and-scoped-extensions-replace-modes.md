# Plugins and scoped Extensions replace major and minor modes

pye has no modes. A Plugin is loaded once and registers Commands, Settings, Event types and Extension classes. Extension instances, such as `PythonSupport(indent=4)`, are attached to a Scope by Activation Rules. While attached, an instance contributes keymaps, Subscriptions, Decoration Layers and Setting values. A narrower Scope can replace or reconfigure an instance, and detaching it removes everything it contributed.

We chose this over Emacs's major and minor modes because modes mix several unrelated mechanisms, and their order depends on when hooks happen to run. Typed instances attached to a known Scope can be inspected, so "why is this key bound here?" has a direct answer: an instance, at a Scope, attached by a rule.

## Consequences

- Behaviour that is about language, like highlighting and indentation, attaches at buffer Scope. Behaviour about presentation, like a review keymap, attaches at view Scope.
- Workspace config files can only set constructor arguments for registered Extension classes, never code (see ADR 0005).
