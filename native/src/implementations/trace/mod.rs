//! The recorder behind `interfaces::trace`: a `tracing` Layer that keeps
//! finished `native.*` spans in a capped buffer while recording.
//!
//! Driven only by the Python glue (`trace_start`, `trace_stop`,
//! `drain_spans`). When not recording, the Layer's only work per span is
//! one relaxed load of the recording flag.

use std::cell::Cell;
use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, MutexGuard, Once};
use std::time::Instant;

use tracing::field::{Field, Visit};
use tracing::span::{Attributes, Id, Record};
use tracing::subscriber::Interest;
use tracing::{Metadata, Subscriber};
use tracing_subscriber::Layer;
use tracing_subscriber::layer::{Context, SubscriberExt};
use tracing_subscriber::registry::{LookupSpan, Registry};

use crate::interfaces::trace::{Anchor, AttrValue, LABEL_FIELDS, NativeSpan, is_label};

const PREFIX: &str = "native.";

/// Read on every enabled check; the only cost of a span while off.
static RECORDING: AtomicBool = AtomicBool::new(false);
static STATE: Mutex<State> = Mutex::new(State {
    generation: 0,
    base_ns: 0,
    started: None,
    max_spans: 0,
    next_id: 1,
    finished: VecDeque::new(),
});

thread_local! {
    static ANCHOR: Cell<Option<Anchor>> = const { Cell::new(None) };
}

struct State {
    /// Bumped by `start`, so spans opened before it aren't kept.
    generation: u64,
    base_ns: u64,
    started: Option<Instant>,
    max_spans: usize,
    next_id: u64,
    finished: VecDeque<NativeSpan>,
}

impl State {
    fn now_ns(&self) -> u64 {
        let elapsed = self.started.map_or(0, |s| s.elapsed().as_nanos());
        self.base_ns
            .saturating_add(u64::try_from(elapsed).unwrap_or(u64::MAX))
    }
}

/// The recorder's lock. Never held while calling out, so poisoning can only
/// come from a bug here; the state stays usable either way.
fn state() -> MutexGuard<'static, State> {
    STATE.lock().unwrap_or_else(|e| e.into_inner())
}

/// Installs `NativeLayer` as the process's global `tracing` subscriber.
/// Called once when `kelpye._native` is imported; later calls do nothing.
pub fn install() {
    static ONCE: Once = Once::new();
    ONCE.call_once(|| {
        // Fails only if the host process already set one; then nothing is
        // recorded, which is the safe outcome.
        let _ = tracing::subscriber::set_global_default(Registry::default().with(NativeLayer));
    });
}

/// Clears what was recorded and starts recording. At most `max_spans`
/// finished spans are kept; past that the oldest are dropped. `now_ns` is
/// the Python monotonic clock now, so `NativeSpan::start_ns` is on it.
/// Starting while recording starts over with the new arguments.
pub fn start(now_ns: u64, max_spans: usize) {
    let mut st = state();
    st.generation += 1;
    st.base_ns = now_ns;
    st.started = Some(Instant::now());
    st.max_spans = max_spans;
    st.next_id = 1;
    st.finished = VecDeque::new();
    RECORDING.store(true, Ordering::Release);
}

/// Stops recording. What was recorded stays drainable.
pub fn stop() {
    let _st = state();
    RECORDING.store(false, Ordering::Release);
}

pub fn recording() -> bool {
    RECORDING.load(Ordering::Relaxed)
}

/// Takes every span recorded so far, in the order they finished.
pub fn drain() -> Vec<NativeSpan> {
    state().finished.drain(..).collect()
}

pub fn current_anchor() -> Option<Anchor> {
    ANCHOR.with(Cell::get)
}

pub fn in_anchor<R>(anchor: Option<Anchor>, f: impl FnOnce() -> R) -> R {
    struct Restore(Option<Anchor>);
    impl Drop for Restore {
        fn drop(&mut self) {
            ANCHOR.with(|a| a.set(self.0));
        }
    }
    let _restore = Restore(ANCHOR.with(|a| a.replace(anchor)));
    f()
}

/// What the Layer keeps on an open, recorded span.
struct Open {
    id: u64,
    parent: Option<u64>,
    anchor: Anchor,
    generation: u64,
    start_ns: u64,
    attrs: Vec<(&'static str, AttrValue)>,
    failed: bool,
}

impl Visit for Open {
    fn record_i64(&mut self, field: &Field, value: i64) {
        self.set(field.name(), AttrValue::Int(value));
    }

    fn record_u64(&mut self, field: &Field, value: u64) {
        if let Ok(value) = i64::try_from(value) {
            self.set(field.name(), AttrValue::Int(value));
        }
    }

    fn record_f64(&mut self, field: &Field, value: f64) {
        self.set(field.name(), AttrValue::Float(value));
    }

    fn record_bool(&mut self, field: &Field, value: bool) {
        if field.name() == "failed" {
            self.failed = value;
        } else {
            self.set(field.name(), AttrValue::Bool(value));
        }
    }

    /// A Label, only under a name in `LABEL_FIELDS`; other text is dropped.
    fn record_str(&mut self, field: &Field, value: &str) {
        if LABEL_FIELDS.contains(&field.name()) && is_label(value) {
            self.set(field.name(), AttrValue::Label(value.into()));
        }
    }

    /// `%` and `?` values and anything else: never recorded.
    fn record_debug(&mut self, _field: &Field, _value: &dyn std::fmt::Debug) {}
}

impl Open {
    fn set(&mut self, key: &'static str, value: AttrValue) {
        match self.attrs.iter_mut().find(|(k, _)| *k == key) {
            Some(slot) => slot.1 = value,
            None => self.attrs.push((key, value)),
        }
    }
}

pub struct NativeLayer;

impl<S> Layer<S> for NativeLayer
where
    S: Subscriber + for<'a> LookupSpan<'a>,
{
    fn register_callsite(&self, metadata: &'static Metadata<'static>) -> Interest {
        if metadata.is_span() && metadata.name().starts_with(PREFIX) {
            Interest::sometimes()
        } else {
            Interest::never()
        }
    }

    fn enabled(&self, metadata: &Metadata<'_>, _ctx: Context<'_, S>) -> bool {
        RECORDING.load(Ordering::Relaxed) && metadata.name().starts_with(PREFIX)
    }

    fn on_new_span(&self, attrs: &Attributes<'_>, id: &Id, ctx: Context<'_, S>) {
        let Some(span) = ctx.span(id) else { return };
        let recorded_parent = span.scope().skip(1).find_map(|s| {
            s.extensions()
                .get::<Open>()
                .map(|p| (p.id, p.anchor, p.generation))
        });
        let (parent, anchor) = match recorded_parent {
            Some((pid, anchor, _)) => (Some(pid), anchor),
            None => match current_anchor() {
                Some(anchor) => (None, anchor),
                None => return,
            },
        };
        let (native_id, generation, start_ns) = {
            let mut st = state();
            if !RECORDING.load(Ordering::Relaxed) {
                return;
            }
            if matches!(recorded_parent, Some((_, _, g)) if g != st.generation) {
                return;
            }
            let native_id = st.next_id;
            st.next_id += 1;
            (native_id, st.generation, st.now_ns())
        };
        let mut open = Open {
            id: native_id,
            parent,
            anchor,
            generation,
            start_ns,
            attrs: Vec::new(),
            failed: false,
        };
        attrs.record(&mut open);
        span.extensions_mut().insert(open);
    }

    fn on_record(&self, id: &Id, values: &Record<'_>, ctx: Context<'_, S>) {
        if let Some(span) = ctx.span(id)
            && let Some(open) = span.extensions_mut().get_mut::<Open>()
        {
            values.record(open);
        }
    }

    fn on_close(&self, id: Id, ctx: Context<'_, S>) {
        let Some(span) = ctx.span(&id) else { return };
        let Some(open) = span.extensions_mut().remove::<Open>() else {
            return;
        };
        let mut st = state();
        if !RECORDING.load(Ordering::Relaxed) || open.generation != st.generation {
            return;
        }
        let end_ns = st.now_ns();
        if st.max_spans == 0 {
            return;
        }
        if st.finished.len() >= st.max_spans {
            st.finished.pop_front();
        }
        st.finished.push_back(NativeSpan {
            id: open.id,
            parent: open.parent,
            anchor: open.anchor,
            name: span.metadata().name(),
            start_ns: open.start_ns,
            duration_ns: end_ns.saturating_sub(open.start_ns),
            attrs: open.attrs,
            failed: open.failed,
        });
    }
}

/// The recorder is process-wide, so tests that record take turns.
#[cfg(test)]
pub(crate) static SERIAL: Mutex<()> = Mutex::new(());

/// For tests: runs `f` under an anchor while recording, and returns what
/// it recorded.
#[cfg(test)]
pub(crate) fn record_anchored<R>(f: impl FnOnce() -> R) -> (R, Vec<NativeSpan>) {
    let _turn = SERIAL.lock().unwrap_or_else(|e| e.into_inner());
    install();
    start(1_000, 100);
    let anchor = Anchor {
        trace_id: 7,
        span_id: 9,
    };
    let out = in_anchor(Some(anchor), f);
    stop();
    (out, drain())
}

/// Contract of `interfaces::trace`, driven through the recorder.
#[cfg(test)]
mod tests {
    use super::{SERIAL, drain, install, record_anchored, start, stop};
    use crate::interfaces::trace::{
        Anchor, AttrValue, LABEL_MAX_LEN, current_anchor, in_anchor, is_label,
    };

    const A: Anchor = Anchor {
        trace_id: 7,
        span_id: 9,
    };

    fn recording<R>(f: impl FnOnce() -> R) -> R {
        let _turn = SERIAL.lock().unwrap_or_else(|e| e.into_inner());
        install();
        start(1_000, 100);
        let out = f();
        stop();
        out
    }

    #[test]
    fn labels_are_short_names() {
        for good in [
            "python",
            "c_sharp",
            "Modus-Vivendi",
            "v1.2+rc",
            &"a".repeat(LABEL_MAX_LEN),
        ] {
            assert!(is_label(good), "{good:?} was refused");
        }
        for bad in [
            "",
            "-x",
            ".hidden",
            "two words",
            "a/b",
            "https:x",
            "me@host",
            "line\n",
            "é",
            &"a".repeat(LABEL_MAX_LEN + 1),
        ] {
            assert!(!is_label(bad), "{bad:?} was accepted");
        }
    }

    #[test]
    fn text_is_recorded_only_as_a_label_under_a_label_field() {
        let buffer_text = String::from("hunter2");
        let long = "a".repeat(LABEL_MAX_LEN + 1);
        let ((), spans) = record_anchored(|| {
            drop(tracing::info_span!("native.test.ok", grammar = "python").entered());
            drop(tracing::info_span!("native.test.long", grammar = long.as_str()).entered());
            drop(tracing::info_span!("native.test.charset", grammar = "../x y").entered());
            // A word of Buffer text under a field that isn't a label field.
            drop(tracing::info_span!("native.test.content", text = buffer_text.as_str()).entered());
            drop(tracing::info_span!("native.test.display", grammar = %"python").entered());
            drop(tracing::info_span!("native.test.debug", grammar = ?"python").entered());
        });
        let attrs: Vec<_> = spans.iter().map(|s| (s.name, s.attrs.clone())).collect();
        assert_eq!(
            attrs,
            vec![
                (
                    "native.test.ok",
                    vec![("grammar", AttrValue::Label("python".into()))]
                ),
                ("native.test.long", vec![]),
                ("native.test.charset", vec![]),
                ("native.test.content", vec![]),
                ("native.test.display", vec![]),
                ("native.test.debug", vec![]),
            ]
        );
    }

    #[test]
    fn anchored_spans_are_recorded_with_parents_and_numeric_attrs() {
        let spans = recording(|| {
            in_anchor(Some(A), || {
                let outer = tracing::info_span!(
                    "native.test.outer",
                    edits = 3u64,
                    big = true,
                    text = "secret"
                );
                let _o = outer.enter();
                let _i = tracing::info_span!("native.test.inner", ratio = 0.5).entered();
                let _ignored = tracing::info_span!("dependency.span").entered();
            });
            drain()
        });
        let [inner, outer] = &spans[..] else {
            panic!("expected 2 spans, got {spans:?}")
        };
        assert_eq!(
            (outer.name, outer.parent, outer.anchor),
            ("native.test.outer", None, A)
        );
        assert_eq!(
            (inner.name, inner.parent, inner.anchor),
            ("native.test.inner", Some(outer.id), A)
        );
        assert_eq!(
            outer.attrs,
            vec![("edits", AttrValue::Int(3)), ("big", AttrValue::Bool(true))]
        );
        assert!(outer.start_ns >= 1_000 && !outer.failed);
    }

    #[test]
    fn root_spans_without_an_anchor_are_dropped() {
        let spans = recording(|| {
            let _s = tracing::info_span!("native.test.orphan").entered();
            drop(_s);
            drain()
        });
        assert!(spans.is_empty());
    }

    #[test]
    fn a_worker_carries_the_anchor() {
        let spans = recording(|| {
            in_anchor(Some(A), || {
                let carried = current_anchor();
                std::thread::spawn(move || {
                    in_anchor(carried, || {
                        drop(tracing::info_span!("native.test.work").entered())
                    })
                })
                .join()
                .unwrap();
            });
            drain()
        });
        let [work] = &spans[..] else {
            panic!("expected 1 span, got {spans:?}")
        };
        assert_eq!(
            (work.name, work.anchor, work.parent),
            ("native.test.work", A, None)
        );
    }

    #[test]
    fn nothing_is_recorded_when_not_recording() {
        let _turn = SERIAL.lock().unwrap_or_else(|e| e.into_inner());
        install();
        start(0, 100);
        stop();
        in_anchor(Some(A), || {
            drop(tracing::info_span!("native.test.off").entered())
        });
        assert!(drain().is_empty());
        assert_eq!(current_anchor(), None);
    }

    #[test]
    fn a_failed_span_is_marked() {
        let spans = recording(|| {
            in_anchor(Some(A), || {
                let s = tracing::info_span!("native.test.fails", failed = tracing::field::Empty)
                    .entered();
                s.record("failed", true);
            });
            drain()
        });
        assert!(spans[0].failed);
        assert!(
            spans[0].attrs.is_empty(),
            "failed is a flag of the span, not an attr"
        );
    }
}
