//! Tests that need the real speakrs model files. They are `#[ignore]`; the sweep runs them with
//! `--include-ignored` and `OT_ENGINE_TEST_MODELS=<provisioned directory>` on the CPU feature.
//! A guard test fails when the variable is set and a required file is missing, so a skip is
//! never silent.

#![cfg(feature = "cpu")]
#![expect(
    clippy::unwrap_used,
    reason = "helpers outside #[test] functions; a failed unwrap is a failed test"
)]

use std::path::{Path, PathBuf};

use ot_engine_diar::backend::{DiarBackend, smoke};
use ot_engine_diar::load::{LoadSpec, Math, Mode, load};
use ot_engine_diar::types::{DiarInput, DiarOptions};
use ot_engine_gpu::{ModelId, Residency};

fn models_dir() -> Option<PathBuf> {
    std::env::var_os("OT_ENGINE_TEST_MODELS").map(PathBuf::from)
}

fn spec(dir: &Path) -> LoadSpec {
    LoadSpec {
        model: ModelId::new("speakrs-community1"),
        dir: dir.to_owned(),
        mode: Mode::Cpu,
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

#[test]
fn the_model_directory_is_complete_when_the_variable_is_set() {
    let Some(dir) = models_dir() else { return };
    let err = load(&spec(&dir), None, None).err();
    assert!(
        !matches!(&err, Some(e) if e.to_string().contains("lacks")),
        "OT_ENGINE_TEST_MODELS is set but the directory is incomplete: {err:?}"
    );
}

#[test]
fn an_empty_directory_fails_the_load_and_names_what_is_missing() {
    let empty = tempfile::tempdir().unwrap();
    let err = load(&spec(empty.path()), None, None)
        .err()
        .expect("a load error");
    let text = err.to_string();
    assert!(
        text.contains("lacks") && text.contains("provision"),
        "{text}"
    );
}

#[test]
fn a_refused_lease_fails_the_load_before_any_file_is_read() {
    use std::sync::Arc;

    use ot_engine_gpu::fake::FakeProbe;
    use ot_engine_gpu::{EvictingGovernor, VramBudget};

    let probe = Arc::new(FakeProbe::new(12 << 30, 12 << 30));
    let budget = VramBudget {
        vram_budget_mb: 2_000,
        headroom_mb: 0,
        reserved_external_mb: 0,
        pcm_arena_mb: 0,
    };
    let ledger = EvictingGovernor::new(budget, probe).unwrap();
    let empty = tempfile::tempdir().unwrap();
    let mut s = spec(empty.path());
    s.mode = Mode::Cuda;
    s.weights_bytes = 3_000 << 20;
    let err = load(&s, Some(&ledger), None).err().expect("a load error");
    let text = err.to_string();
    assert!(text.contains("ledger refused"), "{text}");
    assert!(!text.contains("lacks"), "no file was looked at: {text}");
}

#[test]
#[ignore = "needs OT_ENGINE_TEST_MODELS (speakrs model files)"]
fn diarize_fixture_cpu() {
    let dir = models_dir().expect("OT_ENGINE_TEST_MODELS");
    let (mut backend, _) = load(&spec(&dir), None, None).unwrap();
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

#[test]
#[ignore = "needs OT_ENGINE_TEST_MODELS (speakrs model files)"]
fn embed_equals_inline_centroid_direction() {
    let dir = models_dir().expect("OT_ENGINE_TEST_MODELS");
    let (mut backend, _) = load(&spec(&dir), None, None).unwrap();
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
    let centroid = d.centroids.first().expect("a centroid");
    let turn = d
        .exclusive
        .iter()
        .find(|t| t.speaker == centroid.label)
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

#[test]
#[ignore = "needs OT_ENGINE_TEST_MODELS (speakrs model files)"]
fn the_smoke_run_passes_on_the_loaded_models() {
    let dir = models_dir().expect("OT_ENGINE_TEST_MODELS");
    let (mut backend, _) = load(&spec(&dir), None, None).unwrap();
    smoke(&mut backend).unwrap();
}
