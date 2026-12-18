//! Contract v1 messages to and from the core types. Thin by design: no behaviour lives here.

use std::time::Duration;

use ot_engine_core::job::StageTimings;
use ot_engine_core::registry::{JobEvent, Terminal};
use ot_engine_core::{
    AudioSeconds, Class, EngineError, FairnessKey, JobId, JobSpec, ReadyState, StageName,
    UserMessage,
};
use ot_engine_proto::v1 as pb;
use prost::Message;

use super::status::to_job_error;

/// Deadline of a job that asks for none (`deadline_s = 0`): the Celery visibility timeout,
/// which every job finishes well inside at engine speeds.
pub(crate) const DEFAULT_DEADLINE: Duration = Duration::from_secs(6 * 3600);

fn invalid(msg: impl Into<String>) -> EngineError {
    EngineError::InvalidArgument(UserMessage(msg.into()))
}

/// Parses a UUID field; `field` names it in the error.
///
/// # Errors
///
/// `InvalidArgument` when `value` is not a UUID.
pub(crate) fn uuid_field(field: &str, value: &str) -> Result<uuid::Uuid, EngineError> {
    uuid::Uuid::parse_str(value).map_err(|_| invalid(format!("{field} is not a UUID")))
}

/// The admission class of a request.
///
/// # Errors
///
/// `InvalidArgument` for `PRIORITY_UNSPECIFIED` (the contract makes callers choose).
pub(crate) fn class(priority: pb::Priority) -> Result<Class, EngineError> {
    match priority {
        pb::Priority::Interactive => Ok(Class::Interactive),
        pb::Priority::Bulk => Ok(Class::Bulk),
        pb::Priority::Backfill => Ok(Class::Backfill),
        pb::Priority::Unspecified => Err(invalid("priority is unspecified")),
    }
}

/// A request's `deadline_s`: 0 is the engine's default.
#[must_use]
pub(crate) fn deadline(deadline_s: u32) -> Duration {
    match deadline_s {
        0 => DEFAULT_DEADLINE,
        s => Duration::from_secs(u64::from(s)),
    }
}

/// What admission and the queue need from a `SubmitRequest`.
///
/// # Errors
///
/// `InvalidArgument` for a malformed id, file reference, priority or fairness key.
pub(crate) fn job_spec(req: &pb::SubmitRequest) -> Result<JobSpec, EngineError> {
    let file_ref = if req.file_ref.is_empty() {
        uuid::Uuid::nil()
    } else {
        uuid_field("file_ref", &req.file_ref)?
    };
    Ok(JobSpec {
        id: JobId(uuid_field("job_id", &req.job_id)?),
        file_ref,
        class: class(req.priority())?,
        fairness: FairnessKey::from_wire(&req.fairness_key)
            .ok_or_else(|| invalid("fairness_key must be empty or 16 bytes"))?,
        declared_duration: req.declared_duration_s.map(AudioSeconds),
        deadline: deadline(req.deadline_s),
        device_bytes: 0,
    })
}

/// The coarse progress stage the thin task maps onto `TranscriptionStage`.
#[must_use]
pub(crate) const fn progress_stage(stage: StageName) -> pb::ProgressStage {
    match stage {
        StageName::Queue | StageName::Fetch => pb::ProgressStage::Fetch,
        StageName::Decode | StageName::Vad => pb::ProgressStage::Decode,
        StageName::Asr | StageName::Align => pb::ProgressStage::Transcribe,
        StageName::Diarization | StageName::Embed => pb::ProgressStage::Diarize,
        StageName::Assemble | StageName::Redact => pb::ProgressStage::Assemble,
    }
}

/// A job's measurements as `JobResult.stage_timings`. The pipeline's last stage calls this with
/// `ctx.meter.snapshot()` when it builds the result.
#[must_use]
pub(crate) fn stage_timings(t: &StageTimings) -> pb::StageTimings {
    pb::StageTimings {
        seconds: t
            .seconds
            .iter()
            .map(|(s, v)| (s.as_str().to_owned(), *v))
            .collect(),
        transfer: Some(pb::Transfer {
            h2d_bytes: t.transfer.h2d_bytes,
            d2h_bytes: t.transfer.d2h_bytes,
            pcie_copies: t.transfer.pcie_copies,
            upstream_h2d_bytes: t.transfer.upstream_h2d_bytes,
        }),
        decode: Some(pb::Decode {
            first_audio_s: t.decode.first_audio_s,
            bytes_read: t.decode.bytes_read,
            object_bytes: t.decode.object_bytes,
        }),
    }
}

fn event(kind: pb::job_event::Kind) -> pb::JobEvent {
    pb::JobEvent { kind: Some(kind) }
}

/// A result as one `result` event, or as ordered `result_chunk` events when its encoding is
/// larger than `chunk_bytes` (versioning rule 5).
#[must_use]
pub(crate) fn result_events(result: &pb::JobResult, chunk_bytes: usize) -> Vec<pb::JobEvent> {
    if result.encoded_len() <= chunk_bytes {
        return vec![event(pb::job_event::Kind::Result(Box::new(result.clone())))];
    }
    let bytes = result.encode_to_vec();
    let chunks: Vec<&[u8]> = bytes.chunks(chunk_bytes.max(1)).collect();
    let last = chunks.len().saturating_sub(1);
    chunks
        .into_iter()
        .enumerate()
        .map(|(i, data)| {
            event(pb::job_event::Kind::ResultChunk(pb::ResultChunk {
                seq: u32::try_from(i).unwrap_or(u32::MAX),
                last: i == last,
                data: data.to_vec(),
            }))
        })
        .collect()
}

/// One core event as the wire events it becomes.
#[must_use]
pub(crate) fn wire_events(
    ev: &JobEvent<pb::JobResult>,
    chunk_bytes: usize,
    state: &ReadyState,
) -> Vec<pb::JobEvent> {
    use pb::job_event::Kind;
    match ev {
        JobEvent::Accepted {
            queue_position,
            reattached,
        } => vec![event(Kind::Accepted(pb::Accepted {
            queue_position: *queue_position,
            reattached: *reattached,
        }))],
        JobEvent::Progress(p) => vec![event(Kind::Progress(pb::Progress {
            stage: progress_stage(p.stage).into(),
            fraction: f64::from(p.fraction),
        }))],
        JobEvent::Terminal(Terminal::Result(r)) => result_events(r, chunk_bytes),
        JobEvent::Terminal(Terminal::Error(e)) => {
            vec![event(Kind::Error(to_job_error(e, state)))]
        }
        JobEvent::Terminal(Terminal::Cancelled) => vec![event(Kind::Cancelled(pb::Cancelled {}))],
    }
}

/// A gender verdict as the wire's `Gender`.
#[must_use]
pub(crate) fn wire_gender(g: &ot_engine_diar::types::Gender) -> pb::Gender {
    pb::Gender {
        label: g.label.clone(),
        confidence: g.confidence,
        windows: g.windows,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn request() -> pb::SubmitRequest {
        pb::SubmitRequest {
            job_id: "6f1c1e0e-4a7b-4f4e-9d61-0d5e3c7b9a10".into(),
            file_ref: "0b9a3b44-1b8e-4d0f-a3c4-7a3e9b2f1c55".into(),
            priority: pb::Priority::Interactive.into(),
            fairness_key: vec![3; 16],
            declared_duration_s: Some(61.5),
            ..Default::default()
        }
    }

    #[test]
    fn a_request_maps_onto_a_spec() {
        let spec = job_spec(&request()).unwrap();
        assert_eq!(spec.class, Class::Interactive);
        assert_eq!(spec.fairness, FairnessKey([3; 16]));
        assert_eq!(spec.declared_duration, Some(AudioSeconds(61.5)));
        assert_eq!(spec.deadline, DEFAULT_DEADLINE);
    }

    #[test]
    fn malformed_fields_are_invalid_arguments() {
        for bad in [
            pb::SubmitRequest {
                job_id: "nope".into(),
                ..request()
            },
            pb::SubmitRequest {
                priority: pb::Priority::Unspecified.into(),
                ..request()
            },
            pb::SubmitRequest {
                fairness_key: vec![1; 3],
                ..request()
            },
        ] {
            assert!(matches!(
                job_spec(&bad),
                Err(EngineError::InvalidArgument(_))
            ));
        }
    }

    #[test]
    fn a_large_result_is_chunked_in_order_and_reassembles() {
        let result = pb::JobResult {
            language: "x".repeat(10_000),
            ..Default::default()
        };
        let events = result_events(&result, 4096);
        assert!(events.len() >= 3);
        let mut bytes = Vec::new();
        for (i, e) in events.iter().enumerate() {
            let Some(pb::job_event::Kind::ResultChunk(c)) = &e.kind else {
                panic!("expected a chunk");
            };
            assert_eq!(c.seq as usize, i);
            assert_eq!(c.last, i == events.len() - 1);
            bytes.extend_from_slice(&c.data);
        }
        assert_eq!(pb::JobResult::decode(bytes.as_slice()).unwrap(), result);
        assert_eq!(result_events(&result, 1 << 20).len(), 1);
    }
}
