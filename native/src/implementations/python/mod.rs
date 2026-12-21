//! The Python surface of `kelpye._native` (typed in `src/kelpye/_native.pyi`).
//!
//! `RopeStorage` implements the core's `TextStorage` protocol and
//! `RopeText` the `Text` protocol, with exactly their semantics and errors
//! (`kelpye.interfaces.text.text`). Positions are read as `PyPosition`, in
//! `u64`, wider than `proto::Position`'s `u32`, so a Position past `u32`
//! still follows the protocol: `clamp` clamps it, and `offset_of`, `slice`
//! and `apply` raise `ValueError`, never `OverflowError`.

pub mod grammar;
pub mod syntax;

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};

use pyo3::exceptions::{PyIndexError, PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyInt, PyTuple, PyType};

use crate::implementations::flex::TaffyFlex;
use crate::implementations::rope::{Encoding, RopeShared, RopeSnapshot};
use crate::implementations::trace;
use crate::interfaces::flex::{Direction as FlexDirection, FlexItem, FlexLayout, FlexNode, NodeKind};
use crate::interfaces::text::SharedText;
use crate::interfaces::trace::{Anchor, AttrValue, in_anchor};
use crate::proto;

/// Runs a pymethod body, turning a panic into a normal `PyErr` (never
/// `PanicException`, which is a `BaseException`).
fn guarded<R>(f: impl FnOnce() -> PyResult<R> + std::panic::UnwindSafe) -> PyResult<R> {
    catch_unwind(f).unwrap_or_else(|payload| {
        let why = payload
            .downcast_ref::<&str>()
            .map(|s| (*s).to_owned())
            .or_else(|| payload.downcast_ref::<String>().cloned())
            .unwrap_or_else(|| "unknown panic".to_owned());
        Err(PyRuntimeError::new_err(format!(
            "internal error in kelpye._native: {why}"
        )))
    })
}

/// The callable given to `trace_start`, while recording.
static ANCHOR_FN: Mutex<Option<Py<PyAny>>> = Mutex::new(None);
/// Whether this recording already reported a raising `anchor()`.
static ANCHOR_REPORTED: AtomicBool = AtomicBool::new(false);

fn anchor_fn() -> std::sync::MutexGuard<'static, Option<Py<PyAny>>> {
    ANCHOR_FN.lock().unwrap_or_else(|e| e.into_inner())
}

/// For instrumented pymethods: while recording, fetches the anchor from
/// the callable given to `trace_start` and runs `f` under it; otherwise
/// runs `f` with no anchor. Calls Python only while recording. If the
/// anchor callable raises, `f` runs with no anchor and the error goes to
/// `PyErr::write_unraisable` the first time per recording, never to the
/// caller.
fn anchored<R>(py: Python<'_>, f: impl FnOnce() -> R) -> R {
    if !trace::recording() {
        return in_anchor(None, f);
    }
    let callable = anchor_fn().as_ref().map(|c| c.clone_ref(py));
    let anchor = callable.and_then(|c| {
        match c
            .call0(py)
            .and_then(|a| a.extract::<Option<(u128, u64)>>(py))
        {
            Ok(a) => a.map(|(trace_id, span_id)| Anchor { trace_id, span_id }),
            Err(err) => {
                if !ANCHOR_REPORTED.swap(true, Ordering::Relaxed) {
                    err.write_unraisable(py, Some(c.bind(py)));
                }
                None
            }
        }
    });
    in_anchor(anchor, f)
}

fn value_error(e: impl std::fmt::Display) -> PyErr {
    PyValueError::new_err(e.to_string())
}

static POSITION: PyOnceLock<Py<PyType>> = PyOnceLock::new();
static RANGE: PyOnceLock<Py<PyType>> = PyOnceLock::new();
static TEXT_EDIT: PyOnceLock<Py<PyType>> = PyOnceLock::new();
const TEXT_MODULE: &str = "kelpye.interfaces.text.text";

fn py_position(py: Python<'_>, (line, col): (usize, usize)) -> PyResult<Py<PyAny>> {
    Ok(POSITION
        .import(py, TEXT_MODULE, "Position")?
        .call1((line, col))?
        .unbind())
}

fn py_text_edit(py: Python<'_>, edit: proto::TextEdit) -> PyResult<Py<PyAny>> {
    let range = edit.range.unwrap_or_default();
    let pos = |p: Option<proto::Position>| {
        let p = p.unwrap_or_default();
        py_position(py, (p.line as usize, p.col as usize))
    };
    let range = RANGE
        .import(py, TEXT_MODULE, "Range")?
        .call1((pos(range.start)?, pos(range.end)?))?;
    Ok(TEXT_EDIT
        .import(py, TEXT_MODULE, "TextEdit")?
        .call1((range, edit.text))?
        .unbind())
}

fn narrow(p: PyPosition) -> PyResult<proto::Position> {
    match (u32::try_from(p.line), u32::try_from(p.col)) {
        (Ok(line), Ok(col)) => Ok(proto::Position { line, col }),
        _ => Err(PyValueError::new_err(format!(
            "Position({}, {}) is not in the text",
            p.line, p.col
        ))),
    }
}

impl TryFrom<PyTextEdit> for proto::TextEdit {
    type Error = PyErr;

    fn try_from(e: PyTextEdit) -> PyResult<Self> {
        Ok(proto::TextEdit {
            range: Some(proto::Range {
                start: Some(narrow(e.range.start)?),
                end: Some(narrow(e.range.end)?),
            }),
            text: e.text,
        })
    }
}

/// The code-point `Text` methods, shared by `RopeStorage` (on its latest
/// revision) and `RopeText`.
impl RopeSnapshot {
    fn py_line(&self, index: isize) -> PyResult<String> {
        guarded(AssertUnwindSafe(|| {
            let rope = self.rope();
            match usize::try_from(index) {
                Ok(i) if i < rope.len_lines() => {
                    let mut line = rope.line(i).to_string();
                    if line.ends_with('\n') {
                        line.pop();
                    }
                    Ok(line)
                }
                _ => Err(PyIndexError::new_err(format!(
                    "line {index} is out of range"
                ))),
            }
        }))
    }

    fn py_lines(&self, start: isize, stop: isize) -> PyResult<Vec<String>> {
        guarded(AssertUnwindSafe(|| {
            let count = self.rope().len_lines();
            let clamp = |i: isize| usize::try_from(i).unwrap_or(0).min(count);
            (clamp(start)..clamp(stop).max(clamp(start)))
                .map(|i| self.py_line(i as isize))
                .collect()
        }))
    }

    fn py_offset(&self, pos: PyPosition) -> PyResult<usize> {
        guarded(AssertUnwindSafe(|| {
            self.char_of(pos.line, pos.col).ok_or_else(|| {
                PyValueError::new_err(format!(
                    "Position({}, {}) is not in the text",
                    pos.line, pos.col
                ))
            })
        }))
    }

    fn py_slice(&self, range: PyRange) -> PyResult<String> {
        guarded(AssertUnwindSafe(|| {
            let (start, end) = (self.py_offset(range.start)?, self.py_offset(range.end)?);
            if start > end {
                return Err(PyValueError::new_err("range start is after its end"));
            }
            Ok(self.rope().slice(start..end).to_string())
        }))
    }

    fn py_position_at(&self, py: Python<'_>, offset: isize) -> PyResult<Py<PyAny>> {
        guarded(AssertUnwindSafe(|| match usize::try_from(offset) {
            Ok(o) if o <= self.rope().len_chars() => py_position(py, self.position_of(o)),
            _ => Err(PyValueError::new_err(format!(
                "offset {offset} is out of range"
            ))),
        }))
    }

    fn py_clamp(&self, py: Python<'_>, pos: PyPosition) -> PyResult<Py<PyAny>> {
        guarded(AssertUnwindSafe(|| {
            let last = self.rope().len_lines() - 1;
            let line = usize::try_from(pos.line).unwrap_or(usize::MAX).min(last);
            let col = usize::try_from(pos.col)
                .unwrap_or(usize::MAX)
                .min(self.line_len(line));
            py_position(py, (line, col))
        }))
    }

    fn py_to_units(
        &self,
        py: Python<'_>,
        positions: Vec<PyPosition>,
        encoding: &str,
    ) -> PyResult<Vec<(usize, usize)>> {
        let encoding: Encoding = encoding.parse().map_err(value_error)?;
        let positions: Vec<_> = positions.into_iter().map(|p| (p.line, p.col)).collect();
        py.detach(|| {
            guarded(AssertUnwindSafe(|| {
                self.to_units(&positions, encoding).map_err(value_error)
            }))
        })
    }

    fn py_from_units(
        &self,
        py: Python<'_>,
        units: Vec<(PyUnit, PyUnit)>,
        encoding: &str,
    ) -> PyResult<Vec<Py<PyAny>>> {
        let encoding: Encoding = encoding.parse().map_err(value_error)?;
        let units: Vec<_> = units.into_iter().map(|(l, c)| (l.0, c.0)).collect();
        let positions =
            py.detach(|| guarded(AssertUnwindSafe(|| Ok(self.from_units(&units, encoding)))))?;
        positions.into_iter().map(|p| py_position(py, p)).collect()
    }

    fn py_applied(&self, py: Python<'_>, batch: Vec<PyTextEdit>) -> PyResult<RopeText> {
        let edits = batch
            .into_iter()
            .map(proto::TextEdit::try_from)
            .collect::<PyResult<Vec<_>>>()?;
        let snapshot = anchored(py, || {
            py.detach(|| guarded(AssertUnwindSafe(|| self.applied(&edits).map_err(value_error))))
        })?;
        Ok(RopeText { snapshot })
    }
}

/// An external `(line, col)` value: any int outside `u32` (negative or past
/// 32 bits, however large) is a `ValueError`, never an `OverflowError`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct PyUnit(u32);

impl<'a, 'py> FromPyObject<'a, 'py> for PyUnit {
    type Error = PyErr;

    fn extract(ob: Borrowed<'a, 'py, PyAny>) -> PyResult<Self> {
        let int = ob.cast::<PyInt>()?;
        int.extract::<u32>().map(PyUnit).map_err(|_| {
            PyValueError::new_err(format!("{} is not a 32-bit unsigned value", int.as_any()))
        })
    }
}

/// A `kelpye.interfaces.text.text.Position` as Python passes it, read by
/// attribute like the `proto` types but in `u64`.
#[derive(Clone, Copy, Debug, PartialEq, Eq, FromPyObject)]
pub(crate) struct PyPosition {
    pub line: u64,
    pub col: u64,
}

/// A `Range` of `PyPosition`s.
#[derive(Clone, Copy, Debug, PartialEq, Eq, FromPyObject)]
pub(crate) struct PyRange {
    pub start: PyPosition,
    pub end: PyPosition,
}

/// A `TextEdit` with a `PyRange`.
#[derive(Clone, Debug, PartialEq, Eq, FromPyObject)]
pub(crate) struct PyTextEdit {
    pub range: PyRange,
    pub text: String,
}

/// A Buffer's text. Frozen: edits go through the shared rope, so a
/// `RopeStorage` is safe to share with worker threads.
#[pyclass(frozen, module = "kelpye._native")]
pub struct RopeStorage {
    shared: Arc<RopeShared>,
}

impl RopeStorage {
    /// For Rust consumers holding a `&Bound<RopeStorage>`.
    pub fn shared(&self) -> &Arc<RopeShared> {
        &self.shared
    }
}

#[pymethods]
impl RopeStorage {
    #[new]
    #[pyo3(signature = (text = ""))]
    fn new(text: &str) -> PyResult<Self> {
        guarded(|| {
            Ok(Self {
                shared: Arc::new(RopeShared::new(text)),
            })
        })
    }

    /// Instrumented as `native.rope.apply`. Returns a tuple of `TextEdit`.
    fn apply(&self, py: Python<'_>, batch: Vec<PyTextEdit>) -> PyResult<Py<PyTuple>> {
        let edits = batch
            .into_iter()
            .map(proto::TextEdit::try_from)
            .collect::<PyResult<Vec<_>>>()?;
        let shared = &self.shared;
        let inverse = anchored(py, || {
            py.detach(|| {
                guarded(AssertUnwindSafe(|| {
                    shared.apply(&edits).map_err(value_error)
                }))
            })
        })?;
        let items = inverse
            .into_iter()
            .map(|e| py_text_edit(py, e))
            .collect::<PyResult<Vec<_>>>()?;
        Ok(PyTuple::new(py, items)?.unbind())
    }

    fn snapshot(&self) -> RopeText {
        RopeText {
            snapshot: self.shared.snapshot(),
        }
    }

    fn shared_text(&self) -> syntax::SharedText {
        syntax::SharedText::new(Arc::clone(&self.shared))
    }

    #[getter]
    fn line_count(&self) -> usize {
        self.shared.snapshot().rope().len_lines()
    }

    fn line(&self, index: isize) -> PyResult<String> {
        self.shared.snapshot().py_line(index)
    }

    fn lines(&self, start: isize, stop: isize) -> PyResult<Vec<String>> {
        self.shared.snapshot().py_lines(start, stop)
    }

    fn slice(&self, range: PyRange) -> PyResult<String> {
        self.shared.snapshot().py_slice(range)
    }

    fn __str__(&self) -> String {
        self.shared.snapshot().rope().to_string()
    }

    fn offset_of(&self, pos: PyPosition) -> PyResult<usize> {
        self.shared.snapshot().py_offset(pos)
    }

    fn position_at(&self, py: Python<'_>, offset: isize) -> PyResult<Py<PyAny>> {
        self.shared.snapshot().py_position_at(py, offset)
    }

    fn clamp(&self, py: Python<'_>, pos: PyPosition) -> PyResult<Py<PyAny>> {
        self.shared.snapshot().py_clamp(py, pos)
    }

    /// `encoding` is a `PositionEncoding` value.
    fn to_units(
        &self,
        py: Python<'_>,
        positions: Vec<PyPosition>,
        encoding: &str,
    ) -> PyResult<Vec<(usize, usize)>> {
        self.shared.snapshot().py_to_units(py, positions, encoding)
    }

    fn from_units(
        &self,
        py: Python<'_>,
        units: Vec<(PyUnit, PyUnit)>,
        encoding: &str,
    ) -> PyResult<Vec<Py<PyAny>>> {
        self.shared.snapshot().py_from_units(py, units, encoding)
    }

    fn applied(&self, py: Python<'_>, batch: Vec<PyTextEdit>) -> PyResult<RopeText> {
        self.shared.snapshot().py_applied(py, batch)
    }
}

/// An immutable revision of a `RopeStorage`.
#[pyclass(frozen, module = "kelpye._native")]
pub struct RopeText {
    snapshot: RopeSnapshot,
}

#[pymethods]
impl RopeText {
    #[getter]
    fn line_count(&self) -> usize {
        self.snapshot.rope().len_lines()
    }

    fn line(&self, index: isize) -> PyResult<String> {
        self.snapshot.py_line(index)
    }

    fn lines(&self, start: isize, stop: isize) -> PyResult<Vec<String>> {
        self.snapshot.py_lines(start, stop)
    }

    fn slice(&self, range: PyRange) -> PyResult<String> {
        self.snapshot.py_slice(range)
    }

    fn __str__(&self) -> String {
        self.snapshot.rope().to_string()
    }

    fn offset_of(&self, pos: PyPosition) -> PyResult<usize> {
        self.snapshot.py_offset(pos)
    }

    fn position_at(&self, py: Python<'_>, offset: isize) -> PyResult<Py<PyAny>> {
        self.snapshot.py_position_at(py, offset)
    }

    fn clamp(&self, py: Python<'_>, pos: PyPosition) -> PyResult<Py<PyAny>> {
        self.snapshot.py_clamp(py, pos)
    }

    /// `encoding` is a `PositionEncoding` value.
    fn to_units(
        &self,
        py: Python<'_>,
        positions: Vec<PyPosition>,
        encoding: &str,
    ) -> PyResult<Vec<(usize, usize)>> {
        self.snapshot.py_to_units(py, positions, encoding)
    }

    fn from_units(
        &self,
        py: Python<'_>,
        units: Vec<(PyUnit, PyUnit)>,
        encoding: &str,
    ) -> PyResult<Vec<Py<PyAny>>> {
        self.snapshot.py_from_units(py, units, encoding)
    }

    fn applied(&self, py: Python<'_>, batch: Vec<PyTextEdit>) -> PyResult<RopeText> {
        self.snapshot.py_applied(py, batch)
    }
}

/// See `trace::start`. `anchor()` returns the active Python span's
/// `(trace_id, span_id)`, or `None` when nothing may be recorded (no span,
/// or a secret Prompt is active). See `anchored` for an `anchor()` that
/// raises.
#[pyfunction]
pub fn trace_start(now_ns: u64, max_spans: usize, anchor: Py<PyAny>) {
    *anchor_fn() = Some(anchor);
    ANCHOR_REPORTED.store(false, Ordering::Relaxed);
    trace::start(now_ns, max_spans);
}

#[pyfunction]
pub fn trace_stop() {
    trace::stop();
    anchor_fn().take();
}

/// Each span as the `NativeSpan` tuple in `_native.pyi`.
#[pyfunction]
pub fn drain_spans(py: Python<'_>) -> PyResult<Vec<Py<PyTuple>>> {
    trace::drain()
        .into_iter()
        .map(|s| {
            let attrs = s
                .attrs
                .iter()
                .map(|(key, value)| match value {
                    AttrValue::Int(v) => (*key, *v).into_pyobject(py).map(|t| t.into_any()),
                    AttrValue::Float(v) => (*key, *v).into_pyobject(py).map(|t| t.into_any()),
                    AttrValue::Bool(v) => (*key, *v).into_pyobject(py).map(|t| t.into_any()),
                    AttrValue::Label(v) => (*key, &**v).into_pyobject(py).map(|t| t.into_any()),
                })
                .collect::<PyResult<Vec<_>>>()?;
            let fields = (
                s.id,
                s.parent,
                s.anchor.trace_id,
                s.anchor.span_id,
                s.name,
                s.start_ns,
                s.duration_ns,
                PyTuple::new(py, attrs)?,
                s.failed,
            );
            Ok(fields.into_pyobject(py)?.unbind())
        })
        .collect()
}

/// One `FlexNode` as Python passes it: `(parent, kind, gap, grow, shrink,
/// basis)`, `parent` -1 for the root, `kind` 0 leaf, 1 row, 2 column.
type PyFlexNode = (i64, i64, i64, f32, f32, i64);

fn flex_node(i: usize, (parent, kind, gap, grow, shrink, basis): PyFlexNode) -> PyResult<FlexNode> {
    let bad = |what: String| PyValueError::new_err(format!("flex node {i}: {what}"));
    let cells = |what: &str, v: i64| u16::try_from(v).map_err(|_| bad(format!("{what} {v} is not 0..=65535")));
    let parent = match parent {
        -1 => None,
        p => Some(usize::try_from(p).map_err(|_| bad(format!("parent {p}")))?),
    };
    let kind = match kind {
        0 => NodeKind::Leaf,
        1 => NodeKind::Split { direction: FlexDirection::Row, gap: cells("gap", gap)? },
        2 => NodeKind::Split { direction: FlexDirection::Column, gap: cells("gap", gap)? },
        k => return Err(bad(format!("kind {k}"))),
    };
    Ok(FlexNode { parent, kind, item: FlexItem { grow, shrink, basis: cells("basis", basis)? } })
}

/// Lays out a flex tree (`interfaces::flex`): one `(top, left, width,
/// height)` per node, absolute, in the nodes' order. ValueError for an
/// invalid tree.
#[pyfunction]
pub fn flex_layout(py: Python<'_>, nodes: Vec<PyFlexNode>, width: u16, height: u16) -> PyResult<Vec<(u16, u16, u16, u16)>> {
    let nodes = nodes.into_iter().enumerate().map(|(i, n)| flex_node(i, n)).collect::<PyResult<Vec<_>>>()?;
    let rects = anchored(py, || {
        guarded(AssertUnwindSafe(|| TaffyFlex.layout(&nodes, width, height).map_err(|e| value_error(format!("{e:?}")))))
    })?;
    Ok(rects.into_iter().map(|r| (r.top, r.left, r.width, r.height)).collect())
}
