//! Tells the grammar store (src/implementations/grammar) where this build's
//! dependencies' build scripts write their output: tree-sitter-language-pack
//! compiles into its own output directory there a path it loads grammar
//! libraries from without verifying them.

use std::path::PathBuf;

fn main() {
    // `<build dir>/kelpye-native-<hash>/out`, beside `<build dir>/tree-sitter-language-pack-<hash>/out`.
    let out = PathBuf::from(std::env::var_os("OUT_DIR").expect("cargo sets OUT_DIR"));
    let build = out
        .parent()
        .and_then(|p| p.parent())
        .expect("OUT_DIR is <build dir>/<package>-<hash>/out");
    println!("cargo:rustc-env=KELPYE_CARGO_BUILD_DIR={}", build.display());
    println!("cargo:rerun-if-changed=build.rs");
}
