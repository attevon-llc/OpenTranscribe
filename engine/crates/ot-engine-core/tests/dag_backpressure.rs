//! The stage DAG: bounded edges block producers, stages overlap across jobs, errors and
//! cancellation end a job at the stage they reach.

use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Duration;

use ot_engine_core::admission::NoDeviceArena;
use ot_engine_core::dag::Pipeline;
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_core::{
    Admission, AdmissionLimits, AudioSeconds, Class, EngineError, FairnessKey, JobCtx, JobId,
    JobSpec, Permit, Readiness, Rejection, Stage, StageError, StageName,
};
use tokio::sync::Semaphore;
use tokio::time::Instant;
use tokio_util::sync::CancellationToken;

/// A stage that counts what it took, waits on an optional gate, then sleeps.
struct Probe {
    name: StageName,
    taken: Arc<AtomicUsize>,
    gate: Option<Arc<Semaphore>>,
    sleep: Duration,
    fail_on: Option<u32>,
}

impl Probe {
    fn new(name: StageName) -> Self {
        Self {
            name,
            taken: Arc::new(AtomicUsize::new(0)),
            gate: None,
            sleep: Duration::ZERO,
            fail_on: None,
        }
    }
}

impl Stage for Probe {
    type In = u32;
    type Out = u32;

    fn name(&self) -> StageName {
        self.name
    }

    async fn run(&self, _ctx: &JobCtx, input: u32) -> Result<u32, StageError> {
        self.taken.fetch_add(1, Ordering::SeqCst);
        if let Some(gate) = &self.gate {
            // A closed semaphore never happens here; if it did, the stage would just run.
            if let Ok(permit) = gate.acquire().await {
                permit.forget();
            }
        }
        if !self.sleep.is_zero() {
            tokio::time::sleep(self.sleep).await;
        }
        if self.fail_on == Some(input) {
            return Err(EngineError::Internal(format!("probe failed on {input}")));
        }
        Ok(input + 1)
    }
}

struct Env {
    adm: Admission,
    metrics: Arc<EngineMetrics>,
}

fn env() -> Env {
    let readiness = Readiness::new();
    readiness.set_ready();
    let metrics = Arc::new(EngineMetrics::default());
    let adm = Admission::new(
        AdmissionLimits {
            max_audio_seconds_in_flight: 1e12,
            unknown_duration_s: 1.0,
        },
        readiness,
        Arc::new(NoDeviceArena),
        Arc::clone(&metrics),
    );
    Env { adm, metrics }
}

fn ctx(env: &Env) -> Result<(JobCtx, Permit, CancellationToken), Rejection> {
    let spec = JobSpec {
        id: JobId(uuid::Uuid::new_v4()),
        file_ref: uuid::Uuid::new_v4(),
        class: Class::Bulk,
        fairness: FairnessKey::default(),
        declared_duration: Some(AudioSeconds(1.0)),
        deadline: Duration::from_secs(3600),
        device_bytes: 0,
    };
    let permit = env.adm.try_admit(&spec)?;
    let cancel = CancellationToken::new();
    let (ctx, _progress) = JobCtx::new(&spec, &permit, cancel.clone(), Instant::now());
    Ok((ctx, permit, cancel))
}

async fn settle() {
    for _ in 0..50 {
        tokio::task::yield_now().await;
    }
}

#[tokio::test(start_paused = true)]
async fn full_edge_blocks_its_producer() {
    let env = env();
    let first = Probe::new(StageName::Fetch);
    let taken = Arc::clone(&first.taken);
    let gate = Arc::new(Semaphore::new(0));
    let last = Probe {
        gate: Some(Arc::clone(&gate)),
        ..Probe::new(StageName::Diarization)
    };
    // head 2 -> fetch (1 worker) -> edge 2 -> decode (1 worker) -> edge 2 -> diarization
    // (1 worker, paused) -> edge 2 -> result.
    let pipeline = Arc::new(
        Pipeline::<u32, u32>::builder(Arc::clone(&env.metrics), first, 1, 2)
            .then(Probe::new(StageName::Decode), 1, 2)
            .then(last, 1, 2)
            .finish(2),
    );
    let submitted = Arc::new(AtomicUsize::new(0));
    let producer = tokio::spawn({
        let pipeline = Arc::clone(&pipeline);
        let submitted = Arc::clone(&submitted);
        let jobs: Vec<_> = (0..100).map(|_| ctx(&env).unwrap()).collect();
        async move {
            let mut replies = Vec::new();
            for (i, (ctx, permit, _)) in jobs.into_iter().enumerate() {
                replies.push((
                    pipeline.submit(ctx, u32::try_from(i).unwrap()).await,
                    permit,
                ));
                submitted.fetch_add(1, Ordering::SeqCst);
            }
            replies
        }
    });
    settle().await;
    tokio::time::advance(Duration::from_secs(5)).await;
    settle().await;
    // Edges before the paused stage: fetch->decode 2, decode->diarization 2; workers: fetch 1,
    // decode 1, diarization 1 (holding one). Fetch can have taken at most those plus itself.
    let bound = 2 + 2 + 1 + 1 + 1;
    let first_taken = taken.load(Ordering::SeqCst);
    assert!(first_taken <= bound, "fetch took {first_taken} > {bound}");
    // The producer is blocked at the head: it submitted at most what fits plus the head edge.
    let in_flight = submitted.load(Ordering::SeqCst);
    assert!(in_flight <= bound + 2, "submitted {in_flight}");
    tokio::time::advance(Duration::from_secs(5)).await;
    settle().await;
    assert_eq!(
        taken.load(Ordering::SeqCst),
        first_taken,
        "no growth while blocked"
    );
    // Release the paused stage: everything drains and every job gets its reply.
    gate.add_permits(1000);
    let replies = producer.await.unwrap();
    for (i, (rx, _permit)) in replies.into_iter().enumerate() {
        assert_eq!(
            rx.unwrap().await.unwrap().unwrap(),
            u32::try_from(i).unwrap() + 3
        );
    }
    // The blocked time is added when each wait ends.
    let text = env.metrics.render().unwrap();
    let blocked = text
        .lines()
        .find(|l| l.starts_with("ot_engine_edge_blocked_seconds_total{edge=\"queue_fetch\"}"))
        .and_then(|l| l.rsplit_once(' '))
        .map(|(_, v)| v.parse::<f64>().unwrap())
        .unwrap();
    assert!(
        blocked >= 10.0,
        "the producer's 10 s wait is counted: {blocked}"
    );
}

#[tokio::test(start_paused = true)]
async fn stages_of_different_jobs_overlap() {
    let env = env();
    let a = Probe {
        sleep: Duration::from_secs(1),
        ..Probe::new(StageName::Decode)
    };
    let b = Probe {
        sleep: Duration::from_secs(1),
        ..Probe::new(StageName::Diarization)
    };
    let pipeline = Pipeline::<u32, u32>::builder(Arc::clone(&env.metrics), a, 1, 4)
        .then(b, 1, 4)
        .finish(4);
    let start = Instant::now();
    let mut held = Vec::new();
    for i in 0..4 {
        let (ctx, permit, _) = ctx(&env).unwrap();
        held.push((pipeline.submit(ctx, i).await.unwrap(), permit));
    }
    for (rx, _p) in held {
        rx.await.unwrap().unwrap();
    }
    // Serial would be 8 s; pipelined is 4 x 1 s in stage a plus the last 1 s in stage b.
    assert_eq!(start.elapsed(), Duration::from_secs(5));
}

#[tokio::test(start_paused = true)]
async fn a_failing_stage_ends_the_job_with_its_error_and_records_timings() {
    let env = env();
    let later = Probe::new(StageName::Diarization);
    let later_taken = Arc::clone(&later.taken);
    let failing = Probe {
        fail_on: Some(7),
        sleep: Duration::from_millis(250),
        ..Probe::new(StageName::Decode)
    };
    let pipeline = Pipeline::<u32, u32>::builder(Arc::clone(&env.metrics), failing, 1, 1)
        .then(later, 1, 1)
        .finish(1);
    let (ctx, _permit, _) = ctx(&env).unwrap();
    let meter = Arc::clone(&ctx.meter);
    let r = pipeline.submit(ctx, 7).await.unwrap().await.unwrap();
    assert!(matches!(r, Err(EngineError::Internal(_))));
    assert_eq!(later_taken.load(Ordering::SeqCst), 0);
    let timings = meter.snapshot();
    assert_eq!(timings.seconds, vec![(StageName::Decode, 0.25)]);
    pipeline.shutdown().await;
}

/// A stage running two engine stages at once, which records each part itself.
struct BothAtOnce;

impl Stage for BothAtOnce {
    type In = u32;
    type Out = u32;

    fn name(&self) -> StageName {
        StageName::Asr
    }

    fn timed(&self) -> bool {
        false
    }

    async fn run(&self, ctx: &JobCtx, input: u32) -> Result<u32, StageError> {
        tokio::time::sleep(Duration::from_millis(500)).await;
        ctx.meter.add_stage(StageName::Asr, 0.5);
        ctx.meter.add_stage(StageName::Diarization, 0.25);
        Ok(input)
    }
}

#[tokio::test(start_paused = true)]
async fn a_stage_that_times_itself_records_only_its_parts() {
    let env = env();
    let pipeline = Pipeline::<u32, u32>::builder(Arc::clone(&env.metrics), BothAtOnce, 1, 1)
        .then(Probe::new(StageName::Assemble), 1, 1)
        .finish(1);
    let (ctx, _permit, _) = ctx(&env).unwrap();
    let meter = Arc::clone(&ctx.meter);
    pipeline
        .submit(ctx, 1)
        .await
        .unwrap()
        .await
        .unwrap()
        .unwrap();
    assert_eq!(
        meter.snapshot().seconds,
        vec![
            (StageName::Asr, 0.5),
            (StageName::Diarization, 0.25),
            (StageName::Assemble, 0.0)
        ]
    );
    pipeline.shutdown().await;
}

#[tokio::test(start_paused = true)]
async fn a_cancelled_job_stops_at_the_running_stage() {
    let env = env();
    let slow = Probe {
        sleep: Duration::from_secs(60),
        ..Probe::new(StageName::Decode)
    };
    let later = Probe::new(StageName::Diarization);
    let later_taken = Arc::clone(&later.taken);
    let pipeline = Pipeline::<u32, u32>::builder(Arc::clone(&env.metrics), slow, 1, 1)
        .then(later, 1, 1)
        .finish(1);
    let (ctx, _permit, cancel) = ctx(&env).unwrap();
    let rx = pipeline.submit(ctx, 1).await.unwrap();
    settle().await;
    cancel.cancel();
    assert!(matches!(rx.await.unwrap(), Err(EngineError::Cancelled)));
    assert_eq!(later_taken.load(Ordering::SeqCst), 0);
}
