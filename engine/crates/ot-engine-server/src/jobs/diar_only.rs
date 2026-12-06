//! The diarization-only job: `Jobs.Submit` with `asr.family = EXTERNAL` and no transcript runs
//! ingest, diarization and assembly, and returns `diarize_records`, `overlap`, `centroids`,
//! `stage_timings` and `provenance`.
//!
//! A request that needs a feature this engine does not serve (ASR, an external transcript,
//! assigned assembly, a waveform) is refused with `FAILED_PRECONDITION` (contract §4.4); the
//! client's `required_features` already stops most of them at `Submit`, and these checks stop
//! a client that did not list them. This is the path M1 uses to measure the core and ingest end
//! to end.

use std::collections::BTreeMap;
use std::sync::Arc;

use ot_engine_core::{EngineError, JobCtx, Stage, StageError, StageName};
use ot_engine_diar::{DiarDone, DiarJob, DiarOptions, Diarization};
use ot_engine_proto::v1 as pb;

use crate::grpc::convert::stage_timings;
use crate::ingest::{self, Ingest};

/// The shortest overlap region returned when the request names none (the Python default).
pub const DEFAULT_OVERLAP_MIN_S: f64 = 0.25;

/// What travels through the diarization stage untouched.
pub struct JobCarry {
    /// Waveform peaks from ingest.
    pub waveform: BTreeMap<String, pb::WaveformResolution>,
    /// The request asked for overlap regions.
    pub detect_overlap: bool,
}

fn unsupported(what: &str, feature: &str) -> EngineError {
    EngineError::FailedPrecondition(format!(
        "{what} needs the feature {feature}, which this engine does not serve"
    ))
}

/// Refuses what a diarization-only engine cannot do.
fn validate(req: &pb::JobRequest) -> Result<(), EngineError> {
    let family = req.asr.as_ref().map(pb::AsrOptions::family);
    match family {
        Some(pb::AsrFamily::External) => {}
        Some(pb::AsrFamily::Unspecified) | None => {
            return Err(ingest::invalid("asr.family is unspecified"));
        }
        Some(_) => return Err(unsupported("speech recognition", "jobs.asr")),
    }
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
    if req.assembly.as_ref().map(pb::AssemblyOptions::mode) == Some(pb::AssemblyMode::Assigned) {
        return Err(unsupported("assigned assembly", "jobs.assembly"));
    }
    if !req.diarization.as_ref().is_some_and(|d| d.enabled) {
        return Err(ingest::invalid(
            "a diarization job needs diarization.enabled",
        ));
    }
    Ok(())
}

/// `JobRequest` to a recording to diarize.
pub struct RequestStage {
    ingest: Option<Arc<dyn Ingest>>,
}

impl RequestStage {
    /// A stage that decodes through `ingest`, when there is one.
    #[must_use]
    pub const fn new(ingest: Option<Arc<dyn Ingest>>) -> Self {
        Self { ingest }
    }
}

impl Stage for RequestStage {
    type In = pb::JobRequest;
    type Out = DiarJob<JobCarry>;

    fn name(&self) -> StageName {
        StageName::Decode
    }

    async fn run(&self, ctx: &JobCtx, req: pb::JobRequest) -> Result<Self::Out, StageError> {
        validate(&req)?;
        let diarization = req.diarization.unwrap_or_default();
        if diarization.num_speakers.is_some()
            || diarization.min_speakers.is_some()
            || diarization.max_speakers.is_some()
        {
            tracing::warn!(job_id = %ctx.id, "speaker-count hints are logged and ignored");
        }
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
        Ok(DiarJob {
            pcm: got.pcm,
            file_id: ctx.id.to_string(),
            opts: DiarOptions {
                return_centroids: diarization.return_centroids,
                request_gender: diarization.request_gender,
            },
            detect_overlap: diarization.detect_overlap,
            overlap_min_duration_s: diarization
                .overlap_min_duration_s
                .unwrap_or(DEFAULT_OVERLAP_MIN_S),
            carry: JobCarry {
                waveform: got.waveform,
                detect_overlap: diarization.detect_overlap,
            },
        })
    }
}

/// The diarization as a `JobResult`; the last stage of the job pipeline.
pub struct AssembleStage {
    provenance: pb::Provenance,
}

impl AssembleStage {
    /// A stage that stamps `provenance` on every result.
    #[must_use]
    pub const fn new(provenance: pb::Provenance) -> Self {
        Self { provenance }
    }
}

fn records(d: &Diarization) -> Vec<pb::DiarizeRecord> {
    d.exclusive
        .iter()
        .map(|t| pb::DiarizeRecord {
            start_s: t.start,
            end_s: t.end,
            speaker: t.speaker.to_string(),
        })
        .collect()
}

fn centroids(d: &Diarization) -> Vec<pb::Centroid> {
    d.centroids
        .iter()
        .map(|c| pb::Centroid {
            label: c.label.to_string(),
            vector: c.vector.to_vec(),
            chunk_count: c.chunk_count,
            speech_seconds: c.speech_seconds,
        })
        .collect()
}

/// The verdicts of a result as the wire's `speaker_gender` map; empty unless the engine ran the
/// model.
pub(crate) fn speaker_gender(d: &Diarization) -> std::collections::HashMap<String, pb::Gender> {
    d.gender
        .iter()
        .flatten()
        .map(|(label, g)| {
            (
                label.to_string(),
                pb::Gender {
                    label: g.label.clone(),
                    confidence: g.confidence,
                    windows: g.windows,
                },
            )
        })
        .collect()
}

impl Stage for AssembleStage {
    type In = DiarDone<JobCarry>;
    type Out = pb::JobResult;

    fn name(&self) -> StageName {
        StageName::Assemble
    }

    async fn run(
        &self,
        ctx: &JobCtx,
        done: DiarDone<JobCarry>,
    ) -> Result<pb::JobResult, StageError> {
        let overlap = done.carry.detect_overlap.then(|| pb::Overlap {
            count: u32::try_from(done.overlap.regions.len()).unwrap_or(u32::MAX),
            duration_s: done.overlap.duration(),
            regions: done
                .overlap
                .regions
                .iter()
                .map(|r| pb::TimeSpan {
                    start_s: r.start,
                    end_s: r.end,
                })
                .collect(),
        });
        Ok(pb::JobResult {
            diarize_records: records(&done.diarization),
            overlap,
            centroids: centroids(&done.diarization),
            centroids_normalised: true,
            speaker_gender: speaker_gender(&done.diarization),
            waveform: done.carry.waveform.into_iter().collect(),
            provenance: Some(self.provenance.clone()),
            stage_timings: Some(stage_timings(&ctx.meter.snapshot())),
            audio_duration_s: done.duration.0,
            ..pb::JobResult::default()
        })
    }
}
