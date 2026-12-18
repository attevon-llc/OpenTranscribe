//! The ingest stages as the engine core's [`Stage`] implementations.
//!
//! Thin adapters over [`Ingest`]: they turn a `JobCtx` into a [`JobHandle`], write the timings and
//! decode facts into the job's meter, and map every failure onto an [`EngineError`].

use std::sync::Arc;

use ot_engine_core::job::DecodeFacts;
use ot_engine_core::{EngineError, JobCtx, Stage, StageError, StageName, UserMessage};

use crate::errors::{DecodeError, ErrorClass};
use crate::ingest::{DecodeParams, Decoded, Fetched, Ingest, IngestError, JobHandle, SourceSpec};
use crate::metrics::FailureReason;
use crate::source::FetchError;

/// What the fetch stage consumes.
#[derive(Debug, Clone)]
pub struct FetchInput {
    /// Where the recording is.
    pub spec: SourceSpec,
    /// What the decode should do with it.
    pub params: DecodeParams,
}

/// What the fetch stage hands to the decode stage.
pub struct FetchedJob {
    /// The opened source.
    pub fetched: Fetched,
    /// Carried through from [`FetchInput`].
    pub params: DecodeParams,
}

impl std::fmt::Debug for FetchedJob {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("FetchedJob")
            .field("fetched", &self.fetched)
            .finish_non_exhaustive()
    }
}

/// Opens the source and learns its size.
#[derive(Debug)]
pub struct FetchStage {
    ingest: Arc<Ingest>,
}

/// Decodes the recording into the host spool.
#[derive(Debug)]
pub struct DecodeStage {
    ingest: Arc<Ingest>,
}

impl FetchStage {
    /// A fetch stage over `ingest`.
    pub fn new(ingest: Arc<Ingest>) -> Self {
        Self { ingest }
    }
}

impl DecodeStage {
    /// A decode stage over `ingest`.
    pub fn new(ingest: Arc<Ingest>) -> Self {
        Self { ingest }
    }
}

fn handle(ctx: &JobCtx) -> JobHandle {
    let progress = ctx.progress.clone();
    let job = ctx.clone();
    JobHandle {
        cancel: ctx.cancel.clone(),
        deadline: ctx.deadline,
        progress: Box::new(move |fraction| progress.report(StageName::Decode, fraction)),
        correct_duration: Box::new(move |duration| job.correct_duration(duration)),
    }
}

impl Stage for FetchStage {
    type In = FetchInput;
    type Out = FetchedJob;

    fn name(&self) -> StageName {
        StageName::Fetch
    }

    async fn run(&self, ctx: &JobCtx, input: FetchInput) -> Result<FetchedJob, StageError> {
        let fetched = self
            .ingest
            .fetch(&input.spec, &handle(ctx))
            .await
            .map_err(engine_error)?;
        ctx.meter
            .add_stage(StageName::Fetch, fetched.elapsed().as_secs_f64());
        Ok(FetchedJob {
            fetched,
            params: input.params,
        })
    }
}

impl Stage for DecodeStage {
    type In = FetchedJob;
    type Out = Decoded;

    fn name(&self) -> StageName {
        StageName::Decode
    }

    async fn run(&self, ctx: &JobCtx, input: FetchedJob) -> Result<Decoded, StageError> {
        let decoded = self
            .ingest
            .decode(input.fetched, input.params, &handle(ctx))
            .await
            .map_err(engine_error)?;
        ctx.meter.add_stage(StageName::Decode, decoded.facts.wall_s);
        ctx.meter.set_decode(DecodeFacts {
            first_audio_s: decoded.facts.first_audio_s,
            bytes_read: decoded.facts.bytes_read,
            object_bytes: decoded.facts.object_bytes,
        });
        Ok(decoded)
    }
}

const UNREADABLE: &str = "Unable to access the uploaded file. Please try uploading again.";

/// Maps an ingest failure onto the engine's error, one gRPC status per cause.
pub fn engine_error(error: IngestError) -> EngineError {
    let decode = match error {
        IngestError::Deadline => return EngineError::DeadlineExceeded,
        IngestError::Decode(decode) => decode,
    };
    match &decode {
        DecodeError::Cancelled => EngineError::Cancelled,
        // Our decode task died, not the file: never reported as a bad file.
        DecodeError::Interrupted => {
            EngineError::Internal("the decode stopped before the end of the recording".into())
        }
        DecodeError::Source(fetch) => source_error(fetch),
        DecodeError::Child(FailureReason::Timeout) => EngineError::DeadlineExceeded,
        DecodeError::Spool(crate::spool::SpoolError::Io(_)) => {
            EngineError::Internal("spool I/O failed".into())
        }
        DecodeError::Spool(crate::spool::SpoolError::BudgetTimeout) => {
            EngineError::Unavailable("the PCM spool budget stayed exhausted".into())
        }
        _ => match decode.class() {
            ErrorClass::Cancelled => EngineError::Cancelled,
            // A crash, a limit or a filter kill on this file ends this job as a bad file: a
            // requeue would only repeat it.
            ErrorClass::InvalidMedia | ErrorClass::AudioDecode => {
                EngineError::InvalidArgument(UserMessage(decode.user_message()))
            }
            ErrorClass::Source => EngineError::Unavailable("source unavailable".into()),
        },
    }
}

fn source_error(fetch: &FetchError) -> EngineError {
    match fetch {
        FetchError::NotFound
        | FetchError::PathEscape
        | FetchError::Ssrf(_)
        | FetchError::Redirect
        | FetchError::RangeNotHonoured => {
            EngineError::InvalidArgument(UserMessage(UNREADABLE.into()))
        }
        FetchError::Status(code) if (400..500).contains(code) => {
            EngineError::InvalidArgument(UserMessage(UNREADABLE.into()))
        }
        // A decode that asks for far more bytes than the file holds is a broken or hostile file.
        FetchError::BudgetExceeded => {
            EngineError::InvalidArgument(UserMessage(crate::errors::text::GENERIC.into()))
        }
        FetchError::Timeout | FetchError::Status(_) | FetchError::Transport(_) => {
            EngineError::Unavailable("source unavailable".into())
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::errors::text;

    #[test]
    fn failures_map_onto_one_status_each() {
        use crate::source::FetchError as F;
        let case = |e: DecodeError| engine_error(IngestError::Decode(e));
        assert!(
            matches!(case(DecodeError::Corrupt), EngineError::InvalidArgument(m) if m.0 == text::CORRUPT)
        );
        assert!(matches!(
            case(DecodeError::Cancelled),
            EngineError::Cancelled
        ));
        assert!(matches!(
            case(DecodeError::Interrupted),
            EngineError::Internal(_)
        ));
        assert!(matches!(
            case(DecodeError::Source(F::Timeout)),
            EngineError::Unavailable(_)
        ));
        assert!(matches!(
            case(DecodeError::Source(F::NotFound)),
            EngineError::InvalidArgument(_)
        ));
        assert!(matches!(
            case(DecodeError::Source(F::Status(503))),
            EngineError::Unavailable(_)
        ));
        assert!(matches!(
            case(DecodeError::Source(F::Status(403))),
            EngineError::InvalidArgument(_)
        ));
        assert!(matches!(
            case(DecodeError::Child(FailureReason::Seccomp)),
            EngineError::InvalidArgument(_)
        ));
        assert!(matches!(
            case(DecodeError::Child(FailureReason::Timeout)),
            EngineError::DeadlineExceeded
        ));
        assert!(matches!(
            case(DecodeError::Source(F::BudgetExceeded)),
            EngineError::InvalidArgument(_)
        ));
        assert!(matches!(
            engine_error(IngestError::Deadline),
            EngineError::DeadlineExceeded
        ));
    }
}
