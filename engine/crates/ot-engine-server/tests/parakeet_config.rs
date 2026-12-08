//! The Parakeet backend's configuration from the engine config (
//! "Profile mapping").

use std::path::{Path, PathBuf};
use std::time::Duration;

use ot_engine_config::{GpuFacts, LoadInputs, MapEnv, Resolvable, load};
use ot_engine_server::parakeet::{model_table, models, parakeet_config};

const V3: &str = "parakeet-tdt-0_6b-v3";
const V2: &str = "parakeet-tdt-0_6b-v2";

fn config_dir() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../config")
}

fn card() -> Option<GpuFacts> {
    Some(GpuFacts {
        name: "NVIDIA GeForce RTX 3080 Ti".into(),
        total_mb: 12_288,
        compute_capability: (8, 6),
        sm_count: 80,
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
    let c = parakeet_config(&loaded.config, V3).unwrap();
    let m = &loaded.config.models.parakeet_tdt_0_6b_v3;
    assert_eq!(
        c.scheduler.max_batch, 8,
        "the sweep file's batching.max_batch"
    );
    assert_eq!(c.scheduler.batch_wait, Duration::from_micros(2000));
    assert_eq!(c.scheduler.decoder_rows, m.scriptrs.decoder_rows);
    assert_eq!(c.weights_mb, 1400, "vram.weights_mb");
    assert_eq!(c.model_dir, PathBuf::from(&m.scriptrs.dir));
    assert_eq!(
        (c.slices.min_s, c.slices.max_s, c.slices.skip_silence_s),
        (240, 600, Some(10))
    );
    assert_eq!((c.slices_in_flight_per_job, c.max_slices_in_flight), (2, 4));
    assert_eq!(
        c.live_open_launch_windows, m.scriptrs.live_open_launch_windows,
        "scriptrs.live_open_launch_windows"
    );
    assert_eq!(c.live_open_launch_windows, 1, "one window per batch launch");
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
    let c = parakeet_config(&loaded.config, V3).unwrap();
    assert_eq!(c.scheduler.max_batch, 32, "batching.max_batch");
    assert_eq!(c.scheduler.batch_wait, Duration::ZERO);
    assert_eq!(c.weights_mb, 1200, "vram.weights_mb");
}

/// A configuration that has not measured Parakeet leaves its values pending; the mapping names them.
#[test]
fn a_pending_value_is_refused_by_name() {
    let loaded = load(&LoadInputs {
        operator_file: None,
        env: &MapEnv::default(),
        gpu: None,
    })
    .unwrap();
    let mut config = loaded.config;
    config.models.parakeet_tdt_0_6b_v3.batching.max_batch = Resolvable::pending("S14");
    let err = parakeet_config(&config, V3).unwrap_err();
    assert!(err.contains("models.parakeet-tdt-0_6b-v3."), "{err}");
    assert!(err.contains("pending"), "{err}");
}

/// v2 is a second model with its own table, directory and lease, built by the same mapping.
#[test]
fn v2_has_its_own_table_and_directory() {
    let loaded = load(&LoadInputs {
        operator_file: None,
        env: &MapEnv::default(),
        gpu: card(),
    })
    .unwrap();
    let c = parakeet_config(&loaded.config, V2).unwrap();
    let m = &loaded.config.models.parakeet_tdt_0_6b_v2;
    assert_eq!(c.model_dir, PathBuf::from(&m.scriptrs.dir));
    assert!(
        c.model_dir
            .ends_with("parakeet-tdt-0_6b-v2/ff259a9006fcd3fe19077ec5b76165c7703a7245")
    );
    assert_eq!(c.weights_mb, 1200);
    assert_eq!(
        models(&loaded.config),
        [V3, V2, LIGHT],
        "the default model is first"
    );
    let err = parakeet_config(&loaded.config, "parakeet-tdt-0_6b-v9").unwrap_err();
    assert!(err.contains("not a Parakeet model"), "{err}");
}

/// Every upload stayed `processing` because the stage sat under `scratch.root`, which
/// compose mounts read-only into the engine (the workers' handoff WAVs), so every load failed
/// with EROFS. The stage is the engine's own state: it goes under `scratch.spool_dir`, the
/// volume every deployment makes writable for the engine, and follows an operator who moves it.
#[test]
fn the_stage_is_under_the_writable_spool_and_never_the_read_only_scratch_root() {
    for env in [
        MapEnv::default(),
        MapEnv::new([("OT_ENGINE__SCRATCH__SPOOL_DIR", "/elsewhere/spool")]),
    ] {
        let loaded = load(&LoadInputs {
            operator_file: None,
            env: &env,
            gpu: card(),
        })
        .unwrap();
        let scratch = &loaded.config.scratch;
        let mut stages = Vec::new();
        for id in models(&loaded.config) {
            let stage = parakeet_config(&loaded.config, id).unwrap().stage_dir;
            assert!(
                stage.starts_with(&scratch.spool_dir),
                "{id}: {} is not under scratch.spool_dir {}",
                stage.display(),
                scratch.spool_dir
            );
            assert!(
                !stage.starts_with(&scratch.root),
                "{id}: {} is under the read-only scratch.root",
                stage.display()
            );
            stages.push(stage);
        }
        assert_ne!(stages[0], stages[1], "each model stages on its own");
    }
}

const LIGHT: &str = "parakeet-tdt-ctc-110m";

/// An operator file with the 110M model's whole table, overriding the shipped one.
const LIGHT_TABLE: &str = r#"
[models.parakeet-tdt-ctc-110m]
residency = "lazy"
backend = "scriptrs"
[models.parakeet-tdt-ctc-110m.vram]
weights_mb = 300
workspace_mb = 800
[models.parakeet-tdt-ctc-110m.batching]
preferred_batch_sizes = [16]
max_batch = 16
max_queue_delay_us = 0
max_queue_size = 256
live_open_max_batch = 1
[models.parakeet-tdt-ctc-110m.scriptrs]
dir = "/models/engine/parakeet-tdt-ctc-110m/431a349f3051ab85c22b9b7a2741b5fe77065665"
decoder_rows = 64
frames_per_batch = 8192
min_batch = 6
feature_workers = 4
max_requests = 1024
cache_budget_mb = 512
live_open_launch_windows = 1
[models.parakeet-tdt-ctc-110m.slices]
target_s = 300
min_s = 240
max_s = 600
min_cut_silence_ms = 300
skip_silence_s = 10
in_flight_per_job = 2
max_in_flight = 4
"#;

/// The 110M is offered: the shipped config serves it (after v3 and v2, which stay the family's
/// default) from the directory its model set is pulled and converted into, with every value
/// resolved, and an operator file's table replaces the shipped one through the same mapping.
#[test]
fn the_shipped_config_serves_the_110m_and_an_operator_table_overrides_it() {
    let shipped = load(&LoadInputs {
        operator_file: None,
        env: &MapEnv::default(),
        gpu: card(),
    })
    .unwrap();
    assert_eq!(models(&shipped.config), [V3, V2, LIGHT]);
    let c = parakeet_config(&shipped.config, LIGHT).unwrap();
    assert!(
        c.model_dir
            .ends_with("parakeet-tdt-ctc-110m/431a349f3051ab85c22b9b7a2741b5fe77065665")
    );
    assert_eq!((c.weights_mb, c.scheduler.max_batch), (230, 32));
    c.validate().unwrap();

    let dir = tempfile::tempdir().unwrap();
    let file = dir.path().join("operator.toml");
    std::fs::write(&file, LIGHT_TABLE).unwrap();
    let on = load(&LoadInputs {
        operator_file: Some(&file),
        env: &MapEnv::default(),
        gpu: card(),
    })
    .unwrap();
    assert_eq!(models(&on.config), [V3, V2, LIGHT]);
    let c = parakeet_config(&on.config, LIGHT).unwrap();
    assert_eq!((c.weights_mb, c.scheduler.max_batch), (300, 16));
    c.validate().unwrap();
    assert!(model_table(&on.config, "parakeet-tdt-1b").is_err());
}

/// The 110M's table is checked as the other Parakeet tables are: a decoder narrower than the
/// batch is refused at load, by the 110M's own key.
#[test]
fn the_110m_table_is_validated_by_its_own_key() {
    let dir = tempfile::tempdir().unwrap();
    let file = dir.path().join("operator.toml");
    std::fs::write(
        &file,
        LIGHT_TABLE.replace("decoder_rows = 64", "decoder_rows = 4"),
    )
    .unwrap();
    let err = load(&LoadInputs {
        operator_file: Some(&file),
        env: &MapEnv::default(),
        gpu: card(),
    })
    .expect_err("a decoder narrower than the batch is refused")
    .to_string();
    assert!(
        err.contains("models.parakeet-tdt-ctc-110m.scriptrs.decoder_rows"),
        "{err}"
    );
}
