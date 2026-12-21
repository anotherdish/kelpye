//! Native data engines for kelpye, imported in Python as `kelpye._native`.
//!
//! `interfaces` is what Rust code may rely on (no pyo3 or storage-crate
//! types); `implementations` holds the engines and their Python glue.
//!
//! Rules for every function exposed to Python:
//! - Hot-path calls take and return primitives, or the `Position`, `Range`
//!   and `TextEdit` values their interface names. Structured data uses the
//!   types in `proto`: they derive `FromPyObject`, so they are read straight
//!   from the Python dataclasses of the same names, and are returned as
//!   those dataclasses. Positions coming in are the exception: the glue
//!   reads them wider than `proto`'s `u32` (`PyPosition`), so an
//!   out-of-range one gets its protocol answer, not `OverflowError`. Private glue (draining trace spans) may use tuples,
//!   typed in `_native.pyi`.
//! - Never call Python, block on Python, or hold the GIL on a worker thread
//!   or inside an `EditObserver`.
//! - Never let a panic escape. PyO3 turns a panic into `PanicException`,
//!   which is a `BaseException` and would skip the core's error isolation.
//!   Catch it (`std::panic::catch_unwind`) and return a normal `PyErr`.

pub mod implementations;
pub mod interfaces;

/// Generated from `proto/kelpye/v1` by `buf generate`. Do not edit.
#[allow(dead_code)]
pub mod proto {
    include!("gen/kelpye/v1/kelpye.v1.rs");
}

#[pyo3::pymodule]
mod _native {
    #[pymodule_export]
    use crate::implementations::python::grammar::{GrammarError, GrammarLoader, GrammarStore};
    #[pymodule_export]
    use crate::implementations::python::syntax::{
        HighlightQuery, QueryError, SharedText, SyntaxDocument, SyntaxEngine,
    };
    #[pymodule_export]
    use crate::implementations::python::{
        RopeStorage, RopeText, drain_spans, flex_layout, trace_start, trace_stop,
    };

    #[pymodule_init]
    fn init(_m: &pyo3::Bound<'_, pyo3::types::PyModule>) -> pyo3::PyResult<()> {
        crate::implementations::trace::install();
        Ok(())
    }
}
