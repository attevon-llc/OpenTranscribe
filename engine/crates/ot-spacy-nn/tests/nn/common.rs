//! Fixture paths for the parity tests.

use std::path::{Path, PathBuf};

/// Test result with any error.
pub type TestResult<T = ()> = Result<T, Box<dyn std::error::Error>>;

/// The committed fixture directory.
pub fn fixtures() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures")
}

/// The unpacked `en_core_web_sm-3.8.0` directory, from `OT_SPACY_PACKAGE_DIR`. The tests that
/// need the model weights are `#[ignore]`d and fail loudly when run without it.
pub fn package_dir() -> TestResult<PathBuf> {
    let dir = std::env::var_os("OT_SPACY_PACKAGE_DIR")
        .map(PathBuf::from)
        .unwrap_or_default();
    if !dir.join("tok2vec/model").is_file() {
        return Err(
            "set OT_SPACY_PACKAGE_DIR to an unpacked en_core_web_sm-3.8.0 directory".into(),
        );
    }
    Ok(dir)
}
