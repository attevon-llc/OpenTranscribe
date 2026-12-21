//! The wait for a queued language detection's answer.
//!
//! A detection waits in the batcher until the decode lane has room, and on the CPU one lane step
//! (a batch of windows encoded, decoded and aligned) can take minutes on a loaded host. A
//! wall-clock cap on that wait (300 s until 2026-12-21) failed files that were only queued behind
//! slow work. The wait is now bounded as [`crate::backend::LanguageIdentifier::detect`] says: by
//! the job's deadline, and it ends as soon as the job is cancelled. A device that stops answering
//! is the device thread's watchdog's to catch (`resident`, "The watchdog"), which trips the fault
//! latch; a detection that is dropped unanswered (the runner stopped) ends the wait at once.

use std::sync::mpsc::{Receiver, RecvTimeoutError};
use std::time::Duration;

use ot_engine_core::JobCtx;

use crate::error::AsrError;
use crate::types::LanguageScore;

/// How often the wait looks at the job's cancellation, at most.
const LOOK: Duration = Duration::from_millis(250);

/// The detection's answer, waited for until the job's deadline or its cancellation.
///
/// # Errors
///
/// The detection's own error; [`AsrError::Cancelled`] once the job is cancelled;
/// [`AsrError::Backend`] at the deadline, or when the detection was dropped unanswered.
pub(super) fn wait(
    answer: &Receiver<Result<LanguageScore, AsrError>>,
    ctx: &JobCtx,
) -> Result<LanguageScore, AsrError> {
    loop {
        let left = ctx
            .deadline
            .saturating_duration_since(tokio::time::Instant::now());
        if left.is_zero() {
            return Err(AsrError::Backend(
                "the language detection did not answer by the job's deadline".into(),
            ));
        }
        match answer.recv_timeout(left.min(LOOK)) {
            Ok(answer) => return answer,
            Err(RecvTimeoutError::Disconnected) => {
                return Err(AsrError::Backend(
                    "the language detection was dropped unanswered".into(),
                ));
            }
            Err(RecvTimeoutError::Timeout) if ctx.cancel.is_cancelled() => {
                return Err(AsrError::Cancelled);
            }
            Err(RecvTimeoutError::Timeout) => {}
        }
    }
}

#[cfg(test)]
mod tests {
    use std::sync::mpsc;
    use std::time::{Duration, Instant};

    use ot_engine_core::{Class, FairnessKey};
    use tokio_util::sync::CancellationToken;

    use super::*;
    use crate::testing::job_ctx_until;

    fn ctx(cancel: &CancellationToken, deadline: Duration) -> JobCtx {
        let (ctx, _permit) = job_ctx_until(
            1,
            Class::Bulk,
            FairnessKey::default(),
            cancel.clone(),
            deadline,
        )
        .unwrap();
        ctx
    }

    fn english() -> LanguageScore {
        LanguageScore {
            code: "en".into(),
            probability: 0.9,
        }
    }

    #[test]
    fn an_answer_that_comes_late_but_before_the_deadline_is_taken() {
        let cancel = CancellationToken::new();
        let ctx = ctx(&cancel, Duration::from_secs(30));
        let (reply, answer) = mpsc::sync_channel(1);
        let sender = std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(1200));
            reply.send(Ok(english())).unwrap();
        });
        assert_eq!(wait(&answer, &ctx).unwrap().code, "en");
        sender.join().unwrap();
    }

    #[test]
    fn a_cancelled_job_stops_waiting_at_once() {
        let cancel = CancellationToken::new();
        let ctx = ctx(&cancel, Duration::from_secs(30));
        // The reply stays open: the detection is still queued behind other work.
        let (_reply, answer) = mpsc::sync_channel::<Result<LanguageScore, AsrError>>(1);
        let trigger = cancel.clone();
        let canceller = std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(100));
            trigger.cancel();
        });
        let started = Instant::now();
        assert!(matches!(wait(&answer, &ctx), Err(AsrError::Cancelled)));
        assert!(started.elapsed() < Duration::from_secs(5));
        canceller.join().unwrap();
    }

    #[test]
    fn the_job_deadline_bounds_the_wait() {
        let cancel = CancellationToken::new();
        let ctx = ctx(&cancel, Duration::from_millis(300));
        let (_reply, answer) = mpsc::sync_channel::<Result<LanguageScore, AsrError>>(1);
        let started = Instant::now();
        assert!(matches!(wait(&answer, &ctx), Err(AsrError::Backend(_))));
        assert!(started.elapsed() < Duration::from_secs(5));
    }

    #[test]
    fn a_dropped_detection_ends_the_wait() {
        let cancel = CancellationToken::new();
        let ctx = ctx(&cancel, Duration::from_secs(30));
        let (reply, answer) = mpsc::sync_channel::<Result<LanguageScore, AsrError>>(1);
        drop(reply);
        let started = Instant::now();
        assert!(matches!(wait(&answer, &ctx), Err(AsrError::Backend(_))));
        assert!(started.elapsed() < Duration::from_secs(5));
    }
}
