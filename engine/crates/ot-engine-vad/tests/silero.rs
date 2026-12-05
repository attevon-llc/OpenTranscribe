//! Silero v6 on ONNX Runtime against faster-whisper 1.2.1's own probabilities.
//!
//! Needs the model and ONNX Runtime, so the comparison is `#[ignore]`d and runs in sweep T2a
//! (CPU only):
//!
//! ```text
//! OT_ENGINE_TEST_MODELS=<dir holding silero_vad_v6.onnx> ORT_DYLIB_PATH=<libonnxruntime.so> \
//!   CUDA_VISIBLE_DEVICES= cargo test -p ot-engine-vad --test silero -- --include-ignored
//! ```
//!
//! The file is faster-whisper 1.2.1's `faster_whisper/assets/silero_vad_v6.onnx`.

#[path = "common/pcm.rs"]
mod pcm;

use std::path::{Path, PathBuf};

use ot_engine_vad::silero::{SILERO_V6_FILE, SileroOptions, SileroV6};
use ot_engine_vad::{VadError, VadScan};
use serde::Deserialize;

/// The probabilities faster-whisper recorded on sample_short.wav.
#[derive(Deserialize)]
struct Recorded {
    audio_samples: u64,
    probs: Vec<f32>,
}

fn model_path() -> Option<PathBuf> {
    std::env::var_os("OT_ENGINE_TEST_MODELS").map(|d| PathBuf::from(d).join(SILERO_V6_FILE))
}

fn sample_short() -> Result<Vec<f32>, hound::Error> {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../../backend/tests/fixtures/media/sample_short.wav");
    hound::WavReader::open(path)?
        .samples::<i16>()
        .map(|s| s.map(|x| f32::from(x) / 32768.0))
        .collect()
}

#[test]
fn the_silero_model_is_present_when_the_variable_is_set() {
    let Some(path) = model_path() else { return };
    assert!(
        path.is_file(),
        "OT_ENGINE_TEST_MODELS is set but {} is missing; copy faster-whisper 1.2.1's \
         faster_whisper/assets/silero_vad_v6.onnx there",
        path.display()
    );
}

#[test]
fn a_file_that_is_not_the_pinned_model_is_refused() {
    let dir = tempfile::tempdir().unwrap();
    let fake = dir.path().join(SILERO_V6_FILE);
    std::fs::write(&fake, b"not a model").unwrap();
    let err = SileroV6::load(&fake, &SileroOptions::default()).err();
    assert!(
        matches!(&err, Some(VadError::ModelFile { reason, .. }) if reason.contains("sha256")),
        "{err:?}"
    );
}

#[test]
#[ignore = "needs silero_vad_v6.onnx in OT_ENGINE_TEST_MODELS and ONNX Runtime (sweep T2a, CPU)"]
fn silero_matches_faster_whisper_probabilities() {
    let path = model_path().expect("OT_ENGINE_TEST_MODELS must be set");
    let model = SileroV6::load(&path, &SileroOptions::default()).unwrap();
    let fx: Recorded =
        serde_json::from_str(include_str!("fixtures/silero_v6_sample_short.json")).unwrap();
    let audio = sample_short().unwrap();
    assert_eq!(audio.len() as u64, fx.audio_samples);

    let pcm = pcm::GrowingPcm::new(audio);
    // Three steps, so the state and context carry across calls as they do on a growing spool.
    let mut scan = VadScan::new(model, 100);
    for (upto, complete) in [(40_000, false), (100_000, false), (fx.audio_samples, true)] {
        pcm.grow_to(upto, complete);
        scan.advance(&pcm).unwrap();
    }
    let got = scan.frames().probs();
    assert_eq!(got.len(), fx.probs.len());

    let max_diff = got
        .iter()
        .zip(&fx.probs)
        .map(|(a, b)| (a - b).abs())
        .fold(0.0f32, f32::max);
    let agree = got
        .iter()
        .zip(&fx.probs)
        .filter(|(a, b)| (**a >= 0.5) == (**b >= 0.5))
        .count();
    let agreement = agree as f64 / got.len() as f64;
    // Wave 2 plan section 4.4 (provisional): within 0.02, thresholded frames agree on >= 99.5%.
    assert!(max_diff <= 0.02, "max |p - p_fw| = {max_diff}");
    assert!(agreement >= 0.995, "agreement {agreement}");
}
