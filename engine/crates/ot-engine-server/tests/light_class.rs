//! The light Whisper classes (`engine/config/classes/light-*.toml`): each points the Whisper slot
//! at the export the manifest's set pins, and its VRAM lease is `ot_whisper::residency::
//! resident_bytes` of the model's lane, not a guess. No GPU, no model files: the dimensions are
//! the models' public `config.json` at the pinned revisions.

#![cfg(feature = "whisper-cpu")]
#![expect(
    clippy::unwrap_used,
    clippy::indexing_slicing,
    reason = "test helpers; a failed unwrap is a failed test"
)]

use ot_engine_server::models::manifest::Manifest;
use ot_whisper::lane::LaneShape;
use ot_whisper::manifest::Dims;
use ot_whisper::mel::device::HOST_FEATURES_BATCH;
use ot_whisper::residency::{resident_bytes, weights_bytes};

const MIB: u64 = 1024 * 1024;

/// One light model: its class, its engine id and the dimensions of its `config.json` that differ
/// between the models (every one has 1,500 source and 448 target positions and equal encoder and
/// decoder widths and heads).
struct Model {
    class: &'static str,
    id: &'static str,
    mel_bins: usize,
    d_model: usize,
    encoder_layers: usize,
    decoder_layers: usize,
    heads: usize,
    ffn: usize,
    vocab: usize,
    /// Entries of `alignment_heads` in its `generation_config.json`: the replay rows capture one
    /// attention head each.
    alignment_heads: usize,
}

const fn model(
    class: &'static str,
    id: &'static str,
    (mel_bins, d_model, encoder_layers, decoder_layers, heads, ffn): (
        usize,
        usize,
        usize,
        usize,
        usize,
        usize,
    ),
    vocab: usize,
    alignment_heads: usize,
) -> Model {
    Model {
        class,
        id,
        mel_bins,
        d_model,
        encoder_layers,
        decoder_layers,
        heads,
        ffn,
        vocab,
        alignment_heads,
    }
}

const MODELS: [Model; 7] = [
    model(
        "light-tiny",
        "whisper-tiny",
        (80, 384, 4, 4, 6, 1536),
        51865,
        6,
    ),
    model(
        "light-tiny-en",
        "whisper-tiny.en",
        (80, 384, 4, 4, 6, 1536),
        51864,
        8,
    ),
    model(
        "light-base",
        "whisper-base",
        (80, 512, 6, 6, 8, 2048),
        51865,
        8,
    ),
    model(
        "light-base-en",
        "whisper-base.en",
        (80, 512, 6, 6, 8, 2048),
        51864,
        5,
    ),
    model(
        "light-small",
        "whisper-small",
        (80, 768, 12, 12, 12, 3072),
        51865,
        10,
    ),
    model(
        "light-small-en",
        "whisper-small.en",
        (80, 768, 12, 12, 12, 3072),
        51864,
        19,
    ),
    model(
        "light-distil-large-v3",
        "whisper-distil-large-v3",
        (128, 1280, 32, 2, 20, 5120),
        51866,
        20,
    ),
];

fn dims(m: &Model) -> Dims {
    Dims {
        num_mel_bins: m.mel_bins,
        max_source_positions: 1500,
        max_target_positions: 448,
        d_model: m.d_model,
        encoder_layers: m.encoder_layers,
        decoder_layers: m.decoder_layers,
        encoder_attention_heads: m.heads,
        decoder_attention_heads: m.heads,
        encoder_ffn_dim: m.ffn,
        decoder_ffn_dim: m.ffn,
        vocab_size: m.vocab,
    }
}

fn mib_up(bytes: u64) -> u64 {
    bytes.div_ceil(MIB)
}

fn class(name: &str) -> toml::Table {
    ot_engine_config::class_text(name).unwrap().parse().unwrap()
}

#[test]
fn every_light_class_leases_what_its_lane_takes_and_points_at_the_pinned_export() {
    let manifest = Manifest::embedded().unwrap();
    for m in &MODELS {
        let (name, id) = (m.class, m.id);
        let slot = &class(name)["models"]["whisper-large-v3-turbo"];
        assert_eq!(
            slot["native"]["model"].as_str().unwrap(),
            id,
            "{name} model"
        );
        let groups =
            usize::try_from(slot["native"]["lane"]["groups"].as_integer().unwrap()).unwrap();
        let width = usize::try_from(slot["native"]["lane"]["width"].as_integer().unwrap()).unwrap();
        let d = dims(m);
        // The default configuration serves live Whisper by AlignAtt, so the lane keeps its
        // decode-capture rows (`EngineConfig::decode_capture`); batch alignment alone would not.
        let decode = LaneShape::of_model(&d, groups, width)
            .aligning(m.alignment_heads)
            .capturing_decode();
        let detect = LaneShape::of_model(&d, 1, 1);
        let resident = resident_bytes(&d, (&decode, &detect), true, HOST_FEATURES_BATCH).unwrap();
        let (weights, workspace) = (
            u64::try_from(slot["vram"]["weights_mb"].as_integer().unwrap()).unwrap(),
            u64::try_from(slot["vram"]["workspace_mb"].as_integer().unwrap()).unwrap(),
        );
        assert_eq!(weights, mib_up(weights_bytes(&d)), "{name} weights_mb");
        assert_eq!(weights + workspace, mib_up(resident), "{name} lease");

        let set = manifest.set(&format!("{id}-native")).unwrap();
        assert_eq!(
            slot["native"]["dir"].as_str().unwrap(),
            format!("/models/engine/whisper-native/{id}/{}", set.revision),
            "{name} dir"
        );
    }
}
