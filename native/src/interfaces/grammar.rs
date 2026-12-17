//! Tree-sitter Grammars (CONTEXT.md): installed at runtime from a Grammar
//! Bundle, verified, and loaded by name.
//!
//! A `GrammarStore` owns one grammar cache. It never loads a library it
//! hasn't verified, and only `install` touches the network:
//!
//! - `language` reads the cache only. A Grammar that isn't installed is
//!   `NotInstalled`; nothing is ever downloaded to satisfy a load.
//! - Every load verifies the library against the SHA-256 recorded when it
//!   was installed, before it is loaded. A missing or mismatched record, or a
//!   library that isn't a regular file (a symlink included), is
//!   `Integrity`: the library is never loaded, and it no longer counts as
//!   installed.
//! - `install` verifies the Grammar Bundle against the manifest that names
//!   it and, while `trust` is `Embedded`, against the digest compiled into
//!   this build, before anything is written to the cache. A bundle that
//!   fails is `Integrity`, and the cache is as it was.
//! - Names are checked before any IO (`GrammarName`), and a name the build
//!   doesn't know is `Unknown` before any IO too.
//! - A cache directory, or any directory above it, that another user could
//!   write is `Cache`, naming it: nothing is read from or written to the
//!   cache. Writable by its group counts only when the group isn't this
//!   user's private group; writable by everyone is allowed only above the
//!   store's base and with the sticky bit (`/tmp`). The record a library is
//!   checked against lives outside the cache directory, except in the pack's
//!   default cache root.
//! - A load, and the inventory, are `Integrity`, naming the directory, while
//!   a directory the store's loader would take libraries from unverified
//!   holds any file.
//!
//! Sources. `Source::Release` is the release this build was made with;
//! `Url` is an `https` directory serving that release's assets (a mirror);
//! `Directory` is a local directory holding them (`parsers.json` and the
//! platform's bundle). Only the bundle's file name is taken from the
//! manifest: it is always fetched from the same `Source`, so a manifest
//! can't send the store to another host or path.
//!
//! Threads. Every method blocks and may be called from any thread; none
//! calls Python. Concurrent installs into one cache, from any process,
//! serialize, and an install whose Grammars are all installed does no
//! network IO.
//!
//! Spans (interfaces/trace.rs), with counts and byte sizes as fields:
//! `native.grammar.install`, with `native.grammar.fetch` (manifest and
//! bundle download, `bytes`) and `native.grammar.verify` (digest checks and
//! unpacking) under it; `native.grammar.load`, with the `GrammarName` as
//! the `grammar` Label; `native.grammar.inventory`; `native.grammar.clean`.
//! A failed operation records `failed = true`. No path or URL is recorded.

use std::path::PathBuf;

/// A Grammar's name: what the build calls it, or an alias of that name
/// (`shell` for `bash`). Matches `[a-z0-9_]{1,32}`, so it can never name
/// a path.
#[derive(Clone, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct GrammarName(String);

impl GrammarName {
    pub const MAX_LEN: usize = 32;

    pub fn parse(name: &str) -> Result<Self, GrammarError> {
        let ok = (1..=Self::MAX_LEN).contains(&name.len())
            && name
                .bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_');
        if ok {
            Ok(Self(name.to_owned()))
        } else {
            Err(GrammarError::InvalidName(name.chars().take(64).collect()))
        }
    }

    pub fn as_str(&self) -> &str {
        &self.0
    }
}

/// What vouches for a Grammar Bundle's bytes.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Trust {
    /// The bundle must match the digest compiled into this build as well as
    /// the manifest's. `version` is the release the digests are for.
    Embedded { version: String },
    /// The compiled-in digests are for another release, so only the
    /// manifest's digest is checked.
    StaleTable {
        crate_version: String,
        table_version: String,
    },
    /// `TREE_SITTER_LANGUAGE_PACK_MANIFEST_URL` is set in the environment, so
    /// the pack checks only the manifest's digest.
    CustomManifest,
}

/// Where `install` reads a release's assets from.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Source {
    Release,
    /// An `https://` URL of a directory; anything else is `InvalidSource`.
    Url(String),
    /// An absolute path; anything else is `InvalidSource`.
    Directory(PathBuf),
}

/// How an installed Grammar got into the cache, as recorded by the store
/// that installed it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Origin {
    pub source: Source,
    pub trust: Trust,
    pub bundle_sha256: String,
}

/// One Grammar the build knows. `installed` is the SHA-256 recorded for
/// its library when it was installed, None if it isn't installed. `origin`
/// is None when this store has no record of installing it (another program
/// sharing the cache did). `license`, `repo` and `rev` describe the
/// grammar's upstream source.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct GrammarInfo {
    pub name: GrammarName,
    pub installed: Option<String>,
    pub origin: Option<Origin>,
    pub license: Option<String>,
    pub repo: Option<String>,
    pub rev: Option<String>,
}

/// The cache as it is now: every Grammar the build knows, by name, aliases
/// left out. `pack_version` is the release this build installs from;
/// `cache_dir` is the directory libraries are loaded from.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Inventory {
    pub pack_version: String,
    pub trust: Trust,
    pub cache_dir: PathBuf,
    pub grammars: Vec<GrammarInfo>,
}

/// A finished install: the Grammars asked for, by their build names, each
/// with its library's SHA-256. `bundle_sha256` is None when nothing had to
/// be fetched because every Grammar was installed already.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct InstallReport {
    pub source: Source,
    pub trust: Trust,
    pub bundle_sha256: Option<String>,
    pub installed: Vec<(GrammarName, String)>,
}

/// Why a store operation failed. Each carries a one-line reason for people;
/// none carries file contents.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum GrammarError {
    /// Not a `GrammarName`. Nothing was read or written.
    InvalidName(String),
    /// Not a `Source` the store accepts. Nothing was read or written.
    InvalidSource(String),
    /// A valid name this build doesn't know. Nothing was read or written.
    Unknown(String),
    /// Known but not installed, so `language` can't load it.
    NotInstalled(String),
    /// The source couldn't be reached or read: DNS, TLS, an HTTP error
    /// status, a timeout, a missing file in a `Directory`, or a manifest
    /// that isn't this release's. The cache is as it was.
    Network(String),
    /// A bundle or library failed verification. Nothing was loaded, and a
    /// library that failed no longer counts as installed.
    Integrity(String),
    /// The cache can't be used: its directory is writable by another user,
    /// can't be created, or a filesystem error.
    Cache(String),
    /// A verified library couldn't be loaded, or its ABI isn't one this
    /// build's tree-sitter supports.
    Load(String),
}

impl std::fmt::Display for GrammarError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        let (kind, why) = match self {
            Self::InvalidName(s) => ("invalid name", s),
            Self::InvalidSource(s) => ("invalid source", s),
            Self::Unknown(s) => ("unknown grammar", s),
            Self::NotInstalled(s) => ("not installed", s),
            Self::Network(s) => ("network", s),
            Self::Integrity(s) => ("integrity", s),
            Self::Cache(s) => ("cache", s),
            Self::Load(s) => ("load", s),
        };
        write!(f, "{kind}: {why}")
    }
}

impl std::error::Error for GrammarError {}

/// One grammar cache.
pub trait GrammarStore: Send + Sync {
    /// The trust an install would have now.
    fn trust(&self) -> Trust;

    /// Reads the cache only.
    fn inventory(&self) -> Result<Inventory, GrammarError>;

    /// Installs `names` from `source`; those already installed are kept as
    /// they are. All or nothing: on any error none of the missing ones is
    /// installed. Fetches over the network only for `Release` and `Url`,
    /// and only when one of `names` is missing. With `require_embedded`,
    /// a bundle verified with any trust but `Embedded` is `Integrity`: the
    /// trust is checked when the bundle is verified, not before.
    fn install(
        &self,
        names: &[GrammarName],
        source: &Source,
        require_embedded: bool,
    ) -> Result<InstallReport, GrammarError>;

    /// Removes every library and bundle this store's cache holds, and the
    /// `Origin`s it recorded, and returns the names of the Grammars that were installed. Grammars
    /// already loaded stay usable until dropped. Nothing outside the cache
    /// directory is touched.
    fn clean(&self) -> Result<Vec<GrammarName>, GrammarError>;

    /// Verifies and loads an installed Grammar. Never downloads.
    fn language(&self, name: &GrammarName) -> Result<tree_sitter::Language, GrammarError>;
}

/// Interface contract tests, none of which uses the network. An
/// implementation runs them by implementing `Subject` and calling each
/// `pub(crate) fn` from its own `#[test]`.
#[cfg(test)]
pub(crate) mod contract {
    use super::*;
    use std::path::Path;

    pub(crate) trait Subject: GrammarStore + Sized {
        /// A store whose cache lives under `base`.
        fn with_cache_base(base: &Path) -> Result<Self, GrammarError>;

        /// The file `language` loads the Grammar `name` from.
        fn library_path(&self, name: &GrammarName) -> PathBuf;
    }

    fn name(s: &str) -> GrammarName {
        GrammarName::parse(s).unwrap()
    }

    fn sha256(bytes: &[u8]) -> String {
        use sha2::{Digest, Sha256};
        Sha256::digest(bytes)
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect()
    }

    fn files_under(dir: &Path) -> Vec<PathBuf> {
        let mut out = Vec::new();
        let mut stack = vec![dir.to_path_buf()];
        while let Some(d) = stack.pop() {
            for entry in std::fs::read_dir(&d).into_iter().flatten().flatten() {
                let path = entry.path();
                if entry.file_type().is_ok_and(|t| t.is_dir()) {
                    stack.push(path);
                } else {
                    out.push(path);
                }
            }
        }
        out.sort();
        out
    }

    fn private_dir() -> tempfile::TempDir {
        let dir = tempfile::tempdir().unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            std::fs::set_permissions(dir.path(), std::fs::Permissions::from_mode(0o700)).unwrap();
        }
        dir
    }

    /// Names that could reach a path, or aren't the pack's spelling, are
    /// refused.
    pub(crate) fn names_never_name_paths() {
        for bad in [
            "",
            "../python",
            "a/b",
            "Python",
            "py thon",
            "x\0",
            "é",
            &"a".repeat(33),
        ] {
            assert!(
                matches!(GrammarName::parse(bad), Err(GrammarError::InvalidName(_))),
                "{bad:?} was accepted"
            );
        }
        for good in ["python", "c_sharp", "tsx", "c", &"a".repeat(32)] {
            assert_eq!(GrammarName::parse(good).unwrap().as_str(), good);
        }
    }

    /// With an empty cache, a load is `NotInstalled`, an unknown name is
    /// `Unknown`, and neither writes anything.
    pub(crate) fn loads_read_the_cache_only<S: Subject>() {
        let base = private_dir();
        let store = S::with_cache_base(base.path()).unwrap();
        assert!(matches!(
            store.language(&name("python")),
            Err(GrammarError::NotInstalled(_))
        ));
        assert!(matches!(
            store.language(&name("not_a_grammar_xyz")),
            Err(GrammarError::Unknown(_))
        ));
        assert!(matches!(
            store.install(&[name("not_a_grammar_xyz")], &Source::Release, false),
            Err(GrammarError::Unknown(_))
        ));
        assert_eq!(files_under(base.path()), Vec::<PathBuf>::new());
    }

    /// A load records its Grammar's name, even when it fails.
    pub(crate) fn loads_record_the_grammar_name<S: Subject>() {
        use crate::interfaces::trace::AttrValue;

        let base = private_dir();
        let store = S::with_cache_base(base.path()).unwrap();
        let (result, spans) =
            crate::implementations::trace::record_anchored(|| store.language(&name("python")));
        assert!(matches!(result, Err(GrammarError::NotInstalled(_))));
        let load = spans
            .iter()
            .find(|s| s.name == "native.grammar.load")
            .expect("a native.grammar.load span");
        assert!(load.failed);
        assert!(
            load.attrs
                .contains(&("grammar", AttrValue::Label("python".into())))
        );
    }

    /// The inventory of an empty cache lists the build's Grammars, none
    /// installed, under `base`.
    pub(crate) fn inventory_of_an_empty_cache<S: Subject>() {
        let base = private_dir();
        let store = S::with_cache_base(base.path()).unwrap();
        let inv = store.inventory().unwrap();
        assert!(inv.cache_dir.starts_with(base.path()));
        assert_eq!(inv.trust, store.trust());
        let python = inv
            .grammars
            .iter()
            .find(|g| g.name.as_str() == "python")
            .expect("python is a known grammar");
        assert_eq!((&python.installed, &python.origin), (&None, &None));
        assert!(inv.grammars.iter().all(|g| g.installed.is_none()));
        assert!(
            inv.grammars.windows(2).all(|w| w[0].name < w[1].name),
            "sorted, no duplicates"
        );
    }

    /// A library planted in the cache, with a matching sidecar beside it,
    /// is not one this store installed: it is refused before it is loaded
    /// (loading these bytes would fail as `Load`).
    pub(crate) fn planted_libraries_are_never_loaded<S: Subject>() {
        let base = private_dir();
        let store = S::with_cache_base(base.path()).unwrap();
        let lib = store.library_path(&name("python"));
        assert!(lib.starts_with(store.inventory().unwrap().cache_dir));
        std::fs::create_dir_all(lib.parent().unwrap()).unwrap();
        let bytes = b"not a shared library";
        std::fs::write(&lib, bytes).unwrap();
        let mut sidecar = lib.clone().into_os_string();
        sidecar.push(".sha256");
        std::fs::write(&sidecar, format!("{}\n", sha256(bytes))).unwrap();
        match store.language(&name("python")) {
            Err(GrammarError::Integrity(_)) => {}
            other => panic!("a planted library was not refused before loading: {other:?}"),
        }
        let inv = store.inventory().unwrap();
        let python = inv
            .grammars
            .iter()
            .find(|g| g.name.as_str() == "python")
            .unwrap();
        assert_eq!(python.installed, None);
    }

    /// A cache directory other users can write is refused, and nothing is
    /// written into it.
    #[cfg(unix)]
    pub(crate) fn shared_cache_dirs_are_refused<S: Subject>() {
        use std::os::unix::fs::PermissionsExt;
        let base = private_dir();
        let probe = S::with_cache_base(base.path())
            .unwrap()
            .inventory()
            .unwrap()
            .cache_dir;
        std::fs::create_dir_all(&probe).unwrap();
        // The cache directory is private, but one above it (inside the base) isn't.
        std::fs::set_permissions(
            probe.parent().unwrap(),
            std::fs::Permissions::from_mode(0o777),
        )
        .unwrap();
        let before = files_under(base.path());
        let refused = |r: Result<(), GrammarError>| matches!(r, Err(GrammarError::Cache(_)));
        match S::with_cache_base(base.path()) {
            Err(e) => assert!(matches!(e, GrammarError::Cache(_)), "{e:?}"),
            Ok(store) => {
                assert!(refused(store.inventory().map(drop)));
                assert!(refused(store.language(&name("python")).map(drop)));
                assert!(refused(
                    store
                        .install(&[name("python")], &Source::Release, false)
                        .map(drop)
                ));
            }
        }
        assert_eq!(files_under(base.path()), before);
    }

    /// A base under a directory everyone can write is refused unless that
    /// directory is sticky; the base itself is refused even when sticky.
    #[cfg(unix)]
    pub(crate) fn shared_ancestors_are_refused_unless_sticky<S: Subject>() {
        use std::os::unix::fs::PermissionsExt;
        let top = private_dir();
        let shared = top.path().join("shared");
        let base = shared.join("base");
        std::fs::create_dir_all(&base).unwrap();
        std::fs::set_permissions(&base, std::fs::Permissions::from_mode(0o700)).unwrap();
        let mode = |dir: &Path, m: u32| {
            std::fs::set_permissions(dir, std::fs::Permissions::from_mode(m)).unwrap();
        };
        let refused_naming = |dir: &Path| match S::with_cache_base(&base) {
            Err(GrammarError::Cache(why)) => {
                assert!(why.contains(&dir.display().to_string()), "{why}")
            }
            other => panic!("not refused: {:?}", other.map(|_| ())),
        };
        mode(&shared, 0o777);
        refused_naming(&shared);
        mode(&shared, 0o1777);
        let store = S::with_cache_base(&base).unwrap();
        assert!(store.inventory().is_ok());
        mode(&base, 0o1777);
        refused_naming(&base);
        mode(&base, 0o700);
        mode(&shared, 0o700);
    }

    /// A local release whose bundle matches its own manifest but not the
    /// digest compiled into this build is refused while trust is
    /// `Embedded`, and nothing enters the cache.
    pub(crate) fn forged_bundles_are_refused<S: Subject>() {
        let base = private_dir();
        let store = S::with_cache_base(base.path()).unwrap();
        let Trust::Embedded { version } = store.trust() else {
            panic!("this contract needs a release build with no manifest override")
        };
        let release = private_dir();
        let bundle = b"forged bundle bytes";
        // The manifest's own check passes; only the compiled-in digest differs.
        let digest = sha256(bundle);
        let platforms: Vec<String> = [
            "linux-x86_64",
            "linux-aarch64",
            "macos-arm64",
            "macos-x86_64",
            "windows-x86_64",
            "windows-aarch64",
        ]
        .iter()
        .map(|p| {
            format!(
                r#""{p}": {{"url": "https://example.invalid/parsers.tar.zst", "sha256": "{digest}", "size": {}}}"#,
                bundle.len()
            )
        })
        .collect();
        let manifest = format!(
            r#"{{"version": "{version}", "platforms": {{{}}}, "languages": {{"python": {{"group": "all", "size": 1}}}}, "groups": {{"all": ["python"]}}}}"#,
            platforms.join(", ")
        );
        std::fs::write(release.path().join("parsers.json"), manifest).unwrap();
        std::fs::write(release.path().join("parsers.tar.zst"), bundle).unwrap();
        let before = files_under(base.path());
        let result = store.install(
            &[name("python")],
            &Source::Directory(release.path().to_path_buf()),
            false,
        );
        assert!(
            matches!(result, Err(GrammarError::Integrity(_))),
            "{result:?}"
        );
        let after: Vec<PathBuf> = files_under(base.path())
            .into_iter()
            .filter(|p| !before.contains(p))
            .filter(|p| p.file_name().is_none_or(|n| n != ".download.lock"))
            .collect();
        assert_eq!(after, Vec::<PathBuf>::new(), "a refused bundle left files");
        assert!(matches!(
            store.language(&name("python")),
            Err(GrammarError::NotInstalled(_))
        ));
    }

    /// A manifest can't steer the store outside its source: a bundle name
    /// that isn't a plain file name is refused, and nothing is installed.
    pub(crate) fn manifest_names_stay_inside_the_source<S: Subject>() {
        let base = private_dir();
        let store = S::with_cache_base(base.path()).unwrap();
        let version = store.inventory().unwrap().pack_version;
        let outside = private_dir();
        std::fs::write(outside.path().join("parsers.tar.zst"), b"outside").unwrap();
        for url in [
            "https://x.invalid/..",
            "https://x.invalid/",
            "../parsers.tar.zst",
            "https://x.invalid/a%2f..%2fparsers.tar.zst",
            "https://x.invalid/a\\..\\parsers.tar.zst",
        ] {
            let release = private_dir();
            let manifest = format!(
                r#"{{"version": "{version}", "platforms": {{"linux-x86_64": {{"url": "{url}", "sha256": "{}", "size": 7}}, "linux-aarch64": {{"url": "{url}", "sha256": "{}", "size": 7}}, "macos-arm64": {{"url": "{url}", "sha256": "{}", "size": 7}}}}, "languages": {{}}, "groups": {{}}}}"#,
                sha256(b"outside"),
                sha256(b"outside"),
                sha256(b"outside"),
            );
            std::fs::write(release.path().join("parsers.json"), manifest).unwrap();
            let result = store.install(
                &[name("python")],
                &Source::Directory(release.path().to_path_buf()),
                false,
            );
            assert!(
                matches!(
                    result,
                    Err(GrammarError::Network(_) | GrammarError::Integrity(_))
                ),
                "{url}: {result:?}"
            );
            assert!(matches!(
                store.language(&name("python")),
                Err(GrammarError::NotInstalled(_))
            ));
        }
    }

    /// Sources that aren't `https` URLs or absolute paths are refused
    /// before any IO.
    pub(crate) fn sources_are_https_or_absolute<S: Subject>() {
        let base = private_dir();
        let store = S::with_cache_base(base.path()).unwrap();
        for source in [
            Source::Url("http://example.com/release/".into()),
            Source::Url("file:///tmp/release".into()),
            Source::Url("ftp://example.com/".into()),
            Source::Directory(PathBuf::from("relative/dir")),
        ] {
            let result = store.install(&[name("python")], &source, false);
            assert!(
                matches!(result, Err(GrammarError::InvalidSource(_))),
                "{source:?}: {result:?}"
            );
        }
        assert_eq!(files_under(base.path()), Vec::<PathBuf>::new());
    }

    /// `clean` of an empty cache removes nothing and touches nothing
    /// beside the cache directory.
    pub(crate) fn clean_stays_inside_its_cache<S: Subject>() {
        let base = private_dir();
        let keep = base.path().join("keep.txt");
        std::fs::write(&keep, "mine").unwrap();
        let store = S::with_cache_base(base.path()).unwrap();
        assert_eq!(store.clean().unwrap(), Vec::<GrammarName>::new());
        assert_eq!(std::fs::read_to_string(&keep).unwrap(), "mine");
    }
}
