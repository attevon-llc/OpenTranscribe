//! Tests that need the real speakrs model files. They are `#[ignore]`; the sweep runs them with
//! `--include-ignored` and `OT_ENGINE_TEST_MODELS=<provisioned directory>` on the CPU feature.
//! A guard test fails when the variable is set and a required file is missing, so a skip is
//! never silent.

#![cfg(feature = "cpu")]

mod common;

use common::spec;
use ot_engine_diar::load::{Mode, load};

#[test]
fn the_model_directory_is_complete_when_the_variable_is_set() {
    common::the_model_directory_is_complete(Mode::Cpu);
}

#[test]
fn an_empty_directory_fails_the_load_and_names_what_is_missing() {
    let empty = tempfile::tempdir().unwrap();
    let err = load(&spec(empty.path(), Mode::Cpu), None, None)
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
    let mut s = spec(empty.path(), Mode::Cuda);
    s.weights_bytes = 3_000 << 20;
    let err = load(&s, Some(&ledger), None).err().expect("a load error");
    let text = err.to_string();
    assert!(text.contains("ledger refused"), "{text}");
    assert!(!text.contains("lacks"), "no file was looked at: {text}");
}

#[test]
#[ignore = "needs OT_ENGINE_TEST_MODELS (speakrs model files)"]
fn diarize_fixture_cpu() {
    common::diarize_the_fixture(Mode::Cpu);
}

#[test]
#[ignore = "needs OT_ENGINE_TEST_MODELS (speakrs model files)"]
fn embed_equals_inline_centroid_direction() {
    common::embed_equals_inline_centroid_direction(Mode::Cpu);
}

#[test]
#[ignore = "needs OT_ENGINE_TEST_MODELS (speakrs model files)"]
fn the_smoke_run_passes_on_the_loaded_models() {
    common::the_smoke_run_passes(Mode::Cpu);
}

#[test]
#[ignore = "needs OT_ENGINE_TEST_MODELS (speakrs model files)"]
fn a_short_file_embeds_like_the_same_voice_in_a_long_one() {
    common::a_short_file_embeds_like_the_same_voice_in_a_long_one(Mode::Cpu);
}

#[test]
#[ignore = "needs OT_ENGINE_TEST_MODELS (speakrs model files)"]
fn the_identity_names_the_voiceprint_recipe() {
    common::the_identity_names_the_voiceprint_recipe(Mode::Cpu);
}
