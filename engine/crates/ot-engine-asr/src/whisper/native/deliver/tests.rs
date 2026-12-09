use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc::sync_channel;
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant};

use ot_engine_core::Class;
use ot_whisper::lane::LaneError;
use ot_whisper::pipeline::Delivered;

use super::{BACKLOG, Build, Deliverer, Handed, channel};
use crate::backend::{WindowOutcome, WindowStream};
use crate::calibration::finish_segments;
use crate::error::AsrError;
use crate::types::{WindowResult, WindowStats};
use crate::whisper::native::exec::{JobPlan, OnFault, Tag};
use crate::whisper::native::feed::tests::job_with_stream;

/// Rows of the largest alignment matrix: `<|notimestamps|>` and the decoder's 448 positions.
const MAX_ALIGNMENT_ROWS: usize = 449;

/// The longest a test waits for one outcome.
const WAIT: Duration = Duration::from_secs(10);

/// Builds an empty result for every window but `panic_at`, where it panics; records the windows
/// it builds and the jobs it is told to forget.
#[derive(Default)]
struct Fake {
    panic_at: u32,
    built: Arc<Mutex<Vec<(u64, u32)>>>,
    forgotten: Arc<Mutex<Vec<u64>>>,
}

impl Build for Fake {
    fn result(&mut self, job: &Arc<JobPlan>, d: Delivered<Tag>) -> Result<WindowResult, AsrError> {
        self.built
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .push((job.id, d.index));
        assert!(d.index != self.panic_at, "a result builder that panics");
        Ok(WindowResult {
            index: d.index,
            segments: finish_segments(Vec::new(), 0, 1.0)?,
            language: None,
            mean_token_confidence: 0.0,
            stats: WindowStats::default(),
            alignatt: None,
        })
    }

    fn forget(&mut self, job: u64) {
        self.forgotten
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .push(job);
    }
}

fn faults() -> (Arc<AtomicUsize>, OnFault) {
    let count = Arc::new(AtomicUsize::new(0));
    let seen = Arc::clone(&count);
    let on_fault: OnFault = Arc::new(move |_| {
        seen.fetch_add(1, Ordering::SeqCst);
    });
    (count, on_fault)
}

/// Every window of `job`, finished, in order.
fn finished(job: &Arc<JobPlan>) -> Vec<Delivered<Tag>> {
    (0..=job.last_index())
        .map(|index| Delivered {
            job: job.id,
            index,
            tag: Tag {
                job: Arc::clone(job),
                index,
                admitted: Instant::now(),
                queued: Duration::ZERO,
                h2d_bytes: 0,
            },
            result: Err(LaneError::StepBound(0)),
            alignment: None,
            capture: None,
        })
        .collect()
}

/// The next `n` outcomes of `stream`, each as its index and whether it succeeded.
fn outcomes(stream: &mut WindowStream, n: usize) -> Vec<(u32, Result<(), String>)> {
    let deadline = Instant::now() + WAIT;
    (0..n)
        .map(|_| {
            let outcome: WindowOutcome = stream
                .blocking_recv_until(deadline)
                .unwrap_or_else(|e| panic!("{e}"))
                .unwrap_or_else(|| panic!("the stream ended early"));
            match outcome {
                Ok(r) => (r.index, Ok(())),
                Err(f) => (f.index, Err(f.error.to_string())),
            }
        })
        .collect()
}

#[test]
fn a_panic_while_one_result_is_built_fails_that_window_only() {
    let (fault_count, on_fault) = faults();
    let forgotten = Arc::new(Mutex::new(Vec::new()));
    let fake = Fake {
        panic_at: 1,
        forgotten: Arc::clone(&forgotten),
        ..Fake::default()
    };
    let mut deliverer = Deliverer::start(fake, on_fault).unwrap_or_else(|e| panic!("{e}"));
    let (first, _, mut first_stream) = job_with_stream(1, Class::Bulk, 3);
    deliverer
        .send(finished(&first))
        .unwrap_or_else(|e| panic!("{e:?}"));
    let got = outcomes(&mut first_stream, 3);
    assert_eq!(got[0], (0, Ok(())));
    assert_eq!(got[1].0, 1);
    assert!(
        got[1].1.as_ref().is_err_and(|e| e.contains("panicked")),
        "{got:?}"
    );
    assert_eq!(got[2], (2, Ok(())), "the job's later windows still arrive");
    // The thread outlived the panic: another job's windows are still delivered.
    let (second, _, mut second_stream) = job_with_stream(2, Class::Bulk, 1);
    deliverer
        .send(finished(&second))
        .unwrap_or_else(|e| panic!("{e:?}"));
    assert_eq!(outcomes(&mut second_stream, 1), [(0, Ok(()))]);
    drop(deliverer);
    assert_eq!(
        fault_count.load(Ordering::SeqCst),
        0,
        "no fault for one window"
    );
    let forgotten = forgotten.lock().unwrap_or_else(PoisonError::into_inner);
    assert_eq!(
        *forgotten,
        [1, 1, 2],
        "the panicked job's timeline is dropped, then each job's at its last window"
    );
}

#[test]
fn a_delivery_thread_found_gone_trips_on_fault_once_and_fails_the_windows() {
    let (fault_count, on_fault) = faults();
    let (tx, rx) = sync_channel(1);
    drop(rx);
    let mut deliverer = Deliverer {
        tx: Some(tx),
        thread: None,
        on_fault,
        stopped: None,
    };
    let (first, _, mut first_stream) = job_with_stream(1, Class::Bulk, 2);
    assert!(
        deliverer.send(finished(&first)).is_err(),
        "the executor is told"
    );
    assert_eq!(fault_count.load(Ordering::SeqCst), 1);
    let got = outcomes(&mut first_stream, 2);
    assert!(
        got.iter()
            .zip(0..)
            .all(|((index, outcome), want)| *index == want && outcome.is_err()),
        "{got:?}"
    );
    let (second, _, mut second_stream) = job_with_stream(2, Class::Bulk, 1);
    assert!(
        deliverer.send(finished(&second)).is_ok(),
        "only the first send reports it"
    );
    assert_eq!(
        fault_count.load(Ordering::SeqCst),
        1,
        "on_fault is told once"
    );
    let got = outcomes(&mut second_stream, 1);
    assert!(got[0].0 == 0 && got[0].1.is_err(), "{got:?}");
}

#[test]
fn a_cancelled_or_ended_job_is_not_built_and_its_timeline_is_dropped() {
    let (_, on_fault) = faults();
    let fake = Fake {
        panic_at: u32::MAX,
        ..Fake::default()
    };
    let (built, forgotten) = (Arc::clone(&fake.built), Arc::clone(&fake.forgotten));
    let mut deliverer = Deliverer::start(fake, on_fault).unwrap_or_else(|e| panic!("{e}"));
    let (job, _, mut stream) = job_with_stream(7, Class::Bulk, 5);
    let mut windows = finished(&job).into_iter();
    deliverer
        .send(windows.by_ref().take(2).collect())
        .unwrap_or_else(|e| panic!("{e:?}"));
    assert_eq!(outcomes(&mut stream, 2).len(), 2);
    job.cancel.cancel();
    deliverer
        .send(windows.by_ref().take(1).collect())
        .unwrap_or_else(|e| panic!("{e:?}"));
    // A job that ended with nothing left in flight: only the end reaches the thread.
    let (quiet, _, _quiet_stream) = job_with_stream(8, Class::Bulk, 5);
    deliverer
        .send(finished(&quiet).into_iter().take(1).collect())
        .unwrap_or_else(|e| panic!("{e:?}"));
    deliverer.end(vec![8]).unwrap_or_else(|e| panic!("{e:?}"));
    drop(deliverer);
    let built = built.lock().unwrap_or_else(PoisonError::into_inner);
    assert_eq!(
        *built,
        [(7, 0), (7, 1), (8, 0)],
        "a cancelled job's window is not built"
    );
    let forgotten = forgotten.lock().unwrap_or_else(PoisonError::into_inner);
    assert_eq!(*forgotten, [7, 8], "both jobs' timelines are dropped");
}

#[test]
fn the_backlog_is_bounded_in_windows_and_in_alignment_bytes() {
    let (tx, _rx) = channel();
    for _ in 0..BACKLOG {
        assert!(tx.try_send(Handed::Ended(Vec::new())).is_ok());
    }
    assert!(
        tx.try_send(Handed::Ended(Vec::new())).is_err(),
        "the channel refuses past {BACKLOG}"
    );
    let largest_alignment = MAX_ALIGNMENT_ROWS * ot_whisper::mel::FRAMES / 2 * 4;
    assert!(
        BACKLOG * largest_alignment < 200 << 20,
        "a full backlog holds {} MB of alignments",
        (BACKLOG * largest_alignment) >> 20
    );
}
