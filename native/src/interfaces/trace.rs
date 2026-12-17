//! Native spans: what Rust engines record for the profiler.
//!
//! An engine instruments its work with ordinary `tracing` spans
//! (`tracing::info_span!` or `#[tracing::instrument]`). kelpye's Layer
//! records them only while the Python Profile is recording; otherwise each
//! span costs one relaxed atomic load. Recorded spans are drained by the
//! Python tracer, which turns them into `SpanRecord`s owned by `"core"`
//! under the Python span that called into Rust, and hands them to the same
//! exporters as every other span.
//!
//! Rules for every native span:
//! - Named `native.<engine>.<op>`, e.g. `native.rope.apply`. Spans with
//!   other names (from dependencies) are not recorded, and the `kelpye.`
//!   prefix is never used.
//! - Fields are numbers and flags (`i64`, `u64` up to `i64::MAX`, `f64`,
//!   `bool`), and Labels: a `&str` field (`grammar = name.as_str()`) whose
//!   name is in `LABEL_FIELDS` and whose value `is_label`. Any other field,
//!   including text given with `%` or `?`, is dropped, never truncated, so
//!   Buffer content, paths and secrets stay out of a span. Recording
//!   `failed = true` marks the span failed.
//! - A span is kept only if it descends from an `Anchor`: the Python span
//!   active when Python called in, fetched on entry to an instrumented call
//!   only while recording. A root span with no anchor is dropped, which is
//!   also how nothing is recorded while a secret Prompt suppresses tracing.
//! - Work moved to another thread keeps its place in the tree by carrying
//!   the anchor: `let a = current_anchor();` on the calling thread, then
//!   `in_anchor(a, || ...)` on the worker.

/// The Python span that native spans hang under, by its OpenTelemetry ids.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct Anchor {
    pub trace_id: u128,
    pub span_id: u64,
}

/// The only field names a native span records text under. Each holds a
/// name the engine already validated, never content.
pub const LABEL_FIELDS: &[&str] = &[
    "grammar", // a GrammarName (interfaces/grammar.rs)
];

/// The longest Label, in bytes.
pub const LABEL_MAX_LEN: usize = 48;

/// Whether `s` may be recorded as a Label: `[A-Za-z0-9][A-Za-z0-9._+-]*`,
/// at most `LABEL_MAX_LEN` long. The same rule as Python's
/// `kelpye.interfaces.runtime.trace.Label`: no spaces, slashes, colons or
/// `@`, so no prose, path, URL or address fits.
pub fn is_label(s: &str) -> bool {
    let b = s.as_bytes();
    (1..=LABEL_MAX_LEN).contains(&b.len())
        && b[0].is_ascii_alphanumeric()
        && b.iter()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'.' | b'_' | b'+' | b'-'))
}

/// A recorded field value.
#[derive(Clone, Debug, PartialEq)]
pub enum AttrValue {
    Int(i64),
    Float(f64),
    Bool(bool),
    /// Always `is_label`, under a name in `LABEL_FIELDS`.
    Label(Box<str>),
}

/// One finished native span.
///
/// `id` is unique among native spans while recording; `parent` is another
/// native span's id, or `None` for a span directly under `anchor`.
/// `start_ns` is on the Python monotonic clock (`time.monotonic_ns`), from
/// the `now_ns` given when recording started.
#[derive(Clone, Debug, PartialEq)]
pub struct NativeSpan {
    pub id: u64,
    pub parent: Option<u64>,
    pub anchor: Anchor,
    pub name: &'static str,
    pub start_ns: u64,
    pub duration_ns: u64,
    pub attrs: Vec<(&'static str, AttrValue)>,
    pub failed: bool,
}

/// The anchor in effect on this thread: the one set by the innermost
/// `in_anchor`, or `None` outside any. The Python glue only sets one
/// while recording.
pub fn current_anchor() -> Option<Anchor> {
    crate::implementations::trace::current_anchor()
}

/// Runs `f` with `anchor` in effect on this thread, restoring the previous
/// one afterwards, even if `f` panics. `None` runs `f` with no anchor, so
/// its root spans are dropped.
pub fn in_anchor<R>(anchor: Option<Anchor>, f: impl FnOnce() -> R) -> R {
    crate::implementations::trace::in_anchor(anchor, f)
}
