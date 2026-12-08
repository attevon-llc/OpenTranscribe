//! The on-demand Whisper models: the other Whisper models the engine serves beside its slot's,
//! each run only for a job that names it (a per-file choice), with its own language
//! identification and its own window planner, and reported under its own name.

use std::sync::Arc;

use ot_engine_asr::{AsrBackend, AsrOptions, LanguageIdentifier, ModelDescriptor, Task};
use ot_engine_core::EngineError;
use ot_engine_proto::v1 as pb;
use ot_engine_vad::VadFrames;

use super::{Recogniser, Run, Served, Transcript, Verdict, blocking, identify_with};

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
    #[must_use]
    pub fn new(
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
    pub fn engine_id(&self) -> &str {
        &self.backend.descriptor().engine_id
    }
}

impl Recogniser {
    /// Adds the on-demand Whisper models.
    #[must_use]
    pub fn with_on_demand(mut self, models: Vec<WhisperModel>) -> Self {
        self.on_demand = models;
        self
    }

    /// The on-demand Whisper models served.
    pub fn on_demand_descriptors(&self) -> impl Iterator<Item = &ModelDescriptor> {
        self.on_demand.iter().map(|m| m.backend.descriptor())
    }

    /// The index of the on-demand model a request names; `None` for the family's default or a
    /// model that is not one of them.
    pub(super) fn on_demand_index(&self, model: &str) -> Option<usize> {
        if model.is_empty() {
            return None;
        }
        self.on_demand.iter().position(|m| m.engine_id() == model)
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
        let model = self
            .on_demand
            .get(index)
            .ok_or_else(|| EngineError::Internal(format!("no on-demand model {index}")))?;
        let (planner_frames, planner_pcm) = (Arc::clone(frames), Arc::clone(&run.pcm));
        let mut planner = model.backend.planner(&run.opts);
        let windows = blocking(move || {
            let len = planner_pcm.watermark();
            let mut windows = planner.push(&planner_frames, len);
            windows.extend(planner.finish(len));
            Ok(windows)
        })
        .await?;
        let language = match &run.opts.language {
            Some(code) => code.clone(),
            None if model.backend.descriptor().english_only => "en".to_owned(),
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
        })
    }
}

#[cfg(test)]
mod tests;
