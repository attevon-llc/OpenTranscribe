//! The Whisper slot's VRAM lease in `config check`, `config print` and at serve start: sized from
//! the dimensions in the export's `manifest.json` by `ot_whisper::residency::resident_bytes` at
//! the slot's lane, not read from the profile's hand-kept rows. No GPU, no weights: only the
//! manifest of an export is read.

#![cfg(feature = "whisper-cpu")]
#![expect(
    clippy::unwrap_used,
    clippy::indexing_slicing,
    reason = "test helpers; a failed unwrap is a failed test"
)]

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::process::Command;

use ot_engine_config::{
    LoadInputs, MapEnv, WhisperLease, WhisperLeaseSource, check_file_with, load_with, profile_text,
};
use ot_engine_server::asr::whisper_sizer;
use ot_whisper::lane::LaneShape;
use ot_whisper::manifest::{
    Dims, MANIFEST_FILE, MANIFEST_FORMAT, Manifest, MelSpec, Source, TokenIds, WeightDtype,
    WordTiming,
};
use ot_whisper::mel::device::HOST_FEATURES_BATCH;
use ot_whisper::residency::{resident_bytes, weights_bytes, with_groups};

const MIB: u64 = 1024 * 1024;

/// A model of the catalog: its engine id and the dimensions of its `config.json` that differ
/// between the models, with the entries of its `alignment_heads`.
struct Model {
    id: &'static str,
    dims: Dims,
    aligning: Vec<[usize; 2]>,
}

fn large_v3_family(id: &'static str, decoder_layers: usize, aligning: Vec<[usize; 2]>) -> Model {
    Model {
        id,
        dims: Dims {
            num_mel_bins: 128,
            max_source_positions: 1500,
            max_target_positions: 448,
            d_model: 1280,
            encoder_layers: 32,
            decoder_layers,
            encoder_attention_heads: 20,
            decoder_attention_heads: 20,
            encoder_ffn_dim: 5120,
            decoder_ffn_dim: 5120,
            vocab_size: 51866,
        },
        aligning,
    }
}

fn turbo() -> Model {
    large_v3_family(
        "whisper-large-v3-turbo",
        4,
        vec![[2, 4], [2, 11], [3, 3], [3, 6], [3, 11], [3, 14]],
    )
}

fn large_v3() -> Model {
    large_v3_family(
        "whisper-large-v3",
        32,
        vec![
            [7, 0],
            [10, 17],
            [12, 18],
            [16, 1],
            [17, 14],
            [19, 11],
            [21, 4],
            [24, 1],
            [25, 6],
        ],
    )
}

/// A directory holding only the export's manifest.
fn export(model: &Model) -> tempfile::TempDir {
    let dir = tempfile::tempdir().unwrap();
    let manifest = Manifest {
        format: MANIFEST_FORMAT.into(),
        dims: model.dims,
        alignment_heads: model.aligning.clone(),
        word_timing: WordTiming::default(),
        tokens: TokenIds {
            eot: 50257,
            sot: 50258,
            sot_prev: 50362,
            sot_lm: 50361,
            no_speech: 50363,
            no_timestamps: 50364,
            transcribe: 50360,
            translate: 50359,
        },
        languages: BTreeMap::from([("en".to_owned(), 50259)]),
        suppress_tokens: Vec::new(),
        begin_suppress_tokens: Vec::new(),
        mel: MelSpec {
            n_mels: model.dims.num_mel_bins,
            n_fft: 400,
            hop_length: 160,
            sampling_rate: 16_000,
            n_frames: 3000,
        },
        source: Source {
            repository: format!("openai/{}", model.id),
            revision: "fixture".into(),
            license: "MIT".into(),
        },
        dtype: WeightDtype::F16,
        tensors: BTreeMap::new(),
    };
    std::fs::write(
        dir.path().join(MANIFEST_FILE),
        serde_json::to_string(&manifest).unwrap(),
    )
    .unwrap();
    dir
}

/// An operator file that puts the slot on the 3080 Ti profile (device PCM arena on, lane of 8
/// groups of width 5) with `model` exported in `dir`.
fn operator_file(scratch: &Path, model: &Model, dir: &Path) -> PathBuf {
    let path = scratch.join(format!("{}.toml", model.id));
    std::fs::write(
        &path,
        format!(
            "[gpu]\nprofile = \"rtx3080ti-12g\"\n\n[models.whisper-large-v3-turbo.native]\n\
             model = \"{}\"\ndir = \"{}\"\n",
            model.id,
            dir.display()
        ),
    )
    .unwrap();
    path
}

/// The lease the card's registry takes for `model` at the slot's lane (`native.lane`, 8 x 5):
/// computed here from the dimensions, MiB rounded up, as the loader sizes it. The defaults ship
/// live Whisper with AlignAtt (`EngineConfig::decode_capture`), so the lane keeps one
/// decode-capture row per group.
fn expected(model: &Model, device_input: bool) -> WhisperLease {
    let d = &model.dims;
    let decode = LaneShape::of_model(d, 8, 5)
        .aligning(model.aligning.len())
        .capturing_decode();
    let detect = LaneShape::of_model(d, 1, 1);
    let mib = |bytes: u64| bytes.div_ceil(MIB);
    let at = |decode: &LaneShape| {
        resident_bytes(d, (decode, &detect), device_input, HOST_FEATURES_BATCH).unwrap()
    };
    WhisperLease {
        weights_mb: mib(weights_bytes(d)),
        largest_mb: mib(at(&decode)),
        smallest_mb: mib(at(&with_groups(&decode, 1))),
    }
}

#[test]
fn the_profile_serves_live_whisper_by_align_att() {
    let scratch = tempfile::tempdir().unwrap();
    let model = turbo();
    let export = export(&model);
    let file = operator_file(scratch.path(), &model, export.path());
    let checked = check_file_with(&file, whisper_sizer()).unwrap();
    assert!(
        checked.config.decode_capture(),
        "the lease above counts capture rows only when live AlignAtt is on"
    );
}

#[test]
fn config_check_and_start_lease_what_the_exports_dimensions_need() {
    let scratch = tempfile::tempdir().unwrap();
    for model in [turbo(), large_v3()] {
        let export = export(&model);
        let file = operator_file(scratch.path(), &model, export.path());
        let want = expected(&model, true);

        let checked = check_file_with(&file, whisper_sizer()).unwrap();
        assert!(
            checked.config.decode_capture(),
            "{}: live AlignAtt",
            model.id
        );
        assert_eq!(
            checked.whisper_lease,
            WhisperLeaseSource::Dimensions(want),
            "{}: config check",
            model.id
        );
        let vram = &checked.config.models.whisper_large_v3_turbo.vram;
        assert_eq!(
            vram.weights_mb.value(),
            Some(&want.weights_mb),
            "{}",
            model.id
        );
        assert_eq!(
            vram.workspace_mb.value(),
            Some(&want.workspace_mb()),
            "{}",
            model.id
        );

        // `serve` loads through `load_with` with the same sizer (engine_cli::load_config): the
        // lease it reads is the one config check printed.
        let started = load_with(
            &LoadInputs {
                operator_file: Some(&file),
                env: &MapEnv::new([]),
                gpu: None,
            },
            whisper_sizer(),
        )
        .unwrap();
        assert_eq!(started.whisper_lease, checked.whisper_lease, "{}", model.id);
        assert_eq!(
            started.config.models.whisper_large_v3_turbo.vram,
            checked.config.models.whisper_large_v3_turbo.vram
        );
    }
}

/// Large-v3 and turbo share an encoder and differ in the decoder: the lease follows the
/// dimensions, and large-v3's is not the profile's turbo rows.
#[test]
fn the_lease_follows_the_model_not_the_profile() {
    let (small, big) = (expected(&turbo(), true), expected(&large_v3(), true));
    assert!(big.largest_mb > small.largest_mb, "{big:?} {small:?}");
    assert!(big.weights_mb > small.weights_mb);
    assert!(big.smallest_mb < big.largest_mb);
    assert_ne!(big.largest_mb, 1545 + 1307, "{big:?}");
}

/// The GPU profiles' turbo rows, the lease an unsized slot (no export yet) falls back to, sum to
/// the lease the sizer derives for turbo at the slot's lane with the arena on: weights row plus
/// workspace row is `resident_bytes` of 8 groups of 5 with a decode-capture row per group.
#[test]
fn the_profiles_turbo_rows_sum_to_the_derived_lease() {
    let want = expected(&turbo(), true);
    for name in ["rtx3080ti-12g", "a6000-48g", "a10g-24g", "t4-16g"] {
        let text = profile_text(name).unwrap();
        let profile: toml::Table = text.parse().unwrap();
        let vram = &profile["models"]["whisper-large-v3-turbo"]["vram"];
        let row = |k: &str| u64::try_from(vram[k].as_integer().unwrap()).unwrap();
        assert_eq!(
            row("weights_mb") + row("workspace_mb"),
            want.largest_mb,
            "{name}"
        );
    }
}

#[test]
fn the_binary_prints_the_lease_in_config_check() {
    let scratch = tempfile::tempdir().unwrap();
    let model = large_v3();
    let export = export(&model);
    let file = operator_file(scratch.path(), &model, export.path());
    let want = expected(&model, true);
    let out = Command::new(env!("CARGO_BIN_EXE_ot-engine"))
        .args(["config", "check"])
        .arg(&file)
        .env_clear()
        .output()
        .unwrap();
    let stdout = String::from_utf8_lossy(&out.stdout);
    assert_eq!(
        out.status.code(),
        Some(0),
        "{stdout}{}",
        String::from_utf8_lossy(&out.stderr)
    );
    assert!(
        stdout.contains(&format!(
            "whisper lease: {} MB at its lane ({} MB weights + {} MB workspace, {} MB at one group)",
            want.largest_mb,
            want.weights_mb,
            want.workspace_mb(),
            want.smallest_mb
        )),
        "{stdout}"
    );
}

#[test]
fn a_slot_with_no_export_keeps_the_profiles_rows_and_names_the_missing_export() {
    let scratch = tempfile::tempdir().unwrap();
    let model = turbo();
    let missing = scratch.path().join("no-export");
    let file = operator_file(scratch.path(), &model, &missing);
    let loaded = check_file_with(&file, whisper_sizer()).unwrap();
    let WhisperLeaseSource::Unsized(why) = &loaded.whisper_lease else {
        panic!("{:?}", loaded.whisper_lease);
    };
    assert!(why.contains("no-export"), "{why}");
    let vram = &loaded.config.models.whisper_large_v3_turbo.vram;
    assert_eq!(vram.weights_mb.value(), Some(&1545));
}

/// The lite engine as it starts (the CPU image's environment from `docker-compose.yml`, the full
/// model set provisioned): `config print --effective`, which loads exactly as `serve` does, accepts
/// it and puts Whisper on the CPU. It used to exit 2, the CPU build sizing the export for a CUDA
/// lane the 0 MB budget of the `cpu` profile could never hold, and the container crash-looped.
#[test]
fn the_lite_engine_loads_with_the_whisper_export_present() {
    let scratch = tempfile::tempdir().unwrap();
    let model = turbo();
    let export = export(&model);
    // Only the export's location: what the image's /models/engine volume holds once provisioned.
    let file = scratch.path().join("engine.toml");
    std::fs::write(
        &file,
        format!(
            "[models.whisper-large-v3-turbo.native]\ndir = \"{}\"\n",
            export.path().display()
        ),
    )
    .unwrap();
    let out = Command::new(env!("CARGO_BIN_EXE_ot-engine"))
        .args(["config", "print", "--effective", "--operator-file"])
        .arg(&file)
        .env_clear()
        .env("OT_ENGINE__GPU__PROFILE", "cpu")
        .env("OT_ENGINE__CPU__PROFILE", "server")
        .env("OT_ENGINE__CATALOG__PROFILE", "self_hosted")
        .output()
        .unwrap();
    let stdout = String::from_utf8_lossy(&out.stdout);
    assert_eq!(
        out.status.code(),
        Some(0),
        "{stdout}{}",
        String::from_utf8_lossy(&out.stderr)
    );
    let effective: toml::Value = toml::from_str(&stdout).unwrap();
    assert_eq!(
        effective["models"]["whisper-large-v3-turbo"]["native"]["device"].as_str(),
        Some("cpu"),
        "{stdout}"
    );
}
