//! [`ParakeetDecoder`]: re-decode windows on the engine's existing Parakeet backend.
//!
//! No second model copy and no second runtime: each window is one job of class `Live` on the
//! backend the batch path already loaded (`ot_engine_asr::AsrBackend::submit_shared`), so live
//! shares the weights, the calibration and the word assembly with batch transcription, and the
//! model runner orders live windows above every batch class. A batch of windows (one per
//! session, formed by `super::oldest::OldestFormer`) is submitted together, and the backend's
//! own scheduler packs them.
//!
//! Parakeet takes no prompt, so [`DecodeRequest::prompt`] is ignored. Its segment ends are the
//! backend's calibrated segments ([`ot_engine_asr::Segment`]); the commit policy trims at them.

use std::sync::Arc;

use ot_engine_asr::{AsrBackend, AsrOptions, Family, LanguageSet, ModelHold, VadOptions};

use super::LanguageCover;
use super::backend_windows::{JobSource, WindowJob, decoded, primary_language, run_windows};
use super::decoder::{DecodeRequest, Decoded, FamilyDecoder};
use crate::error::LiveError;
use crate::protocol::LiveEngineKind;

/// Parakeet on the engine's Parakeet backend.
pub struct ParakeetDecoder {
    backend: Arc<dyn AsrBackend>,
    jobs: JobSource,
    model: String,
    max_batch: usize,
}

impl std::fmt::Debug for ParakeetDecoder {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ParakeetDecoder")
            .field("model", &self.model)
            .field("max_batch", &self.max_batch)
            .finish_non_exhaustive()
    }
}

impl ParakeetDecoder {
    /// Wraps `backend`; `max_batch` is the most windows one `decode` takes (the family's
    /// `live_open_max_batch`).
    ///
    /// # Errors
    ///
    /// [`LiveError::Failed`] when the backend is not a Parakeet model.
    pub fn new(
        backend: Arc<dyn AsrBackend>,
        jobs: JobSource,
        max_batch: usize,
    ) -> Result<Self, LiveError> {
        let d = backend.descriptor();
        if d.family != Family::Parakeet {
            return Err(LiveError::Failed(format!(
                "{} is not a Parakeet model",
                d.engine_id
            )));
        }
        let model = d.engine_id.clone();
        Ok(Self {
            backend,
            jobs,
            model,
            max_batch: max_batch.max(1),
        })
    }

    /// The languages the model transcribes. Parakeet has no language identification, so never
    /// `auto`.
    #[must_use]
    pub fn languages(&self) -> LanguageCover {
        match &self.backend.descriptor().languages {
            LanguageSet::Codes(codes) => LanguageCover::only(codes.iter().cloned()),
            LanguageSet::Named(_) => LanguageCover::only(Vec::<String>::new()),
        }
    }

    fn options(language: &str) -> AsrOptions {
        AsrOptions {
            language: (language != "auto").then(|| primary_language(language)),
            beam: 1,
            // The endpointer already decided what is speech; the window is decoded whole.
            vad: VadOptions {
                enabled: false,
                ..VadOptions::default()
            },
            ..AsrOptions::default()
        }
    }
}

impl FamilyDecoder for ParakeetDecoder {
    fn kind(&self) -> LiveEngineKind {
        LiveEngineKind::Parakeet
    }

    fn model(&self) -> &str {
        &self.model
    }

    fn word_separator(&self) -> &'static str {
        " "
    }

    fn max_batch(&self) -> usize {
        self.max_batch
    }

    fn decode(&self, batch: &[DecodeRequest<'_>]) -> Vec<Result<Decoded, LiveError>> {
        let windows: Vec<WindowJob<'_>> = batch
            .iter()
            .map(|r| WindowJob {
                samples: r.samples,
                opts: Self::options(r.language),
            })
            .collect();
        run_windows(&*self.backend, &self.jobs, &windows)
            .into_iter()
            .map(|r| r.map(|r| decoded(r.segments.as_slice(), |t| t.trim().to_owned())))
            .collect()
    }

    fn hold(&self) -> Result<Option<ModelHold>, LiveError> {
        self.backend
            .hold()
            .map_err(|e| LiveError::Failed(format!("the Parakeet model cannot be held: {e}")))
    }

    /// A session whose token names this model as the deployment's choice (`pm`: its id, or empty
    /// for the engine's default, this one) has the card keep it.
    fn open_session(
        &self,
        _session_uuid: &str,
        model: Option<&str>,
    ) -> Result<Option<ModelHold>, LiveError> {
        if model.is_some_and(|m| m.is_empty() || m == self.model()) {
            self.backend.keep();
        }
        self.hold()
    }
}
