//! The production gender classifier loaded from a model set directory, served by the engine:
//! `/healthz` and the advertised features follow the loaded model, and a diarization that asks
//! for gender gets the model's verdicts. The set is `ot-encoder`'s seeded tiny wav2vec2
//! classifier laid out as the `gender` set is (`model.safetensors`, `config.json`,
//! `preprocessor_config.json` under `<root>/gender/<revision>`), on the host backend.

use std::path::{Path, PathBuf};
use std::sync::Arc;

use ot_cpu::Compute;
use ot_engine_diar::gender_model::{GenderDevice, GenderProvenance, Wav2vec2Gender};
use serde_json::{Value, json};

use crate::common::http_get;
use crate::harness::{Options, post, start};

const REVISION: &str = "ebbf41293c8dbea45c5bb0de6e3ef77bf89cc2ee";

/// The tiny model copied into `root` as the `gender` set's directory.
fn gender_set(root: &Path) -> std::io::Result<PathBuf> {
    let src = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../ot-encoder/tests/fixtures/tiny-wav2vec2/w2v-cls");
    let dir = root.join("gender").join(REVISION);
    std::fs::create_dir_all(&dir)?;
    for name in [
        "model.safetensors",
        "config.json",
        "preprocessor_config.json",
    ] {
        std::fs::copy(src.join(name), dir.join(name))?;
    }
    Ok(dir)
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_loaded_gender_set_is_reported_advertised_and_used() {
    let root = tempfile::tempdir().expect("tempdir");
    let provenance = GenderProvenance {
        repository: "prithivMLmods/Common-Voice-Gender-Detection".into(),
        revision: REVISION.into(),
        license: "Apache-2.0".into(),
    };
    let dir = gender_set(root.path()).expect("the set is laid out");
    let model = Wav2vec2Gender::load(
        &dir,
        &provenance,
        GenderDevice::Cpu {
            compute: Arc::new(Compute::new(2).expect("the pool starts")),
        },
    )
    .expect("the set loads");
    let e = start(Options {
        gender: Some(Arc::new(model)),
        ..Options::default()
    })
    .await;

    let (_, body) = http_get(e.http, "/healthz", None).await;
    let j: Value = serde_json::from_str(&body).expect("json");
    assert_eq!(j["models_gender"], true);
    let features = j["features"].as_array().expect("features");
    assert!(features.contains(&json!("jobs.gender")) && features.contains(&json!("embed.gender")));

    let asked = post(
        e.http,
        "/diarize",
        r#"{"wav_path":"/audio/10s.wav","gender":true}"#,
        true,
        &[],
    )
    .await;
    assert_eq!(asked.status, 200, "{}", asked.body);
    let g = &asked.json()["speaker_gender"];
    for speaker in ["SPEAKER_00", "SPEAKER_01"] {
        let label = g[speaker]["label"].as_str().expect("label");
        assert!(label == "female" || label == "male", "{g}");
        let confidence = g[speaker]["confidence"].as_f64().expect("confidence");
        assert!((0.5..=1.0).contains(&confidence), "{g}");
    }
    e.stop().await;
}
