//! Speech recognition and diarization of one recording, at the same time.
//!
//! Both read the one decoded copy. Recognition queues the job's windows on the shared Whisper
//! runner and diarization a unit on the speakrs runner, so the two models work on the job
//! together and each runner batches across jobs. The stage records `vad`, `asr` and
//! `diarization` itself (the DAG would book the whole stage under one name).

use std::sync::Arc;
use std::time::Instant;

use ot_engine_core::{AudioSeconds, EngineError, JobCtx, Stage, StageError, StageName};
use ot_engine_diar::{DiarDone, DiarJob, DiarizationStage, HostPcm};
use ot_engine_proto::v1 as pb;

use super::JobParts;
use super::assigned::AssemblyPlan;
use super::request::Planned;
use crate::asr::{Recogniser, Transcript};
use crate::diar::diarization_stage;

/// The recording's work, done.
pub struct Worked {
    /// Its duration.
    pub duration: AudioSeconds,
    /// Recognition, when it was asked for.
    pub transcript: Option<Transcript>,
    /// Diarization, when it was asked for, with whether overlap regions are returned.
    pub diarization: Option<(DiarDone<()>, bool)>,
    /// How the result is put together.
    pub assembly: AssemblyPlan,
    /// Waveform peaks from ingest.
    pub waveform: std::collections::BTreeMap<String, pb::WaveformResolution>,
}

impl std::fmt::Debug for Worked {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Worked")
            .field("transcript", &self.transcript.is_some())
            .field("diarization", &self.diarization.is_some())
            .finish_non_exhaustive()
    }
}

/// Runs recognition beside diarization.
pub struct WorkStage {
    recogniser: Option<Arc<Recogniser>>,
    diarizer: Option<DiarizationStage<()>>,
}

impl std::fmt::Debug for WorkStage {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("WorkStage")
            .field("recogniser", &self.recogniser.is_some())
            .field("diarizer", &self.diarizer.is_some())
            .finish_non_exhaustive()
    }
}

impl WorkStage {
    /// A stage over the registered parts.
    #[must_use]
    pub fn new(parts: &JobParts) -> Self {
        Self {
            recogniser: parts.asr.as_ref().map(|a| Arc::clone(&a.recogniser)),
            diarizer: parts
                .diar
                .as_ref()
                .map(|d| diarization_stage(&d.runner, &d.metrics, d.gender.clone())),
        }
    }
}

const SAMPLE_RATE: f64 = 16_000.0;

fn missing(what: &str) -> EngineError {
    EngineError::Internal(format!(
        "the request stage let through a job needing {what}"
    ))
}

impl Stage for WorkStage {
    type In = Planned;
    type Out = Worked;

    fn name(&self) -> StageName {
        StageName::Asr
    }

    fn timed(&self) -> bool {
        false
    }

    async fn run(&self, ctx: &JobCtx, job: Planned) -> Result<Worked, StageError> {
        let Planned {
            pcm,
            asr,
            diar,
            assembly,
            waveform,
            file_id,
        } = job;
        #[expect(
            clippy::cast_precision_loss,
            reason = "a sample count is far below 2^52"
        )]
        let duration = AudioSeconds(pcm.samples().len() as f64 / SAMPLE_RATE);
        let recognise = async {
            let Some(ask) = asr else {
                return Ok(None);
            };
            let recogniser = self
                .recogniser
                .as_ref()
                .ok_or_else(|| missing("jobs.asr"))?;
            let transcript = recogniser.run(ctx, Arc::clone(&pcm), ask).await?;
            Ok::<_, EngineError>(Some(transcript))
        };
        let diarize = async {
            let Some(ask) = diar else {
                return Ok(None);
            };
            let stage = self
                .diarizer
                .as_ref()
                .ok_or_else(|| missing("jobs.diarize"))?;
            let started = Instant::now();
            let whole: Arc<dyn HostPcm> = Arc::clone(&pcm) as Arc<dyn HostPcm>;
            let done = stage
                .run(
                    ctx,
                    DiarJob {
                        pcm: whole,
                        file_id,
                        opts: ask.opts,
                        detect_overlap: ask.detect_overlap,
                        overlap_min_duration_s: ask.overlap_min_duration_s,
                        carry: (),
                    },
                )
                .await?;
            ctx.meter
                .add_stage(StageName::Diarization, started.elapsed().as_secs_f64());
            Ok::<_, EngineError>(Some((done, ask.detect_overlap)))
        };
        let (transcript, diarization) = tokio::try_join!(recognise, diarize)?;
        Ok(Worked {
            duration,
            transcript,
            diarization,
            assembly,
            waveform,
        })
    }
}
