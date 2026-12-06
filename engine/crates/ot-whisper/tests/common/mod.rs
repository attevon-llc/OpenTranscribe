//! The synthetic Whisper of O-synth-T, exported in FP32 and loaded once per test binary.

use std::path::{Path, PathBuf};
use std::sync::OnceLock;

use ot_whisper::export::{ExportOptions, export_whisper};
use ot_whisper::manifest::WeightDtype;
use ot_whisper::reference::model::HostModel;
use ot_whisper::reference::search::{Arithmetic, LogitRules};
use ot_whisper::st::MappedSafetensors;
use ot_whisper::weights::ModelWeights;
use serde::Deserialize;

/// A test that may fail with any error.
pub(crate) type TestResult<T = ()> = Result<T, Box<dyn std::error::Error>>;

/// The synthetic fixtures directory.
pub(crate) fn fixtures() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/synth")
}

/// The exported model and its host reference.
pub(crate) struct Loaded {
    /// The FP32 host reference.
    pub model: HostModel,
    /// The loaded weights and manifest.
    pub weights: ModelWeights,
    _dir: tempfile::TempDir,
}

/// The model, exported and loaded once.
///
/// # Errors
///
/// Why it could not be loaded.
pub(crate) fn loaded() -> Result<&'static Loaded, String> {
    static LOADED: OnceLock<Result<Loaded, String>> = OnceLock::new();
    let load = || -> TestResult<Loaded> {
        let dir = tempfile::tempdir()?;
        let options = ExportOptions {
            dtype: WeightDtype::F32,
            repository: Some("opentranscribe/synthetic-whisper".into()),
            revision: Some("fixture".into()),
            license: "NOASSERTION".into(),
        };
        export_whisper(&fixtures().join("model"), dir.path(), &options)?;
        let weights = ModelWeights::open(dir.path())?;
        let model = HostModel::new(&weights)?;
        Ok(Loaded {
            model,
            weights,
            _dir: dir,
        })
    };
    LOADED
        .get_or_init(|| load().map_err(|e| format!("cannot load the synthetic model: {e}")))
        .as_ref()
        .map_err(Clone::clone)
}

/// Input `input`'s log-mel features.
///
/// # Errors
///
/// A missing or malformed fixture.
pub(crate) fn features(input: usize) -> TestResult<Vec<f32>> {
    let inputs = MappedSafetensors::open(&fixtures().join("transformers/inputs.safetensors"))?;
    let (shape, all) = inputs.f32("features")?;
    let per = shape[1] * shape[2];
    Ok(all[input * per..(input + 1) * per].to_vec())
}

/// `greedy.json`: the oracle's prompts and greedy tokens per input.
#[derive(Deserialize)]
pub(crate) struct Greedy {
    /// One per input.
    pub sequences: Vec<Sequence>,
}

/// One input's prompt and greedy tokens.
#[derive(Deserialize)]
pub(crate) struct Sequence {
    /// The input index.
    pub input: usize,
    /// Prompt token ids.
    pub prompt: Vec<u32>,
    /// Greedy tokens; the end token is kept when the oracle reached it.
    pub tokens: Vec<u32>,
}

/// The greedy oracle.
///
/// # Errors
///
/// A missing or malformed fixture.
pub(crate) fn greedy_oracle() -> TestResult<Greedy> {
    let text = std::fs::read_to_string(fixtures().join("transformers/greedy.json"))?;
    Ok(serde_json::from_str(&text)?)
}

/// CTranslate2's rules for the model's manifest: its suppress lists, FP32.
///
/// # Errors
///
/// A manifest whose special tokens are out of order.
pub(crate) fn logit_rules(weights: &ModelWeights) -> TestResult<LogitRules> {
    let manifest = weights.manifest();
    Ok(LogitRules {
        special: manifest.special_tokens()?,
        suppress: manifest.suppress_tokens.clone(),
        suppress_begin: manifest.begin_suppress_tokens.clone(),
        repetition_penalty: 1.0,
        no_repeat_ngram_size: 0,
        timestamps: None,
        arithmetic: Arithmetic::F32,
    })
}
