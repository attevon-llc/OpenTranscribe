//! The acoustic re-check of short words' speakers, as the job pipeline runs it: the decision is
//! `ot_engine_assemble::Recheck`; this embeds the words it asks about on the speaker model the
//! diarizer already holds, in one batched pass.
//!
//! It runs only when the request enables it and diarization produced centroids; a word that
//! cannot be embedded, or an embedding pass that fails, leaves the maximum-overlap speakers in
//! place. The job never fails because of it, except by being cancelled or past its deadline.

use std::sync::Arc;
use std::time::Instant;

use ot_engine_assemble::{Candidate, Centroid, Recheck, RecheckConfig, Span};
use ot_engine_core::{EngineError, JobCtx, Stage, StageName};
use ot_engine_diar::embed::WindowRule;
use ot_engine_diar::{DiarDone, EmbedItemSpec, EmbedJob, EmbedStage, HostPcm};

use super::DiarPart;

/// Most words one job embeds; a recording with more keeps its maximum-overlap speakers (the
/// pass is bounded work, and a transcript this disputed is not one a re-check would settle).
pub(super) const MAX_CANDIDATES: usize = 20_000;

/// The re-check's decision over a finished diarization: `None` when it is off, or when fewer than
/// two speakers have a centroid.
pub(super) fn decision(config: Option<RecheckConfig>, done: &DiarDone<()>) -> Option<Recheck> {
    let config = config?;
    let centroids: Vec<Centroid> = done
        .diarization
        .centroids
        .iter()
        .map(|c| Centroid {
            label: c.label.to_string(),
            vector: c.vector.to_vec(),
        })
        .collect();
    let overlaps: Vec<Span> = done
        .overlap
        .regions
        .iter()
        .map(|r| Span {
            start: r.start,
            end: r.end,
        })
        .collect();
    let recheck = Recheck::new(&centroids, &overlaps, config);
    if recheck.is_none() {
        tracing::debug!("acoustic re-check skipped: fewer than two speaker centroids");
    }
    recheck
}

/// Embeds the candidate words.
pub(super) struct Embedder {
    runner: ot_engine_diar::RunnerHandle,
    rule: WindowRule,
    max_windows_per_unit: usize,
    max_windows_per_request: usize,
}

impl std::fmt::Debug for Embedder {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Embedder").finish_non_exhaustive()
    }
}

impl Embedder {
    /// An embedder over the diarizer's runner; `None` without a diarizer.
    pub(super) fn new(diar: Option<&DiarPart>) -> Option<Self> {
        diar.map(|d| Self {
            runner: d.runner.clone(),
            rule: d.window_rule,
            max_windows_per_unit: d.embed.max_windows_per_unit,
            max_windows_per_request: d.embed.max_windows_per_request,
        })
    }

    /// One vector per candidate, in order; `None` for a word that could not be embedded.
    ///
    /// # Errors
    ///
    /// The job was cancelled or its deadline passed. Any other failure of the speaker model
    /// leaves every remaining word without a vector.
    pub(super) async fn embed(
        &self,
        ctx: &JobCtx,
        pcm: &Arc<dyn HostPcm>,
        candidates: &[Candidate],
    ) -> Result<Vec<Option<Vec<f32>>>, EngineError> {
        let started = Instant::now();
        let mut out: Vec<Option<Vec<f32>>> = Vec::with_capacity(candidates.len());
        let batch = self.max_windows_per_request.max(1);
        for chunk in candidates.chunks(batch) {
            let stage = EmbedStage::new(
                self.runner.clone(),
                self.rule,
                self.max_windows_per_unit,
                self.max_windows_per_request,
            );
            let job = EmbedJob {
                pcm: Arc::clone(pcm),
                items: chunk
                    .iter()
                    .enumerate()
                    .map(|(i, c)| EmbedItemSpec {
                        id: i.to_string(),
                        windows: vec![(c.start, c.end)],
                    })
                    .collect(),
                request_gender: false,
            };
            match stage.run(ctx, job).await {
                Ok(done) => out.extend(
                    done.results
                        .into_iter()
                        .map(|r| r.outcome.ok().map(|p| p.vector.to_vec())),
                ),
                Err(e @ (EngineError::Cancelled | EngineError::DeadlineExceeded)) => {
                    return Err(e);
                }
                Err(e) => {
                    tracing::warn!(job_id = %ctx.id, error = %e, "acoustic re-check embedding failed; keeping the labels");
                    break;
                }
            }
        }
        out.resize(candidates.len(), None);
        ctx.meter
            .add_stage(StageName::Embed, started.elapsed().as_secs_f64());
        Ok(out)
    }
}
