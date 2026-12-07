//! The real-model diarization checks both device legs run: the speakrs model files, the fox
//! fixture, and the three scenarios of `models_cpu.rs` and `models_cuda.rs`.
//!
//! Everything here needs `OT_ENGINE_TEST_MODELS=<provisioned directory>` and is `#[ignore]` in
//! the legs that call it; a set variable with an incomplete directory fails, a skip is never
//! silent.

#![expect(
    clippy::unwrap_used,
    clippy::expect_used,
    reason = "helpers outside #[test] functions; a failed unwrap is a failed test"
)]

use std::path::{Path, PathBuf};

use ot_engine_diar::backend::{DiarBackend, smoke};
use ot_engine_diar::load::{LoadSpec, Math, Mode, load};
use ot_engine_diar::types::{DiarInput, DiarOptions};
use ot_engine_gpu::{ModelId, Residency};

pub(crate) fn models_dir() -> Option<PathBuf> {
    std::env::var_os("OT_ENGINE_TEST_MODELS").map(PathBuf::from)
}

pub(crate) fn spec(dir: &Path, mode: Mode) -> LoadSpec {
    LoadSpec {
        model: ModelId::new("speakrs-community1"),
        dir: dir.to_owned(),
        mode,
        segmentation_math: Math::Fp32,
        embedding_math: Math::Fp32,
        graphs: false,
        tune_file: None,
        weights_bytes: 0,
        workspace_bytes: 0,
        residency: Residency::Pinned,
    }
}

fn fox() -> Vec<f32> {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../../backend/tests/fixtures/media/fox_speech.wav");
    let mut reader = hound::WavReader::open(path).unwrap();
    reader
        .samples::<i16>()
        .map(|s| f32::from(s.unwrap()) / 32768.0)
        .collect()
}

/// A set variable names a directory with every file the backend needs.
pub(crate) fn the_model_directory_is_complete(mode: Mode) {
    let Some(dir) = models_dir() else { return };
    let err = load(&spec(&dir, mode), None, None).err();
    assert!(
        !matches!(&err, Some(e) if e.to_string().contains("lacks")),
        "OT_ENGINE_TEST_MODELS is set but the directory is incomplete: {err:?}"
    );
}

/// Diarizing the fox fixture finds a speaker and returns unit-length centroids.
pub(crate) fn diarize_the_fixture(mode: Mode) {
    let dir = models_dir().expect("OT_ENGINE_TEST_MODELS");
    let (mut backend, _) = load(&spec(&dir, mode), None, None).unwrap();
    let audio = fox();
    let input = DiarInput {
        audio: &audio,
        file_id: "fox",
    };
    let inference = backend.infer(&[input]).into_iter().next().unwrap().unwrap();
    let opts = DiarOptions {
        return_centroids: true,
        request_gender: false,
    };
    let d = backend.finisher().finish(inference, opts).unwrap();
    assert!(d.num_speakers >= 1);
    assert!(!d.exclusive.is_empty());
    for c in &d.centroids {
        let norm: f32 = c.vector.iter().map(|x| x * x).sum::<f32>().sqrt();
        assert!(
            (norm - 1.0).abs() < 1e-3,
            "{} is not a unit vector",
            c.label
        );
    }
}

/// The fox fixture repeated to `seconds`, so every speakrs chunk but the last holds real audio.
fn fox_for(seconds: usize) -> Vec<f32> {
    let fox = fox();
    fox.iter().copied().cycle().take(seconds * 16_000).collect()
}

/// A separate `Embed` over a speaker's own turn points the way the inline centroid does.
///
/// The recording is 30 s, not the 3 s fixture: speakrs embeds 10 s chunks and zero-pads the
/// last one, and the WeSpeaker filterbank subtracts each window's mean, so the one chunk of a
/// 3 s file (70 % padding) yields an embedding no unpadded window matches (measured cosine
/// -0.0085, while the masked `Embed` of that same padded chunk equals the inline vector). With
/// whole chunks the inline centroid and the `Embed` of a turn agree (measured 0.99 on the CPU).
pub(crate) fn embed_equals_inline_centroid_direction(mode: Mode) {
    let dir = models_dir().expect("OT_ENGINE_TEST_MODELS");
    let (mut backend, _) = load(&spec(&dir, mode), None, None).unwrap();
    let audio = fox_for(30);
    let input = DiarInput {
        audio: &audio,
        file_id: "fox",
    };
    let inference = backend.infer(&[input]).into_iter().next().unwrap().unwrap();
    let opts = DiarOptions {
        return_centroids: true,
        request_gender: false,
    };
    let d = backend.finisher().finish(inference, opts).unwrap();
    let centroid = d.centroids.first().expect("a centroid");
    let turn = d
        .exclusive
        .iter()
        .filter(|t| t.speaker == centroid.label)
        .max_by(|a, b| (a.end - a.start).total_cmp(&(b.end - b.start)))
        .unwrap();
    let span = &audio[(turn.start * 16_000.0) as usize..(turn.end * 16_000.0) as usize];
    let windows =
        ot_engine_diar::embed::fit_to_window(span, ot_engine_diar::embed::WindowRule::TileTo10s);
    let refs: Vec<&[f32]> = windows.iter().map(Vec::as_slice).collect();
    let vectors: Vec<_> = backend
        .embed(&refs)
        .into_iter()
        .map(Result::unwrap)
        .collect();
    let pooled = ot_engine_diar::embed::pool(&vectors).unwrap();
    let cosine: f32 = pooled
        .vector
        .iter()
        .zip(&centroid.vector)
        .map(|(a, b)| a * b)
        .sum();
    // The S4b value replaces this bound when M0 supplies it (pending row S4b).
    assert!(cosine > 0.5, "cosine {cosine}");
}

/// The backend's own smoke run passes on the loaded models.
pub(crate) fn the_smoke_run_passes(mode: Mode) {
    let dir = models_dir().expect("OT_ENGINE_TEST_MODELS");
    let (mut backend, _) = load(&spec(&dir, mode), None, None).unwrap();
    smoke(&mut backend).unwrap();
}
