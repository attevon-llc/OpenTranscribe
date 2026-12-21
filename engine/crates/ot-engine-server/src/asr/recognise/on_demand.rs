//! The on-demand Whisper models: the other Whisper models the engine serves beside its slot's,
//! each run only for a job that names it (a per-file choice), with its own language
//! identification and its own window planner, and reported under its own name.

use std::sync::Arc;

use ot_engine_asr::{AsrBackend, AsrOptions, LanguageIdentifier, Task};
use ot_engine_core::EngineError;
use ot_engine_proto::v1 as pb;
use ot_engine_vad::VadFrames;

use super::{Recogniser, Run, Served, Transcript, Verdict, family, identify_with, plan_whole};
#[cfg(any(test, feature = "whisper-cpu", feature = "native-whisper"))]
use crate::asr::hot_list::HotList;

/// A loaded on-demand Whisper model.
pub struct WhisperModel {
    pub(super) backend: Arc<dyn AsrBackend>,
    lid: Arc<dyn LanguageIdentifier>,
    served: Served,
}

impl std::fmt::Debug for WhisperModel {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("WhisperModel")
            .field("served", &self.served)
            .finish_non_exhaustive()
    }
}

impl WhisperModel {
    /// A loaded model, the language identification it runs, and the provenance it is reported
    /// under.
    #[cfg(any(test, feature = "whisper-cpu", feature = "native-whisper"))]
    #[must_use]
    pub(crate) fn new(
        backend: Arc<dyn AsrBackend>,
        lid: Arc<dyn LanguageIdentifier>,
        served: Served,
    ) -> Self {
        Self {
            backend,
            lid,
            served,
        }
    }

    /// The model's engine id.
    #[must_use]
    pub(crate) fn engine_id(&self) -> &str {
        &self.backend.descriptor().engine_id
    }

    /// The model's own language identification.
    pub(super) fn identifier(&self) -> &Arc<dyn LanguageIdentifier> {
        &self.lid
    }
}

impl Recogniser {
    /// Adds the on-demand Whisper models.
    #[cfg(any(test, feature = "whisper-cpu", feature = "native-whisper"))]
    #[must_use]
    pub(crate) fn with_on_demand(mut self, models: Vec<WhisperModel>) -> Self {
        self.on_demand = Arc::new(HotList::new(models));
        self
    }

    /// The on-demand Whisper models, which an install from the admin surface appends to while
    /// the engine runs (`asr::activate`).
    #[cfg(any(feature = "whisper-cpu", feature = "native-whisper"))]
    #[must_use]
    pub(crate) fn on_demand_models(&self) -> Arc<HotList<WhisperModel>> {
        Arc::clone(&self.on_demand)
    }

    /// The engine ids of the on-demand Whisper models served.
    #[must_use]
    pub(crate) fn on_demand_ids(&self) -> Vec<String> {
        self.on_demand
            .live()
            .iter()
            .map(|m| m.engine_id().to_owned())
            .collect()
    }

    /// The index of the on-demand model a request names; `None` for the family's default or a
    /// model that is not one of them.
    pub(super) fn on_demand_index(&self, model: &str) -> Option<usize> {
        if model.is_empty() {
            return None;
        }
        self.on_demand.position(|m| m.engine_id() == model)
    }

    /// The on-demand model at `index` (the list is never reordered, so an index stays valid; a
    /// model removed since the job was accepted is not served).
    pub(super) fn on_demand_model(&self, index: usize) -> Result<Arc<WhisperModel>, EngineError> {
        self.on_demand.get(index).ok_or_else(|| {
            EngineError::FailedPrecondition(format!("on-demand model {index} was removed"))
        })
    }

    /// Runs the on-demand model at `index`: its windows planned from the job's VAD frames, the
    /// language the request named, English for an English-only model, else the one the model
    /// identifies.
    pub(super) async fn whisper_on(
        &self,
        run: Run,
        frames: &Arc<VadFrames>,
        index: usize,
        verdict: Verdict,
    ) -> Result<Transcript, EngineError> {
        let model = self.on_demand_model(index)?;
        let windows = plan_whole(model.backend.as_ref(), &run, frames).await?;
        let mut warnings = Vec::new();
        let language = match &run.opts.language {
            _ if model.backend.descriptor().english_only => {
                let (code, warning) = family::english_only_language(run.opts.language.as_deref());
                warnings.extend(warning);
                code
            }
            Some(code) => code.clone(),
            None => {
                identify_with(&model.lid, &run.ctx, &run.pcm, windows.clone())
                    .await?
                    .code
            }
        };
        let task = match run.opts.task {
            Task::Translate => pb::AsrTask::Translate,
            Task::Transcribe => pb::AsrTask::Transcribe,
        };
        let run = Run {
            opts: AsrOptions {
                language: Some(language.clone()),
                ..run.opts
            },
            ..run
        };
        let segments = self.decode(run, &model.backend, windows).await?;
        Ok(Transcript {
            language,
            segments,
            reason: verdict.reason,
            task,
            served: Some(model.served.clone()),
            warnings,
        })
    }
}

#[cfg(test)]
mod tests;
