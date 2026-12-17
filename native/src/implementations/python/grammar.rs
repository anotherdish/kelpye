//! `GrammarStore`, `GrammarLoader` and `GrammarError` in `kelpye._native` (typed in
//! `src/kelpye/_native.pyi`): the `syntax` Plugin's way into
//! `interfaces::grammar`.
//!
//! Every method releases the GIL for its whole run (`Python::detach`) and
//! runs anchored (`super::anchored`), so its `native.grammar.*` spans hang
//! under the calling Python span. `install` blocks on the network: callers
//! run it on a worker thread (`asyncio.to_thread`). Every failure raises
//! `GrammarError`.

use std::panic::AssertUnwindSafe;
use std::path::PathBuf;
use std::sync::Arc;

use pyo3::exceptions::{PyException, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyTuple;

use crate::implementations::grammar::PackGrammars;
use crate::interfaces::grammar;

/// Raised by every `GrammarStore` method. `kind` names the
/// `interfaces::grammar::GrammarError` variant (`FailureKind` in
/// `_native.pyi`); `str()` is `"<kind>: <reason>"`.
#[pyclass(extends = PyException, frozen, module = "kelpye._native")]
pub struct GrammarError {
    #[pyo3(get)]
    kind: String,
    #[pyo3(get)]
    reason: String,
}

const KINDS: [&str; 8] = [
    "invalid-name",
    "invalid-source",
    "unknown",
    "not-installed",
    "network",
    "integrity",
    "cache",
    "load",
];

#[pymethods]
impl GrammarError {
    #[new]
    fn new(kind: String, reason: String) -> PyResult<Self> {
        if !KINDS.contains(&kind.as_str()) {
            return Err(PyValueError::new_err(format!(
                "not a grammar failure kind: {kind:.40}"
            )));
        }
        Ok(Self { kind, reason })
    }

    fn __str__(&self) -> String {
        format!("{}: {}", self.kind, self.reason)
    }
}

pub(super) fn to_py(e: grammar::GrammarError) -> PyErr {
    use grammar::GrammarError as E;
    let (kind, reason) = match e {
        E::InvalidName(s) => ("invalid-name", s),
        E::InvalidSource(s) => ("invalid-source", s),
        E::Unknown(s) => ("unknown", s),
        E::NotInstalled(s) => ("not-installed", s),
        E::Network(s) => ("network", s),
        E::Integrity(s) => ("integrity", s),
        E::Cache(s) => ("cache", s),
        E::Load(s) => ("load", s),
    };
    PyErr::new::<GrammarError, _>((kind.to_owned(), reason))
}

/// Runs `f` without the GIL and anchored, a panic raised as an error.
fn call<T: Send>(
    py: Python<'_>,
    f: impl FnOnce() -> Result<T, grammar::GrammarError> + Send,
) -> PyResult<T> {
    super::anchored(py, || {
        py.detach(|| super::guarded(AssertUnwindSafe(|| f().map_err(to_py))))
    })
}

type PyTrust = (&'static str, String);

fn py_trust(trust: &grammar::Trust) -> PyTrust {
    match trust {
        grammar::Trust::Embedded { version } => ("embedded", version.clone()),
        grammar::Trust::StaleTable {
            crate_version,
            table_version,
        } => (
            "stale-table",
            format!("{crate_version} (built-in digests are for {table_version})"),
        ),
        grammar::Trust::CustomManifest => ("custom-manifest", String::new()),
    }
}

fn py_source(source: &grammar::Source) -> String {
    match source {
        grammar::Source::Release => "release".to_owned(),
        grammar::Source::Url(url) => url.clone(),
        grammar::Source::Directory(path) => path.to_string_lossy().into_owned(),
    }
}

fn source_of(source: Option<String>) -> grammar::Source {
    match source {
        None => grammar::Source::Release,
        Some(s) if s.contains("://") => grammar::Source::Url(s),
        Some(s) => grammar::Source::Directory(PathBuf::from(s)),
    }
}

fn py_inventory(py: Python<'_>, inv: grammar::Inventory) -> PyResult<Py<PyTuple>> {
    let grammars = inv
        .grammars
        .into_iter()
        .map(|g| {
            let origin = g
                .origin
                .map(|o| (py_source(&o.source), py_trust(&o.trust), o.bundle_sha256));
            (
                g.name.as_str().to_owned(),
                g.installed,
                origin,
                g.license,
                g.repo,
                g.rev,
            )
                .into_pyobject(py)
        })
        .collect::<PyResult<Vec<_>>>()?;
    let fields = (
        inv.pack_version,
        py_trust(&inv.trust),
        inv.cache_dir.to_string_lossy().into_owned(),
        PyTuple::new(py, grammars)?,
    );
    Ok(fields.into_pyobject(py)?.unbind())
}

fn load(py: Python<'_>, store: &Arc<dyn grammar::GrammarStore>, name: &str) -> PyResult<u32> {
    let name = grammar::GrammarName::parse(name).map_err(to_py)?;
    call(py, || {
        store
            .language(&name)
            .map(|language| u32::try_from(language.abi_version()).unwrap_or(u32::MAX))
    })
}

/// One grammar cache. Only the `syntax` Plugin holds one: everyone else
/// gets its `GrammarLoader`.
#[pyclass(frozen, module = "kelpye._native")]
pub struct GrammarStore {
    store: Arc<dyn grammar::GrammarStore>,
}

#[pymethods]
impl GrammarStore {
    #[new]
    #[pyo3(signature = (cache_dir = None))]
    fn new(py: Python<'_>, cache_dir: Option<PathBuf>) -> PyResult<Self> {
        let store = call(py, || PackGrammars::new(cache_dir.as_deref()))?;
        Ok(Self {
            store: Arc::new(store),
        })
    }

    fn trust(&self, py: Python<'_>) -> PyResult<PyTrust> {
        call(py, || Ok(py_trust(&self.store.trust())))
    }

    fn inventory(&self, py: Python<'_>) -> PyResult<Py<PyTuple>> {
        let inv = call(py, || self.store.inventory())?;
        py_inventory(py, inv)
    }

    #[pyo3(signature = (names, source = None, *, require_embedded = false))]
    fn install(
        &self,
        py: Python<'_>,
        names: Vec<String>,
        source: Option<String>,
        require_embedded: bool,
    ) -> PyResult<Py<PyTuple>> {
        let names = names
            .iter()
            .map(|n| grammar::GrammarName::parse(n))
            .collect::<Result<Vec<_>, _>>()
            .map_err(to_py)?;
        let source = source_of(source);
        let report = call(py, || self.store.install(&names, &source, require_embedded))?;
        let installed = report
            .installed
            .into_iter()
            .map(|(name, sha)| (name.as_str().to_owned(), sha).into_pyobject(py))
            .collect::<PyResult<Vec<_>>>()?;
        let fields = (
            py_source(&report.source),
            py_trust(&report.trust),
            report.bundle_sha256,
            PyTuple::new(py, installed)?,
        );
        Ok(fields.into_pyobject(py)?.unbind())
    }

    fn load(&self, py: Python<'_>, name: &str) -> PyResult<u32> {
        load(py, &self.store, name)
    }

    fn clean(&self, py: Python<'_>) -> PyResult<Vec<String>> {
        let removed = call(py, || self.store.clean())?;
        Ok(removed.iter().map(|n| n.as_str().to_owned()).collect())
    }

    /// The load-only handle over this store.
    fn loader(&self) -> GrammarLoader {
        GrammarLoader {
            store: Arc::clone(&self.store),
        }
    }
}

/// A store's load-only side: what the `Grammars` Service hands to other
/// Plugins and engines. It can't install or clean.
#[pyclass(frozen, module = "kelpye._native")]
pub struct GrammarLoader {
    store: Arc<dyn grammar::GrammarStore>,
}

impl GrammarLoader {
    /// For Rust consumers holding a `&Bound<GrammarLoader>`, such as a
    /// highlighter loading a Grammar by name.
    pub fn language(
        &self,
        name: &grammar::GrammarName,
    ) -> Result<tree_sitter::Language, grammar::GrammarError> {
        self.store.language(name)
    }
}

#[pymethods]
impl GrammarLoader {
    fn inventory(&self, py: Python<'_>) -> PyResult<Py<PyTuple>> {
        let inv = call(py, || self.store.inventory())?;
        py_inventory(py, inv)
    }

    fn load(&self, py: Python<'_>, name: &str) -> PyResult<u32> {
        load(py, &self.store, name)
    }

    fn detect(&self, file_name: &str) -> Option<String> {
        crate::implementations::grammar::detect(file_name).map(|n| n.as_str().to_owned())
    }
}
