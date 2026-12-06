//! The Parakeet backend's configuration from the engine config (L2-A, wave-2 plan section 10.3,
//! "Profile mapping").

use std::path::{Path, PathBuf};
use std::time::Duration;

use ot_engine_config::{GpuFacts, LoadInputs, MapEnv, load};
use ot_engine_server::parakeet::parakeet_config;

fn config_dir() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../config")
}

fn card() -> Option<GpuFacts> {
    Some(GpuFacts {
        name: "NVIDIA GeForce RTX 3080 Ti".into(),
        total_mb: 12_288,
    })
}

#[test]
fn batching_and_scriptrs_keys_map_to_the_scheduler() {
    let sweep = config_dir().join("operator.sweep.toml");
    let loaded = load(&LoadInputs {
        operator_file: Some(&sweep),
        env: &MapEnv::default(),
        gpu: card(),
    })
    .unwrap();
    let c = parakeet_config(&loaded.config, PathBuf::from("/stage")).unwrap();
    let m = &loaded.config.models.parakeet_tdt_0_6b_v3;
    assert_eq!(
        c.scheduler.max_batch, 8,
        "the sweep file's batching.max_batch"
    );
    assert_eq!(c.scheduler.batch_wait, Duration::from_micros(2000));
    assert_eq!(c.scheduler.decoder_rows, m.scriptrs.decoder_rows);
    assert_eq!(c.weights_mb, 1400, "vram.weights_mb");
    assert_eq!(c.model_dir, PathBuf::from(&m.scriptrs.dir));
    assert_eq!(c.stage_dir, PathBuf::from("/stage"));
    assert_eq!(
        (c.slices.min_s, c.slices.max_s, c.slices.skip_silence_s),
        (240, 600, Some(10))
    );
    assert_eq!((c.slices_in_flight_per_job, c.max_slices_in_flight), (2, 4));
    c.validate().unwrap();
}

/// The rtx3080ti-12g profile carries S7's and S14's measured Parakeet values (2026-12-05).
#[test]
fn the_3080_ti_profile_supplies_the_measured_values() {
    let loaded = load(&LoadInputs {
        operator_file: None,
        env: &MapEnv::default(),
        gpu: card(),
    })
    .unwrap();
    let c = parakeet_config(&loaded.config, PathBuf::from("/stage")).unwrap();
    assert_eq!(c.scheduler.max_batch, 32, "batching.max_batch");
    assert_eq!(c.scheduler.batch_wait, Duration::ZERO);
    assert_eq!(c.weights_mb, 1200, "vram.weights_mb");
}

/// A profile that has not measured Parakeet leaves its values pending; the mapping names them.
#[test]
fn a_pending_value_is_refused_by_name() {
    let a6000 = Some(GpuFacts {
        name: "NVIDIA RTX A6000".into(),
        total_mb: 49_140,
    });
    let loaded = load(&LoadInputs {
        operator_file: None,
        env: &MapEnv::default(),
        gpu: a6000,
    })
    .unwrap();
    let err = parakeet_config(&loaded.config, PathBuf::from("/stage")).unwrap_err();
    assert!(err.contains("models.parakeet-tdt-0_6b-v3."), "{err}");
    assert!(err.contains("pending"), "{err}");
}
