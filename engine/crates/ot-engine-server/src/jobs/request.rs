//! `SubmitRequest` to a decoded recording and what to run on it.
//!
//! A request that needs a part this engine did not load (a recogniser, the diarizer, an
//! external transcript, assigned assembly, a waveform) is refused with `FAILED_PRECONDITION`
//! (contract §4.4); the client's `required_features` already stops most of them at `Submit`, and
//! these checks stop a client that did not list them.

use std::collections::BTreeMap;
use std::sync::Arc;

use ot_engine_asr::{AsrOptions, ModelDescriptor};
use ot_engine_core::{EngineError, JobCtx, Stage, StageError, StageName};
use ot_engine_diar::DiarOptions;
use ot_engine_proto::v1 as pb;

use super::JobParts;
use crate::asr::route;
use crate::ingest::{self, Ingest, JobPcm};

/// The shortest overlap region returned when the request names none (the Python default).
pub const DEFAULT_OVERLAP_MIN_S: f64 = 0.25;

/// What diarization was asked for.
pub struct DiarAsk {
    /// Centroids and gender.
    pub opts: DiarOptions,
    /// Return the overlapping-speech regions.
    pub detect_overlap: bool,
    /// Shortest overlap region kept, seconds.
    pub overlap_min_duration_s: f64,
}

impl std::fmt::Debug for DiarAsk {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("DiarAsk")
            .field("detect_overlap", &self.detect_overlap)
            .field("overlap_min_duration_s", &self.overlap_min_duration_s)
            .finish_non_exhaustive()
    }
}

/// What recognition was asked for, routed to the model this engine serves.
pub struct AsrAsk {
    /// The decode options.
    pub opts: AsrOptions,
    /// `Provenance.asr_routing_reason`.
    pub reason: String,
    /// `AsrOptions.align_languages`: the languages whose words are re-timed when served.
    pub align_languages: Vec<String>,
}

impl std::fmt::Debug for AsrAsk {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("AsrAsk")
            .field("reason", &self.reason)
            .finish_non_exhaustive()
    }
}

/// A decoded recording and the work the request asks of it.
pub struct Planned {
    /// The recording.
    pub pcm: Arc<dyn JobPcm>,
    /// Recognition, or `None` for a diarization-only job.
    pub asr: Option<AsrAsk>,
    /// Diarization, when enabled.
    pub diar: Option<DiarAsk>,
    /// Waveform peaks from ingest.
    pub waveform: BTreeMap<String, pb::WaveformResolution>,
    /// The job's id, for the RTTM.
    pub file_id: String,
}

impl std::fmt::Debug for Planned {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Planned")
            .field("file_id", &self.file_id)
            .field("asr", &self.asr)
            .field("diar", &self.diar)
            .finish_non_exhaustive()
    }
}

fn unsupported(what: &str, feature: &str) -> EngineError {
    EngineError::FailedPrecondition(format!(
        "{what} needs the feature {feature}, which this engine does not serve"
    ))
}

/// The first stage: checks the request against what is loaded, then fetches and decodes.
pub struct RequestStage {
    ingest: Option<Arc<dyn Ingest>>,
    recogniser: Option<ModelDescriptor>,
    diarizer: bool,
}

impl std::fmt::Debug for RequestStage {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("RequestStage")
            .field("diarizer", &self.diarizer)
            .finish_non_exhaustive()
    }
}

impl RequestStage {
    /// A stage over the registered parts.
    #[must_use]
    pub fn new(parts: &JobParts) -> Self {
        Self {
            ingest: parts.ingest.clone(),
            recogniser: parts
                .asr
                .as_ref()
                .map(|a| a.recogniser.descriptor().clone()),
            diarizer: parts.diar.is_some(),
        }
    }

    /// The recognition a request asks for, or `None` for a diarization-only job.
    fn asr(&self, req: &pb::SubmitRequest) -> Result<Option<AsrAsk>, EngineError> {
        let asr = req.asr.clone().unwrap_or_default();
        match asr.family() {
            pb::AsrFamily::Unspecified => Err(ingest::invalid("asr.family is unspecified")),
            pb::AsrFamily::External => {
                if req
                    .external_transcript
                    .as_ref()
                    .is_some_and(|t| !t.segments.is_empty())
                {
                    return Err(unsupported(
                        "an external transcript",
                        "jobs.external_transcript",
                    ));
                }
                if !req.diarization.as_ref().is_some_and(|d| d.enabled) {
                    return Err(ingest::invalid(
                        "a diarization job needs diarization.enabled",
                    ));
                }
                Ok(None)
            }
            _ => {
                let served = self
                    .recogniser
                    .as_ref()
                    .ok_or_else(|| unsupported("speech recognition", "jobs.asr"))?;
                let routed = route(&asr, served)?;
                Ok(Some(AsrAsk {
                    opts: routed.opts,
                    reason: routed.reason,
                    align_languages: asr.align_languages.clone(),
                }))
            }
        }
    }

    fn diar(&self, ctx: &JobCtx, req: &pb::SubmitRequest) -> Result<Option<DiarAsk>, EngineError> {
        let Some(d) = req.diarization.as_ref().filter(|d| d.enabled) else {
            return Ok(None);
        };
        if !self.diarizer {
            return Err(unsupported("diarization", "jobs.diarize"));
        }
        if d.num_speakers.is_some() || d.min_speakers.is_some() || d.max_speakers.is_some() {
            tracing::warn!(job_id = %ctx.id, "speaker-count hints are logged and ignored");
        }
        Ok(Some(DiarAsk {
            opts: DiarOptions {
                return_centroids: d.return_centroids,
                request_gender: d.request_gender,
            },
            detect_overlap: d.detect_overlap,
            overlap_min_duration_s: d.overlap_min_duration_s.unwrap_or(DEFAULT_OVERLAP_MIN_S),
        }))
    }
}

impl Stage for RequestStage {
    type In = pb::SubmitRequest;
    type Out = Planned;

    fn name(&self) -> StageName {
        StageName::Decode
    }

    async fn run(&self, ctx: &JobCtx, req: pb::SubmitRequest) -> Result<Planned, StageError> {
        let asr = self.asr(&req)?;
        if req.assembly.as_ref().map(pb::AssemblyOptions::mode) == Some(pb::AssemblyMode::Assigned)
        {
            return Err(unsupported("assigned assembly", "jobs.assembly"));
        }
        let diar = self.diar(ctx, &req)?;
        let source = req
            .source
            .as_ref()
            .ok_or_else(|| ingest::invalid("source is missing"))?;
        let ingest = self.ingest.as_ref().ok_or_else(ingest::unavailable)?;
        if req.return_waveform && !ingest.serves_waveform() {
            return Err(unsupported("a waveform", "result.waveform"));
        }
        let got = ingest
            .ingest(ctx, source, req.audio_stream_index, req.return_waveform)
            .await?;
        Ok(Planned {
            pcm: got.pcm,
            asr,
            diar,
            waveform: got.waveform,
            file_id: ctx.id.to_string(),
        })
    }
}
