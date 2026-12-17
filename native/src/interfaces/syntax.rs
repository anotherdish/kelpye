//! Syntax Documents (CONTEXT.md): a Buffer's text parsed with one Grammar,
//! kept current as it is edited, and the Captures of the rows on screen.
//!
//! Following edits. A `SyntaxDocument` follows one `SharedText`
//! (interfaces/text.rs), subscribed as an `EditObserver` before `open`
//! returns, from the snapshot `subscribe` returned: `on_apply` only records
//! the batch's `ByteEdit`s. The tree is edited and reparsed lazily, when
//! Captures are next asked for. Dropping the document unsubscribes it.
//!
//! Parsing. `highlights` and `captures_at` first bring the tree up to the
//! latest revision, parsing on the calling thread for at most
//! `Limits::budget` (a zero budget never parses there). A parse that doesn't
//! finish in time carries on on one of the engine's workers; meanwhile
//! Captures come from the last tree, edited with every edit since, so they
//! are positioned on the latest text and `tree_revision` says how far
//! behind the tree is. A call that moves a parse to a worker answers from
//! the tree it had. A document has at most one worker parse in flight;
//! calls meanwhile don't start another. When it lands the engine's
//! `ParseWaker` is told the document's id, even if the text has moved on
//! (the next call schedules again). The engine's workers are a fixed few. A
//! text longer than `Limits::max_bytes` (at most `u32::MAX`, tree-sitter's
//! offsets) is never parsed: the tree is dropped, no edits are recorded and
//! there are no Captures (`TooLarge`) until edits bring it back within the
//! limit. More than `MAX_PENDING_EDITS` edits recorded since the last
//! parse drop the tree too, and the next parse is a full one.
//!
//! Bounds. Rows asked for are clamped to the text and to `MAX_ROWS` after
//! the first; running the query stops at the budget (never under
//! `MIN_QUERY_TIME`, so a zero budget still draws) and at tree-sitter's
//! match limit, answering with the runs found so far (`truncated`).
//!
//! Precedence. `highlights` resolves Captures to runs that don't overlap,
//! each byte taking one Capture: the innermost node's, and among Captures of
//! the same node, the one whose pattern comes last in the query (as in
//! Helix and Neovim: a query lists general patterns first). Only drawn
//! Captures (`HighlightQuery::set_drawn`) take part, so one with no Face,
//! such as `@spell`, never hides one with a Face. A Capture whose name
//! starts with `_` is never drawn.
//!
//! Predicates. Those tree-sitter's query cursor applies (`#eq?`,
//! `#match?`, `#any-of?`, and their `not-` and `any-` forms) are applied. A
//! pattern using any other predicate (`#lua-match?`, `#has-ancestor?`,
//! `#is?`, `#is-not?` ...) is disabled and listed in `disabled_patterns`,
//! so it never matches rather than matching too much; the query's other
//! patterns still apply. `#set!` properties are accepted and ignored.
//! There is no locals tracking, so the `#is-not? local` patterns of shipped
//! queries are disabled too: some variables (parameters, globals) that a
//! locals-aware editor colours apart draw with their general Capture.
//!
//! Threads. Every method may be called from any thread, never blocks for
//! longer than the budget plus the time to read the Captures, and never
//! calls Python. Workers never call Python. A panic while parsing or
//! querying never escapes: the document is `Failed`, has no Captures and
//! parses again after its next edit. tree-sitter's read and progress
//! callbacks are `extern "C"`, where a panic aborts the process, so they
//! catch their own panics and stop the parse.
//!
//! Spans (interfaces/trace.rs), each with the `GrammarName` as the
//! `grammar` Label: `native.syntax.compile` (`patterns`, `disabled`);
//! `native.syntax.parse` (`bytes`, `edits`, `incremental`, `background`,
//! `budget_exceeded`), a background one under the anchor of the call that
//! moved it to a worker; `native.syntax.highlight` (`rows`, `runs`,
//! `stale`, `truncated`). Never text.

use std::ops::Range;
use std::sync::Arc;
use std::time::Duration;

use crate::interfaces::grammar::GrammarName;
use crate::interfaces::text::{Point, SharedText};

/// The most rows one `highlights` call reads.
pub const MAX_ROWS: usize = 1000;

/// The most edits a document records between parses.
pub const MAX_PENDING_EDITS: usize = 10_000;

/// The least time running the query may take, whatever `Limits::budget`.
pub const MIN_QUERY_TIME: Duration = Duration::from_millis(10);

/// The longest `QueryError::message`, in bytes; longer ones are cut at a
/// char boundary.
pub const MAX_MESSAGE_LEN: usize = 200;

/// How much a document may parse, read when it is opened.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Limits {
    /// A text longer than this, in bytes, isn't parsed.
    pub max_bytes: usize,
    /// The longest a parse runs on the calling thread before moving to a
    /// worker.
    pub budget: Duration,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum QueryErrorKind {
    Syntax,
    NodeType,
    Field,
    Capture,
    Predicate,
    Structure,
    Language,
}

/// Why a highlight query didn't compile, at a 0-based `row` and byte
/// `column` of its source. `message` describes the query, never a Buffer,
/// and is at most `MAX_MESSAGE_LEN` long.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct QueryError {
    pub row: usize,
    pub column: usize,
    pub kind: QueryErrorKind,
    pub message: String,
}

impl std::fmt::Display for QueryError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(
            f,
            "{:?} at {}:{}: {}",
            self.kind,
            self.row + 1,
            self.column + 1,
            self.message
        )
    }
}

impl std::error::Error for QueryError {}

/// A pattern that never matches because it uses a predicate this engine
/// doesn't apply. `row` is where the pattern starts in the source.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DisabledPattern {
    pub pattern: usize,
    pub row: usize,
    pub predicate: String,
}

/// A compiled highlight query for one Grammar, shared by every document of
/// that Grammar.
pub trait HighlightQuery: Send + Sync {
    fn grammar(&self) -> &GrammarName;

    /// Every Capture name, by index: what `Run::capture` and
    /// `captures_at` refer to.
    fn capture_names(&self) -> &[String];

    fn disabled_patterns(&self) -> &[DisabledPattern];

    /// The 0-based row of the query's source each pattern starts at, by
    /// pattern index: where a `CaptureAt::pattern` was written.
    fn pattern_rows(&self) -> &[usize];

    /// Which Captures may win a run, by index; replaces the previous set
    /// and applies to every document's next `highlights`. Indices out of
    /// range, and names starting with `_`, are ignored. Until it is called,
    /// every Capture not starting with `_` is drawn.
    fn set_drawn(&self, captures: &[u32]);
}

/// One run of `highlights`: `start..end` in the latest text, non-empty.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Run {
    pub start: Point,
    pub end: Point,
    pub capture: u32,
}

/// `runs` are sorted and don't overlap; each intersects the rows asked
/// for and isn't clipped to them. `revision` is the text revision they are
/// positioned in; `tree_revision` the one the tree was last parsed at
/// (equal when fresh), None when there is no tree. `truncated`: the query
/// stopped at a bound, so later runs are missing.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Highlights {
    pub revision: u64,
    pub tree_revision: Option<u64>,
    pub runs: Vec<Run>,
    pub truncated: bool,
}

/// One Capture at a Point (`captures_at`): the Capture's index, and the
/// index of the pattern that made it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct CaptureAt {
    pub capture: u32,
    pub pattern: u32,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum State {
    /// Nothing asked for Captures yet.
    Unparsed,
    /// The tree is at the latest revision.
    Parsed,
    /// Behind the text: a parse is due or running on a worker.
    Stale,
    TooLarge,
    Failed,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Status {
    pub grammar: GrammarName,
    pub revision: u64,
    pub tree_revision: Option<u64>,
    pub state: State,
    pub len_bytes: usize,
}

/// Told when a worker parse lands. `parsed` runs on the worker: it may
/// only record the id and wake someone; it must not block or call Python.
pub trait ParseWaker: Send + Sync {
    fn parsed(&self, document: u64);
}

pub trait SyntaxDocument: Send + Sync {
    type Query: HighlightQuery;

    /// Unique among this engine's documents.
    fn id(&self) -> u64;

    /// The drawn Captures of the rows `rows` (0-based, end exclusive).
    fn highlights(&self, rows: Range<usize>) -> Highlights;

    /// Every Capture whose node contains the byte at `point` (or ends at
    /// it, at the end of the text), drawn or not, in precedence order: the
    /// one `highlights` draws there, if any, is the last drawn one. Empty
    /// for a Point not in the text.
    fn captures_at(&self, point: Point) -> Vec<CaptureAt>;

    /// Replaces the query, keeping the tree. The query must be for this
    /// document's Grammar, by name and by `Language` (the same loaded
    /// library); otherwise nothing changes and it returns false.
    fn set_query(&self, query: Arc<Self::Query>) -> bool;

    fn query(&self) -> Arc<Self::Query>;

    fn status(&self) -> Status;
}

/// Compiles queries and opens documents; owns the workers and the
/// `ParseWaker` they tell.
pub trait SyntaxEngine: Send + Sync {
    type Query: HighlightQuery;
    type Document: SyntaxDocument<Query = Self::Query>;

    fn compile(
        &self,
        grammar: GrammarName,
        language: tree_sitter::Language,
        source: &str,
    ) -> Result<Arc<Self::Query>, QueryError>;

    /// Follows `text` from now on. Parses nothing yet. Limits can't change:
    /// a document is reopened for new ones.
    fn open<S: SharedText + 'static>(
        &self,
        text: Arc<S>,
        query: Arc<Self::Query>,
        limits: Limits,
    ) -> Self::Document;
}

/// Interface contract tests, with tree-sitter-json's Grammar (a
/// dev-dependency) and the rope (implementations/rope) as the text. An
/// implementation runs them by implementing `Subject` and calling each
/// `pub(crate) fn` from its own `#[test]`.
#[cfg(test)]
pub(crate) mod contract {
    use super::*;
    use crate::implementations::rope::RopeShared;
    use crate::interfaces::text::TextSnapshot;
    use crate::proto;
    use std::sync::Mutex;
    use std::sync::mpsc;

    pub(crate) trait Subject: SyntaxEngine + Sized {
        fn with_waker(waker: Arc<dyn ParseWaker>) -> Self;
    }

    const ROOMY: Limits = Limits {
        max_bytes: 1 << 20,
        budget: Duration::from_secs(5),
    };

    struct Waker(Mutex<mpsc::Sender<u64>>);

    impl ParseWaker for Waker {
        fn parsed(&self, document: u64) {
            let _ = self.0.lock().unwrap().send(document);
        }
    }

    fn engine<S: Subject>() -> (S, mpsc::Receiver<u64>) {
        let (tx, rx) = mpsc::channel();
        (S::with_waker(Arc::new(Waker(Mutex::new(tx)))), rx)
    }

    fn json() -> GrammarName {
        GrammarName::parse("json").unwrap()
    }

    fn compile<S: Subject>(engine: &S, source: &str) -> Arc<S::Query> {
        engine
            .compile(json(), tree_sitter_json::LANGUAGE.into(), source)
            .unwrap()
    }

    const QUERY: &str = r#"
        (string) @string
        (pair key: (string) @property)
        (number) @number
        [(true) (false)] @constant.builtin
        (null) @constant.builtin
        ["{" "}" "[" "]"] @punctuation.bracket
    "#;

    fn edit(sl: u32, sc: u32, el: u32, ec: u32, text: &str) -> proto::TextEdit {
        crate::interfaces::text::contract::edit(sl, sc, el, ec, text)
    }

    fn text_of(text: &RopeShared) -> String {
        let snap = text.snapshot();
        let mut out = String::new();
        while out.len() < snap.len_bytes() {
            out.push_str(snap.chunk_from(out.len()));
        }
        out
    }

    /// (text of the run, capture name) for every run.
    fn named<Q: HighlightQuery>(text: &str, query: &Q, h: &Highlights) -> Vec<(String, String)> {
        let byte = |p: Point| {
            let row_start: usize = text.split_inclusive('\n').take(p.row).map(str::len).sum();
            row_start + p.byte_col
        };
        h.runs
            .iter()
            .map(|r| {
                (
                    text[byte(r.start)..byte(r.end)].to_owned(),
                    query.capture_names()[r.capture as usize].clone(),
                )
            })
            .collect()
    }

    /// After any sequence of edits, a document's runs are those of a
    /// document opened fresh on the same text: incremental parsing never
    /// leaves stale structure behind, across multi-edit batches, multibyte
    /// text and edits that change which rows tokens are on.
    pub(crate) fn edits_reparse_like_a_fresh_parse<S: Subject>() {
        let (engine, _rx) = engine::<S>();
        let query = compile(&engine, QUERY);
        let text = Arc::new(RopeShared::new("{\"a\": 1,\n \"é\": [true, null]}"));
        let doc = engine.open(text.clone(), query.clone(), ROOMY);
        let all = 0..usize::MAX;
        doc.highlights(all.clone());
        let batches: Vec<Vec<proto::TextEdit>> = vec![
            vec![edit(0, 6, 0, 7, "\"one\"")],
            vec![edit(1, 0, 1, 0, "\n"), edit(0, 1, 0, 4, "\"😀\"")],
            vec![edit(2, 7, 2, 11, "false")],
            vec![edit(1, 0, 2, 1, "")],
            vec![edit(0, 0, 0, 0, "["), edit(1, 19, 1, 19, "]")],
        ];
        for batch in batches {
            text.apply(&batch).unwrap();
            let incremental = doc.highlights(all.clone());
            let now = text_of(&text);
            let fresh = engine
                .open(Arc::new(RopeShared::new(&now)), query.clone(), ROOMY)
                .highlights(all.clone());
            assert_eq!(incremental.revision, text.snapshot().revision());
            assert_eq!(incremental.tree_revision, Some(incremental.revision));
            assert_eq!(
                named(&now, &*query, &incremental),
                named(&now, &*query, &fresh),
                "after an edit, on {now:?}"
            );
        }
    }

    /// Runs are positioned in the latest text, sorted, non-overlapping,
    /// and limited to the rows asked for.
    pub(crate) fn runs_cover_the_rows_asked_for<S: Subject>() {
        let (engine, _rx) = engine::<S>();
        let query = compile(&engine, QUERY);
        let src = "{\n\"é\": 1,\n\"b\": \"x\"\n}";
        let doc = engine.open(Arc::new(RopeShared::new(src)), query.clone(), ROOMY);
        let h = doc.highlights(1..2);
        assert_eq!(
            named(src, &*query, &h),
            vec![
                ("\"é\"".to_owned(), "property".to_owned()),
                ("1".to_owned(), "number".to_owned())
            ]
        );
        let all = doc.highlights(0..usize::MAX).runs;
        assert!(all.windows(2).all(|w| w[0].end <= w[1].start), "{all:?}");
        assert!(doc.highlights(10..20).runs.is_empty());
    }

    /// Rows are clamped to the text and to `MAX_ROWS`; nothing panics for
    /// any range.
    #[allow(clippy::reversed_empty_ranges)]
    pub(crate) fn rows_are_bounded<S: Subject>() {
        let (engine, _rx) = engine::<S>();
        let query = compile(&engine, QUERY);
        let src = "[\n".to_owned() + &"1,\n".repeat(MAX_ROWS + 10) + "1]";
        let doc = engine.open(Arc::new(RopeShared::new(&src)), query, ROOMY);
        let h = doc.highlights(0..usize::MAX);
        let last = h.runs.iter().map(|r| r.start.row).max().unwrap();
        assert!(last <= MAX_ROWS, "{last}");
        assert!(doc.highlights(usize::MAX - 1..usize::MAX).runs.is_empty());
        assert!(doc.highlights(5..2).runs.is_empty());
    }

    /// The same node: the later pattern wins. Nested nodes: the inner one
    /// wins. Undrawn Captures never win, and `_` names are never drawn.
    pub(crate) fn precedence<S: Subject>() {
        let (engine, _rx) = engine::<S>();
        let src = "{\"a\": \"b\"}";
        let query = compile(
            &engine,
            "(pair) @pair (string) @first (string) @second (number) @_private",
        );
        let doc = engine.open(Arc::new(RopeShared::new(src)), query.clone(), ROOMY);
        let names = |h: &Highlights| named(src, &*query, h);
        let all = 0..usize::MAX;
        assert_eq!(
            names(&doc.highlights(all.clone())),
            vec![
                ("\"a\"".to_owned(), "second".to_owned()),
                (": ".to_owned(), "pair".to_owned()),
                ("\"b\"".to_owned(), "second".to_owned()),
            ]
        );
        let index = |n: &str| query.capture_names().iter().position(|c| c == n).unwrap() as u32;
        query.set_drawn(&[index("first"), index("_private")]);
        assert_eq!(
            names(&doc.highlights(all.clone())),
            vec![
                ("\"a\"".to_owned(), "first".to_owned()),
                ("\"b\"".to_owned(), "first".to_owned()),
            ]
        );
        let at = doc.captures_at(Point {
            row: 0,
            byte_col: 2,
        });
        let names: Vec<u32> = at.iter().map(|c| c.capture).collect();
        assert_eq!(names, vec![index("pair"), index("first"), index("second")]);
        // Each names its pattern, and that pattern's row in the source.
        let patterns: Vec<u32> = at.iter().map(|c| c.pattern).collect();
        assert_eq!(patterns, vec![0, 1, 2]);
        let lines = compile(&engine, "(pair) @pair\n\n(string) @s");
        assert_eq!(lines.pattern_rows(), &[0, 2]);
        let num = engine.open(Arc::new(RopeShared::new("1")), query.clone(), ROOMY);
        assert!(num.highlights(all).runs.is_empty(), "a _ capture was drawn");
    }

    /// A pattern with a predicate the engine doesn't apply is disabled and
    /// reported; `#match?` and the other patterns still apply.
    pub(crate) fn unknown_predicates_disable_their_pattern<S: Subject>() {
        let (engine, _rx) = engine::<S>();
        let src = "[\"ab\", \"cd\"]";
        let query = compile(
            &engine,
            "((string) @a (#match? @a \"a\"))\n((string) @lua (#lua-match? @lua \"c\"))\n((string) @is (#is-not? local))",
        );
        assert_eq!(
            query.disabled_patterns(),
            &[
                DisabledPattern {
                    pattern: 1,
                    row: 1,
                    predicate: "lua-match?".into()
                },
                DisabledPattern {
                    pattern: 2,
                    row: 2,
                    predicate: "is-not?".into()
                }
            ]
        );
        let doc = engine.open(Arc::new(RopeShared::new(src)), query.clone(), ROOMY);
        assert_eq!(
            named(src, &*query, &doc.highlights(0..1)),
            vec![("\"ab\"".to_owned(), "a".to_owned())]
        );
    }

    /// A query that doesn't compile says where and why, briefly.
    pub(crate) fn query_errors_say_where<S: Subject>() {
        let (engine, _rx) = engine::<S>();
        let lang = || tree_sitter_json::LANGUAGE.into();
        let err = engine
            .compile(json(), lang(), "(string) @s\n(no_such_node) @x")
            .err()
            .unwrap();
        assert_eq!((err.kind, err.row), (QueryErrorKind::NodeType, 1));
        let err = engine.compile(json(), lang(), "(string").err().unwrap();
        assert_eq!(err.kind, QueryErrorKind::Syntax);
        let long = format!("({}) @x", "n".repeat(10_000));
        let err = engine.compile(json(), lang(), &long).err().unwrap();
        assert!(
            err.message.len() <= MAX_MESSAGE_LEN,
            "{}",
            err.message.len()
        );
    }

    /// A zero budget never parses on the calling thread: the first call has
    /// no tree, a worker parses, the waker is told once, and the next call
    /// is fresh. After an edit, the stale tree's runs are shifted onto the
    /// new text until the worker catches up.
    pub(crate) fn budget_moves_parses_to_a_worker<S: Subject>() {
        let (engine, rx) = engine::<S>();
        let query = compile(&engine, QUERY);
        let text = Arc::new(RopeShared::new("[1, 2]"));
        let limits = Limits {
            max_bytes: 1 << 20,
            budget: Duration::ZERO,
        };
        let doc = engine.open(text.clone(), query.clone(), limits);
        let first = doc.highlights(0..1);
        assert_eq!((first.tree_revision, first.runs.len()), (None, 0));
        assert_eq!(rx.recv_timeout(Duration::from_secs(10)), Ok(doc.id()));
        let fresh = doc.highlights(0..1);
        assert_eq!(fresh.tree_revision, Some(0));
        assert_eq!(doc.status().state, State::Parsed);

        text.apply(&[edit(0, 0, 0, 0, "   ")]).unwrap();
        let stale = doc.highlights(0..1);
        assert_eq!((stale.revision, stale.tree_revision), (1, Some(0)));
        let shifted: Vec<usize> = stale.runs.iter().map(|r| r.start.byte_col).collect();
        let before: Vec<usize> = fresh.runs.iter().map(|r| r.start.byte_col + 3).collect();
        assert_eq!(shifted, before);
        assert_eq!(rx.recv_timeout(Duration::from_secs(10)), Ok(doc.id()));
        assert_eq!(doc.highlights(0..1).tree_revision, Some(1));
    }

    /// Over `max_bytes` nothing is parsed or woken; back under, it parses.
    pub(crate) fn max_bytes_stops_parsing<S: Subject>() {
        let (engine, rx) = engine::<S>();
        let query = compile(&engine, QUERY);
        let text = Arc::new(RopeShared::new("[1, 2, 3]"));
        let limits = Limits {
            max_bytes: 8,
            budget: Duration::from_secs(5),
        };
        let doc = engine.open(text.clone(), query, limits);
        let h = doc.highlights(0..1);
        assert_eq!((h.tree_revision, h.runs.len()), (None, 0));
        assert_eq!(doc.status().state, State::TooLarge);
        assert!(rx.recv_timeout(Duration::from_millis(200)).is_err());
        text.apply(&[edit(0, 4, 0, 7, "")]).unwrap();
        assert!(!doc.highlights(0..1).runs.is_empty());
        assert_eq!(doc.status().state, State::Parsed);
    }

    /// `set_query` keeps the tree and refuses another Grammar's query.
    pub(crate) fn set_query_keeps_the_grammar<S: Subject>() {
        let (engine, _rx) = engine::<S>();
        let src = "[1]";
        let doc = engine.open(
            Arc::new(RopeShared::new(src)),
            compile(&engine, QUERY),
            ROOMY,
        );
        let numbers = compile(&engine, "(number) @n");
        assert!(doc.set_query(numbers.clone()));
        assert_eq!(
            named(src, &*numbers, &doc.highlights(0..1)),
            vec![("1".to_owned(), "n".to_owned())]
        );
        let other = engine
            .compile(
                GrammarName::parse("not_json").unwrap(),
                tree_sitter_json::LANGUAGE.into(),
                "(number) @n",
            )
            .unwrap();
        assert!(!doc.set_query(other));
    }

    /// A text whose reads panic: the panic stays inside the engine, the
    /// document is `Failed` with no runs, and the writer carries on.
    struct Exploding {
        inner: RopeShared,
        armed: std::sync::atomic::AtomicBool,
    }

    #[derive(Clone)]
    struct ExplodingSnapshot(crate::implementations::rope::RopeSnapshot, bool);

    impl TextSnapshot for ExplodingSnapshot {
        fn revision(&self) -> u64 {
            self.0.revision()
        }
        fn len_bytes(&self) -> usize {
            self.0.len_bytes()
        }
        fn chunk_from(&self, byte: usize) -> &str {
            assert!(!self.1, "exploding text");
            self.0.chunk_from(byte)
        }
        fn byte_to_position(&self, byte: usize) -> Option<Point> {
            self.0.byte_to_position(byte)
        }
        fn position_to_byte(&self, point: Point) -> Option<usize> {
            self.0.position_to_byte(point)
        }
    }

    impl SharedText for Exploding {
        type Snapshot = ExplodingSnapshot;
        fn snapshot(&self) -> Self::Snapshot {
            ExplodingSnapshot(
                self.inner.snapshot(),
                self.armed.load(std::sync::atomic::Ordering::SeqCst),
            )
        }
        fn subscribe(
            &self,
            observer: std::sync::Weak<dyn crate::interfaces::text::EditObserver>,
        ) -> Self::Snapshot {
            ExplodingSnapshot(self.inner.subscribe(observer), false)
        }
    }

    pub(crate) fn panics_never_escape<S: Subject>() {
        let (engine, _rx) = engine::<S>();
        let text = Arc::new(Exploding {
            inner: RopeShared::new("[1]"),
            armed: true.into(),
        });
        let doc = engine.open(text.clone(), compile(&engine, QUERY), ROOMY);
        let h = doc.highlights(0..1);
        assert!(h.runs.is_empty());
        assert_eq!(doc.status().state, State::Failed);
        text.armed.store(false, std::sync::atomic::Ordering::SeqCst);
        text.inner.apply(&[edit(0, 1, 0, 1, "2, ")]).unwrap();
        assert!(
            !doc.highlights(0..1).runs.is_empty(),
            "no reparse after an edit"
        );
    }

    /// Parses record `native.syntax.parse` and `native.syntax.highlight`
    /// with the Grammar's name as a Label and no text.
    pub(crate) fn spans_carry_the_grammar_and_no_text<S: Subject>() {
        use crate::interfaces::trace::AttrValue;
        let (engine, _rx) = engine::<S>();
        let query = compile(&engine, QUERY);
        let doc = engine.open(Arc::new(RopeShared::new("[\"secret\"]")), query, ROOMY);
        let (_, spans) = crate::implementations::trace::record_anchored(|| doc.highlights(0..1));
        for name in ["native.syntax.parse", "native.syntax.highlight"] {
            let span = spans
                .iter()
                .find(|s| s.name == name)
                .unwrap_or_else(|| panic!("no {name} span"));
            assert!(
                span.attrs
                    .contains(&("grammar", AttrValue::Label("json".into())))
            );
        }
        for span in &spans {
            for (_, value) in &span.attrs {
                assert_ne!(value, &AttrValue::Label("secret".into()));
            }
        }
    }
}
