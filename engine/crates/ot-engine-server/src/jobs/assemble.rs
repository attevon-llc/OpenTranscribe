//! The work of a job as its `JobResult`. `RAW` assembly returns the recogniser's segments and the
//! diarizer's records side by side (the client assigns speakers); `ASSIGNED` returns the
//! transcript with speakers assigned ([`super::assigned`]), on the blocking pool.

use std::sync::Arc;

use ot_engine_assemble::PunktTokenizer;
use ot_engine_core::{EngineError, JobCtx, Stage, StageError, StageName};
use ot_engine_diar::Diarization;
use ot_engine_proto::v1 as pb;

use super::JobParts;
use super::assigned::{AssemblyPlan, finish, prepare, without_fillers};
use super::recheck::{self, Embedder, MAX_CANDIDATES};
use super::work::{Diarized, Worked};
use crate::asr::Transcript;
use crate::grpc::convert::{stage_timings, wire_gender};

/// The last stage of the job pipeline.
#[derive(Debug)]
pub(crate) struct AssembleStage {
    base: pb::Provenance,
    diar: Option<pb::Provenance>,
    asr: Option<(String, String)>,
    punkt: Option<Arc<PunktTokenizer>>,
    embedder: Option<Embedder>,
}

impl AssembleStage {
    /// A stage that stamps the parts' provenance on each result and splits sentences with
    /// `punkt` (none: sentences are left whole).
    #[must_use]
    pub(crate) fn new(parts: &JobParts, punkt: Option<Arc<PunktTokenizer>>) -> Self {
        Self {
            punkt,
            embedder: Embedder::new(parts.diar.as_ref()),
            base: parts.base.clone(),
            diar: parts.diar.as_ref().map(|d| d.provenance.clone()),
            asr: parts
                .asr
                .as_ref()
                .map(|a| (a.provider.clone(), a.model.clone())),
        }
    }

    /// What produced this result: the diarizer's fields when it ran, the recogniser's when it
    /// ran, the engine's always.
    fn provenance(&self, worked: &Worked) -> pb::Provenance {
        let mut p = match (&self.diar, worked.diarization.is_some()) {
            (Some(diar), true) => diar.clone(),
            _ => self.base.clone(),
        };
        if let (Some((provider, model)), Some(transcript)) = (&self.asr, &worked.transcript) {
            let (provider, model) = transcript
                .served
                .as_ref()
                .map_or((provider, model), |s| (&s.provider, &s.model));
            p.asr_provider.clone_from(provider);
            p.asr_model.clone_from(model);
            p.asr_routing_reason.clone_from(&transcript.reason);
            p.word_timing.clone_from(&worked.word_timing);
            p.asr_task = transcript.task.into();
            p.asr_warnings.clone_from(&transcript.warnings);
        }
        p
    }

    /// The model that made the transcript: the one served for this job, else the installed one.
    fn model<'a>(&'a self, transcript: &'a Transcript) -> &'a str {
        transcript
            .served
            .as_ref()
            .map(|s| s.model.as_str())
            .or_else(|| self.asr.as_ref().map(|(_, model)| model.as_str()))
            .unwrap_or_default()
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
fn speaker_gender(d: &Diarization) -> std::collections::HashMap<String, pb::Gender> {
    d.gender
        .iter()
        .flatten()
        .map(|(label, g)| (label.to_string(), wire_gender(g)))
        .collect()
}

impl AssembleStage {
    /// The speaker-assigned transcript, computed off the async workers: a long recording holds
    /// tens of thousands of words. With the acoustic re-check on, the short words it asks about
    /// are embedded between the two blocking halves. `records` (the diarization's, built once
    /// per job) are handed back for the result.
    async fn assigned(
        &self,
        ctx: &JobCtx,
        plan: AssemblyPlan,
        (segments, records): (Vec<pb::Segment>, Vec<pb::DiarizeRecord>),
        diarized: Option<&Diarized>,
    ) -> Result<(Vec<pb::AssignedSegment>, Vec<pb::DiarizeRecord>), EngineError> {
        let recheck = diarized.and_then(|d| recheck::decision(plan.recheck, &d.done));
        let punkt = self.punkt.clone();
        let first = recheck.clone();
        let (prepared, records) = tokio::task::spawn_blocking(move || {
            prepare(&plan, &segments, &records, punkt.as_deref(), first.as_ref())
                .map(|p| (p, records))
        })
        .await
        .map_err(|e| EngineError::Internal(format!("assembly failed: {e}")))??;
        let vectors = match (&recheck, diarized, &self.embedder) {
            (Some(_), Some(d), Some(embedder)) if !prepared.candidates.is_empty() => {
                if prepared.candidates.len() > MAX_CANDIDATES {
                    tracing::warn!(
                        job_id = %ctx.id,
                        candidates = prepared.candidates.len(),
                        "acoustic re-check skipped: too many words to embed"
                    );
                    None
                } else {
                    Some(
                        embedder
                            .embed(ctx, &d.done.pcm, &prepared.candidates)
                            .await?,
                    )
                }
            }
            _ => None,
        };
        let (assigned, moved) = tokio::task::spawn_blocking(move || {
            let pass = recheck.as_ref().zip(vectors.as_deref());
            finish(prepared, pass)
        })
        .await
        .map_err(|e| EngineError::Internal(format!("assembly failed: {e}")))?;
        if moved > 0 {
            tracing::info!(job_id = %ctx.id, moved, "acoustic re-check moved short words to another speaker");
        }
        Ok((assigned, records))
    }
}

impl Stage for AssembleStage {
    type In = Worked;
    type Out = pb::JobResult;

    fn name(&self) -> StageName {
        StageName::Assemble
    }

    async fn run(&self, ctx: &JobCtx, worked: Worked) -> Result<pb::JobResult, StageError> {
        let provenance = self.provenance(&worked);
        let mut result = pb::JobResult {
            provenance: Some(provenance),
            audio_duration_s: worked.duration.0,
            ..pb::JobResult::default()
        };
        let mut records = worked
            .diarization
            .as_ref()
            .map(|d| records(&d.done.diarization))
            .unwrap_or_default();
        if let Some(transcript) = worked.transcript {
            // Only Parakeet says hesitation sounds; another model's transcript is never filtered.
            let mut plan = worked.assembly;
            plan.drop_fillers &= self.model(&transcript).starts_with("parakeet");
            result.language = transcript.language;
            if plan.assigned {
                let input = (transcript.segments, std::mem::take(&mut records));
                (result.assigned_segments, records) = self
                    .assigned(ctx, plan, input, worked.diarization.as_ref())
                    .await?;
            } else if plan.drop_fillers {
                result.segments = without_fillers(&transcript.segments);
            } else {
                result.segments = transcript.segments;
            }
        }
        if let Some(Diarized {
            done,
            detect_overlap,
            report_centroids,
        }) = worked.diarization
        {
            result.overlap = detect_overlap.then(|| pb::Overlap {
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
            result.diarize_records = records;
            if report_centroids {
                result.centroids = centroids(&done.diarization);
            }
            result.speaker_gender = speaker_gender(&done.diarization);
            result.centroids_normalised = true;
        }
        result.waveform = worked.waveform.into_iter().collect();
        result.stage_timings = Some(stage_timings(&ctx.meter.snapshot()));
        Ok(result)
    }
}
