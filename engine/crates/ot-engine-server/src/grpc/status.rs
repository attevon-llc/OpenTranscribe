//! `EngineError` on the wire: a gRPC status before `Accepted`, a `JobError` event after it.
//!
//! The error model in the header of `engine.proto`: the status carries
//! `google.rpc.ErrorInfo` (domain `ot-engine.v1`, `reason` = an `ErrorReason` name) and, when a
//! retry delay applies, `google.rpc.RetryInfo`; a `JobError` carries the same code, reason and
//! delay as fields. Built with tonic-types' `StatusExt` (gRPC "richer error model",
//! <https://grpc.io/docs/guides/error/>).

use std::collections::HashMap;
use std::time::Duration;

use ot_engine_core::{EngineError, ReadyState, RejectReason};
use ot_engine_proto::v1 as pb;
use tonic::{Code, Status};
use tonic_types::{ErrorDetails, StatusExt};

/// `ErrorInfo.domain` of every engine error.
pub(crate) const DOMAIN: &str = "ot-engine.v1";

/// The gRPC code of an engine error (one to one).
#[must_use]
pub(crate) const fn code(e: &EngineError) -> Code {
    match e {
        EngineError::ResourceExhausted { .. } => Code::ResourceExhausted,
        EngineError::Unavailable(_) => Code::Unavailable,
        EngineError::InvalidArgument(_) => Code::InvalidArgument,
        EngineError::FailedPrecondition(_)
        | EngineError::ExceedsVramBudget(_)
        | EngineError::ModelNotServed(_) => Code::FailedPrecondition,
        EngineError::DeadlineExceeded => Code::DeadlineExceeded,
        EngineError::Cancelled => Code::Cancelled,
        EngineError::Internal(_) => Code::Internal,
    }
}

/// The machine-readable reason. `Unavailable` carries no reason of its own, so it is read from
/// the engine's state when the error is reported: draining, faulted or still starting.
#[must_use]
pub(crate) const fn reason(e: &EngineError, state: &ReadyState) -> pb::ErrorReason {
    match e {
        EngineError::ResourceExhausted { reason, .. } => match reason {
            RejectReason::QueueFull => pb::ErrorReason::QueueFull,
            RejectReason::AudioBudget => pb::ErrorReason::AudioBudget,
            RejectReason::DeviceBytes => pb::ErrorReason::DeviceBytes,
            RejectReason::NotReady => pb::ErrorReason::NotReady,
            RejectReason::Draining => pb::ErrorReason::Draining,
        },
        EngineError::Unavailable(_) => match state {
            ReadyState::Draining => pb::ErrorReason::Draining,
            ReadyState::Faulted(_) => pb::ErrorReason::GpuFault,
            ReadyState::Starting => pb::ErrorReason::NotReady,
            ReadyState::Ready => pb::ErrorReason::Unspecified,
        },
        EngineError::ExceedsVramBudget(_) => pb::ErrorReason::ExceedsVramBudget,
        EngineError::ModelNotServed(_) => pb::ErrorReason::ModelNotServed,
        EngineError::InvalidArgument(_)
        | EngineError::FailedPrecondition(_)
        | EngineError::DeadlineExceeded
        | EngineError::Cancelled
        | EngineError::Internal(_) => pb::ErrorReason::Unspecified,
    }
}

const fn retry_after(e: &EngineError) -> Option<Duration> {
    match e {
        EngineError::ResourceExhausted { retry_after, .. } => Some(*retry_after),
        _ => None,
    }
}

/// A status with explicit reason (for refusals the server decides itself, e.g. an unknown
/// required feature).
#[must_use]
pub(crate) fn status_with_reason(
    code: Code,
    message: &str,
    reason: pb::ErrorReason,
    retry: Option<Duration>,
) -> Status {
    let mut details = ErrorDetails::new();
    details.set_error_info(
        reason.as_str_name(),
        DOMAIN,
        HashMap::<String, String>::new(),
    );
    if retry.is_some() {
        details.set_retry_info(retry);
    }
    Status::with_error_details(code, message, details)
}

/// The status of a call that failed before it produced an event.
#[must_use]
pub(crate) fn to_status(e: &EngineError, state: &ReadyState) -> Status {
    status_with_reason(code(e), &e.to_string(), reason(e, state), retry_after(e))
}

/// The `JobError` event of a job that failed after `Accepted`.
#[must_use]
pub(crate) fn to_job_error(e: &EngineError, state: &ReadyState) -> pb::JobError {
    let code = match code(e) {
        Code::InvalidArgument => pb::ErrorCode::InvalidArgument,
        Code::DeadlineExceeded => pb::ErrorCode::DeadlineExceeded,
        Code::ResourceExhausted => pb::ErrorCode::ResourceExhausted,
        Code::FailedPrecondition => pb::ErrorCode::FailedPrecondition,
        Code::Unavailable => pb::ErrorCode::Unavailable,
        _ => pb::ErrorCode::Internal,
    };
    pb::JobError {
        code: code.into(),
        retryable: e.retryable(),
        message: e.to_string(),
        retry_after_ms: retry_after(e)
            .map_or(0, |d| u64::try_from(d.as_millis()).unwrap_or(u64::MAX)),
        reason: reason(e, state).into(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use ot_engine_core::UserMessage;

    /// A model no budget can hold is an answer no retry changes: no `RetryInfo`, not retryable,
    /// and not `RESOURCE_EXHAUSTED`, which the client's channel retries by itself.
    #[test]
    fn a_model_that_exceeds_the_vram_budget_is_a_precondition_without_retry() {
        let e = EngineError::ExceedsVramBudget("it needs 3167 MiB".into());
        let s = to_status(&e, &ReadyState::Ready);
        assert_eq!(s.code(), Code::FailedPrecondition);
        assert_eq!(
            s.get_details_error_info().unwrap().reason,
            "ERROR_REASON_EXCEEDS_VRAM_BUDGET"
        );
        assert!(s.get_details_retry_info().is_none());
        let je = to_job_error(&e, &ReadyState::Ready);
        assert!(!je.retryable);
        assert_eq!(je.retry_after_ms, 0);
        assert_eq!(je.code(), pb::ErrorCode::FailedPrecondition);
        assert_eq!(je.reason(), pb::ErrorReason::ExceedsVramBudget);
    }

    /// A model this engine does not serve: no retry serves it, installing it does. The reason
    /// lets the API fail the file with its configuration sentence instead of retrying for hours.
    #[test]
    fn a_model_that_is_not_served_is_a_precondition_with_its_reason() {
        let e = EngineError::ModelNotServed("Whisper model \"whisper-medium\"".into());
        let s = to_status(&e, &ReadyState::Ready);
        assert_eq!(s.code(), Code::FailedPrecondition);
        assert_eq!(
            s.get_details_error_info().unwrap().reason,
            "ERROR_REASON_MODEL_NOT_SERVED"
        );
        assert!(s.get_details_retry_info().is_none());
        let je = to_job_error(&e, &ReadyState::Ready);
        assert!(!je.retryable);
        assert_eq!(je.code(), pb::ErrorCode::FailedPrecondition);
        assert_eq!(je.reason(), pb::ErrorReason::ModelNotServed);
    }

    #[test]
    fn resource_exhausted_carries_reason_and_retry_info() {
        let e = EngineError::ResourceExhausted {
            reason: RejectReason::AudioBudget,
            retry_after: Duration::from_millis(1500),
        };
        let s = to_status(&e, &ReadyState::Ready);
        assert_eq!(s.code(), Code::ResourceExhausted);
        let info = s.get_details_error_info().unwrap();
        assert_eq!(info.reason, "ERROR_REASON_AUDIO_BUDGET");
        assert_eq!(info.domain, DOMAIN);
        assert_eq!(
            s.get_details_retry_info().unwrap().retry_delay,
            Some(Duration::from_millis(1500))
        );
        let je = to_job_error(&e, &ReadyState::Ready);
        assert_eq!(je.retry_after_ms, 1500);
        assert!(je.retryable);
        assert_eq!(je.code(), pb::ErrorCode::ResourceExhausted);
    }

    #[test]
    fn unavailable_reason_follows_the_engine_state() {
        let e = EngineError::Unavailable("x".into());
        assert_eq!(reason(&e, &ReadyState::Draining), pb::ErrorReason::Draining);
        assert_eq!(
            reason(&e, &ReadyState::Faulted("cuda".into())),
            pb::ErrorReason::GpuFault
        );
        assert_eq!(reason(&e, &ReadyState::Starting), pb::ErrorReason::NotReady);
        assert!(
            to_status(&e, &ReadyState::Draining)
                .get_details_retry_info()
                .is_none()
        );
    }

    #[test]
    fn every_error_maps_to_its_own_code() {
        let all = [
            EngineError::ResourceExhausted {
                reason: RejectReason::QueueFull,
                retry_after: Duration::ZERO,
            },
            EngineError::Unavailable(String::new()),
            EngineError::InvalidArgument(UserMessage(String::new())),
            EngineError::FailedPrecondition(String::new()),
            EngineError::DeadlineExceeded,
            EngineError::Cancelled,
            EngineError::Internal(String::new()),
        ];
        let codes: std::collections::HashSet<i32> = all.iter().map(|e| code(e) as i32).collect();
        assert_eq!(codes.len(), all.len());
    }
}
