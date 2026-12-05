//! The two stages of the engine that run on the model runner: diarization of one recording and
//! batched `Embed`. Both are [`ot_engine_core::Stage`]s, so the DAG gives them bounded edges,
//! cancellation and per-stage timings.

use std::marker::PhantomData;
use std::sync::Arc;
use std::time::Instant;

use ot_engine_core::metrics::{EngineMetrics, JobKind, JobKindLabels};
use ot_engine_core::{AudioSeconds, EngineError, JobCtx, Stage, StageError, StageName};

use crate::backend::HostPcm;
use crate::embed::{Pooled, WindowPlan, WindowRule, plan_windows, pool};
use crate::error::DiarError;
use crate::result::overlap_regions;
use crate::runner::{DiarRequest, RunnerHandle};
use crate::types::{DiarOptions, Diarization, OverlapInfo, Vector};

const SAMPLE_RATE: f64 = 16_000.0;

/// What `DiarizationStage` consumes: one decoded recording and what the request asked for.
///
/// `X` is whatever the caller's later stages need and this one does not touch (the job
/// pipeline carries the waveform and the provenance of the request through it).
pub struct DiarJob<X = ()> {
    /// The recording, 16 kHz mono f32.
    pub pcm: Arc<dyn HostPcm>,
    /// An id for the RTTM output.
    pub file_id: String,
    /// Centroids and gender.
    pub opts: DiarOptions,
    /// Compute the overlapping-speech regions.
    pub detect_overlap: bool,
    /// Shortest overlap region kept, seconds.
    pub overlap_min_duration_s: f64,
    /// Handed through to [`DiarDone::carry`].
    pub carry: X,
}

/// What `DiarizationStage` produces; the recording rides along for the stages after it.
pub struct DiarDone<X = ()> {
    /// The recording.
    pub pcm: Arc<dyn HostPcm>,
    /// Its duration.
    pub duration: AudioSeconds,
    /// The mapped result.
    pub diarization: Diarization,
    /// Overlap regions (empty unless detection was requested).
    pub overlap: OverlapInfo,
    /// What the job brought in.
    pub carry: X,
}

/// Diarizes one recording on the model runner.
pub struct DiarizationStage<X = ()> {
    runner: RunnerHandle,
    metrics: Arc<EngineMetrics>,
    _carry: PhantomData<fn(X) -> X>,
}

impl<X> DiarizationStage<X> {
    /// A stage over `runner`.
    #[must_use]
    pub const fn new(runner: RunnerHandle, metrics: Arc<EngineMetrics>) -> Self {
        Self {
            runner,
            metrics,
            _carry: PhantomData,
        }
    }
}

impl<X: Send + 'static> Stage for DiarizationStage<X> {
    type In = DiarJob<X>;
    type Out = DiarDone<X>;

    fn name(&self) -> StageName {
        StageName::Diarization
    }

    async fn run(&self, ctx: &JobCtx, job: DiarJob<X>) -> Result<DiarDone<X>, StageError> {
        let DiarJob {
            pcm,
            file_id,
            opts,
            detect_overlap,
            overlap_min_duration_s,
            carry,
        } = job;
        let duration = AudioSeconds(pcm.samples().len() as f64 / SAMPLE_RATE);
        let started = Instant::now();
        let diarization = self
            .runner
            .diarize(
                ctx,
                DiarRequest {
                    audio: Arc::clone(&pcm),
                    file_id,
                    opts,
                },
            )
            .await
            .map_err(DiarError::into_engine)?;
        let wall = started.elapsed().as_secs_f64();
        if wall > 0.0 {
            self.metrics
                .job_rtf
                .get_or_create(&JobKindLabels {
                    kind: JobKind::Diarize,
                })
                .observe(duration.0 / wall);
        }
        let overlap = if detect_overlap {
            overlap_regions(&diarization.overlapping, overlap_min_duration_s)
        } else {
            OverlapInfo::default()
        };
        Ok(DiarDone {
            pcm,
            duration,
            diarization,
            overlap,
            carry,
        })
    }
}

/// One vector the caller wants: the windows are averaged into it.
#[derive(Debug, Clone, PartialEq)]
pub struct EmbedItemSpec {
    /// The caller's id, echoed in the result.
    pub id: String,
    /// The windows, as `(start_s, end_s)` spans of the recording.
    pub windows: Vec<(f64, f64)>,
}

/// What `EmbedStage` consumes.
pub struct EmbedJob {
    /// The recording the spans refer to.
    pub pcm: Arc<dyn HostPcm>,
    /// The items, in request order.
    pub items: Vec<EmbedItemSpec>,
}

/// Why an item has no vector.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Skip {
    /// The item has no windows.
    NoWindows,
    /// Every window is shorter than the model's minimum.
    TooShort,
    /// Every window lies outside the audio.
    OutOfRange,
}

/// One item's answer, in request order.
#[derive(Debug, Clone, PartialEq)]
pub struct EmbedItemResult {
    /// The caller's id.
    pub id: String,
    /// The pooled vector, or why there is none.
    pub outcome: Result<Pooled, Skip>,
}

/// What `EmbedStage` produces.
#[derive(Debug, Clone, PartialEq)]
pub struct EmbedDone {
    /// One per requested item, in request order.
    pub results: Vec<EmbedItemResult>,
}

/// One window to embed: which item it feeds and how to cut it from the recording.
struct Planned {
    item: usize,
    start: usize,
    end: usize,
    plan: WindowPlan,
}

/// Cuts each item's spans by the window rule, embeds the windows on the model runner in units
/// of at most `max_windows_per_unit`, and pools each item's windows.
pub struct EmbedStage {
    runner: RunnerHandle,
    rule: WindowRule,
    max_windows_per_unit: usize,
    max_windows_per_request: usize,
}

impl EmbedStage {
    /// A stage over `runner` with the configured rule and bounds.
    #[must_use]
    pub const fn new(
        runner: RunnerHandle,
        rule: WindowRule,
        max_windows_per_unit: usize,
        max_windows_per_request: usize,
    ) -> Self {
        Self {
            runner,
            rule,
            max_windows_per_unit,
            max_windows_per_request,
        }
    }

    fn plan(&self, job: &EmbedJob) -> Result<(Vec<Planned>, Vec<Option<Skip>>), StageError> {
        let min = self.runner.capabilities().min_embed_samples;
        let audio = job.pcm.samples();
        let mut planned = Vec::new();
        let mut why_not = vec![None; job.items.len()];
        for (i, item) in job.items.iter().enumerate() {
            if item.windows.is_empty() {
                why_not[i] = Some(Skip::NoWindows);
            }
            let mut best: Option<Skip> = None;
            for &(s, e) in &item.windows {
                let (start, end) = sample_range(s, e, audio.len())?;
                if end <= start {
                    best = best.or(Some(Skip::OutOfRange));
                } else if end - start < min {
                    best = Some(Skip::TooShort);
                } else {
                    for plan in plan_windows(end - start, self.rule) {
                        planned.push(Planned {
                            item: i,
                            start,
                            end,
                            plan,
                        });
                    }
                }
            }
            if why_not[i].is_none() {
                why_not[i] = best;
            }
        }
        if planned.len() > self.max_windows_per_request {
            return Err(EngineError::InvalidArgument(ot_engine_core::UserMessage(
                format!(
                    "the request needs {} embedding windows; the limit is {}",
                    planned.len(),
                    self.max_windows_per_request
                ),
            )));
        }
        Ok((planned, why_not))
    }
}

/// The sample range of a span, clamped to the recording. A span that is not finite, or whose
/// end precedes its start, is the caller's mistake.
fn sample_range(start_s: f64, end_s: f64, len: usize) -> Result<(usize, usize), StageError> {
    if !(start_s.is_finite() && end_s.is_finite()) || start_s < 0.0 || end_s < start_s {
        return Err(EngineError::InvalidArgument(ot_engine_core::UserMessage(
            format!("the window {start_s}..{end_s} s is not valid"),
        )));
    }
    // Rounded, not truncated: 12345 / 16000 * 16000 is 12344.999999999998 in f64, and a span
    // computed from a sample count must read back as that count.
    let start = ((start_s * SAMPLE_RATE).round() as usize).min(len);
    let end = ((end_s * SAMPLE_RATE).round() as usize).min(len);
    Ok((start, end))
}

impl Stage for EmbedStage {
    type In = EmbedJob;
    type Out = EmbedDone;

    fn name(&self) -> StageName {
        StageName::Embed
    }

    async fn run(&self, ctx: &JobCtx, job: EmbedJob) -> Result<EmbedDone, StageError> {
        let (planned, why_not) = self.plan(&job)?;
        let audio = job.pcm.samples();
        let mut per_item: Vec<Vec<Vector>> = vec![Vec::new(); job.items.len()];
        for chunk in planned.chunks(self.max_windows_per_unit.max(1)) {
            let windows: Vec<Vec<f32>> = chunk
                .iter()
                .map(|p| p.plan.cut(&audio[p.start..p.end]))
                .collect();
            let vectors = self
                .runner
                .embed(ctx, windows)
                .await
                .map_err(DiarError::into_engine)?;
            for (p, v) in chunk.iter().zip(vectors) {
                per_item[p.item].push(v.map_err(DiarError::into_engine)?);
            }
        }
        let started = Instant::now();
        let results = job
            .items
            .iter()
            .zip(per_item)
            .zip(why_not)
            .map(|((item, vectors), why)| {
                let outcome = if vectors.is_empty() {
                    Err(why.unwrap_or(Skip::OutOfRange))
                } else {
                    Ok(pool(&vectors).ok_or_else(|| {
                        EngineError::Internal(format!(
                            "the embeddings of item {} have no direction",
                            item.id
                        ))
                    })?)
                };
                Ok(EmbedItemResult {
                    id: item.id.clone(),
                    outcome,
                })
            })
            .collect::<Result<Vec<_>, StageError>>()?;
        tracing::debug!(
            items = results.len(),
            pool_ms = started.elapsed().as_millis(),
            "pooled embeddings"
        );
        Ok(EmbedDone { results })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_span_computed_from_a_sample_count_reads_back_as_that_count() {
        for n in [1_001_usize, 1_003, 12_345, 99_999] {
            let seconds = n as f64 / SAMPLE_RATE;
            assert_eq!(sample_range(0.0, seconds, n + 10).ok(), Some((0, n)), "{n}");
        }
    }

    #[test]
    fn spans_are_clamped_to_the_recording_and_bad_spans_are_refused() {
        assert_eq!(sample_range(1.0, 99.0, 32_000).ok(), Some((16_000, 32_000)));
        assert_eq!(
            sample_range(50.0, 51.0, 32_000).ok(),
            Some((32_000, 32_000))
        );
        assert!(sample_range(f64::NAN, 1.0, 100).is_err());
        assert!(sample_range(2.0, 1.0, 100).is_err());
        assert!(sample_range(-1.0, 1.0, 100).is_err());
    }
}
