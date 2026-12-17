//! `SharedText`, `SyntaxEngine`, `SyntaxDocument`, `HighlightQuery` and
//! `QueryError` in `kelpye._native` (typed in `src/kelpye/_native.pyi`): the
//! `syntax` Plugin's way into `interfaces::syntax`.
//!
//! Every method that parses or queries releases the GIL and runs anchored,
//! so its `native.syntax.*` spans hang under the calling Python span.
//! Positions cross as code points; the engine works in bytes, so runs are
//! converted with the rope at the revision they were computed for.

use std::panic::AssertUnwindSafe;
use std::sync::{Arc, Condvar, Mutex};
use std::time::Duration;

use pyo3::exceptions::{PyException, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyTuple};

use super::grammar::{GrammarLoader, to_py as grammar_error};
use crate::implementations::rope::{RopeShared, RopeSnapshot};
use crate::implementations::syntax::{TsDocument, TsEngine, TsQuery};
use crate::interfaces::grammar::GrammarName;
use crate::interfaces::syntax::{
    self, HighlightQuery as _, Limits, ParseWaker, State, SyntaxDocument as _, SyntaxEngine as _,
};
use crate::interfaces::text::{Point, SharedText as _, TextSnapshot};

/// A `RopeStorage`'s text for Rust engines. Opaque to Python but for its
/// revision.
#[pyclass(frozen, module = "kelpye._native")]
pub struct SharedText {
    text: Arc<RopeShared>,
}

impl SharedText {
    pub fn new(text: Arc<RopeShared>) -> Self {
        Self { text }
    }
}

#[pymethods]
impl SharedText {
    #[getter]
    fn revision(&self) -> u64 {
        self.text.snapshot().revision()
    }
}

const KINDS: [&str; 7] = [
    "syntax",
    "node-type",
    "field",
    "capture",
    "predicate",
    "structure",
    "language",
];

/// Raised by `SyntaxEngine.compile` for a query that doesn't compile.
#[pyclass(extends = PyException, frozen, module = "kelpye._native")]
pub struct QueryError {
    #[pyo3(get)]
    kind: String,
    #[pyo3(get)]
    row: usize,
    #[pyo3(get)]
    column: usize,
    #[pyo3(get)]
    reason: String,
}

#[pymethods]
impl QueryError {
    #[new]
    fn new(kind: String, row: usize, column: usize, reason: String) -> PyResult<Self> {
        if !KINDS.contains(&kind.as_str()) {
            return Err(PyValueError::new_err(format!(
                "not a query error kind: {kind:.40}"
            )));
        }
        Ok(Self {
            kind,
            row,
            column,
            reason,
        })
    }

    fn __str__(&self) -> String {
        format!(
            "{} at {}:{}: {}",
            self.kind,
            self.row + 1,
            self.column + 1,
            self.reason
        )
    }
}

fn query_error(e: syntax::QueryError) -> PyErr {
    use syntax::QueryErrorKind as K;
    let kind = match e.kind {
        K::Syntax => "syntax",
        K::NodeType => "node-type",
        K::Field => "field",
        K::Capture => "capture",
        K::Predicate => "predicate",
        K::Structure => "structure",
        K::Language => "language",
    };
    PyErr::new::<QueryError, _>((kind.to_owned(), e.row, e.column, e.message))
}

/// Runs `f` without the GIL and anchored, a panic raised as an error.
fn call<T: Send>(py: Python<'_>, f: impl FnOnce() -> PyResult<T> + Send) -> PyResult<T> {
    super::anchored(py, || py.detach(|| super::guarded(AssertUnwindSafe(f))))
}

#[pyclass(frozen, module = "kelpye._native")]
pub struct HighlightQuery {
    query: Arc<TsQuery>,
}

#[pymethods]
impl HighlightQuery {
    #[getter]
    fn grammar(&self) -> &str {
        self.query.grammar().as_str()
    }

    #[getter]
    fn capture_names<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        PyTuple::new(py, self.query.capture_names())
    }

    #[getter]
    fn disabled_patterns<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        PyTuple::new(
            py,
            self.query
                .disabled_patterns()
                .iter()
                .map(|d| (d.pattern, d.row, d.predicate.clone())),
        )
    }

    #[getter]
    fn pattern_rows<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        PyTuple::new(py, self.query.pattern_rows())
    }

    fn set_drawn(&self, captures: Vec<u32>) {
        self.query.set_drawn(&captures);
    }
}

type PyStatus = (String, u64, Option<u64>, &'static str, usize);

/// The code-point column of a byte Point, clamped into the text.
fn char_col(snap: &RopeSnapshot, p: Point) -> u32 {
    let rope = snap.rope();
    let row = p.row.min(rope.len_lines() - 1);
    let byte = (rope.line_to_byte(row) + p.byte_col).min(rope.len_bytes());
    let col = rope.byte_to_char(byte) - rope.line_to_char(row);
    u32::try_from(col).unwrap_or(u32::MAX)
}

fn clamp_row(i: i64) -> usize {
    usize::try_from(i.max(0)).unwrap_or(usize::MAX)
}

#[pyclass(frozen, module = "kelpye._native")]
pub struct SyntaxDocument {
    doc: TsDocument,
    text: Arc<RopeShared>,
}

#[pymethods]
impl SyntaxDocument {
    #[getter]
    fn id(&self) -> u64 {
        self.doc.id()
    }

    fn highlights<'py>(
        &self,
        py: Python<'py>,
        first_line: i64,
        last_line: i64,
    ) -> PyResult<(u64, Option<u64>, Bound<'py, PyBytes>)> {
        let rows = if last_line < first_line || last_line < 0 {
            0..0
        } else {
            clamp_row(first_line)..clamp_row(last_line).saturating_add(1)
        };
        let (revision, tree_revision, packed) = call(py, || {
            let h = self.doc.highlights(rows);
            let snap = self.text.snapshot();
            let mut packed: Vec<u8> = Vec::with_capacity(h.runs.len() * 20);
            if snap.revision() == h.revision {
                for r in &h.runs {
                    let ints = [
                        u32::try_from(r.start.row).unwrap_or(u32::MAX),
                        char_col(&snap, r.start),
                        u32::try_from(r.end.row).unwrap_or(u32::MAX),
                        char_col(&snap, r.end),
                        r.capture,
                    ];
                    for i in ints {
                        packed.extend_from_slice(&i.to_ne_bytes());
                    }
                }
            }
            Ok((h.revision, h.tree_revision, packed))
        })?;
        Ok((revision, tree_revision, PyBytes::new(py, &packed)))
    }

    fn captures_at<'py>(
        &self,
        py: Python<'py>,
        line: i64,
        col: i64,
    ) -> PyResult<Bound<'py, PyTuple>> {
        let found = call(py, || {
            let (Ok(line), Ok(col)) = (u64::try_from(line), u64::try_from(col)) else {
                return Ok(Vec::new());
            };
            let snap = self.text.snapshot();
            let Some(char) = snap.char_of(line, col) else {
                return Ok(Vec::new());
            };
            let Some(point) = snap.byte_to_position(snap.rope().char_to_byte(char)) else {
                return Ok(Vec::new());
            };
            Ok(self
                .doc
                .captures_at(point)
                .into_iter()
                .map(|c| (c.capture, c.pattern))
                .collect())
        })?;
        PyTuple::new(py, found)
    }

    fn set_query(&self, query: &Bound<'_, HighlightQuery>) -> PyResult<()> {
        if self.doc.set_query(query.get().query.clone()) {
            Ok(())
        } else {
            Err(PyValueError::new_err(format!(
                "a query for {} can't replace this document's {} query",
                query.get().query.grammar().as_str(),
                self.doc.query().grammar().as_str()
            )))
        }
    }

    #[getter]
    fn query(&self) -> HighlightQuery {
        HighlightQuery {
            query: self.doc.query(),
        }
    }

    fn status(&self, py: Python<'_>) -> PyResult<PyStatus> {
        let s = py.detach(|| self.doc.status());
        let state = match s.state {
            State::Unparsed => "unparsed",
            State::Parsed => "parsed",
            State::Stale => "stale",
            State::TooLarge => "too-large",
            State::Failed => "failed",
        };
        Ok((
            s.grammar.as_str().to_owned(),
            s.revision,
            s.tree_revision,
            state,
            s.len_bytes,
        ))
    }
}

/// Records which documents' worker parses landed, for `wait_parsed`.
#[derive(Default)]
struct Landed {
    ids: Mutex<(Vec<u64>, bool)>,
    cv: Condvar,
}

impl ParseWaker for Landed {
    fn parsed(&self, document: u64) {
        let mut g = self.ids.lock().unwrap_or_else(|e| e.into_inner());
        if !g.0.contains(&document) {
            g.0.push(document);
        }
        self.cv.notify_all();
    }
}

#[pyclass(frozen, module = "kelpye._native")]
pub struct SyntaxEngine {
    engine: TsEngine,
    landed: Arc<Landed>,
}

#[pymethods]
impl SyntaxEngine {
    #[new]
    fn new() -> Self {
        let landed = Arc::new(Landed::default());
        Self {
            engine: TsEngine::new(landed.clone()),
            landed,
        }
    }

    fn compile(
        &self,
        py: Python<'_>,
        loader: &Bound<'_, GrammarLoader>,
        grammar: &str,
        source: &str,
    ) -> PyResult<HighlightQuery> {
        let name = GrammarName::parse(grammar).map_err(grammar_error)?;
        let loader = loader.get();
        let query = call(py, || {
            let language = loader.language(&name).map_err(grammar_error)?;
            self.engine
                .compile(name, language, source)
                .map_err(query_error)
        })?;
        Ok(HighlightQuery { query })
    }

    #[pyo3(signature = (text, query, *, max_bytes, budget_ms))]
    fn open(
        &self,
        text: &Bound<'_, SharedText>,
        query: &Bound<'_, HighlightQuery>,
        max_bytes: usize,
        budget_ms: u64,
    ) -> SyntaxDocument {
        let text = text.get().text.clone();
        let limits = Limits {
            max_bytes,
            budget: Duration::from_millis(budget_ms),
        };
        SyntaxDocument {
            doc: self
                .engine
                .open(text.clone(), query.get().query.clone(), limits),
            text,
        }
    }

    fn wait_parsed(&self, py: Python<'_>, timeout: f64) -> Vec<u64> {
        let timeout = Duration::try_from_secs_f64(timeout.max(0.0)).unwrap_or(Duration::MAX);
        py.detach(|| {
            let g = self.landed.ids.lock().unwrap_or_else(|e| e.into_inner());
            let (mut g, _) = self
                .landed
                .cv
                .wait_timeout_while(
                    g,
                    timeout.min(Duration::from_secs(86_400)),
                    |(ids, closed)| ids.is_empty() && !*closed,
                )
                .unwrap_or_else(|e| e.into_inner());
            if g.1 {
                g.0.clear();
                return Vec::new();
            }
            std::mem::take(&mut g.0)
        })
    }

    fn close(&self, py: Python<'_>) {
        {
            let mut g = self.landed.ids.lock().unwrap_or_else(|e| e.into_inner());
            g.1 = true;
            self.landed.cv.notify_all();
        }
        py.detach(|| self.engine.close());
    }
}
