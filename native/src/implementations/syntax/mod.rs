//! The tree-sitter engine behind `interfaces::syntax`.
//!
//! A document's tree lives behind one lock with everything needed to bring
//! it up to the latest text: the edits recorded by its `EditObserver` are
//! drained into it (`Tree::edit`) at the start of every call. A parse that
//! passes the budget on the calling thread is resumed, not restarted, on a
//! worker: tree-sitter keeps a halted parse in its `Parser`, which moves to
//! the worker with the same snapshot. Edits made while the worker parses
//! are kept and replayed on the tree it returns.

use std::cell::Cell;
use std::ops::{ControlFlow, Range};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, RwLock, Weak, mpsc};
use std::thread::JoinHandle;
use std::time::Instant;

use tracing::field::Empty;
use tree_sitter::{
    InputEdit, Language, Node, ParseOptions, ParseState, Parser, Query, QueryCursor,
    QueryCursorOptions, QueryCursorState, StreamingIterator, Tree,
};

use crate::interfaces::grammar::GrammarName;
use crate::interfaces::syntax::{
    CaptureAt, DisabledPattern, HighlightQuery, Highlights, Limits, MAX_MESSAGE_LEN,
    MAX_PENDING_EDITS, MAX_ROWS, MIN_QUERY_TIME, ParseWaker, QueryError, QueryErrorKind, Run,
    State, Status, SyntaxDocument, SyntaxEngine,
};
use crate::interfaces::text::{ByteEdit, EditBatch, EditObserver, Point, SharedText, TextSnapshot};
use crate::interfaces::trace::{current_anchor, in_anchor};

/// Worker threads per engine.
const WORKERS: usize = 2;
/// tree-sitter's in-progress match limit for one query run.
const MATCH_LIMIT: u32 = 256;

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

// --- text, type-erased ---------------------------------------------------------------------

/// `TextSnapshot` as an object, so a document isn't generic over its text.
pub(crate) trait DynSnap: Send + Sync {
    fn revision(&self) -> u64;
    fn len_bytes(&self) -> usize;
    fn chunk_from(&self, byte: usize) -> &str;
    fn byte_to_position(&self, byte: usize) -> Option<Point>;
    fn position_to_byte(&self, point: Point) -> Option<usize>;
}

impl<T: TextSnapshot> DynSnap for T {
    fn revision(&self) -> u64 {
        TextSnapshot::revision(self)
    }
    fn len_bytes(&self) -> usize {
        TextSnapshot::len_bytes(self)
    }
    fn chunk_from(&self, byte: usize) -> &str {
        TextSnapshot::chunk_from(self, byte)
    }
    fn byte_to_position(&self, byte: usize) -> Option<Point> {
        TextSnapshot::byte_to_position(self, byte)
    }
    fn position_to_byte(&self, point: Point) -> Option<usize> {
        TextSnapshot::position_to_byte(self, point)
    }
}

trait DynText: Send + Sync {
    fn snapshot(&self) -> Arc<dyn DynSnap>;
}

struct Text<S>(Arc<S>);

impl<S: SharedText> DynText for Text<S> {
    fn snapshot(&self) -> Arc<dyn DynSnap> {
        Arc::new(self.0.snapshot())
    }
}

/// The text from `byte`, even when `byte` is inside a char (tree-sitter
/// may ask there after an edit): the rest of that char's chunk.
fn bytes_from(snap: &dyn DynSnap, byte: usize) -> &[u8] {
    let chunk = snap.chunk_from(byte);
    if !chunk.is_empty() || byte >= snap.len_bytes() {
        return chunk.as_bytes();
    }
    for back in 1..=3 {
        let Some(start) = byte.checked_sub(back) else {
            break;
        };
        let chunk = snap.chunk_from(start);
        if !chunk.is_empty() {
            return chunk.as_bytes().get(back..).unwrap_or(&[]);
        }
    }
    &[]
}

/// A node's text in chunks, for `#eq?` and `#match?`.
struct NodeText<'a> {
    snap: &'a dyn DynSnap,
    pos: usize,
    end: usize,
}

impl<'a> Iterator for NodeText<'a> {
    type Item = &'a [u8];

    fn next(&mut self) -> Option<&'a [u8]> {
        if self.pos >= self.end {
            return None;
        }
        let chunk = bytes_from(self.snap, self.pos);
        if chunk.is_empty() {
            self.pos = self.end;
            return None;
        }
        let take = chunk.len().min(self.end - self.pos);
        self.pos += take;
        Some(&chunk[..take])
    }
}

fn ts_point(p: Point) -> tree_sitter::Point {
    tree_sitter::Point {
        row: p.row,
        column: p.byte_col,
    }
}

fn point(p: tree_sitter::Point) -> Point {
    Point {
        row: p.row,
        byte_col: p.column,
    }
}

fn input_edit(e: &ByteEdit) -> InputEdit {
    InputEdit {
        start_byte: e.start_byte,
        old_end_byte: e.old_end_byte,
        new_end_byte: e.new_end_byte,
        start_position: ts_point(e.start),
        old_end_position: ts_point(e.old_end),
        new_end_position: ts_point(e.new_end),
    }
}

// --- queries -------------------------------------------------------------------------------

pub struct TsQuery {
    grammar: GrammarName,
    language: Language,
    query: Query,
    names: Vec<String>,
    disabled: Vec<DisabledPattern>,
    pattern_rows: Vec<usize>,
    drawn: RwLock<Arc<[bool]>>,
}

impl TsQuery {
    fn drawn(&self) -> Arc<[bool]> {
        self.drawn.read().unwrap_or_else(|e| e.into_inner()).clone()
    }
}

impl HighlightQuery for TsQuery {
    fn grammar(&self) -> &GrammarName {
        &self.grammar
    }

    fn capture_names(&self) -> &[String] {
        &self.names
    }

    fn disabled_patterns(&self) -> &[DisabledPattern] {
        &self.disabled
    }

    fn pattern_rows(&self) -> &[usize] {
        &self.pattern_rows
    }

    fn set_drawn(&self, captures: &[u32]) {
        let mut drawn = vec![false; self.names.len()];
        for &c in captures {
            if let Some(name) = self.names.get(c as usize)
                && !name.starts_with('_')
            {
                drawn[c as usize] = true;
            }
        }
        *self.drawn.write().unwrap_or_else(|e| e.into_inner()) = drawn.into();
    }
}

fn cut(message: &str) -> String {
    if message.len() <= MAX_MESSAGE_LEN {
        return message.to_owned();
    }
    let mut end = MAX_MESSAGE_LEN;
    while !message.is_char_boundary(end) {
        end -= 1;
    }
    message[..end].to_owned()
}

fn query_error(e: tree_sitter::QueryError) -> QueryError {
    use tree_sitter::QueryErrorKind as K;
    let kind = match e.kind {
        K::Syntax => QueryErrorKind::Syntax,
        K::NodeType => QueryErrorKind::NodeType,
        K::Field => QueryErrorKind::Field,
        K::Capture => QueryErrorKind::Capture,
        K::Predicate => QueryErrorKind::Predicate,
        K::Structure => QueryErrorKind::Structure,
        K::Language => QueryErrorKind::Language,
    };
    QueryError {
        row: e.row,
        column: e.column,
        kind,
        message: cut(&e.message),
    }
}

fn compile_query(
    grammar: GrammarName,
    language: Language,
    source: &str,
) -> Result<TsQuery, QueryError> {
    let mut query = Query::new(&language, source).map_err(query_error)?;
    let mut disabled = Vec::new();
    let mut pattern_rows = Vec::with_capacity(query.pattern_count());
    for pattern in 0..query.pattern_count() {
        let start = query.start_byte_for_pattern(pattern).min(source.len());
        let row = source.as_bytes()[..start]
            .iter()
            .filter(|&&b| b == b'\n')
            .count();
        pattern_rows.push(row);
        let unapplied = query
            .general_predicates(pattern)
            .first()
            .map(|p| p.operator.to_string())
            .or_else(|| {
                query
                    .property_predicates(pattern)
                    .first()
                    .map(|(_, positive)| if *positive { "is?" } else { "is-not?" }.to_owned())
            });
        if let Some(predicate) = unapplied {
            query.disable_pattern(pattern);
            disabled.push(DisabledPattern {
                pattern,
                row,
                predicate,
            });
        }
    }
    let names: Vec<String> = query
        .capture_names()
        .iter()
        .map(|&n| n.to_owned())
        .collect();
    let drawn: Arc<[bool]> = names.iter().map(|n| !n.starts_with('_')).collect();
    Ok(TsQuery {
        grammar,
        language,
        query,
        names,
        disabled,
        pattern_rows,
        drawn: RwLock::new(drawn),
    })
}

// --- documents -----------------------------------------------------------------------------

#[derive(Default)]
struct PendingEdits {
    edits: Vec<(u64, ByteEdit)>,
    /// More than `MAX_PENDING_EDITS` arrived: they were dropped, up to `latest`.
    overflowed: bool,
    latest: u64,
}

/// The document's `EditObserver`: only records.
struct Recorder(Arc<Mutex<PendingEdits>>);

impl EditObserver for Recorder {
    fn on_apply(&self, batch: &EditBatch<'_>) {
        let mut p = lock(&self.0);
        p.latest = batch.revision;
        if p.overflowed {
            return;
        }
        if p.edits.len() + batch.edits.len() > MAX_PENDING_EDITS {
            p.overflowed = true;
            p.edits = Vec::new();
            return;
        }
        p.edits
            .extend(batch.edits.iter().map(|e| (batch.revision, *e)));
    }
}

struct DocState {
    query: Arc<TsQuery>,
    /// Parsed at `tree_revision`, then edited with every edit up to `edited_to`.
    tree: Option<Tree>,
    tree_revision: Option<u64>,
    edited_to: u64,
    edits_since_parse: usize,
    /// None while a worker has it.
    parser: Option<Parser>,
    /// The revision a worker is parsing, and the edits made since.
    in_flight: Option<u64>,
    since_flight: Vec<ByteEdit>,
    flight_lost: bool,
    failed_at: Option<u64>,
    asked: bool,
}

impl DocState {
    fn drop_tree(&mut self) {
        self.tree = None;
        self.tree_revision = None;
        self.edits_since_parse = 0;
    }

    fn apply(&mut self, e: &ByteEdit) {
        if let Some(tree) = &mut self.tree {
            tree.edit(&input_edit(e));
            self.edits_since_parse += 1;
            if self.edits_since_parse > MAX_PENDING_EDITS {
                self.drop_tree();
            }
        }
        if self.in_flight.is_some() && !self.flight_lost {
            self.since_flight.push(*e);
            if self.since_flight.len() > MAX_PENDING_EDITS {
                self.flight_lost = true;
                self.since_flight = Vec::new();
            }
        }
    }
}

struct Doc {
    id: u64,
    grammar: GrammarName,
    text: Box<dyn DynText>,
    pending: Arc<Mutex<PendingEdits>>,
    limits: Limits,
    engine: Arc<EngineShared>,
    state: Mutex<DocState>,
}

enum Parsed {
    Done(Tree),
    Halted,
    Panicked,
}

/// Parses `snap`, stopping at `deadline` or when the engine closes. Never
/// panics: tree-sitter's callbacks catch their own panics.
fn parse(
    parser: &mut Parser,
    snap: &dyn DynSnap,
    old: Option<&Tree>,
    deadline: Option<Instant>,
    closed: &AtomicBool,
    resume: bool,
) -> Parsed {
    if !resume {
        parser.reset();
    }
    let panicked = Cell::new(false);
    let mut read = |byte: usize, _: tree_sitter::Point| -> &[u8] {
        if panicked.get() {
            return &[];
        }
        catch_unwind(AssertUnwindSafe(|| bytes_from(snap, byte))).unwrap_or_else(|_| {
            panicked.set(true);
            &[]
        })
    };
    let mut progress = |_: &ParseState| -> ControlFlow<()> {
        let stop = catch_unwind(AssertUnwindSafe(|| {
            panicked.get()
                || closed.load(Ordering::Relaxed)
                || deadline.is_some_and(|d| Instant::now() >= d)
        }))
        .unwrap_or(true);
        if stop {
            ControlFlow::Break(())
        } else {
            ControlFlow::Continue(())
        }
    };
    let result = catch_unwind(AssertUnwindSafe(|| {
        parser.parse_with_options(
            &mut read,
            old,
            Some(ParseOptions::new().progress_callback(&mut progress)),
        )
    }));
    match result {
        Err(_) => Parsed::Panicked,
        Ok(_) if panicked.get() => Parsed::Panicked,
        Ok(Some(tree)) => Parsed::Done(tree),
        Ok(None) => Parsed::Halted,
    }
}

/// One Capture found by a query run.
struct Found<'tree> {
    start: usize,
    end: usize,
    start_point: Point,
    end_point: Point,
    node: Node<'tree>,
    pattern: u32,
    capture: u32,
    seq: usize,
}

/// Whether `a` wins over `b`, two Captures whose nodes are nested: the
/// inner node, then the later pattern.
fn outranks(a: &Found<'_>, b: &Found<'_>) -> bool {
    if a.node.id() == b.node.id() {
        return (a.pattern, a.seq) > (b.pattern, b.seq);
    }
    if (a.start, a.end) == (b.start, b.end) {
        return b.node.child_with_descendant(a.node).is_some();
    }
    a.start >= b.start && a.end <= b.end
}

/// Runs `query` over `bytes` of `tree`, keeping the Captures `keep` allows
/// whose nodes intersect `bytes`. True if a bound cut it short.
fn find<'tree>(
    query: &TsQuery,
    tree: &'tree Tree,
    snap: &dyn DynSnap,
    bytes: Range<usize>,
    deadline: Instant,
    keep: impl Fn(&Found<'tree>) -> bool,
) -> (Vec<Found<'tree>>, bool) {
    let mut cursor = QueryCursor::new();
    cursor.set_match_limit(MATCH_LIMIT);
    cursor.set_byte_range(bytes.clone());
    let timed_out = Cell::new(false);
    let mut progress = |_: &QueryCursorState| -> ControlFlow<()> {
        let late = catch_unwind(|| Instant::now() >= deadline).unwrap_or(true);
        if late {
            timed_out.set(true);
            ControlFlow::Break(())
        } else {
            ControlFlow::Continue(())
        }
    };
    let text = |node: Node<'_>| NodeText {
        snap,
        pos: node.start_byte(),
        end: node.end_byte(),
    };
    let mut found = Vec::new();
    {
        let mut captures = cursor.captures_with_options(
            &query.query,
            tree.root_node(),
            text,
            QueryCursorOptions::new().progress_callback(&mut progress),
        );
        while let Some((m, i)) = captures.next() {
            let c = m.captures()[*i];
            let f = Found {
                start: c.node.start_byte(),
                end: c.node.end_byte(),
                start_point: point(c.node.start_position()),
                end_point: point(c.node.end_position()),
                node: c.node,
                pattern: m.pattern_index as u32,
                capture: c.index,
                seq: found.len(),
            };
            let intersects = f.start < bytes.end.max(bytes.start + 1) && f.end > bytes.start;
            if intersects && keep(&f) {
                found.push(f);
            }
            if found.len() > 1 << 20 {
                timed_out.set(true);
                break;
            }
        }
    }
    let truncated = timed_out.get() || cursor.did_exceed_match_limit();
    (found, truncated)
}

/// The drawn runs of `found`: each byte takes its winning Capture; runs of
/// one Capture that touch are joined.
fn resolve(mut found: Vec<Found<'_>>, window: Range<usize>) -> Vec<Run> {
    found.retain(|f| f.start < f.end);
    found.sort_by_key(|f| (f.start, f.seq));
    let mut bounds: Vec<(usize, Point)> = found
        .iter()
        .flat_map(|f| [(f.start, f.start_point), (f.end, f.end_point)])
        .collect();
    bounds.sort_by_key(|b| b.0);
    bounds.dedup_by_key(|b| b.0);
    let mut runs: Vec<(usize, usize, Point, Point, u32)> = Vec::new();
    let mut active: Vec<usize> = Vec::new();
    let mut next = 0;
    for w in bounds.windows(2) {
        let ((a, pa), (b, pb)) = (w[0], w[1]);
        active.retain(|&k| found[k].end > a);
        while next < found.len() && found[next].start <= a {
            if found[next].end > a {
                active.push(next);
            }
            next += 1;
        }
        let Some(win) = active
            .iter()
            .copied()
            .reduce(|x, y| if outranks(&found[y], &found[x]) { y } else { x })
        else {
            continue;
        };
        let capture = found[win].capture;
        match runs.last_mut() {
            Some(last) if last.1 == a && last.4 == capture => {
                last.1 = b;
                last.3 = pb;
            }
            _ => runs.push((a, b, pa, pb, capture)),
        }
    }
    runs.into_iter()
        .filter(|r| r.0 < window.end.max(window.start + 1) && r.1 > window.start)
        .map(|(_, _, start, end, capture)| Run {
            start,
            end,
            capture,
        })
        .collect()
}

impl Doc {
    /// The latest snapshot, with every edit up to it drained into the tree.
    fn prepare(&self, st: &mut DocState) -> Arc<dyn DynSnap> {
        for _ in 0..1000 {
            let snap = self.text.snapshot();
            self.sync(st, snap.revision());
            if st.edited_to == snap.revision() {
                return snap;
            }
            if st.edited_to > snap.revision() {
                continue; // edits were lost past this snapshot: take a newer one
            }
            std::thread::yield_now(); // its on_apply hasn't run yet
        }
        // Edits the observer never delivered: start again from this text.
        let snap = self.text.snapshot();
        st.drop_tree();
        st.flight_lost = true;
        st.edited_to = snap.revision();
        snap
    }

    /// Drains recorded edits up to revision `upto` into `st`.
    fn sync(&self, st: &mut DocState, upto: u64) {
        let mut p = lock(&self.pending);
        if p.overflowed {
            p.overflowed = false;
            p.edits.clear();
            st.drop_tree();
            st.flight_lost = true;
            st.edited_to = st.edited_to.max(p.latest);
            return;
        }
        let take = p.edits.iter().take_while(|(r, _)| *r <= upto).count();
        let drained: Vec<(u64, ByteEdit)> = p.edits.drain(..take).collect();
        drop(p);
        let base = st.edited_to;
        for (revision, edit) in drained {
            if revision > base {
                st.apply(&edit);
                st.edited_to = st.edited_to.max(revision);
            }
        }
    }

    fn max_bytes(&self) -> usize {
        self.limits.max_bytes.min(u32::MAX as usize)
    }

    /// Brings the tree to `snap`, parsing for at most the budget here and
    /// moving on to a worker past it.
    fn ensure_parsed(self: &Arc<Self>, st: &mut DocState, snap: &Arc<dyn DynSnap>) {
        let revision = snap.revision();
        if st.tree_revision == Some(revision)
            || st.failed_at == Some(revision)
            || st.in_flight.is_some()
        {
            return;
        }
        let Some(mut parser) = st.parser.take().or_else(|| self.new_parser(st)) else {
            st.failed_at = Some(revision);
            st.drop_tree();
            return;
        };
        let old = st.tree.clone();
        if self.limits.budget.is_zero() {
            self.submit(st, parser, snap.clone(), old, false);
            return;
        }
        let span = tracing::info_span!(
            "native.syntax.parse",
            grammar = self.grammar.as_str(),
            bytes = snap.len_bytes() as u64,
            edits = st.edits_since_parse as u64,
            incremental = old.is_some(),
            background = false,
            budget_exceeded = Empty,
            failed = Empty,
        );
        let entered = span.enter();
        let deadline = Instant::now() + self.limits.budget;
        let closed = &self.engine.closed;
        match parse(
            &mut parser,
            &**snap,
            old.as_ref(),
            Some(deadline),
            closed,
            false,
        ) {
            Parsed::Done(tree) => {
                span.record("budget_exceeded", false);
                st.tree = Some(tree);
                st.tree_revision = Some(revision);
                st.edits_since_parse = 0;
                st.failed_at = None;
                st.parser = Some(parser);
            }
            Parsed::Panicked => {
                span.record("failed", true);
                parser.reset();
                st.parser = Some(parser);
                st.failed_at = Some(revision);
                st.drop_tree();
            }
            Parsed::Halted => {
                span.record("budget_exceeded", true);
                drop(entered);
                self.submit(st, parser, snap.clone(), old, true);
            }
        }
    }

    fn new_parser(&self, st: &DocState) -> Option<Parser> {
        let mut parser = Parser::new();
        parser.set_language(&st.query.language).ok()?;
        Some(parser)
    }

    fn submit(
        self: &Arc<Self>,
        st: &mut DocState,
        parser: Parser,
        snap: Arc<dyn DynSnap>,
        old: Option<Tree>,
        resume: bool,
    ) {
        st.in_flight = Some(snap.revision());
        st.since_flight.clear();
        st.flight_lost = false;
        let job = Job {
            doc: self.clone(),
            parser,
            snap,
            old,
            resume,
            anchor: current_anchor(),
        };
        if let Err(mpsc::SendError(job)) = self.engine.send(job) {
            let mut parser = job.parser;
            parser.reset();
            st.parser = Some(parser);
            st.in_flight = None;
        }
    }

    /// A worker parse ended: install its tree, brought up to the latest edits.
    fn landed(&self, mut parser: Parser, revision: u64, outcome: Parsed) -> bool {
        let mut st = lock(&self.state);
        self.sync(&mut st, u64::MAX);
        let told = match outcome {
            Parsed::Done(mut tree) => {
                if !st.flight_lost {
                    for e in &st.since_flight {
                        tree.edit(&input_edit(e));
                    }
                    st.edits_since_parse = st.since_flight.len();
                    st.tree = Some(tree);
                    st.tree_revision = Some(revision);
                    st.failed_at = None;
                }
                true
            }
            Parsed::Panicked => {
                parser.reset();
                st.failed_at = Some(revision);
                st.drop_tree();
                true
            }
            Parsed::Halted => {
                parser.reset();
                false
            }
        };
        st.in_flight = None;
        st.since_flight = Vec::new();
        st.flight_lost = false;
        st.parser = Some(parser);
        told
    }

    fn rows(snap: &dyn DynSnap, rows: Range<usize>) -> Option<Range<usize>> {
        let len = snap.len_bytes();
        let count = snap.byte_to_position(len).map_or(1, |p| p.row + 1);
        let first = rows.start.min(count);
        let end = rows.end.min(count).min(first.saturating_add(MAX_ROWS));
        if first >= end {
            return None;
        }
        let start = snap.position_to_byte(Point {
            row: first,
            byte_col: 0,
        })?;
        let stop = if end < count {
            snap.position_to_byte(Point {
                row: end,
                byte_col: 0,
            })?
        } else {
            len
        };
        Some(start..stop)
    }

    fn highlights(self: &Arc<Self>, rows: Range<usize>) -> Highlights {
        let span = tracing::info_span!(
            "native.syntax.highlight",
            grammar = self.grammar.as_str(),
            rows = Empty,
            runs = Empty,
            stale = Empty,
            truncated = Empty,
            failed = Empty,
        );
        let _entered = span.enter();
        let mut st = lock(&self.state);
        st.asked = true;
        let snap = self.prepare(&mut st);
        let revision = snap.revision();
        let empty = |tree_revision| Highlights {
            revision,
            tree_revision,
            runs: Vec::new(),
            truncated: false,
        };
        if snap.len_bytes() > self.max_bytes() {
            st.drop_tree();
            return empty(None);
        }
        self.ensure_parsed(&mut st, &snap);
        let tree_revision = st.tree_revision;
        let (Some(tree), Some(window)) = (st.tree.as_ref(), Self::rows(&*snap, rows.clone()))
        else {
            return empty(tree_revision);
        };
        let query = st.query.clone();
        let drawn = query.drawn();
        let deadline = Instant::now() + self.limits.budget.max(MIN_QUERY_TIME);
        let result = catch_unwind(AssertUnwindSafe(|| {
            let (found, truncated) = find(&query, tree, &*snap, window.clone(), deadline, |f| {
                drawn.get(f.capture as usize).copied().unwrap_or(false)
            });
            (resolve(found, window.clone()), truncated)
        }));
        let Ok((runs, truncated)) = result else {
            span.record("failed", true);
            st.failed_at = Some(revision);
            st.drop_tree();
            return empty(None);
        };
        span.record(
            "rows",
            rows.end.saturating_sub(rows.start).min(MAX_ROWS) as u64,
        );
        span.record("runs", runs.len() as u64);
        span.record("stale", tree_revision != Some(revision));
        span.record("truncated", truncated);
        Highlights {
            revision,
            tree_revision,
            runs,
            truncated,
        }
    }

    fn captures_at(self: &Arc<Self>, at: Point) -> Vec<CaptureAt> {
        let mut st = lock(&self.state);
        st.asked = true;
        let snap = self.prepare(&mut st);
        if snap.len_bytes() > self.max_bytes() {
            st.drop_tree();
            return Vec::new();
        }
        let Some(byte) = snap.position_to_byte(at) else {
            return Vec::new();
        };
        self.ensure_parsed(&mut st, &snap);
        let Some(tree) = st.tree.as_ref() else {
            return Vec::new();
        };
        let query = st.query.clone();
        let len = snap.len_bytes();
        let deadline = Instant::now() + self.limits.budget.max(MIN_QUERY_TIME);
        let result = catch_unwind(AssertUnwindSafe(|| {
            let contains = |f: &Found<'_>| {
                (f.start <= byte && byte < f.end)
                    || (byte == len && f.end == len && f.start < f.end)
            };
            let range = byte.saturating_sub(1)..(byte + 1).min(len.max(1));
            let (mut found, _) = find(&query, tree, &*snap, range, deadline, contains);
            found.sort_by(|a, b| {
                if outranks(a, b) {
                    std::cmp::Ordering::Greater
                } else if outranks(b, a) {
                    std::cmp::Ordering::Less
                } else {
                    std::cmp::Ordering::Equal
                }
            });
            found
                .iter()
                .map(|f| CaptureAt {
                    capture: f.capture,
                    pattern: f.pattern,
                })
                .collect::<Vec<_>>()
        }));
        result.unwrap_or_default()
    }

    fn status(&self) -> Status {
        let st = lock(&self.state);
        let snap = self.text.snapshot();
        let revision = snap.revision();
        let state = if !st.asked {
            State::Unparsed
        } else if snap.len_bytes() > self.max_bytes() {
            State::TooLarge
        } else if st.failed_at == Some(revision) {
            State::Failed
        } else if st.tree_revision == Some(revision) && st.edited_to == revision {
            State::Parsed
        } else {
            State::Stale
        };
        Status {
            grammar: self.grammar.clone(),
            revision,
            tree_revision: st.tree_revision,
            state,
            len_bytes: snap.len_bytes(),
        }
    }
}

pub struct TsDocument {
    doc: Arc<Doc>,
    /// Dropping it unsubscribes the document.
    _observer: Arc<dyn EditObserver>,
}

impl SyntaxDocument for TsDocument {
    type Query = TsQuery;

    fn id(&self) -> u64 {
        self.doc.id
    }

    fn highlights(&self, rows: Range<usize>) -> Highlights {
        self.doc.highlights(rows)
    }

    fn captures_at(&self, point: Point) -> Vec<CaptureAt> {
        self.doc.captures_at(point)
    }

    fn set_query(&self, query: Arc<TsQuery>) -> bool {
        let mut st = lock(&self.doc.state);
        if query.grammar != self.doc.grammar || query.language != st.query.language {
            return false;
        }
        st.query = query;
        true
    }

    fn query(&self) -> Arc<TsQuery> {
        lock(&self.doc.state).query.clone()
    }

    fn status(&self) -> Status {
        self.doc.status()
    }
}

// --- the engine ----------------------------------------------------------------------------

struct Job {
    doc: Arc<Doc>,
    parser: Parser,
    snap: Arc<dyn DynSnap>,
    old: Option<Tree>,
    resume: bool,
    anchor: Option<crate::interfaces::trace::Anchor>,
}

impl Job {
    fn run(self) {
        let Job {
            doc,
            mut parser,
            snap,
            old,
            resume,
            anchor,
        } = self;
        let revision = snap.revision();
        let outcome = in_anchor(anchor, || {
            let span = tracing::info_span!(
                "native.syntax.parse",
                grammar = doc.grammar.as_str(),
                bytes = snap.len_bytes() as u64,
                incremental = old.is_some(),
                background = true,
                budget_exceeded = resume,
                failed = Empty,
            );
            let _entered = span.enter();
            let outcome = parse(
                &mut parser,
                &*snap,
                old.as_ref(),
                None,
                &doc.engine.closed,
                resume,
            );
            if matches!(outcome, Parsed::Panicked) {
                span.record("failed", true);
            }
            outcome
        });
        if doc.landed(parser, revision, outcome) {
            doc.engine.waker.parsed(doc.id);
        }
    }
}

struct EngineShared {
    waker: Arc<dyn ParseWaker>,
    queue: Mutex<Option<mpsc::Sender<Job>>>,
    closed: AtomicBool,
    next_id: AtomicU64,
}

impl EngineShared {
    fn send(&self, job: Job) -> Result<(), mpsc::SendError<Job>> {
        match lock(&self.queue).as_ref() {
            Some(tx) if !self.closed.load(Ordering::Relaxed) => tx.send(job),
            _ => Err(mpsc::SendError(job)),
        }
    }
}

pub struct TsEngine {
    shared: Arc<EngineShared>,
    workers: Mutex<Vec<JoinHandle<()>>>,
}

impl TsEngine {
    pub fn new(waker: Arc<dyn ParseWaker>) -> Self {
        let (tx, rx) = mpsc::channel::<Job>();
        let rx = Arc::new(Mutex::new(rx));
        let shared = Arc::new(EngineShared {
            waker,
            queue: Mutex::new(Some(tx)),
            closed: AtomicBool::new(false),
            next_id: AtomicU64::new(1),
        });
        let workers = (0..WORKERS)
            .filter_map(|i| {
                let rx = rx.clone();
                std::thread::Builder::new()
                    .name(format!("kelpye-syntax-{i}"))
                    .spawn(move || {
                        loop {
                            let job = lock(&rx).recv();
                            let Ok(job) = job else { return };
                            let _ = catch_unwind(AssertUnwindSafe(|| job.run()));
                        }
                    })
                    .ok()
            })
            .collect();
        Self {
            shared,
            workers: Mutex::new(workers),
        }
    }

    /// Stops the workers: a parse running or queued stops at once (its
    /// progress check sees `closed`) and is tried again at its document's
    /// next call.
    pub fn close(&self) {
        self.shared.closed.store(true, Ordering::SeqCst);
        lock(&self.shared.queue).take();
        let workers = std::mem::take(&mut *lock(&self.workers));
        for w in workers {
            let _ = w.join();
        }
    }
}

impl Drop for TsEngine {
    fn drop(&mut self) {
        self.close();
    }
}

impl SyntaxEngine for TsEngine {
    type Query = TsQuery;
    type Document = TsDocument;

    fn compile(
        &self,
        grammar: GrammarName,
        language: Language,
        source: &str,
    ) -> Result<Arc<TsQuery>, QueryError> {
        let span = tracing::info_span!(
            "native.syntax.compile",
            grammar = grammar.as_str(),
            patterns = Empty,
            disabled = Empty,
            failed = Empty,
        );
        let _entered = span.enter();
        let compiled = catch_unwind(AssertUnwindSafe(|| {
            compile_query(grammar, language, source)
        }))
        .unwrap_or_else(|_| {
            Err(QueryError {
                row: 0,
                column: 0,
                kind: QueryErrorKind::Language,
                message: "the query compiler failed".to_owned(),
            })
        });
        match compiled {
            Ok(q) => {
                span.record("patterns", q.pattern_rows.len() as u64);
                span.record("disabled", q.disabled.len() as u64);
                Ok(Arc::new(q))
            }
            Err(e) => {
                span.record("failed", true);
                Err(e)
            }
        }
    }

    fn open<S: SharedText + 'static>(
        &self,
        text: Arc<S>,
        query: Arc<TsQuery>,
        limits: Limits,
    ) -> TsDocument {
        let pending = Arc::new(Mutex::new(PendingEdits::default()));
        let observer: Arc<dyn EditObserver> = Arc::new(Recorder(pending.clone()));
        let weak: Weak<dyn EditObserver> = Arc::downgrade(&observer);
        let base = text.subscribe(weak);
        let revision = TextSnapshot::revision(&base);
        lock(&pending).latest = revision;
        let doc = Arc::new(Doc {
            id: self.shared.next_id.fetch_add(1, Ordering::Relaxed),
            grammar: query.grammar.clone(),
            text: Box::new(Text(text)),
            pending,
            limits,
            engine: self.shared.clone(),
            state: Mutex::new(DocState {
                query,
                tree: None,
                tree_revision: None,
                edited_to: revision,
                edits_since_parse: 0,
                parser: None,
                in_flight: None,
                since_flight: Vec::new(),
                flight_lost: false,
                failed_at: None,
                asked: false,
            }),
        });
        TsDocument {
            doc,
            _observer: observer,
        }
    }
}

#[cfg(test)]
mod tests {
    use std::sync::Arc;

    use super::TsEngine;
    use crate::interfaces::syntax::ParseWaker;
    use crate::interfaces::syntax::contract::{self, Subject};

    impl Subject for TsEngine {
        fn with_waker(waker: Arc<dyn ParseWaker>) -> Self {
            TsEngine::new(waker)
        }
    }

    #[test]
    fn edits_reparse_like_a_fresh_parse() {
        contract::edits_reparse_like_a_fresh_parse::<TsEngine>();
    }

    #[test]
    fn runs_cover_the_rows_asked_for() {
        contract::runs_cover_the_rows_asked_for::<TsEngine>();
    }

    #[test]
    fn precedence() {
        contract::precedence::<TsEngine>();
    }

    #[test]
    fn unknown_predicates_disable_their_pattern() {
        contract::unknown_predicates_disable_their_pattern::<TsEngine>();
    }

    #[test]
    fn query_errors_say_where() {
        contract::query_errors_say_where::<TsEngine>();
    }

    #[test]
    fn budget_moves_parses_to_a_worker() {
        contract::budget_moves_parses_to_a_worker::<TsEngine>();
    }

    #[test]
    fn max_bytes_stops_parsing() {
        contract::max_bytes_stops_parsing::<TsEngine>();
    }

    #[test]
    fn rows_are_bounded() {
        contract::rows_are_bounded::<TsEngine>();
    }

    #[test]
    fn set_query_keeps_the_grammar() {
        contract::set_query_keeps_the_grammar::<TsEngine>();
    }

    #[test]
    fn panics_never_escape() {
        contract::panics_never_escape::<TsEngine>();
    }

    #[test]
    fn spans_carry_the_grammar_and_no_text() {
        contract::spans_carry_the_grammar_and_no_text::<TsEngine>();
    }
}
