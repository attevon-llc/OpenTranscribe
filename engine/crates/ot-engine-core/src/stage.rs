//! The `Stage` trait and the closed set of stage names.

use std::future::Future;

use crate::error::StageError;
use crate::job::JobCtx;

/// Every pipeline stage [MP §3.9]. Metric labels and `stage_timings` keys come from here.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub enum StageName {
    /// Waiting in the admission queue.
    Queue,
    /// Reading the source (object store, scratch path, URL).
    Fetch,
    /// Demux and decode to PCM.
    Decode,
    /// Voice activity detection and window planning.
    Vad,
    /// Speech recognition.
    Asr,
    /// Word re-timing by CTC forced alignment, after recognition.
    Align,
    /// Speaker diarization.
    Diarization,
    /// Speaker embeddings for given windows.
    Embed,
    /// Result assembly.
    Assemble,
    /// Media redaction.
    Redact,
}

impl StageName {
    /// Every stage, in pipeline order.
    pub const ALL: &'static [Self] = &[
        Self::Queue,
        Self::Fetch,
        Self::Decode,
        Self::Vad,
        Self::Asr,
        Self::Align,
        Self::Diarization,
        Self::Embed,
        Self::Assemble,
        Self::Redact,
    ];

    /// Index into per-stage arrays (`ALL[s.index()] == s`).
    #[must_use]
    pub const fn index(self) -> usize {
        self as usize
    }

    /// The label value and the `stage_timings.seconds` key.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Queue => "queue",
            Self::Fetch => "fetch",
            Self::Decode => "decode",
            Self::Vad => "vad",
            Self::Asr => "asr",
            Self::Align => "align",
            Self::Diarization => "diarization",
            Self::Embed => "embed",
            Self::Assemble => "assemble",
            Self::Redact => "redact",
        }
    }
}

/// One step of the pipeline. Stages are connected by bounded channels; a full channel blocks
/// the stage before it [MP §3.11.3].
///
/// `run` is called on a tokio worker: a CPU-bound body moves its work to `spawn_blocking` or a
/// bounded pool it owns, and a GPU stage hands a unit to its model runner and awaits a
/// `oneshot`. The future may be dropped when the job is cancelled; work that cannot be
/// interrupted keeps the job's budget with [`JobCtx::defer_release`].
pub trait Stage: Send + Sync + 'static {
    /// What the stage consumes.
    type In: Send + 'static;
    /// What the stage produces.
    type Out: Send + 'static;

    /// Which stage this is (metrics and timings).
    fn name(&self) -> StageName;

    /// Whether the pipeline adds this stage's wall time to the job's `stage_timings` under
    /// [`name`](Self::name). A stage that runs several engine stages at once (speech
    /// recognition beside diarization) returns `false` and records each part itself with
    /// [`JobMeter::add_stage`](crate::job::JobMeter::add_stage); the stage metrics are kept
    /// either way.
    fn timed(&self) -> bool {
        true
    }

    /// Runs the stage for one job.
    fn run(
        &self,
        ctx: &JobCtx,
        input: Self::In,
    ) -> impl Future<Output = Result<Self::Out, StageError>> + Send;
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn index_matches_all_order() {
        for (i, s) in StageName::ALL.iter().enumerate() {
            assert_eq!(s.index(), i);
        }
    }
}
