//! The tiny fixtures of `scripts/encoder_oracle/tiny_bert.py`, shared by the CPU tests.

use std::path::{Path, PathBuf};

use ot_encoder::export::ExportOptions;
use ot_encoder::manifest::WeightDtype;

/// A test that may fail with any error.
pub type TestResult<T = ()> = Result<T, Box<dyn std::error::Error>>;

/// The snapshot directory of one tiny model.
pub fn tiny_dir(name: &str) -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures/tiny")
        .join(name)
}

/// Export options for a fixture, which is not a Hub cache path.
pub fn options(name: &str, dtype: WeightDtype) -> ExportOptions {
    ExportOptions {
        dtype,
        repository: Some(format!("ot-encoder-fixtures/{name}")),
        revision: Some("tiny_bert.py".into()),
        license: "Apache-2.0".into(),
    }
}
