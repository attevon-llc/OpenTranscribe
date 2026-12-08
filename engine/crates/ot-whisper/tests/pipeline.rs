//! The standalone window pipeline (LN-C2, plan section 5.7) on the host lane, with a model
//! whose every window decodes token 1 until its step limit, so each window's length says which
//! window it is.
//!
//! - Results come back in window order per job while windows of different lengths refill the
//!   lane, with a producer thread blocked by a full queue.
//! - The engine's admission runs the pipeline unchanged: L1-C's `ClassQueue` gives class
//!   priority and round-robin between fairness keys, and each window holds its job's `Permit`
//!   budget until its result is delivered.

use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::thread;
use std::time::Duration;

use ot_engine_core::admission::NoDeviceArena;
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_core::{
    Admission, AdmissionLimits, AudioSeconds, Class, ClassQueue, FairnessKey, JobId, JobSpec,
    PermitHold, QueueConfig, Readiness,
};
use ot_whisper::lane::host::{HostLane, RowStepper};
use ot_whisper::lane::{
    LaneConfig, LaneError, LaneRules, LaneShape, LaneWindow, OpenGate, WhisperLane,
};
use ot_whisper::pipeline::{
    AdmissionSource, Delivered, JobWindow, PushError, Transcriber, WindowQueue,
};
use ot_whisper::reference::search::{Arithmetic, LogitRules, Strategy, WindowSearch};
use ot_whisper::vocab::SpecialTokens;

type TestResult<T = ()> = Result<T, Box<dyn std::error::Error>>;

struct Ones;

impl RowStepper for Ones {
    type Window = ();

    fn encode(&mut self, _features: &[f32]) -> Result<(), LaneError> {
        Ok(())
    }

    fn step(
        &mut self,
        _: &(),
        _row: usize,
        _token: u32,
        _hist: &[i32],
    ) -> Result<Vec<f32>, LaneError> {
        let mut logits = vec![-10.0; 8];
        logits[1] = 0.0;
        Ok(logits)
    }
}

fn rules() -> TestResult<LogitRules> {
    Ok(LogitRules {
        special: SpecialTokens::new(2, 3, 4, 5, 8)?,
        suppress: Vec::new(),
        suppress_begin: Vec::new(),
        repetition_penalty: 1.0,
        no_repeat_ngram_size: 0,
        timestamps: None,
        arithmetic: Arithmetic::F32,
    })
}

/// Window `index` of `job`, decoding exactly `steps` tokens.
fn job_window<T>(job: u64, index: u32, last: bool, steps: u32, tag: T) -> TestResult<JobWindow<T>> {
    Ok(JobWindow {
        job,
        index,
        last,
        window: LaneWindow {
            input: Arc::<[f32]>::from(Vec::new()).into(),
            prompt: vec![3, 5],
            search: WindowSearch {
                rules: rules()?,
                strategy: Strategy::Beam {
                    width: 1,
                    patience: 1.0,
                },
                length_penalty: 1.0,
                max_new_tokens: Some(2 * steps - 2),
                max_initial_timestamp_index: 50,
                num_hypotheses: 1,
                detect_language: false,
            },
            align: None,
            capture: false,
            tag,
        },
    })
}

fn transcriber<S: AdmissionSource<T>, T>(
    groups: usize,
    source: S,
) -> TestResult<Transcriber<HostLane<Ones>, S, T>> {
    let shape = LaneShape {
        groups,
        width: 1,
        positions: 64,
        layers: 1,
        d_model: 1,
        capture_heads: 0,
        frames: 0,
        replay_rows: 0,
        patience: 1.0,
    };
    let rules = LaneRules::of(&rules()?);
    let config = LaneConfig {
        steps_per_check: 2,
        rules: rules.clone(),
    };
    let lane = WhisperLane::new(HostLane::new(Ones, shape, rules), config)?;
    Ok(Transcriber::new(lane, source))
}

fn length<T>(d: &Delivered<T>) -> usize {
    d.result
        .as_ref()
        .map_or(0, |r| r.hypotheses[0].tokens.len())
}

/// Window `i` of job `j` decodes `steps(j, i)` tokens: a job's even windows are long and its odd
/// ones short, so a later window often finishes before an earlier one.
fn steps(job: u64, index: u32) -> u32 {
    let job = u32::try_from(job).unwrap_or(0);
    if index.is_multiple_of(2) {
        12 + job
    } else {
        2 + job
    }
}

#[test]
fn results_come_back_in_window_order_per_job_while_a_full_queue_blocks_the_producer() -> TestResult
{
    let queue = Arc::new(WindowQueue::new(2));
    let blocked = Arc::new(AtomicUsize::new(0));
    let producer = {
        let (queue, blocked) = (Arc::clone(&queue), Arc::clone(&blocked));
        thread::spawn(move || -> Result<(), String> {
            for job in 0..3u64 {
                for index in 0..9u32 {
                    let mut w = job_window(job, index, index == 8, steps(job, index), ())
                        .map_err(|e| e.to_string())?;
                    loop {
                        match queue.push_timeout(w, Duration::from_millis(1)) {
                            Ok(()) => break,
                            Err(PushError::Full(back)) => {
                                blocked.fetch_add(1, Ordering::Relaxed);
                                w = *back;
                            }
                            Err(PushError::Closed(_)) => return Err("closed".into()),
                        }
                    }
                }
            }
            queue.close();
            Ok(())
        })
    };
    // The consumer starts only once the producer has met the full queue.
    for _ in 0..5000 {
        if blocked.load(Ordering::Relaxed) > 0 {
            break;
        }
        thread::sleep(Duration::from_millis(1));
    }
    assert!(
        blocked.load(Ordering::Relaxed) > 0,
        "the producer never met a full queue"
    );
    let mut pipeline = transcriber(3, Arc::clone(&queue))?;
    let mut got: Vec<(u64, u32, usize)> = Vec::new();
    pipeline.run(&mut OpenGate, Duration::from_millis(50), |d| {
        got.push((d.job, d.index, length(&d)))
    })?;
    producer.join().map_err(|_| "producer panicked")??;
    for job in 0..3u64 {
        let mine: Vec<(u32, usize)> = got
            .iter()
            .filter(|g| g.0 == job)
            .map(|g| (g.1, g.2))
            .collect();
        let want: Vec<(u32, usize)> = (0..9).map(|i| (i, steps(job, i) as usize)).collect();
        assert_eq!(mine, want, "job {job}");
    }
    assert!(pipeline.is_idle());
    Ok(())
}

#[test]
fn a_full_queue_refuses_a_push_until_a_window_is_taken() -> TestResult {
    let queue = WindowQueue::new(1);
    queue
        .push_timeout(job_window(0, 0, false, 2, ())?, Duration::ZERO)
        .map_err(|_| "first push")?;
    let second = job_window(0, 1, true, 2, ())?;
    let Err(PushError::Full(second)) = queue.push_timeout(second, Duration::from_millis(20)) else {
        return Err("a full queue took a window".into());
    };
    assert_eq!(queue.take(4).len(), 1);
    queue
        .push_timeout(*second, Duration::ZERO)
        .map_err(|_| "push after take")?;
    queue.close();
    let third = job_window(1, 0, true, 2, ())?;
    assert!(matches!(
        queue.push_timeout(third, Duration::ZERO),
        Err(PushError::Closed(_))
    ));
    Ok(())
}

/// The engine's source: one `ClassQueue`, the one ordering implementation (wave-1 plan 2.3).
struct Classed(ClassQueue<JobWindow<PermitHold>>);

impl AdmissionSource<PermitHold> for Classed {
    fn take(&self, max: usize) -> Vec<JobWindow<PermitHold>> {
        (0..max)
            .map_while(|_| self.0.try_pop_where(|_| true))
            .map(|q| q.item)
            .collect()
    }
    fn waiting(&self) -> usize {
        self.0.len()
    }
    fn is_closed(&self) -> bool {
        true
    }
    fn wait(&self, _timeout: Duration) {}
}

fn spec(class: Class, key: u8, seconds: f64) -> JobSpec {
    JobSpec {
        id: JobId(uuid::Uuid::from_u128(u128::from(key))),
        file_ref: uuid::Uuid::from_u128(u128::from(key)),
        class,
        fairness: FairnessKey([key; 16]),
        declared_duration: Some(AudioSeconds(seconds)),
        deadline: Duration::from_secs(3600),
        device_bytes: 0,
    }
}

#[test]
fn class_priority_and_fairness_order_admission_and_permits_hold_until_delivery() -> TestResult {
    let readiness = Readiness::new();
    readiness.set_ready();
    let limits = AdmissionLimits {
        max_audio_seconds_in_flight: 1000.0,
        unknown_duration_s: 30.0,
    };
    let admission = Admission::new(
        limits,
        readiness,
        Arc::new(NoDeviceArena),
        Arc::new(EngineMetrics::default()),
    );
    let queue = ClassQueue::new(&QueueConfig::new(64, 0.0));
    // Job A (bulk) queues six windows first, then job B (bulk, another owner) one, then job C
    // (interactive) one. All windows are equally long, so they finish in admission order.
    let jobs = [
        (1u64, Class::Bulk, b'a', 6u32),
        (2, Class::Bulk, b'b', 1),
        (3, Class::Interactive, b'c', 1),
    ];
    for (job, class, key, windows) in jobs {
        let spec = spec(class, key, 30.0 * f64::from(windows));
        let permit = admission.try_admit(&spec).map_err(|e| format!("{e:?}"))?;
        for index in 0..windows {
            let w = job_window(job, index, index + 1 == windows, 4, permit.defer_release())?;
            queue
                .try_push(class, spec.fairness, AudioSeconds(30.0), w)
                .map_err(|e| e.to_string())?;
        }
        permit.mark_completed();
        // The job's handle ends here; its windows keep the budget charged.
    }
    assert!(admission.snapshot().inflight_audio_s > 0.0);
    let mut pipeline = transcriber(2, Classed(queue))?;
    // Equal windows admitted together finish together: each round's deliveries are one batch.
    let mut rounds: Vec<Vec<(u64, u32)>> = Vec::new();
    for _ in 0..100 {
        if pipeline.is_idle() {
            break;
        }
        let delivered = pipeline.step(&mut OpenGate)?;
        if !delivered.is_empty() {
            // Dropping a delivered result releases its share of the job's budget.
            rounds.push(delivered.iter().map(|d| (d.job, d.index)).collect());
        }
    }
    // Interactive first; then bulk alternates between owners, so B does not wait behind A.
    assert_eq!(
        rounds[..2],
        [vec![(1, 0), (3, 0)], vec![(1, 1), (2, 0)]],
        "{rounds:?}"
    );
    let order: Vec<(u64, u32)> = rounds.concat();
    assert_eq!(order.len(), 8);
    assert_eq!(admission.snapshot().inflight_audio_s, 0.0);
    Ok(())
}
