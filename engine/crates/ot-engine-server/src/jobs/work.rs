//! Speech recognition and diarization of one recording, at the same time once recognition has
//! started to decode (`Decoding`): a job whose recognition model is refused runs no
//! diarization.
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
use crate::align::{Alignment, align_segments};
use crate::asr::{Decoding, Recogniser, Transcript};
use crate::diar::diarization_stage;
use crate::ingest::JobPcm;

/// Diarization of a job, with what the request asked to see of it.
pub(crate) struct Diarized {
    /// The diarizer's result.
    pub done: DiarDone<()>,
    /// Return the overlapping-speech regions.
    pub detect_overlap: bool,
    /// Return the centroids.
    pub report_centroids: bool,
}

impl std::fmt::Debug for Diarized {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Diarized")
            .field("detect_overlap", &self.detect_overlap)
            .field("report_centroids", &self.report_centroids)
            .finish_non_exhaustive()
    }
}

/// The recording's work, done.
pub(crate) struct Worked {
    /// Its duration.
    pub duration: AudioSeconds,
    /// Recognition, when it was asked for.
    pub transcript: Option<Transcript>,
    /// `Provenance.word_timing`: empty unless forced alignment re-timed the words.
    pub word_timing: String,
    /// Diarization, when it was asked for.
    pub diarization: Option<Diarized>,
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
pub(crate) struct WorkStage {
    recogniser: Option<Arc<Recogniser>>,
    align: Option<Arc<Alignment>>,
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
    pub(crate) fn new(parts: &JobParts) -> Self {
        Self {
            recogniser: parts.asr.as_ref().map(|a| Arc::clone(&a.recogniser)),
            align: parts.asr.as_ref().map(|a| Arc::clone(&a.align)),
            diarizer: parts
                .diar
                .as_ref()
                .map(|d| diarization_stage(&d.runner, &d.metrics, d.gender.clone())),
        }
    }
}

const SAMPLE_RATE: f64 = 16_000.0;

impl WorkStage {
    /// Re-times the transcript's words when the job listed its language and an aligner is
    /// served for it, on the blocking pool, timed as `align`; returns `Provenance.word_timing`.
    async fn align(
        &self,
        ctx: &JobCtx,
        pcm: &Arc<dyn JobPcm>,
        asked: &[String],
        transcript: &mut Transcript,
    ) -> Result<String, EngineError> {
        let Some(served) = self
            .align
            .as_ref()
            .and_then(|a| a.pick(&transcript.language, asked))
        else {
            return Ok(String::new());
        };
        served.admit()?;
        let started = Instant::now();
        let pcm = Arc::clone(pcm);
        let mut segments = std::mem::take(&mut transcript.segments);
        let word_timing = served.word_timing().to_owned();
        let (segments, report) = tokio::task::spawn_blocking(move || {
            let held = served.acquire()?;
            let report = align_segments(held.aligner()?, pcm.samples(), &mut segments)?;
            Ok::<_, EngineError>((segments, report))
        })
        .await
        .map_err(|e| EngineError::Internal(format!("the alignment task failed: {e}")))??;
        transcript.segments = segments;
        ctx.meter
            .add_stage(StageName::Align, started.elapsed().as_secs_f64());
        tracing::info!(
            job_id = %ctx.id,
            chunks = report.chunks,
            aligned = report.aligned,
            fallbacks = report.fallbacks,
            "words re-timed by forced alignment"
        );
        Ok(word_timing)
    }
}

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
        // Diarization starts once recognition decodes (its models are loaded and admitted), so a
        // job whose recognition model is refused spends no GPU time on diarization first. A job
        // without recognition diarizes at once.
        let (decoding, decoded) = Decoding::channel();
        let recognise = async {
            let Some(ask) = asr else {
                decoding.fire();
                return Ok(None);
            };
            let recogniser = self
                .recogniser
                .as_ref()
                .ok_or_else(|| missing("jobs.asr"))?;
            let asked = ask.align_languages().to_vec();
            let mut transcript = recogniser
                .run(ctx, Arc::clone(&pcm), ask, decoding.clone())
                .await?;
            // Recognition is done: whatever path it took, diarization must not wait longer.
            decoding.fire();
            let word_timing = self.align(ctx, &pcm, &asked, &mut transcript).await?;
            Ok::<_, EngineError>(Some((transcript, word_timing)))
        };
        let diarize = async {
            let Some(ask) = diar else {
                return Ok(None);
            };
            if decoded.await.is_err() {
                // The signal was dropped unfired: recognition ended without decoding, and its
                // answer is the job's.
                return Ok(None);
            }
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
            Ok::<_, EngineError>(Some(Diarized {
                done,
                detect_overlap: ask.detect_overlap,
                report_centroids: ask.report_centroids,
            }))
        };
        let (recognised, diarization) = tokio::try_join!(recognise, diarize)?;
        let (transcript, word_timing) = match recognised {
            Some((t, timing)) => (Some(t), timing),
            None => (None, String::new()),
        };
        Ok(Worked {
            duration,
            transcript,
            word_timing,
            diarization,
            assembly,
            waveform,
        })
    }
}
