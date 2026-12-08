//! The architecture differences inside the Whisper family, on variants of the synthetic Whisper of
//! the test fixtures: a checkpoint without usable alignment heads (distil-medium.en and
//! distil-large-v2 list none; distil-small.en lists its teacher's, layers up to 11 of a 4-layer
//! decoder), the English-only builds (`.en`: no languages, no task tokens in the prompt) and the
//! 128-bin log-mel of large-v3 and its distillations. Each variant is the fixture with one file
//! changed, exported and run on the FP32 host reference.

use std::path::{Path, PathBuf};

use ot_whisper::export::{ExportOptions, export_whisper};
use ot_whisper::manifest::{Manifest, WeightDtype};
use ot_whisper::mel::PadMode;
use ot_whisper::reference::mel::log_mel;
use ot_whisper::reference::model::HostModel;
use ot_whisper::st::MappedSafetensors;
use ot_whisper::weights::ModelWeights;
use safetensors::{Dtype, View};
use serde_json::Value;

type TestResult<T = ()> = Result<T, Box<dyn std::error::Error>>;

fn synth() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/synth/model")
}

fn options() -> ExportOptions {
    ExportOptions {
        dtype: WeightDtype::F32,
        repository: Some("opentranscribe/synthetic-whisper".into()),
        revision: Some("fixture".into()),
        license: "NOASSERTION".into(),
    }
}

/// A copy of the fixture checkpoint with `edit` applied to one of its JSON files.
fn variant(file: &str, edit: impl FnOnce(&mut Value)) -> TestResult<tempfile::TempDir> {
    let dir = tempfile::tempdir()?;
    for name in [
        "config.json",
        "generation_config.json",
        "tokenizer.json",
        "model.safetensors",
    ] {
        std::fs::copy(synth().join(name), dir.path().join(name))?;
    }
    let path = dir.path().join(file);
    let mut json: Value = serde_json::from_slice(&std::fs::read(&path)?)?;
    edit(&mut json);
    std::fs::write(&path, serde_json::to_vec_pretty(&json)?)?;
    Ok(dir)
}

fn export(model: &Path) -> TestResult<(tempfile::TempDir, Manifest)> {
    let out = tempfile::tempdir()?;
    let manifest = export_whisper(model, out.path(), &options())?;
    Ok((out, manifest))
}

/// The fixture's decoder: 2 layers of 2 heads, so the second half is layer 1.
const SECOND_HALF: [[usize; 2]; 2] = [[1, 0], [1, 1]];

#[test]
fn a_checkpoint_without_alignment_heads_times_words_on_the_second_half_of_the_decoder() -> TestResult
{
    let none = variant("generation_config.json", |g| {
        g.as_object_mut().map(|o| o.remove("alignment_heads"));
    })?;
    let (_out, manifest) = export(none.path())?;
    assert_eq!(manifest.alignment_heads, SECOND_HALF);
    let empty = variant("generation_config.json", |g| {
        g["alignment_heads"] = Value::Array(Vec::new());
    })?;
    assert_eq!(export(empty.path())?.1.alignment_heads, SECOND_HALF);
    Ok(())
}

#[test]
fn heads_of_layers_the_decoder_does_not_have_are_replaced_not_exported() -> TestResult {
    let teacher = variant("generation_config.json", |g| {
        g["alignment_heads"] = serde_json::json!([[6, 6], [1, 0]]);
    })?;
    let (_out, manifest) = export(teacher.path())?;
    assert_eq!(manifest.alignment_heads, SECOND_HALF);
    Ok(())
}

#[test]
fn the_checkpoints_own_heads_are_kept_when_they_fit() -> TestResult {
    let own = variant("generation_config.json", |g| {
        g["alignment_heads"] = serde_json::json!([[0, 1]]);
    })?;
    assert_eq!(export(own.path())?.1.alignment_heads, vec![[0, 1]]);
    Ok(())
}

#[test]
fn an_english_only_build_exports_with_no_languages() -> TestResult {
    let english = variant("generation_config.json", |g| {
        if let Some(o) = g.as_object_mut() {
            o.remove("lang_to_id");
            o.remove("task_to_id");
            o.insert("is_multilingual".into(), Value::Bool(false));
        }
    })?;
    let (_out, manifest) = export(english.path())?;
    assert!(manifest.languages.is_empty(), "{:?}", manifest.languages);
    let multilingual = export(&synth())?.1;
    assert!(!multilingual.languages.is_empty());
    assert_eq!(
        manifest.tokens, multilingual.tokens,
        "the special ids come from the tokenizer when generation_config has no task table"
    );
    Ok(())
}

/// One stored tensor of a rewritten checkpoint.
struct Owned {
    shape: Vec<usize>,
    bytes: Vec<u8>,
}

impl View for &Owned {
    fn dtype(&self) -> Dtype {
        Dtype::F32
    }

    fn shape(&self) -> &[usize] {
        &self.shape
    }

    fn data(&self) -> std::borrow::Cow<'_, [u8]> {
        std::borrow::Cow::Borrowed(&self.bytes)
    }

    fn data_len(&self) -> usize {
        self.bytes.len()
    }
}

/// The fixture with `num_mel_bins` 128: conv1 takes 128 input channels (the first 80 are the
/// fixture's, the rest a deterministic pattern), as large-v3's and its distillations' does.
fn mel_128() -> TestResult<tempfile::TempDir> {
    let dir = variant("config.json", |c| c["num_mel_bins"] = Value::from(128))?;
    let source = MappedSafetensors::open(&synth().join("model.safetensors"))?;
    let tensors = source.tensors()?;
    let mut owned = Vec::new();
    for name in tensors.names() {
        let (mut shape, mut values) = source.f32(name)?;
        if name.ends_with("encoder.conv1.weight") {
            let (out, inp, k) = (shape[0], shape[1], shape[2]);
            let mut wide = vec![0.0_f32; out * 128 * k];
            for o in 0..out {
                for c in 0..128 {
                    for t in 0..k {
                        wide[(o * 128 + c) * k + t] = if c < inp {
                            values[(o * inp + c) * k + t]
                        } else {
                            let i = u16::try_from((o * 131 + c * 7 + t) % 97)?;
                            (f32::from(i) - 48.0) / 480.0
                        };
                    }
                }
            }
            (shape, values) = (vec![out, 128, k], wide);
        }
        let bytes = values.iter().flat_map(|v| v.to_le_bytes()).collect();
        owned.push((name.to_owned(), Owned { shape, bytes }));
    }
    let views: Vec<(String, &Owned)> = owned.iter().map(|(n, t)| (n.clone(), t)).collect();
    safetensors::serialize_to_file(views, None, &dir.path().join("model.safetensors"))?;
    Ok(dir)
}

fn tone() -> Vec<i16> {
    (0..16_000 * 4)
        .map(|i: i32| {
            let t = f64::from(i) / 16_000.0;
            let v = 6000.0 * (2.0 * std::f64::consts::PI * 440.0 * t).sin();
            #[expect(clippy::cast_possible_truncation, reason = "bounded by the amplitude")]
            let s = v as i16;
            s
        })
        .collect()
}

#[test]
fn a_128_bin_model_exports_and_encodes_128_bin_features() -> TestResult {
    let model = mel_128()?;
    let (out, manifest) = export(model.path())?;
    assert_eq!(
        (manifest.dims.num_mel_bins, manifest.mel.n_mels),
        (128, 128)
    );
    let weights = ModelWeights::open(out.path())?;
    let host = HostModel::new(&weights)?;
    #[expect(clippy::cast_possible_truncation, reason = "log-mel values are small")]
    let features: Vec<f32> = log_mel(&tone(), 128, PadMode::FeaturesZero)?
        .iter()
        .map(|v| *v as f32)
        .collect();
    assert_eq!(features.len(), 128 * 3000);
    let encoded = host.encode(&features, None)?;
    assert_eq!(encoded.len(), 1500 * manifest.dims.d_model);
    assert!(encoded.iter().all(|v| v.is_finite()));
    let eighty = log_mel(&tone(), 80, PadMode::FeaturesZero)?;
    #[expect(clippy::cast_possible_truncation, reason = "log-mel values are small")]
    let eighty: Vec<f32> = eighty.iter().map(|v| *v as f32).collect();
    assert!(
        host.encode(&eighty, None).is_err(),
        "an 80-bin window is refused by a 128-bin model, not read as a shorter window"
    );
    Ok(())
}

/// CrisperWhisper's layout: large-v3's 128-bin log-mel, alignment heads of its own (its
/// attention-loss heads in `generation_config.json`) and no `tokenizer.json`, only the slow
/// tokenizer's files with every space its own token (`tests/fixtures/synth/crisper`).
fn crisper_layout() -> TestResult<tempfile::TempDir> {
    let dir = mel_128()?;
    std::fs::remove_file(dir.path().join(ot_whisper::export::TOKENIZER_FILE))?;
    for name in ["vocab.json", "merges.txt", "tokenizer_config.json"] {
        std::fs::copy(synth().join("../crisper").join(name), dir.path().join(name))?;
    }
    let path = dir.path().join("generation_config.json");
    let mut generation: Value = serde_json::from_slice(&std::fs::read(&path)?)?;
    generation["alignment_heads"] = serde_json::json!([[1, 1], [0, 0]]);
    std::fs::write(&path, serde_json::to_vec_pretty(&generation)?)?;
    Ok(dir)
}

#[test]
fn a_fine_tune_with_only_slow_tokenizer_files_exports_with_its_mels_heads_and_a_tokenizer()
-> TestResult {
    let model = crisper_layout()?;
    let (out, manifest) = export(model.path())?;
    assert_eq!(
        (manifest.dims.num_mel_bins, manifest.mel.n_mels),
        (128, 128)
    );
    assert_eq!(manifest.alignment_heads, vec![[1, 1], [0, 0]]);
    assert_eq!(
        manifest.tokens,
        export(&synth())?.1.tokens,
        "the special ids are the declared ones, holes or not"
    );
    let written = std::fs::read(out.path().join(ot_whisper::export::TOKENIZER_FILE))?;
    let tokenizer = tokenizers::Tokenizer::from_bytes(&written).map_err(|e| e.to_string())?;
    assert_eq!(
        tokenizer.token_to_id("<|notimestamps|>"),
        Some(manifest.tokens.no_timestamps)
    );
    ModelWeights::open(out.path())?;
    Ok(())
}
