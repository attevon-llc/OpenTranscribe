//! The on-demand Whisper models of the shipped configuration
//! (`[models.whisper-large-v3-turbo.native.on_demand]`): exactly the Whisper models the
//! descriptors give the native runtime, each pointing at the export of the revision the manifest
//! pins, each with a metrics label, and each one's lease (`ot_whisper::residency::resident_bytes`
//! of the slot's lane over its `config.json` dimensions) fits the reference card's budget alone.
//! No GPU and no model files.

#![cfg(feature = "whisper-cpu")]
#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

use std::collections::BTreeSet;

use ot_engine_asr::{Descriptors, Runtime};
use ot_engine_core::metrics::ModelLabel;
use ot_engine_server::models::manifest::Manifest;
use ot_whisper::lane::LaneShape;
use ot_whisper::manifest::Dims;
use ot_whisper::mel::device::HOST_FEATURES_BATCH;
use ot_whisper::residency::resident_bytes;

const MIB: u64 = 1024 * 1024;

fn config() -> ot_engine_config::EngineConfig {
    ot_engine_config::load(&ot_engine_config::LoadInputs {
        operator_file: None,
        env: &ot_engine_config::MapEnv::new([("OT_ENGINE__GPU__PROFILE", "rtx3080ti-12g")]),
        gpu: None,
    })
    .unwrap()
    .config
}

#[test]
fn every_native_whisper_model_is_served_on_demand_from_its_pinned_export() {
    let cfg = config();
    let listed: BTreeSet<&str> = cfg
        .models
        .whisper_large_v3_turbo
        .native
        .on_demand
        .keys()
        .map(String::as_str)
        .collect();
    let descriptors = Descriptors::embedded().unwrap();
    let native: BTreeSet<&str> = descriptors
        .all()
        .iter()
        .filter(|d| d.runtimes.contains(&Runtime::Native))
        .map(|d| d.engine_id.as_str())
        .collect();
    assert_eq!(listed, native);
    let manifest = Manifest::embedded().unwrap();
    for (id, dir) in &cfg.models.whisper_large_v3_turbo.native.on_demand {
        let set = manifest.set(&format!("{id}-native")).unwrap();
        assert_eq!(
            dir,
            &format!("/models/engine/whisper-native/{id}/{}", set.revision),
            "{id}"
        );
        assert!(
            ModelLabel::from_id(id).is_some(),
            "{id} has no metrics label"
        );
    }
}

/// `config.json` of each model at its pinned revision: mel bins, width, encoder and decoder
/// layers, heads, FFN width, vocabulary; and the alignment heads its export times words on.
const MODELS: [(&str, [usize; 7], usize); 10] = [
    ("whisper-large-v3", [128, 1280, 32, 32, 20, 5120, 51866], 10),
    (
        "whisper-crisperwhisper",
        [128, 1280, 32, 32, 20, 5120, 51866],
        10,
    ),
    ("whisper-large-v2", [80, 1280, 32, 32, 20, 5120, 51865], 23),
    ("whisper-large-v1", [80, 1280, 32, 32, 20, 5120, 51865], 9),
    ("whisper-medium", [80, 1024, 24, 24, 16, 4096, 51865], 6),
    ("whisper-medium.en", [80, 1024, 24, 24, 16, 4096, 51864], 18),
    (
        "whisper-distil-large-v3.5",
        [128, 1280, 32, 2, 20, 5120, 51866],
        20,
    ),
    (
        "whisper-distil-large-v2",
        [80, 1280, 32, 2, 20, 5120, 51865],
        20,
    ),
    (
        "whisper-distil-medium.en",
        [80, 1024, 24, 2, 16, 4096, 51864],
        16,
    ),
    (
        "whisper-distil-small.en",
        [80, 768, 12, 4, 12, 3072, 51864],
        24,
    ),
];

#[test]
fn each_on_demand_model_fits_the_reference_card_alone() {
    let cfg = config();
    let budget_mb = *cfg.gpu.vram_budget_mb.value().unwrap();
    let lane = &cfg.models.whisper_large_v3_turbo.native.lane;
    let (groups, width) = (lane.groups as usize, lane.width as usize);
    for (id, [mels, d, enc, dec, heads, ffn, vocab], aligning) in MODELS {
        let dims = Dims {
            num_mel_bins: mels,
            max_source_positions: 1500,
            max_target_positions: 448,
            d_model: d,
            encoder_layers: enc,
            decoder_layers: dec,
            encoder_attention_heads: heads,
            decoder_attention_heads: heads,
            encoder_ffn_dim: ffn,
            decoder_ffn_dim: ffn,
            vocab_size: vocab,
        };
        let decode = LaneShape::of_model(&dims, groups, width).aligning(aligning);
        let detect = LaneShape::of_model(&dims, 1, 1);
        let lease = resident_bytes(&dims, (&decode, &detect), false, HOST_FEATURES_BATCH)
            .unwrap()
            .div_ceil(MIB);
        eprintln!("{id}: lease {lease} MiB (provisional, derived)");
        assert!(lease < budget_mb, "{id}: {lease} MiB > {budget_mb} MiB");
    }
}
