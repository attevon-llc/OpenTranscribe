//! The feed from jobs into the runner's batcher: a job's windows enter the batcher's bounded
//! class queue as room frees, never more than it holds.
//!
//! A job submits every window at once (its word timing runs across them in order), and a long
//! file has more windows than a class queue holds (`max_queue_size`). Refusing it would refuse
//! every long file. So the windows wait in the job's backlog, and [`Feed::pump`] moves windows
//! into the batcher as it takes them. The submitter pumps once; the executor pumps after every
//! batch it takes, which is exactly when room appears. The batcher stays the one place where
//! classes and fairness decide what runs next.
//!
//! The batcher refuses per class, so the feed waits per class: each class has its own queue of
//! jobs, pumped on its own, and a full Bulk queue never holds back an Interactive job's windows.
//! Within a class the jobs take turns, one window each (the fairness rule `parakeet/rotation.rs` keeps for slices), so
//! one long file cannot fill the class queue while a shorter one waits behind it.

use std::collections::VecDeque;
use std::sync::{Arc, Mutex, MutexGuard, OnceLock, PoisonError};

use ot_engine_core::{AudioSeconds, Class};
use ot_engine_gpu::batcher::Submission;
use ot_engine_gpu::runner::{RunnerHandle, SubmitError};

use super::exec::{JobPlan, Kind, Work};

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

/// What one class's turn ended on.
enum Turn {
    /// Every waiting window of the class entered the batcher.
    Drained,
    /// The class queue is full; its windows wait for the next pump.
    Full,
    /// The runner has stopped.
    Closed,
}

/// Jobs whose windows have not all entered the batcher, per class, in turn order.
#[derive(Default)]
pub(crate) struct Feed {
    handle: OnceLock<RunnerHandle<Work, Kind>>,
    waiting: Mutex<[VecDeque<Arc<JobPlan>>; Class::ALL.len()]>,
}

impl std::fmt::Debug for Feed {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        let waiting: usize = lock(&self.waiting).iter().map(VecDeque::len).sum();
        f.debug_struct("Feed")
            .field("waiting", &waiting)
            .finish_non_exhaustive()
    }
}

impl Feed {
    /// Connects the feed to the runner it fills; later calls are ignored.
    pub(crate) fn attach(&self, handle: RunnerHandle<Work, Kind>) {
        let _ = self.handle.set(handle);
    }

    /// Queues `windows` (the job's next ones, in index order) in its class, and moves what fits
    /// into the batcher. An open job submits again as its plan grows; a job already waiting
    /// keeps its one place in the turn.
    pub(crate) fn submit(&self, job: &Arc<JobPlan>, windows: Vec<Work>) {
        lock(&job.backlog).extend(windows);
        {
            let mut waiting = lock(&self.waiting);
            let class = &mut waiting[job.class.index()];
            if !class.iter().any(|j| Arc::ptr_eq(j, job)) {
                class.push_back(Arc::clone(job));
            }
        }
        self.pump();
    }

    /// Moves waiting windows into the batcher, each class on its own until the batcher refuses
    /// one of it, the jobs of a class one window at a time in turn. A cancelled job's windows
    /// are dropped; when the runner has stopped, every waiting window is dropped, and each
    /// job's stream ends short (its caller reports the missing windows).
    pub(crate) fn pump(&self) {
        let Some(handle) = self.handle.get() else {
            return;
        };
        let mut waiting = lock(&self.waiting);
        for class in waiting.iter_mut() {
            if let Turn::Closed = pump_class(handle, class) {
                for job in waiting.iter_mut().flat_map(|c| c.drain(..)) {
                    lock(&job.backlog).clear();
                }
                return;
            }
        }
    }
}

/// Moves `jobs`' windows into the batcher, one window of each job in turn, until the class is
/// full or empty. A job keeps its place in the turn when the batcher refuses its window.
fn pump_class(handle: &RunnerHandle<Work, Kind>, jobs: &mut VecDeque<Arc<JobPlan>>) -> Turn {
    while let Some(job) = jobs.pop_front() {
        let mut backlog = lock(&job.backlog);
        if job.cancel.is_cancelled() {
            backlog.clear();
        }
        let Some(work) = backlog.pop_front() else {
            continue;
        };
        let cost = match &work {
            Work::Window { index, .. } => job.layout().window(*index).1,
            Work::Detect { .. } => 0.0,
        };
        let submission = Submission {
            class: job.class,
            fairness: job.fairness,
            cost: AudioSeconds(cost),
            key: Kind::Transcribe,
            item: work,
        };
        match handle.submit(submission) {
            Ok(()) => {
                let more = !backlog.is_empty();
                drop(backlog);
                if more {
                    jobs.push_back(job);
                }
            }
            Err(SubmitError::Busy(busy)) => {
                backlog.push_front(busy.item);
                drop(backlog);
                jobs.push_front(job);
                return Turn::Full;
            }
            Err(SubmitError::Closed(_)) => {
                backlog.clear();
                return Turn::Closed;
            }
        }
    }
    Turn::Drained
}

#[cfg(test)]
pub(super) mod tests {
    use std::sync::mpsc;
    use std::time::Duration;

    use ot_engine_core::FairnessKey;
    use ot_engine_gpu::batcher::{BatcherConfig, BatcherCore};
    use ot_engine_gpu::runner::ModelRunner;
    use ot_engine_gpu::{ClassCap, ModelId, SystemClock};
    use ot_whisper::lane::LaneRules;
    use ot_whisper::lid::language_search;
    use ot_whisper::reference::search::{Arithmetic, LogitRules};
    use ot_whisper::vocab::SpecialTokens;
    use tokio_util::sync::CancellationToken;

    use super::*;
    use crate::backend::{WindowStream, window_channel};
    use crate::types::LanguageScore;
    use crate::whisper::native::exec::WindowAudio;
    use crate::whisper::native::layout::Layout;
    use crate::whisper::native::text::Prompt;

    /// A runner whose executor never takes a batch until the test ends, so the batcher's class
    /// queues hold what the feed moved in.
    fn runner(max_queue_size: usize) -> (ModelRunner<Work, Kind>, mpsc::Sender<()>) {
        let (release, wait) = mpsc::channel::<()>();
        let config = BatcherConfig {
            preferred_batch_sizes: Vec::new(),
            max_batch: 8,
            max_queue_delay: Duration::ZERO,
            max_queue_size,
            live_open_max_batch: 1,
            backfill_min_share: 0.0,
        };
        let runner = ModelRunner::spawn_continuous(
            ModelId::new("whisper-large-v3-turbo"),
            BatcherCore::new(config, ClassCap::default()),
            Arc::default(),
            Arc::new(SystemClock),
            move |_driver| {
                let _ = wait.recv();
            },
        )
        .unwrap_or_else(|e| panic!("{e}"));
        (runner, release)
    }

    fn job(id: u64, class: Class, windows: usize) -> (Arc<JobPlan>, Vec<Work>) {
        let (job, work, _) = job_with_stream(id, class, windows);
        (job, work)
    }

    /// A job of `windows` one-second windows of no audio, its work, and the stream its results
    /// arrive on.
    pub(in crate::whisper::native) fn job_with_stream(
        id: u64,
        class: Class,
        windows: usize,
    ) -> (Arc<JobPlan>, Vec<Work>, WindowStream) {
        let (sink, stream) = window_channel(windows);
        let special = SpecialTokens::new(2, 3, 4, 5, 8).unwrap_or_else(|e| panic!("{e}"));
        let rules = LaneRules::of(&LogitRules {
            special,
            suppress: Vec::new(),
            suppress_begin: Vec::new(),
            repetition_penalty: 1.0,
            no_repeat_ngram_size: 0,
            timestamps: None,
            arithmetic: Arithmetic::F32,
        });
        let job = Arc::new(JobPlan {
            id,
            layout: Mutex::new(Layout::placed(vec![(0.0, 1.0); windows], 1.0)),
            prompt: Prompt {
                tokens: Vec::new(),
                start_sequence: Vec::new(),
            },
            search: language_search(&rules),
            alignatt: None,
            language: LanguageScore {
                code: "en".into(),
                probability: 1.0,
            },
            offset_ms: 0,
            hallucination_silence_s: None,
            normaliser: crate::descriptors::WordNormaliser::None,
            sink,
            cancel: CancellationToken::new(),
            class,
            fairness: FairnessKey::default(),
            backlog: Mutex::new(VecDeque::new()),
            source: None,
            _work: None,
        });
        let work = (0..windows)
            .map(|index| Work::Window {
                job: Arc::clone(&job),
                index: u32::try_from(index).unwrap_or(u32::MAX),
                audio: WindowAudio::Read(Vec::new()),
            })
            .collect();
        (job, work, stream)
    }

    /// The jobs and indices of the windows queued in the batcher, taken out of it.
    fn take_queued(handle: &RunnerHandle<Work, Kind>) -> Vec<(u64, u32)> {
        handle
            .cancel_where(|_| true)
            .into_iter()
            .filter_map(|w| match w {
                Work::Window { job, index, .. } => Some((job.id, index)),
                Work::Detect { .. } => None,
            })
            .collect()
    }

    #[test]
    fn a_full_bulk_class_does_not_hold_back_an_interactive_job() {
        let (runner, release) = runner(1);
        let feed = Feed::default();
        feed.attach(runner.handle());
        let (bulk, bulk_windows) = job(1, Class::Bulk, 3);
        feed.submit(&bulk, bulk_windows);
        let (interactive, interactive_windows) = job(2, Class::Interactive, 2);
        feed.submit(&interactive, interactive_windows);
        let mut queued = take_queued(&runner.handle());
        queued.sort_unstable();
        assert_eq!(queued, [(1, 0), (2, 0)]);
        drop(release);
        runner
            .shutdown(Duration::from_secs(5))
            .unwrap_or_else(|e| panic!("{e}"));
    }

    #[test]
    fn the_jobs_of_a_class_take_turns() {
        let (runner, release) = runner(2);
        let handle = runner.handle();
        let feed = Feed::default();
        feed.attach(runner.handle());
        let (long, long_windows) = job(1, Class::Bulk, 5);
        feed.submit(&long, long_windows);
        let (short, short_windows) = job(2, Class::Bulk, 2);
        feed.submit(&short, short_windows);
        assert_eq!(take_queued(&handle), [(1, 0), (1, 1)]);
        feed.pump();
        assert_eq!(take_queued(&handle), [(1, 2), (2, 0)]);
        feed.pump();
        assert_eq!(take_queued(&handle), [(1, 3), (2, 1)]);
        feed.pump();
        assert_eq!(take_queued(&handle), [(1, 4)]);
        drop(release);
        runner
            .shutdown(Duration::from_secs(5))
            .unwrap_or_else(|e| panic!("{e}"));
    }

    #[test]
    fn a_job_that_submits_again_while_waiting_keeps_one_turn() {
        let (runner, release) = runner(2);
        let handle = runner.handle();
        let feed = Feed::default();
        feed.attach(runner.handle());
        let (long, mut long_windows) = job(1, Class::Bulk, 5);
        let later = long_windows.split_off(3);
        feed.submit(&long, long_windows);
        let (short, short_windows) = job(2, Class::Bulk, 2);
        feed.submit(&short, short_windows);
        // The open job's plan grows while it waits for room.
        feed.submit(&long, later);
        assert_eq!(take_queued(&handle), [(1, 0), (1, 1)]);
        feed.pump();
        assert_eq!(take_queued(&handle), [(1, 2), (2, 0)]);
        feed.pump();
        assert_eq!(take_queued(&handle), [(1, 3), (2, 1)], "one window each");
        feed.pump();
        assert_eq!(take_queued(&handle), [(1, 4)]);
        drop(release);
        runner
            .shutdown(Duration::from_secs(5))
            .unwrap_or_else(|e| panic!("{e}"));
    }
}
