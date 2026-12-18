//! Which voiceprint space this build's embeddings belong to, and the load-time check that the
//! linked speakrs really computes it.
//!
//! A voiceprint is only comparable with voiceprints of the same model **and** the same embedding
//! computation. The engine reports both as one string, `Provenance.diarization_model`
//! (`model_identity`); the backend stores it in the speaker index's `_meta` and refuses vectors
//! of any other identity, and its voiceprint upgrade re-embeds an index written under another one
//! (`backend/app/services/voiceprint_upgrade`). So a change to the embedding computation that
//! moves the vectors changes [`VOICEPRINT_RECIPE`] in the same commit.

use speakrs::inference::EmbeddingModel;
use speakrs::pipeline::PipelineError;

use crate::embed::WINDOW_SAMPLES;
use crate::error::DiarError;
use crate::speakrs_backend::classify;

/// The embedding computation of this build, after the model revision in `model_identity`.
///
/// `real-frame-cmn`: speakrs with the U16 patch (`engine/upstream/UPSTREAM_PRS.md`), which
/// normalizes the filterbank of a window shorter than 10 s (the zero-padded last chunk of a
/// recording, or a whole file shorter than one window) over its real frames instead of over the
/// padding too. The backend's pin (`backend/app/core/embedding_models.py`) holds the same
/// string; `test_speaker_model_pin_matches_manifest.py` keeps them equal.
pub const VOICEPRINT_RECIPE: &str = "real-frame-cmn";

/// `<repository>@<revision>+<recipe>`: the speaker model of the provisioned set and the
/// computation of this build.
#[must_use]
pub(crate) fn model_identity() -> String {
    format!(
        "{}@{}+{VOICEPRINT_RECIPE}",
        speakrs::models::MODEL_REPOSITORY,
        speakrs::models::MODEL_REVISION
    )
}

/// A cosine this close to 1 means the two probe inputs embedded alike, so the linked speakrs
/// zero pads a short window into its normalization: it lacks U16. Measured on the CPU backend:
/// 0.2026 with U16, exactly 1 without it.
const SAME_INPUT: f32 = 0.999;

/// Refuses a speakrs that does not compute [`VOICEPRINT_RECIPE`].
///
/// With U16 a 2 s clip is normalized over its own frames, so it embeds unlike the same clip that
/// the caller zero padded to the whole window (padding the caller adds is real input); without
/// U16 speakrs pads the clip with the same zeros itself and the two embeddings are equal. A build
/// against the unpatched crates.io package (a `cargo` run without the untracked `patches.local.toml` of `engine/.cargo/`)
/// would otherwise report the new identity for vectors of the old space.
///
/// # Errors
///
/// [`DiarError::Load`] when the two embeddings agree; the classified failure of an embedding.
pub(crate) fn check_recipe(emb: &mut EmbeddingModel) -> Result<(), DiarError> {
    let clip: Vec<f32> = (0..2 * 16_000)
        .map(|i| {
            let t = i as f32 / 16_000.0;
            0.1 * (std::f32::consts::TAU * 220.0 * t).sin()
                + 0.05 * (std::f32::consts::TAU * 1_330.0 * t).sin()
        })
        .collect();
    let mut padded = clip.clone();
    padded.resize(WINDOW_SAMPLES, 0.0);
    let embed = |emb: &mut EmbeddingModel, audio: &[f32]| {
        emb.embed(audio)
            .map(|v| v.to_vec())
            .map_err(|e| classify(&PipelineError::from(e)))
    };
    let short = embed(emb, &clip)?;
    let full = embed(emb, &padded)?;
    let dot = |a: &[f32], b: &[f32]| a.iter().zip(b).map(|(x, y)| x * y).sum::<f32>();
    let cosine = dot(&short, &full) / (dot(&short, &short) * dot(&full, &full)).sqrt();
    if cosine.is_finite() && cosine < SAME_INPUT {
        return Ok(());
    }
    Err(DiarError::Load(format!(
        "the linked speakrs does not compute the voiceprint recipe `{VOICEPRINT_RECIPE}` (probe \
         cosine {cosine}): build with the patched crates (`cargo xtask upstream vendor`, \
         engine/README.md \"Patched upstream crates\")"
    )))
}
