//! The native Silero v6 against faster-whisper 1.2.1's own probabilities on `sample_short.wav`.
//!
//! Needs the weights, so the comparison is `#[ignore]`d and runs in the coordinator's wave (CPU
//! only):
//!
//! ```text
//! OT_ENGINE_TEST_MODELS=<dir holding silero_vad_v6.onnx> CUDA_VISIBLE_DEVICES= \
//!   cargo test -p ot-engine-vad --test native -- --include-ignored
//! ```
//!
//! The file is faster-whisper 1.2.1's `faster_whisper/assets/silero_vad_v6.onnx`.

#[path = "common/fixture.rs"]
mod fixture;
#[path = "common/pcm.rs"]
mod pcm;

use std::path::{Path, PathBuf};

use ot_engine_vad::native::{SILERO_V6_FILE, SileroNative};
use ot_engine_vad::{VadFrames, VadScan, regions};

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
fn the_silero_weights_are_present_when_the_variable_is_set() {
    let Some(path) = model_path() else { return };
    assert!(
        path.is_file(),
        "OT_ENGINE_TEST_MODELS is set but {} is missing; copy faster-whisper 1.2.1's \
         faster_whisper/assets/silero_vad_v6.onnx there",
        path.display()
    );
}

#[test]
#[ignore = "needs silero_vad_v6.onnx in OT_ENGINE_TEST_MODELS (coordinator's wave, CPU)"]
fn native_silero_matches_faster_whisper() {
    let path = model_path().expect("OT_ENGINE_TEST_MODELS must be set");
    let model = SileroNative::load(&path).unwrap();
    let fx = fixture::fixture().unwrap();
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
    // Plan 3.1 row 4: per-window |delta| <= 1e-4.
    assert!(max_diff <= 1e-4, "max |p - p_fw| = {max_diff}");

    let frames = VadFrames::from_parts(got.to_vec(), fx.audio_samples, true);
    for case in &fx.cases {
        let want: Vec<_> = case.regions.iter().map(|r| r[0]..r[1]).collect();
        let params = case.params.region_params();
        assert_eq!(regions(&frames, &params), want, "regions for {params:?}");
    }
}
