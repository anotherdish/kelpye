//! Native data engines for kelpye (ADR 0008).
//!
//! Nothing is implemented yet. Engines added here sit behind the
//! interfaces in `kelpye.implementations.core.interfaces`.
//!
//! Rules for every function exposed to Python:
//! - Take and return the types in `proto`. They derive `FromPyObject`, so
//!   they are read straight from the Python dataclasses of the same names.
//! - Never let a panic escape. PyO3 turns a panic into `PanicException`,
//!   which is a `BaseException` and would skip the core's error isolation.
//!   Catch it (`std::panic::catch_unwind`) and return a normal `PyErr`.

/// Generated from `proto/kelpye/v1` by `buf generate`. Do not edit.
#[allow(dead_code)]
pub mod proto {
    include!("gen/kelpye/v1/kelpye.v1.rs");
}

#[pyo3::pymodule]
mod _native {}
