//! The seam between the runner and the model code: [`DiarBackend`] is what speakrs implements
//! and what the fakes of the tests implement, so everything above it is tested without a model.

use std::ops::Deref;
use std::sync::Arc;

use crate::embed::WINDOW_SAMPLES;
use crate::error::DiarError;
use crate::live::{LocalActivity, MaskedItem};
use crate::types::{DiarInput, DiarOptions, Diarization, Vector};

/// A recording's samples on the host, 16 kHz mono f32: a mapped spool in production, a `Vec`
/// in tests. Anything that derefs to `[f32]` is one.
pub trait HostPcm: Send + Sync + 'static {
    /// The whole recording.
    fn samples(&self) -> &[f32];
}

impl<T> HostPcm for T
where
    T: Deref<Target = [f32]> + Send + Sync + 'static,
{
    fn samples(&self) -> &[f32] {
        self
    }
}

/// What the loaded models are, for `/healthz`, provenance and the runner's unit sizes.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DiarCapabilities {
    /// Execution mode, `cuda`, `cuda-fast` or `cpu`.
    pub mode: String,
    /// Segmentation math, `fp32` or `tf32`.
    pub segmentation_math: String,
    /// Embedding math, `fp32` or `tf32`.
    pub embedding_math: String,
    /// Model repository and revision the weights came from.
    pub model_revision: String,
    /// Fewest samples the embedding model accepts.
    pub min_embed_samples: usize,
    /// Samples between two segmentation windows (the upload geometry of `h2d`).
    pub step_samples: usize,
    /// Windows per upload batch.
    pub batch_windows: usize,
    /// Samples of one segmentation window (speakrs' `SegmentationModel::window_samples`, 10 s
    /// for segmentation-3.0); live diarization segments windows of exactly this length.
    pub window_samples: usize,
}

/// The CPU half of diarization: clustering and reconstruction. It holds no model, so it runs on
/// the CPU pool while the runner thread takes the next unit.
pub trait Finisher<I>: Send + Sync {
    /// Finishes one recording's inference into a [`Diarization`].
    ///
    /// # Errors
    ///
    /// [`DiarError::Post`] when clustering fails.
    fn finish(&self, inference: I, opts: DiarOptions) -> Result<Diarization, DiarError>;
}

/// One loaded model set. Owned by the runner thread, so its methods take `&mut self`.
pub trait DiarBackend: Send + 'static {
    /// What `infer` hands to the finisher.
    type Inference: Send + 'static;

    /// What is loaded.
    fn capabilities(&self) -> &DiarCapabilities;

    /// GPU work for one or more recordings; one result per input, in order. A call over several
    /// recordings that fails as a whole reports the failure for each of them; the runner then
    /// re-runs them one by one (speakrs' own queue does the same, wave-1 plan F9).
    fn infer(&mut self, inputs: &[DiarInput<'_>]) -> Vec<Result<Self::Inference, DiarError>>;

    /// One embedding per window (each already cut by the window rule); one result per window.
    fn embed(&mut self, windows: &[&[f32]]) -> Vec<Result<Vector, DiarError>>;

    /// Live diarization: the local segmentation of each window (each [`DiarCapabilities`]
    /// `window_samples` long); one result per window.
    fn segment(&mut self, windows: &[&[f32]]) -> Vec<Result<LocalActivity, DiarError>>;

    /// Live diarization: one embedding per masked local speaker of `windows`; one result per
    /// item.
    fn embed_masked(
        &mut self,
        windows: &[&[f32]],
        items: &[MaskedItem],
    ) -> Vec<Result<Vector, DiarError>>;

    /// The handle for the CPU half.
    fn finisher(&self) -> Arc<dyn Finisher<Self::Inference>>;
}

/// The smoke run before `models_state` becomes `verified`: one embedding of a tone and one
/// diarization of a short clip must complete and give finite numbers.
///
/// # Errors
///
/// The backend's error, or [`DiarError::Load`] when an embedding is not finite.
pub fn smoke<B: DiarBackend>(backend: &mut B) -> Result<(), DiarError> {
    let tone: Vec<f32> = (0..WINDOW_SAMPLES)
        .map(|i| (i as f32 * 0.05).sin() * 0.1)
        .collect();
    let embedded = backend.embed(&[&tone]);
    let vector = embedded
        .into_iter()
        .next()
        .ok_or_else(|| DiarError::Load("the smoke embedding returned nothing".into()))??;
    if !vector.iter().all(|x| x.is_finite()) {
        return Err(DiarError::Load("the smoke embedding is not finite".into()));
    }
    let input = DiarInput {
        audio: &tone,
        file_id: "smoke",
    };
    backend
        .infer(&[input])
        .into_iter()
        .next()
        .ok_or_else(|| DiarError::Load("the smoke diarization returned nothing".into()))??;
    Ok(())
}
