//! The real speakrs model files on a CUDA card: the GPU leg of `models_cpu.rs`, same scenarios,
//! `Mode::Cuda`. `#[ignore]`; `scripts/run-diarization-gpu-tests.sh` runs it with
//! `--include-ignored`, `OT_ENGINE_TEST_MODELS=<provisioned directory>` and one idle card made
//! visible (`CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=<n>`). A guard test fails when the
//! variable is set and a required file is missing, so a skip is never silent.

#![cfg(any(feature = "cuda", feature = "cuda-rtx30"))]

mod common;

use ot_engine_diar::load::Mode;

#[test]
fn the_model_directory_is_complete_when_the_variable_is_set() {
    common::the_model_directory_is_complete(Mode::Cuda);
}

#[test]
#[ignore = "needs OT_ENGINE_TEST_MODELS (speakrs model files) and a CUDA card"]
fn diarize_fixture_cuda() {
    common::diarize_the_fixture(Mode::Cuda);
}

#[test]
#[ignore = "needs OT_ENGINE_TEST_MODELS (speakrs model files) and a CUDA card"]
fn embed_equals_inline_centroid_direction_cuda() {
    common::embed_equals_inline_centroid_direction(Mode::Cuda);
}

#[test]
#[ignore = "needs OT_ENGINE_TEST_MODELS (speakrs model files) and a CUDA card"]
fn the_smoke_run_passes_on_the_loaded_models_cuda() {
    common::the_smoke_run_passes(Mode::Cuda);
}

#[test]
#[ignore = "needs OT_ENGINE_TEST_MODELS (speakrs model files) and a CUDA card"]
fn a_short_file_embeds_like_the_same_voice_in_a_long_one_cuda() {
    common::a_short_file_embeds_like_the_same_voice_in_a_long_one(Mode::Cuda);
}

#[test]
#[ignore = "needs OT_ENGINE_TEST_MODELS (speakrs model files) and a CUDA card"]
fn the_identity_names_the_voiceprint_recipe_cuda() {
    common::the_identity_names_the_voiceprint_recipe(Mode::Cuda);
}
