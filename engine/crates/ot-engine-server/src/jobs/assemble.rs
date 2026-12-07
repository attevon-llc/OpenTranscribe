//! The work of a job as its `JobResult`, `RAW` assembly: the recogniser's segments and the
//! diarizer's records side by side (the client assigns speakers).

use ot_engine_core::{JobCtx, Stage, StageError, StageName};
use ot_engine_diar::Diarization;
use ot_engine_proto::v1 as pb;

use super::JobParts;
use super::work::Worked;
use crate::grpc::convert::{stage_timings, wire_gender};

/// The last stage of the job pipeline.
#[derive(Debug)]
pub struct AssembleStage {
    base: pb::Provenance,
    diar: Option<pb::Provenance>,
    asr: Option<(String, String)>,
}

impl AssembleStage {
    /// A stage that stamps the parts' provenance on each result.
    #[must_use]
    pub fn new(parts: &JobParts) -> Self {
        Self {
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
        }
        p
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
        if let Some(transcript) = worked.transcript {
            result.language = transcript.language;
            result.segments = transcript.segments;
        }
        if let Some((done, detect_overlap)) = worked.diarization {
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
            result.diarize_records = records(&done.diarization);
            result.centroids = centroids(&done.diarization);
            result.speaker_gender = speaker_gender(&done.diarization);
            result.centroids_normalised = true;
        }
        result.waveform = worked.waveform.into_iter().collect();
        result.stage_timings = Some(stage_timings(&ctx.meter.snapshot()));
        Ok(result)
    }
}
