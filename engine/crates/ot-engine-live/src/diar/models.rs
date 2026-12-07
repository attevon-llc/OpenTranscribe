//! The seam to the diarization models: the two calls a tick makes, as plain types. The server
//! implements it over the speakrs runner (one weight copy with batch diarization and the
//! voiceprints); the tests over a scripted stub. Every call carries the windows of every session
//! due this tick, so the models see one batch per call.

use std::sync::Arc;

use async_trait::async_trait;

use crate::error::LiveError;

/// One window's local segmentation: `frames` rows of `speakers` activations in `[0, 1]`
/// (segmentation-3.0's powerset decoded to per-speaker activity).
#[derive(Debug, Clone, PartialEq)]
pub struct LocalSegmentation {
    /// Frames of the window.
    pub frames: usize,
    /// Local speakers.
    pub speakers: usize,
    /// Row-major `frames` x `speakers`.
    pub values: Vec<f32>,
}

impl LocalSegmentation {
    /// One local speaker's activations, frame by frame.
    pub fn column(&self, speaker: usize) -> impl Iterator<Item = f32> + '_ {
        self.values
            .iter()
            .skip(speaker)
            .step_by(self.speakers.max(1))
            .copied()
    }

    /// The activations with every frame where two or more speakers overlap zeroed: the clean
    /// mask the masked embedding prefers (speakrs' `clean_masks` rule).
    #[must_use]
    pub fn clean_column(&self, speaker: usize) -> Vec<f32> {
        self.values
            .chunks_exact(self.speakers.max(1))
            .map(|row| {
                let v = row.get(speaker).copied().unwrap_or(0.0);
                if row.iter().sum::<f32>() < 2.0 {
                    v
                } else {
                    0.0
                }
            })
            .collect()
    }
}

/// One masked embedding: a local speaker of one window of the same tick.
#[derive(Debug, Clone, PartialEq)]
pub struct MaskRequest {
    /// Index of the window in the call's window list.
    pub window: usize,
    /// The speaker's activations over the window.
    pub mask: Vec<f32>,
    /// The same with overlapped frames zeroed; used when it keeps enough speech.
    pub clean_mask: Vec<f32>,
}

/// The diarization models as live diarization uses them.
#[async_trait]
pub trait LiveDiarModels: Send + Sync {
    /// Samples of one segmentation window (160 000 for segmentation-3.0's 10 s).
    fn window_samples(&self) -> usize;

    /// Size of one speaker embedding (256).
    fn embedding_dim(&self) -> usize;

    /// The local segmentation of every window, in order; `None` for a window the model could
    /// not segment (it is read as silence).
    ///
    /// # Errors
    ///
    /// [`LiveError`] when the call as a whole could not run (queue full, deadline, the runner
    /// stopped); the tick then retries the same windows.
    async fn segment(
        &self,
        windows: Vec<Arc<[f32]>>,
    ) -> Result<Vec<Option<LocalSegmentation>>, LiveError>;

    /// One embedding per request, in order; `None` for one the model could not embed (that
    /// local speaker is then left out of the window).
    ///
    /// # Errors
    ///
    /// As [`Self::segment`].
    async fn embed(
        &self,
        windows: Vec<Arc<[f32]>>,
        requests: Vec<MaskRequest>,
    ) -> Result<Vec<Option<Vec<f32>>>, LiveError>;
}
