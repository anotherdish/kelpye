//! `PackGrammars`: the `GrammarStore` (interfaces/grammar.rs) over
//! tree-sitter-language-pack.
//!
//! Implementation contract:
//! - Loads only through `Pack::language_cache_only`. `Pack::language`,
//!   `Pack::parser`, `Pack::process` and `Pack::download*` fetch on a miss
//!   and are never called.
//! - Installs by fetching a release's `parsers.json` and the platform's
//!   bundle itself (`native.grammar.fetch`) into a private (0700) staging
//!   directory, then handing that directory to
//!   `DownloadManager::install_from_dir` (`native.grammar.verify`), which
//!   checks the bundle against the manifest and the compiled-in digests
//!   before writing anything. So a mirror (`Source::Url`) gets the same
//!   verification as the release host, without the pack's process-wide
//!   `TREE_SITTER_LANGUAGE_PACK_MANIFEST_URL`. Staging is removed after.
//!   A bundle the cache already holds under the manifest's digest
//!   (`bundles/`) is staged from there, not fetched again;
//!   `install_from_dir` verifies it again either way.
//! - Installs into one cache serialize across processes on a `flock` of
//!   its version directory (unix), and look at what is missing again once
//!   they hold it, so a second install of the same Grammars fetches nothing.
//! - `require_embedded` is checked against `bundle_trust()` before fetching,
//!   and again just before and just after `install_from_dir` (which takes
//!   the cache lock itself, so this store can't hold it around the call);
//!   a trust that changed under the install removes what it unpacked. So a
//!   change to the environment between asking and installing can't weaken it.
//! - Every load builds a fresh `Pack`, whose registry hasn't loaded the
//!   Grammar yet, so the library is verified again before it is handed out.
//! - Before using a cache, it checks every directory from `/` down to the
//!   cache directory (above the base, as the base resolves): each must be
//!   owned by this user or root, and not writable by other users. Writable by
//!   its group is allowed only when that group is this user's private group
//!   (this user's primary group in `/etc/group` with no members but this
//!   user, and no other `/etc/passwd` entry has it as primary). Writable by
//!   everyone is allowed only above the base and with the sticky bit (`/tmp`),
//!   where no other user can rename or remove what this user owns in it.
//! - The pack loads, before its verified cache and without verifying it, any
//!   library in `TREE_SITTER_LANGUAGE_PACK_LIBS_DIR` or else in the
//!   `<build dir>/tree-sitter-language-pack-<hash>/out/libs` its build script
//!   compiled in (`build.rs` passes the build dir). This build compiles no
//!   grammar there, so while either holds any file, or can't be read, loads
//!   and the inventory are `Integrity`, naming the directory.
//! - Fetching: `https` only, redirects only to `https`, the platform's
//!   trust store, a timeout per request, the manifest capped at 1 MiB and
//!   the bundle at the manifest's `size` (itself capped at 256 MiB). The
//!   bundle is fetched from the source directory by the file name the
//!   manifest's `url` ends in, never from that URL; a name that isn't a
//!   plain file name after percent-decoding is refused. TLS roots follow
//!   `TREE_SITTER_LANGUAGE_PACK_TLS_ROOTS` as the pack's own fetches do.
//! - Before any IO, names are checked against the build's own list
//!   (`language_source`; `Pack::has_language` reads the cache), so `Unknown`
//!   needs no manifest.
//! - `Origin`s are kept in `kelpye-origins.json` in the cache's version
//!   directory, written atomically after each install and removed by
//!   `clean`. It is informational: verification never reads it.
//!
//! Dependency contract (tree-sitter-language-pack 2.2, `download` feature):
//! - Assumptions: `install_from_dir` verifies the bundle against the
//!   manifest's SHA-256 and, when `bundle_trust()` is `Embedded`, against
//!   the table compiled into the crate, before writing to the cache; it
//!   records each unpacked library's SHA-256 (a sidecar in the default
//!   cache root, else a ledger under that root) from the bytes it wrote.
//!   `language_cache_only` never touches the network, and before `dlopen`
//!   re-hashes a library from the cache against that record, refusing (and
//!   deleting) one that is missing a record, mismatched or not a regular
//!   file; a library in its unverified directories (above) is loaded first,
//!   unchecked. Library file names are `library_file_name`'s. A
//!   cache directory not owned by this user (or root), or group/other
//!   writable, is refused. Mutations hold `<version dir>/.download.lock`
//!   (`flock`), so installs serialize across processes on a local
//!   filesystem. `PackConfig::cache_dir` is a base: the pack appends
//!   `tree-sitter-language-pack/v<version>/libs`.
//! - Environment the pack reads, which this store doesn't override:
//!   `TREE_SITTER_LANGUAGE_PACK_CACHE_DIR` (the default cache root, where
//!   records for every cache directory live) and
//!   `TREE_SITTER_LANGUAGE_PACK_MANIFEST_URL` (turns trust to
//!   `CustomManifest`, which `install_from_dir` then honours too).
//! - Boundary crossings: HTTPS GETs to the `Source` host for two files,
//!   with no credentials and nothing about the user beyond the request
//!   itself. Libraries the bundle holds are native code run in kelpye's
//!   process once loaded: the digest checks above are the only gate.
//! - Failure mapping: `Error::LanguageNotFound` → `Unknown`;
//!   `CacheMiss` → `NotInstalled`; `Download` and our own fetch errors
//!   (DNS, TLS, HTTP status, timeout, over the size cap, a manifest for
//!   another version or with no bundle for this platform), `Json` (a
//!   manifest that doesn't parse) and `AcquisitionTimeout` → `Network`;
//!   `ChecksumMismatch`, `UntrustedBundle`, `UntrustedLibrary` →
//!   `Integrity`; cache-directory refusals, `CacheLock`, `LockPoisoned`, `Config`
//!   and IO → `Cache`; `DynamicLoad`, `NullLanguagePointer`, `ParserSetup` →
//!   `Load`.

use std::collections::{HashMap, HashSet};
use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Mutex, PoisonError};
use std::time::Duration;

use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use tracing::field::Empty;
use tree_sitter_language_pack::download::ParserManifest;
use tree_sitter_language_pack::{
    BundleTrust, DownloadManager, Error as PackError, Pack, PackConfig, library_file_name,
};

use crate::interfaces::grammar::{
    GrammarError, GrammarInfo, GrammarName, GrammarStore, InstallReport, Inventory, Origin, Source,
    Trust,
};

const RELEASE_BASE: &str =
    "https://github.com/xberg-io/tree-sitter-language-pack/releases/download";
const MANIFEST: &str = "parsers.json";
const MAX_MANIFEST_BYTES: u64 = 1 << 20;
const MAX_BUNDLE_BYTES: u64 = 256 << 20;
const MAX_URL_LEN: usize = 2048;
const MAX_ORIGINS_BYTES: u64 = 4 << 20;
const CONNECT_TIMEOUT: Duration = Duration::from_secs(30);
const MANIFEST_TIMEOUT: Duration = Duration::from_secs(60);
const BUNDLE_TIMEOUT: Duration = Duration::from_secs(600);
const ORIGINS: &str = "kelpye-origins.json";
const TLS_ROOTS_ENV: &str = "TREE_SITTER_LANGUAGE_PACK_TLS_ROOTS";
const LIBS_DIR_ENV: &str = "TREE_SITTER_LANGUAGE_PACK_LIBS_DIR";
/// The build dir of this build's packages (`build.rs`).
const CARGO_BUILD_DIR: &str = env!("KELPYE_CARGO_BUILD_DIR");

static SEQ: AtomicU64 = AtomicU64::new(0);

pub struct PackGrammars {
    /// The pack release this build installs, as its cache paths spell it.
    version: String,
    /// `PackConfig::cache_dir`: the cache is `<base>/tree-sitter-language-pack/v<version>`.
    base: PathBuf,
    /// Serializes this store's installs and cleans.
    busy: Mutex<()>,
}

/// The Grammar the pack uses for a file named `file_name` (no directory),
/// by its extension or name, installed or not.
pub fn detect(file_name: &str) -> Option<GrammarName> {
    if file_name.contains(['/', '\\']) {
        return None;
    }
    tree_sitter_language_pack::detect_language_from_path(file_name)
        .and_then(|name| GrammarName::parse(name).ok())
}

impl PackGrammars {
    /// A store whose cache lives under `base`, or the pack's default
    /// cache root when None.
    pub fn new(base: Option<&Path>) -> Result<Self, GrammarError> {
        let pack = match base {
            Some(b) if !b.is_absolute() => {
                return Err(GrammarError::Cache(format!(
                    "{} is not an absolute path",
                    b.display()
                )));
            }
            Some(b) => Pack::with_config(PackConfig {
                cache_dir: Some(b.to_path_buf()),
                ..PackConfig::default()
            })
            .map_err(cache_error)?,
            None => Pack::new(),
        };
        // `<base>/tree-sitter-language-pack/v<version>/libs`
        let libs = PathBuf::from(pack.cache_dir().map_err(cache_error)?);
        let version_dir = libs.parent();
        let version = version_dir
            .and_then(Path::file_name)
            .and_then(|n| n.to_str())
            .and_then(|n| n.strip_prefix('v'));
        let base = version_dir.and_then(Path::parent).and_then(Path::parent);
        let (Some(version), Some(base)) = (version, base) else {
            return Err(GrammarError::Cache(format!(
                "unexpected cache layout: {}",
                libs.display()
            )));
        };
        let store = Self {
            version: version.to_owned(),
            base: base.to_path_buf(),
            busy: Mutex::new(()),
        };
        store.check_dirs()?;
        Ok(store)
    }

    fn version_dir(&self) -> PathBuf {
        self.base
            .join("tree-sitter-language-pack")
            .join(format!("v{}", self.version))
    }

    fn cache_dir(&self) -> PathBuf {
        self.version_dir().join("libs")
    }

    fn manager(&self) -> DownloadManager {
        DownloadManager::with_cache_dir(&self.version, self.cache_dir())
    }

    /// Every existing directory from `/` down to the cache directory must be
    /// one no other user can write to (the implementation contract above).
    fn check_dirs(&self) -> Result<(), GrammarError> {
        // The nearest existing directory at or above the base, resolved, and those above it.
        let mut nearest = self.base.as_path();
        let real = loop {
            match fs::canonicalize(nearest) {
                Ok(real) => break real,
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                    nearest = nearest.parent().ok_or_else(|| io_error(nearest, &e))?;
                }
                Err(e) => return Err(io_error(nearest, &e)),
            }
        };
        let base_exists = nearest == self.base;
        for (i, dir) in real.ancestors().enumerate() {
            let meta = fs::metadata(dir).map_err(|e| io_error(dir, &e))?;
            check_dir(dir, &meta, !(i == 0 && base_exists), &private_group)?;
        }
        if !base_exists {
            return Ok(());
        }
        let tslp = self.base.join("tree-sitter-language-pack");
        for dir in [tslp, self.version_dir(), self.cache_dir()] {
            match fs::metadata(&dir) {
                Ok(meta) => check_dir(&dir, &meta, false, &private_group)?,
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(()),
                Err(e) => return Err(io_error(&dir, &e)),
            }
        }
        Ok(())
    }

    /// Creates the cache's version directory, private, then checks the
    /// directories above it again.
    fn make_version_dir(&self) -> Result<PathBuf, GrammarError> {
        let dir = self.version_dir();
        let mut builder = fs::DirBuilder::new();
        builder.recursive(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::DirBuilderExt;
            builder.mode(0o700);
        }
        builder.create(&dir).map_err(|e| io_error(&dir, &e))?;
        self.check_dirs()?;
        Ok(dir)
    }

    /// Where the pack records the digest a library in this cache was
    /// installed with: the sidecar in its default cache root, else the
    /// ledger under that root (the dependency contract above).
    fn anchor(&self) -> Option<Anchor> {
        let default = DownloadManager::default_cache_dir(&self.version).ok()?;
        if same_directory(&self.cache_dir(), &default) {
            Some(Anchor::Sidecar)
        } else {
            Some(Anchor::Ledger(default.parent()?.join("ledger")))
        }
    }

    fn origins_path(&self) -> PathBuf {
        self.version_dir().join(ORIGINS)
    }

    /// The recorded `Origin`s, with the library digest each was recorded
    /// for. Unreadable records read as none: they are informational.
    fn read_origins(&self) -> HashMap<String, (Origin, String)> {
        let path = self.origins_path();
        let Ok(meta) = fs::symlink_metadata(&path) else {
            return HashMap::new();
        };
        if !meta.is_file() || meta.len() > MAX_ORIGINS_BYTES {
            return HashMap::new();
        }
        let parsed: Option<Value> = fs::read(&path)
            .ok()
            .and_then(|b| serde_json::from_slice(&b).ok());
        let Some(Value::Object(map)) = parsed else {
            return HashMap::new();
        };
        map.into_iter()
            .filter_map(|(name, v)| Some((name, origin_from_json(&v)?)))
            .collect()
    }

    fn write_origins(
        &self,
        origins: &HashMap<String, (Origin, String)>,
    ) -> Result<(), GrammarError> {
        let map: serde_json::Map<String, Value> = origins
            .iter()
            .map(|(name, (o, lib))| (name.clone(), origin_to_json(o, lib)))
            .collect();
        let path = self.origins_path();
        let tmp = path.with_file_name(format!(
            ".{ORIGINS}.{}.{}.tmp",
            std::process::id(),
            SEQ.fetch_add(1, Ordering::Relaxed)
        ));
        let bytes = serde_json::to_vec(&Value::Object(map))
            .map_err(|e| GrammarError::Cache(e.to_string()))?;
        fs::write(&tmp, bytes)
            .and_then(|()| fs::rename(&tmp, &path))
            .map_err(|e| {
                let _ = fs::remove_file(&tmp);
                io_error(&path, &e)
            })
    }

    /// Fetches the release's manifest and this platform's bundle into a
    /// staging directory and installs `missing` from it with the pack's
    /// `install_from_dir`. Returns the trust the bundle was verified with
    /// and its SHA-256.
    fn install_missing(
        &self,
        missing: &[String],
        from: &Location,
        require_embedded: bool,
    ) -> Result<(Trust, String), GrammarError> {
        let manager = self.manager();
        let embedded_or_refuse = |m: &DownloadManager| match trust_of(
            m.bundle_trust(),
            &self.version,
        ) {
            t @ Trust::Embedded { .. } => Ok(t),
            t if require_embedded => Err(GrammarError::Integrity(format!(
                "installing without asking needs the bundle checked against a digest built into kelpye, but its trust is {}",
                trust_name(&t)
            ))),
            t => Ok(t),
        };
        embedded_or_refuse(&manager)?;
        let staging = Staging::new(&self.make_version_dir()?)?;
        let agent = matches!(from, Location::Http(_)).then(agent);
        let manifest_bytes = fetch(
            agent.as_ref(),
            from,
            MANIFEST,
            MAX_MANIFEST_BYTES,
            MANIFEST_TIMEOUT,
        )?;
        let manifest: ParserManifest = serde_json::from_slice(&manifest_bytes)
            .map_err(|e| GrammarError::Network(format!("the release manifest isn't valid: {e}")))?;
        if manifest.version != self.version {
            return Err(GrammarError::Network(format!(
                "the release manifest is for version {:.40}, but this build installs {}",
                manifest.version, self.version
            )));
        }
        let platform = platform_key();
        let bundle = manifest.platforms.get(&platform).ok_or_else(|| {
            GrammarError::Network(format!("the release has no grammar bundle for {platform}"))
        })?;
        if !is_sha256(&bundle.sha256) {
            return Err(GrammarError::Integrity(
                "the release manifest's bundle digest isn't a SHA-256".into(),
            ));
        }
        if bundle.size > MAX_BUNDLE_BYTES {
            return Err(GrammarError::Network(format!(
                "the release manifest says its bundle is {} bytes, over the {MAX_BUNDLE_BYTES} kelpye accepts",
                bundle.size
            )));
        }
        let file = bundle_file_name(&bundle.url)?;
        let staged = staging.0.join(&file);
        write_file(&staging.0.join(MANIFEST), &manifest_bytes)?;
        let cached = self
            .version_dir()
            .join("bundles")
            .join(format!("{platform}-{}.tar.zst", bundle.sha256));
        if !copy_cached(&cached, &staged, bundle.size)? {
            let data = fetch(agent.as_ref(), from, &file, bundle.size, BUNDLE_TIMEOUT)?;
            write_file(&staged, &data)?;
        }

        let verify = tracing::info_span!(
            "native.grammar.verify",
            grammars = missing.len() as u64,
            failed = Empty
        );
        let trust = traced(&verify, || {
            let trust = embedded_or_refuse(&manager)?;
            let names: Vec<&str> = missing.iter().map(String::as_str).collect();
            manager
                .install_from_dir(&staging.0, &names)
                .map_err(pack_error)?;
            // The trust is read from the environment as the bundle is verified:
            // one that changed under the install is refused after the fact.
            if let Err(e) = embedded_or_refuse(&manager) {
                for name in missing {
                    let lib = self.cache_dir().join(library_file_name(name));
                    let _ = fs::remove_file(sidecar(&lib));
                    let _ = fs::remove_file(&lib);
                }
                return Err(e);
            }
            Ok(trust)
        })?;
        Ok((trust, bundle.sha256.clone()))
    }
}

impl GrammarStore for PackGrammars {
    fn trust(&self) -> Trust {
        trust_of(self.manager().bundle_trust(), &self.version)
    }

    fn inventory(&self) -> Result<Inventory, GrammarError> {
        let span = tracing::info_span!(
            "native.grammar.inventory",
            grammars = Empty,
            installed = Empty,
            failed = Empty
        );
        traced(&span, || {
            self.check_dirs()?;
            refuse_unverified(&unverified_dirs())?;
            let cache_dir = self.cache_dir();
            let present = file_names(&cache_dir)?;
            let anchor = self.anchor();
            let origins = if present.is_empty() {
                HashMap::new()
            } else {
                self.read_origins()
            };
            let mut seen = HashSet::new();
            let mut grammars = Vec::new();
            for source in tree_sitter_language_pack::language_sources() {
                let Ok(name) = GrammarName::parse(&source.language) else {
                    continue; // a name no one can ask for
                };
                if !seen.insert(source.language.clone()) {
                    continue;
                }
                let file = library_file_name(&source.language);
                let installed = if present.contains(&file) {
                    recorded_digest(anchor.as_ref(), &cache_dir.join(&file))
                } else {
                    None
                };
                let origin = installed.as_ref().and_then(|digest| {
                    origins
                        .get(&source.language)
                        .filter(|(_, lib)| lib == digest)
                        .map(|(o, _)| o.clone())
                });
                grammars.push(GrammarInfo {
                    name,
                    installed,
                    origin,
                    license: source.license,
                    repo: source.repo,
                    rev: source.rev,
                });
            }
            grammars.sort_by(|a, b| a.name.cmp(&b.name));
            span.record("grammars", grammars.len() as u64);
            span.record(
                "installed",
                grammars.iter().filter(|g| g.installed.is_some()).count() as u64,
            );
            Ok(Inventory {
                pack_version: self.version.clone(),
                trust: self.trust(),
                cache_dir,
                grammars,
            })
        })
    }

    fn install(
        &self,
        names: &[GrammarName],
        source: &Source,
        require_embedded: bool,
    ) -> Result<InstallReport, GrammarError> {
        let span = tracing::info_span!(
            "native.grammar.install",
            grammars = names.len() as u64,
            missing = Empty,
            failed = Empty
        );
        traced(&span, || {
            let from = self.location(source)?;
            let mut wanted: Vec<String> = Vec::new();
            for name in names {
                let canonical = canonical_name(name)?;
                if !wanted.contains(&canonical) {
                    wanted.push(canonical);
                }
            }
            self.check_dirs()?;
            let _busy = self.busy.lock().unwrap_or_else(PoisonError::into_inner);
            let anchor = self.anchor();
            let cache_dir = self.cache_dir();
            let digest = |name: &str| {
                recorded_digest(anchor.as_ref(), &cache_dir.join(library_file_name(name)))
            };
            let missing_now = || -> Vec<String> {
                wanted
                    .iter()
                    .filter(|n| digest(n).is_none())
                    .cloned()
                    .collect()
            };
            let mut missing = missing_now();
            // Another process may be installing into this cache: wait for it,
            // then look again.
            let mut other = if missing.is_empty() {
                None
            } else {
                dir_lock(&self.make_version_dir()?)?
            };
            let _other = match other.as_mut() {
                Some(lock) => {
                    let guard = lock
                        .write()
                        .map_err(|e| io_error(&self.version_dir(), &e))?;
                    missing = missing_now();
                    Some(guard)
                }
                None => None,
            };
            span.record("missing", missing.len() as u64);
            let (trust, bundle_sha256) = if missing.is_empty() {
                (self.trust(), None)
            } else {
                let (trust, sha) = self.install_missing(&missing, &from, require_embedded)?;
                (trust, Some(sha))
            };
            let installed = wanted
                .iter()
                .map(|n| {
                    let d = digest(n).ok_or_else(|| {
                        GrammarError::Cache(format!("{n} isn't in the cache after installing it"))
                    })?;
                    Ok((GrammarName::parse(n)?, d))
                })
                .collect::<Result<Vec<_>, GrammarError>>()?;
            if let Some(sha) = &bundle_sha256 {
                let mut origins = self.read_origins();
                for (name, lib) in &installed {
                    if missing.iter().any(|m| m == name.as_str()) {
                        let origin = Origin {
                            source: source.clone(),
                            trust: trust.clone(),
                            bundle_sha256: sha.clone(),
                        };
                        origins.insert(name.as_str().to_owned(), (origin, lib.clone()));
                    }
                }
                self.write_origins(&origins)?;
            }
            Ok(InstallReport {
                source: source.clone(),
                trust,
                bundle_sha256,
                installed,
            })
        })
    }

    fn clean(&self) -> Result<Vec<GrammarName>, GrammarError> {
        let span = tracing::info_span!("native.grammar.clean", removed = Empty, failed = Empty);
        traced(&span, || {
            self.check_dirs()?;
            let _busy = self.busy.lock().unwrap_or_else(PoisonError::into_inner);
            if !self.version_dir().exists() {
                span.record("removed", 0u64);
                return Ok(Vec::new());
            }
            let removed: Vec<GrammarName> = self
                .inventory()?
                .grammars
                .into_iter()
                .filter(|g| g.installed.is_some())
                .map(|g| g.name)
                .collect();
            self.manager().clean_cache().map_err(pack_error)?;
            match fs::remove_file(self.origins_path()) {
                Err(e) if e.kind() != std::io::ErrorKind::NotFound => {
                    return Err(io_error(&self.origins_path(), &e));
                }
                _ => {}
            }
            span.record("removed", removed.len() as u64);
            Ok(removed)
        })
    }

    fn language(&self, name: &GrammarName) -> Result<tree_sitter::Language, GrammarError> {
        let span = tracing::info_span!(
            "native.grammar.load",
            grammar = name.as_str(),
            failed = Empty
        );
        traced(&span, || {
            let canonical = canonical_name(name)?;
            self.check_dirs()?;
            refuse_unverified(&unverified_dirs())?;
            let lib = self.cache_dir().join(library_file_name(&canonical));
            match fs::symlink_metadata(&lib) {
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                    return Err(GrammarError::NotInstalled(name.as_str().to_owned()));
                }
                Err(e) => return Err(io_error(&lib, &e)),
                Ok(meta) if !meta.is_file() => {
                    return Err(GrammarError::Integrity(format!(
                        "{}'s library isn't a regular file",
                        name.as_str()
                    )));
                }
                Ok(_) => {}
            }
            // A Pack per load: its registry keeps what it loaded, so a fresh one
            // verifies the library again before handing it out.
            let pack = Pack::with_config(PackConfig {
                cache_dir: Some(self.base.clone()),
                ..PackConfig::default()
            })
            .map_err(cache_error)?;
            match pack.language_cache_only(&canonical) {
                Ok(language) => Ok(language),
                // The library was there: the pack refused it, and removed it.
                Err(PackError::CacheMiss(_)) => Err(GrammarError::Integrity(format!(
                    "{}'s library doesn't match the digest recorded when it was installed, so it was removed",
                    name.as_str()
                ))),
                Err(e) => Err(pack_error(e)),
            }
        })
    }
}

impl PackGrammars {
    fn location(&self, source: &Source) -> Result<Location, GrammarError> {
        match source {
            Source::Release => Ok(Location::Http(format!("{RELEASE_BASE}/v{}/", self.version))),
            Source::Url(url) => {
                let ok = url.starts_with("https://")
                    && url.len() > "https://".len()
                    && url.len() <= MAX_URL_LEN
                    && !url
                        .chars()
                        .any(|c| c.is_whitespace() || c.is_control() || c == '?' || c == '#');
                if !ok {
                    return Err(GrammarError::InvalidSource(format!(
                        "a mirror must be an https:// URL of a directory: {:.80}",
                        url.escape_debug()
                    )));
                }
                let dir = if url.ends_with('/') {
                    url.clone()
                } else {
                    format!("{url}/")
                };
                Ok(Location::Http(dir))
            }
            Source::Directory(path) if path.is_absolute() => Ok(Location::Dir(path.clone())),
            Source::Directory(path) => Err(GrammarError::InvalidSource(format!(
                "{} is not an absolute path",
                path.display()
            ))),
        }
    }
}

/// Where a release's assets are read from: an `https` directory URL
/// ending in `/`, or a local directory.
enum Location {
    Http(String),
    Dir(PathBuf),
}

enum Anchor {
    Sidecar,
    Ledger(PathBuf),
}

/// A private directory in the cache, removed when dropped.
struct Staging(PathBuf);

impl Staging {
    fn new(parent: &Path) -> Result<Self, GrammarError> {
        let dir = parent.join(format!(
            ".kelpye-staging-{}-{}",
            std::process::id(),
            SEQ.fetch_add(1, Ordering::Relaxed)
        ));
        let mut builder = fs::DirBuilder::new();
        #[cfg(unix)]
        {
            use std::os::unix::fs::DirBuilderExt;
            builder.mode(0o700);
        }
        builder.create(&dir).map_err(|e| io_error(&dir, &e))?;
        Ok(Self(dir))
    }
}

impl Drop for Staging {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

/// A lock on `dir` that other processes' installs into this cache take too
/// (`flock` on the directory itself, so no file is added to the cache).
#[cfg(unix)]
fn dir_lock(dir: &Path) -> Result<Option<fd_lock::RwLock<fs::File>>, GrammarError> {
    let file = fs::File::open(dir).map_err(|e| io_error(dir, &e))?;
    Ok(Some(fd_lock::RwLock::new(file)))
}

#[cfg(not(unix))]
fn dir_lock(_dir: &Path) -> Result<Option<fd_lock::RwLock<fs::File>>, GrammarError> {
    Ok(None)
}

/// Runs `f` in `span`, marking it failed if `f` fails.
fn traced<T>(
    span: &tracing::Span,
    f: impl FnOnce() -> Result<T, GrammarError>,
) -> Result<T, GrammarError> {
    let out = span.in_scope(f);
    if out.is_err() {
        span.record("failed", true);
    }
    out
}

/// The pack's own name for `name`, which may be an alias.
fn canonical_name(name: &GrammarName) -> Result<String, GrammarError> {
    tree_sitter_language_pack::language_source(name.as_str())
        .map(|s| s.language)
        .map_err(|_| GrammarError::Unknown(name.as_str().to_owned()))
}

fn trust_of(trust: Result<BundleTrust, PackError>, version: &str) -> Trust {
    match trust {
        Ok(BundleTrust::Embedded { version, .. }) => Trust::Embedded { version },
        Ok(BundleTrust::StaleTable {
            crate_version,
            table_version,
        }) => Trust::StaleTable {
            crate_version,
            table_version,
        },
        Ok(BundleTrust::CustomManifest) => Trust::CustomManifest,
        // A trust this build doesn't know, or an unreadable table: never embedded.
        Ok(_) | Err(_) => Trust::StaleTable {
            crate_version: version.to_owned(),
            table_version: "unknown".to_owned(),
        },
    }
}

fn trust_name(trust: &Trust) -> &'static str {
    match trust {
        Trust::Embedded { .. } => "embedded",
        Trust::StaleTable { .. } => "stale-table",
        Trust::CustomManifest => "custom-manifest",
    }
}

fn trust_to_json(trust: &Trust) -> Value {
    match trust {
        Trust::Embedded { version } => json!({"kind": "embedded", "version": version}),
        Trust::StaleTable {
            crate_version,
            table_version,
        } => {
            json!({"kind": "stale-table", "crate_version": crate_version, "table_version": table_version})
        }
        Trust::CustomManifest => json!({"kind": "custom-manifest"}),
    }
}

fn trust_from_json(v: &Value) -> Option<Trust> {
    let s = |k: &str| v.get(k)?.as_str().map(str::to_owned);
    match v.get("kind")?.as_str()? {
        "embedded" => Some(Trust::Embedded {
            version: s("version")?,
        }),
        "stale-table" => Some(Trust::StaleTable {
            crate_version: s("crate_version")?,
            table_version: s("table_version")?,
        }),
        "custom-manifest" => Some(Trust::CustomManifest),
        _ => None,
    }
}

fn origin_to_json(origin: &Origin, library_sha256: &str) -> Value {
    let source = match &origin.source {
        Source::Release => json!({"release": true}),
        Source::Url(url) => json!({"url": url}),
        Source::Directory(path) => json!({"directory": path.to_string_lossy()}),
    };
    json!({
        "source": source,
        "trust": trust_to_json(&origin.trust),
        "bundle_sha256": origin.bundle_sha256,
        "library_sha256": library_sha256,
    })
}

fn origin_from_json(v: &Value) -> Option<(Origin, String)> {
    let source = v.get("source")?;
    let source = if source.get("release").is_some() {
        Source::Release
    } else if let Some(url) = source.get("url").and_then(Value::as_str) {
        Source::Url(url.to_owned())
    } else {
        Source::Directory(PathBuf::from(source.get("directory")?.as_str()?))
    };
    let origin = Origin {
        source,
        trust: trust_from_json(v.get("trust")?)?,
        bundle_sha256: v.get("bundle_sha256")?.as_str()?.to_owned(),
    };
    Some((origin, v.get("library_sha256")?.as_str()?.to_owned()))
}

/// `PackError` → `GrammarError`, as the dependency contract maps it.
fn pack_error(e: PackError) -> GrammarError {
    let why = e.to_string();
    match e {
        PackError::LanguageNotFound(_) => GrammarError::Unknown(why),
        PackError::CacheMiss(_) => GrammarError::NotInstalled(why),
        PackError::Download { .. } | PackError::Json(_) | PackError::AcquisitionTimeout { .. } => {
            GrammarError::Network(why)
        }
        PackError::ChecksumMismatch { .. }
        | PackError::UntrustedBundle { .. }
        | PackError::UntrustedLibrary { .. } => GrammarError::Integrity(why),
        PackError::DynamicLoad(_)
        | PackError::NullLanguagePointer(_)
        | PackError::ParserSetup(_) => GrammarError::Load(why),
        _ => GrammarError::Cache(why),
    }
}

fn cache_error(e: PackError) -> GrammarError {
    GrammarError::Cache(e.to_string())
}

fn io_error(path: &Path, e: &std::io::Error) -> GrammarError {
    GrammarError::Cache(format!("{}: {e}", path.display()))
}

unsafe extern "C" {
    #[cfg(unix)]
    safe fn getuid() -> u32;
    #[cfg(unix)]
    safe fn getgid() -> u32;
}

/// Refuses `dir` unless it is a directory owned by this user or root that
/// no other user can write to. `above` is a directory above the cache's base,
/// which may be writable by everyone if it is sticky. `private_group` tells
/// whether a gid is this user's private group.
#[cfg(unix)]
fn check_dir(
    dir: &Path,
    meta: &fs::Metadata,
    above: bool,
    private_group: &dyn Fn(u32) -> bool,
) -> Result<(), GrammarError> {
    use std::os::unix::fs::MetadataExt;
    if !meta.is_dir() {
        return Err(GrammarError::Cache(format!(
            "{} is not a directory",
            dir.display()
        )));
    }
    let me = getuid();
    if meta.uid() != me && meta.uid() != 0 {
        return Err(GrammarError::Cache(format!(
            "{} is owned by uid {}, not you (uid {me}) or root",
            dir.display(),
            meta.uid()
        )));
    }
    let mode = meta.mode();
    if above && mode & 0o1000 != 0 {
        return Ok(()); // sticky: no one else can rename or remove what is yours in it
    }
    if mode & 0o002 != 0 {
        return Err(GrammarError::Cache(format!(
            "{} is writable by every user (mode {:o}); run `chmod o-w {}`, or keep the grammar cache elsewhere",
            dir.display(),
            mode & 0o7777,
            dir.display()
        )));
    }
    if mode & 0o020 != 0 && !private_group(meta.gid()) {
        return Err(GrammarError::Cache(format!(
            "{} is writable by its group (gid {}, mode {:o}), which isn't your private group; run `chmod g-w {}`",
            dir.display(),
            meta.gid(),
            mode & 0o7777,
            dir.display()
        )));
    }
    Ok(())
}

#[cfg(not(unix))]
fn check_dir(
    dir: &Path,
    meta: &fs::Metadata,
    _above: bool,
    _private_group: &dyn Fn(u32) -> bool,
) -> Result<(), GrammarError> {
    if meta.is_dir() {
        Ok(())
    } else {
        Err(GrammarError::Cache(format!(
            "{} is not a directory",
            dir.display()
        )))
    }
}

/// Whether `gid` is this user's private group, as the local account files say.
#[cfg(unix)]
fn private_group(gid: u32) -> bool {
    let read = |p: &str| fs::read_to_string(p).unwrap_or_default();
    is_private_group(
        gid,
        getuid(),
        getgid(),
        &read("/etc/passwd"),
        &read("/etc/group"),
    )
}

#[cfg(not(unix))]
fn private_group(_gid: u32) -> bool {
    false
}

/// Whether `gid` is the primary group `my_gid` of the user `uid`, with no
/// member but that user in `group` and no other user in `passwd` having it as
/// primary. A group or user missing from the files, or NIS `+`/`-` lines,
/// make it not private.
fn is_private_group(gid: u32, uid: u32, my_gid: u32, passwd: &str, group: &str) -> bool {
    let lines = |text: &str| -> Option<Vec<Vec<String>>> {
        let mut out = Vec::new();
        for line in text
            .lines()
            .filter(|l| !l.trim().is_empty() && !l.starts_with('#'))
        {
            if line.starts_with('+') || line.starts_with('-') {
                return None;
            }
            out.push(line.split(':').map(str::to_owned).collect());
        }
        Some(out)
    };
    let (Some(users), Some(groups)) = (lines(passwd), lines(group)) else {
        return false;
    };
    if gid != my_gid {
        return false;
    }
    let num = |f: &[String], i: usize| f.get(i).and_then(|v| v.parse::<u32>().ok());
    let mut me = None;
    for f in &users {
        match (num(f, 2), num(f, 3)) {
            (Some(u), _) if u == uid => me = f.first().cloned(),
            (_, Some(g)) if g == gid => return false,
            _ => {}
        }
    }
    let Some(me) = me else {
        return false;
    };
    let entries: Vec<&Vec<String>> = groups.iter().filter(|f| num(f, 2) == Some(gid)).collect();
    !entries.is_empty()
        && entries.iter().all(|f| {
            f.get(3)
                .is_some_and(|m| m.split(',').all(|m| m.is_empty() || m == me))
        })
}

/// The directories the pack loads libraries from without verifying them:
/// `TREE_SITTER_LANGUAGE_PACK_LIBS_DIR` when set, and every
/// `tree-sitter-language-pack-*/out/libs` in this build's build dir. A build
/// dir that can't be read is listed itself, so it is refused.
fn unverified_dirs() -> Vec<PathBuf> {
    let mut dirs = Vec::new();
    if let Some(dir) =
        std::env::var_os(LIBS_DIR_ENV).filter(|d| !d.to_string_lossy().trim().is_empty())
    {
        dirs.push(PathBuf::from(dir));
    }
    match fs::read_dir(CARGO_BUILD_DIR) {
        Ok(entries) => dirs.extend(
            entries
                .flatten()
                .filter(|e| {
                    e.file_name()
                        .to_string_lossy()
                        .starts_with("tree-sitter-language-pack-")
                })
                .map(|e| e.path().join("out").join("libs")),
        ),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
        Err(_) => dirs.push(PathBuf::from(CARGO_BUILD_DIR)),
    }
    dirs
}

/// Refuses loading while any of `dirs` holds anything, or can't be read.
fn refuse_unverified(dirs: &[PathBuf]) -> Result<(), GrammarError> {
    for dir in dirs {
        let held = match fs::read_dir(dir) {
            Ok(mut entries) => entries.next().is_some(),
            Err(e) => e.kind() != std::io::ErrorKind::NotFound,
        };
        if held {
            return Err(GrammarError::Integrity(format!(
                "kelpye loads no grammars while {} holds files or can't be read: tree-sitter-language-pack \
                 would load libraries from it without verifying them. Remove what is in it{}",
                dir.display(),
                if std::env::var_os(LIBS_DIR_ENV).is_some_and(|d| d == dir.as_os_str()) {
                    format!(", or unset {LIBS_DIR_ENV}")
                } else {
                    String::new()
                }
            )));
        }
    }
    Ok(())
}

fn same_directory(a: &Path, b: &Path) -> bool {
    a == b || matches!((fs::canonicalize(a), fs::canonicalize(b)), (Ok(a), Ok(b)) if a == b)
}

fn sidecar(library: &Path) -> PathBuf {
    let mut name = library.as_os_str().to_owned();
    name.push(".sha256");
    PathBuf::from(name)
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn is_sha256(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|b| b.is_ascii_hexdigit())
}

/// The digest the pack recorded for `library` when it installed it, if
/// `library` is a regular file with such a record.
fn recorded_digest(anchor: Option<&Anchor>, library: &Path) -> Option<String> {
    if !fs::symlink_metadata(library).ok()?.is_file() {
        return None;
    }
    let text = match anchor? {
        Anchor::Sidecar => fs::read_to_string(sidecar(library)).ok()?,
        Anchor::Ledger(dir) => {
            let canonical = fs::canonicalize(library).ok()?;
            #[cfg(unix)]
            let key = {
                use std::os::unix::ffi::OsStrExt;
                Sha256::digest(canonical.as_os_str().as_bytes())
            };
            #[cfg(not(unix))]
            let key = Sha256::digest(canonical.to_string_lossy().as_bytes());
            fs::read_to_string(dir.join(format!("{}.sha256", hex(&key)))).ok()?
        }
    };
    let digest = text.split_ascii_whitespace().next()?;
    is_sha256(digest).then(|| digest.to_ascii_lowercase())
}

/// The names of the files in `dir`; none if it doesn't exist.
fn file_names(dir: &Path) -> Result<HashSet<String>, GrammarError> {
    match fs::read_dir(dir) {
        Ok(entries) => Ok(entries
            .flatten()
            .filter_map(|e| e.file_name().into_string().ok())
            .collect()),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(HashSet::new()),
        Err(e) => Err(io_error(dir, &e)),
    }
}

/// The file name a manifest's bundle `url` ends in, if it is a plain one.
fn bundle_file_name(url: &str) -> Result<String, GrammarError> {
    let name = url.rsplit('/').next().unwrap_or_default();
    let plain = (1..=255).contains(&name.len())
        && !name.starts_with('.')
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-' | b'+'));
    if plain {
        Ok(name.to_owned())
    } else {
        Err(GrammarError::Integrity(format!(
            "the release manifest names a bundle that isn't a plain file name: {:.120}",
            url.escape_debug()
        )))
    }
}

/// The pack's name for this platform's bundle.
fn platform_key() -> String {
    let os = if cfg!(target_os = "macos") {
        "macos"
    } else if cfg!(target_os = "windows") {
        "windows"
    } else {
        "linux"
    };
    let arch = if cfg!(target_arch = "aarch64") {
        if cfg!(target_os = "macos") {
            "arm64"
        } else {
            "aarch64"
        }
    } else {
        std::env::consts::ARCH
    };
    format!("{os}-{arch}")
}

fn agent() -> ureq::Agent {
    use ureq::tls::{RootCerts, TlsConfig};
    let roots = match std::env::var(TLS_ROOTS_ENV) {
        Ok(v) if v.trim().eq_ignore_ascii_case("webpki") => RootCerts::WebPki,
        _ => RootCerts::PlatformVerifier,
    };
    ureq::Agent::config_builder()
        .tls_config(TlsConfig::builder().root_certs(roots).build())
        .https_only(true)
        .timeout_connect(Some(CONNECT_TIMEOUT))
        .proxy(ureq::Proxy::try_from_env())
        .build()
        .new_agent()
}

/// Reads `file` from `from`, at most `cap` bytes (`native.grammar.fetch`).
fn fetch(
    agent: Option<&ureq::Agent>,
    from: &Location,
    file: &str,
    cap: u64,
    timeout: Duration,
) -> Result<Vec<u8>, GrammarError> {
    let span = tracing::info_span!("native.grammar.fetch", bytes = Empty, failed = Empty);
    traced(&span, || {
        let data = match (from, agent) {
            (Location::Http(dir), Some(agent)) => {
                let url = format!("{dir}{file}");
                let network = |e: ureq::Error| GrammarError::Network(format!("{url}: {e}"));
                let mut response = agent
                    .get(&url)
                    .config()
                    .timeout_global(Some(timeout))
                    .build()
                    .call()
                    .map_err(network)?;
                response
                    .body_mut()
                    .with_config()
                    .limit(cap)
                    .read_to_vec()
                    .map_err(network)?
            }
            (Location::Dir(dir), _) => {
                let path = dir.join(file);
                let missing = |e: std::io::Error| {
                    GrammarError::Network(format!("can't read {}: {e}", path.display()))
                };
                let f = fs::File::open(&path).map_err(missing)?;
                if !f.metadata().map_err(missing)?.is_file() {
                    return Err(GrammarError::Network(format!(
                        "{} is not a regular file",
                        path.display()
                    )));
                }
                let mut data = Vec::new();
                f.take(cap + 1).read_to_end(&mut data).map_err(missing)?;
                if data.len() as u64 > cap {
                    return Err(GrammarError::Network(format!(
                        "{} is over the {cap} bytes expected",
                        path.display()
                    )));
                }
                data
            }
            (Location::Http(_), None) => {
                return Err(GrammarError::Network("no HTTP client".into()));
            }
        };
        span.record("bytes", data.len() as u64);
        Ok(data)
    })
}

/// Copies the cache's own copy of a bundle to `dest`, if it holds one of
/// at most `size` bytes. `install_from_dir` verifies it again.
fn copy_cached(cached: &Path, dest: &Path, size: u64) -> Result<bool, GrammarError> {
    match fs::symlink_metadata(cached) {
        Ok(meta) if meta.is_file() && meta.len() <= size => {
            fs::copy(cached, dest).map_err(|e| io_error(dest, &e))?;
            Ok(true)
        }
        _ => Ok(false),
    }
}

fn write_file(path: &Path, data: &[u8]) -> Result<(), GrammarError> {
    fs::write(path, data).map_err(|e| io_error(path, &e))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::interfaces::grammar::contract::{self, Subject};

    impl Subject for PackGrammars {
        fn with_cache_base(base: &Path) -> Result<Self, GrammarError> {
            PackGrammars::new(Some(base))
        }

        fn library_path(&self, name: &GrammarName) -> PathBuf {
            self.cache_dir()
                .join(library_file_name(&canonical_name(name).unwrap()))
        }
    }

    #[test]
    fn names_never_name_paths() {
        contract::names_never_name_paths();
    }

    #[test]
    fn loads_read_the_cache_only() {
        contract::loads_read_the_cache_only::<PackGrammars>();
    }

    #[test]
    fn loads_record_the_grammar_name() {
        contract::loads_record_the_grammar_name::<PackGrammars>();
    }

    #[test]
    fn inventory_of_an_empty_cache() {
        contract::inventory_of_an_empty_cache::<PackGrammars>();
    }

    #[test]
    fn planted_libraries_are_never_loaded() {
        contract::planted_libraries_are_never_loaded::<PackGrammars>();
    }

    #[cfg(unix)]
    #[test]
    fn shared_cache_dirs_are_refused() {
        contract::shared_cache_dirs_are_refused::<PackGrammars>();
    }

    #[cfg(unix)]
    #[test]
    fn shared_ancestors_are_refused_unless_sticky() {
        contract::shared_ancestors_are_refused_unless_sticky::<PackGrammars>();
    }

    #[cfg(unix)]
    #[test]
    fn group_writable_dirs_need_a_private_group() {
        use std::os::unix::fs::{MetadataExt, PermissionsExt};
        let dir = tempfile::tempdir().unwrap();
        fs::set_permissions(dir.path(), fs::Permissions::from_mode(0o770)).unwrap();
        let meta = fs::metadata(dir.path()).unwrap();
        for above in [false, true] {
            assert!(check_dir(dir.path(), &meta, above, &|g| g == meta.gid()).is_ok());
            match check_dir(dir.path(), &meta, above, &|_| false) {
                Err(GrammarError::Cache(why)) => {
                    assert!(
                        why.contains(&dir.path().display().to_string())
                            && why.contains("chmod g-w"),
                        "{why}"
                    );
                }
                other => panic!("{other:?}"),
            }
        }
    }

    #[test]
    fn a_private_group_has_no_one_else_in_it() {
        let passwd = "root:x:0:0::/root:/bin/sh\nme:x:1000:1000::/home/me:/bin/sh\nyou:x:1001:1001::/home/you:/bin/sh\n";
        let group = "root:x:0:\nme:x:1000:\nyou:x:1001:\nusers:x:100:me,you\n";
        let private =
            |gid, passwd: &str, group: &str| is_private_group(gid, 1000, 1000, passwd, group);
        assert!(private(1000, passwd, group));
        assert!(private(
            1000,
            passwd,
            &group.replace("me:x:1000:", "me:x:1000:me")
        ));
        assert!(!private(100, passwd, group), "not my primary group");
        assert!(
            !private(1000, passwd, &group.replace("me:x:1000:", "me:x:1000:you")),
            "another member"
        );
        let shared = format!("{passwd}other:x:1002:1000::/home/other:/bin/sh\n");
        assert!(
            !private(1000, &shared, group),
            "another user's primary group"
        );
        assert!(
            !private(1000, passwd, "root:x:0:\n"),
            "not in the group file"
        );
        assert!(
            !private(1000, "root:x:0:0::/:/bin/sh\n", group),
            "I'm not in the passwd file"
        );
        assert!(
            !private(1000, &format!("{passwd}+::::::\n"), group),
            "NIS entries can't be read"
        );
    }

    #[test]
    fn unverified_dirs_holding_anything_refuse_loads() {
        let dir = tempfile::tempdir().unwrap();
        let empty = dir.path().join("empty");
        let missing = dir.path().join("missing");
        let held = dir.path().join("held");
        fs::create_dir(&empty).unwrap();
        fs::create_dir(&held).unwrap();
        assert_eq!(refuse_unverified(&[empty.clone(), missing.clone()]), Ok(()));
        fs::write(held.join(library_file_name("python")), b"planted").unwrap();
        match refuse_unverified(&[empty, missing, held.clone()]) {
            Err(GrammarError::Integrity(why)) => {
                assert!(why.contains(&held.display().to_string()), "{why}")
            }
            other => panic!("{other:?}"),
        }
    }

    /// `build.rs` points at the build dir the pack's own output is in, so
    /// the path compiled into the pack is among the unverified dirs.
    #[test]
    fn the_packs_compiled_in_libs_dir_is_found() {
        let found = unverified_dirs();
        assert!(
            found.iter().any(|d| d.is_dir()
                && d.ends_with("out/libs")
                && d.parent()
                    .and_then(Path::parent)
                    .and_then(Path::file_name)
                    .is_some_and(|n| {
                        n.to_string_lossy()
                            .starts_with("tree-sitter-language-pack-")
                    })),
            "{found:?}"
        );
    }

    #[test]
    fn forged_bundles_are_refused() {
        contract::forged_bundles_are_refused::<PackGrammars>();
    }

    #[test]
    fn manifest_names_stay_inside_the_source() {
        contract::manifest_names_stay_inside_the_source::<PackGrammars>();
    }

    #[test]
    fn sources_are_https_or_absolute() {
        contract::sources_are_https_or_absolute::<PackGrammars>();
    }

    #[test]
    fn clean_stays_inside_its_cache() {
        contract::clean_stays_inside_its_cache::<PackGrammars>();
    }
}
