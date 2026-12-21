//! Native Whisper as a model of the card's registry (plan
//! `v080_whisper_loader_and_batch_invariance` section 6.6), on the CPU: the synthetic Whisper on
//! the host lane, a fake card (`FakeProbe`), a manual or system clock, and a second model as a
//! diarization stand-in, as `ot-whisper/tests/residency.rs` models it.
//!
//! - a lazy model is absent until its first window, loads once for two concurrent jobs, and its
//!   lease is the whole resident footprint;
//! - it is evicted when idle and another model needs the room, never while work is queued or in
//!   flight, after the backfill models, and it reloads for the next job;
//! - a failed load leaves no lease and fails only its windows; a load that never finds room
//!   fails them `NoRoom`;
//! - jobs and evictions churning from two threads never deadlock; `submit` never blocks the
//!   async runtime while the model loads; the class priority of the batcher survives the
//!   device thread.
//!
//! Every test runs under [`bounded`]: a hang fails it instead of stalling the suite.

#![cfg(feature = "native")]

mod native_support;

use std::any::Any;
use std::path::Path;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::mpsc::RecvTimeoutError;
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant};

use native_support::{Res, audio, batcher, collect, descriptor, model, run, submit, windows};
use ot_engine_asr::whisper::native::{
    Budget, DeviceProbe, LaneSizes, NativeConfig, NativeDevice, NativeResidence, NativeWhisper,
    OnFault, WHISPER_GROUP, slot_lease,
};
use ot_engine_asr::{AsrError, WindowResult};
use ot_engine_core::Class;
use ot_engine_gpu::fake::{FakeProbe, ManualClock};
use ot_engine_gpu::governor::LeaseKind;
use ot_engine_gpu::{
    Clock, EvictingGovernor, Governor, Lease, LoadError, LoadedModel, ModelId, ModelLoader,
    ModelRegistry, ModelSpec, ModelState, RegistryError, RegistrySettings, Residency, SystemClock,
    VramBudget,
};
use ot_whisper::lane::LaneShape;
use ot_whisper::mel::device::HOST_FEATURES_BATCH;
use ot_whisper::residency::resident_bytes;
use ot_whisper::weights::ModelWeights;

const MIB: u64 = 1024 * 1024;
const WHISPER: &str = "whisper-large-v3-turbo";
/// The stand-in's weights.
const STAND_IN_MIB: u64 = 64;
/// The longest any test may take.
const LIMIT: Duration = Duration::from_secs(600);
const POLL: Duration = Duration::from_millis(2);

/// Runs `body` on its own thread and fails if it does not finish within [`LIMIT`].
fn bounded(body: impl FnOnce() -> Res + Send + 'static) -> Res {
    let (done, finished) = std::sync::mpsc::sync_channel(1);
    std::thread::spawn(move || {
        let _ = done.send(body().map_err(|e| e.to_string()));
    });
    match finished.recv_timeout(LIMIT) {
        Ok(result) => result.map_err(Into::into),
        Err(RecvTimeoutError::Timeout) => {
            Err(format!("the test did not finish within {LIMIT:?}: a hang").into())
        }
        Err(RecvTimeoutError::Disconnected) => {
            Err("the test panicked (its message is above)".into())
        }
    }
}

struct Instance;

impl LoadedModel for Instance {
    fn as_any(&self) -> &dyn Any {
        self
    }
}

/// A second model on the card that only takes memory.
struct StandIn {
    mib: u64,
}

impl ModelLoader for StandIn {
    fn weights_bytes(&self) -> u64 {
        self.mib * MIB
    }
    fn workspace_bytes(&self, _class: u32) -> u64 {
        0
    }
    fn load(&self, _weights: &Lease) -> Result<Arc<dyn LoadedModel>, LoadError> {
        Ok(Arc::new(Instance))
    }
    fn unload(&self, _model: Arc<dyn LoadedModel>) {}
}

/// The lane geometry every test uses: `groups` windows of two rows.
fn sizes(groups: usize) -> LaneSizes {
    LaneSizes {
        groups,
        width: 2,
        steps_per_check: 8,
        decode_capture: false,
    }
}

/// What the registry must lease for the model resident: its weights, both lanes and a log-mel
/// batch, computed from the shapes the backend builds (section 6.4).
fn resident(dir: &Path, groups: usize) -> Res<u64> {
    let weights = ModelWeights::open(dir)?;
    let m = weights.manifest();
    let decode = LaneShape::of_model(&m.dims, groups, 2).aligning(m.alignment_heads.len());
    let detect = LaneShape::of_model(&m.dims, 1, 1);
    Ok(resident_bytes(
        &m.dims,
        (&decode, &detect),
        false,
        HOST_FEATURES_BATCH,
    )?)
}

/// A card, its registry and native Whisper registered on it.
struct World {
    dir: tempfile::TempDir,
    gov: Arc<EvictingGovernor>,
    reg: ModelRegistry,
    probe: DeviceProbe,
    faults: Arc<AtomicUsize>,
    whisper: Arc<NativeWhisper>,
}

/// How a world is built.
struct Plan {
    /// Room beyond Whisper's resident footprint, MiB (rounded up).
    spare_mib: u64,
    clock: Arc<dyn Clock>,
    load_wait: Duration,
    groups: usize,
}

impl Plan {
    fn new(spare_mib: u64) -> Self {
        Self {
            spare_mib,
            clock: Arc::new(ManualClock::default()),
            load_wait: Duration::from_secs(30),
            groups: 3,
        }
    }
}

impl World {
    /// Lazy Whisper serving `interactive`, with a probe that may hold its first build.
    fn new(plan: Plan, probe: DeviceProbe) -> Res<Self> {
        let dir = model()?;
        let resident_mib = resident(dir.path(), plan.groups)?.div_ceil(MIB);
        let budget = VramBudget {
            vram_budget_mb: resident_mib + plan.spare_mib,
            headroom_mb: 0,
            reserved_external_mb: 0,
            pcm_arena_mb: 0,
        };
        let card = Arc::new(FakeProbe::new(1 << 40, 1 << 40));
        let gov = Arc::new(EvictingGovernor::new(budget, card)?);
        let settings = RegistrySettings {
            min_residency: Duration::ZERO,
            load_wait: plan.load_wait,
            load_order: Vec::new(),
        };
        let reg = ModelRegistry::new(Arc::clone(&gov), plan.clock, settings);
        let faults = Arc::new(AtomicUsize::new(0));
        let seen = Arc::clone(&faults);
        let on_fault: OnFault = Arc::new(move |_| {
            seen.fetch_add(1, Ordering::SeqCst);
        });
        let config = NativeConfig {
            dir: dir.path().to_path_buf(),
            device: NativeDevice::Host,
            sizes: sizes(plan.groups),
            batcher: batcher(256),
            budget: Budget::default(),
            residence: NativeResidence::Registry {
                registry: reg.clone(),
                residency: Residency::Lazy,
                class: Class::Interactive,
            },
        };
        let whisper = NativeWhisper::start_probed(descriptor()?, &config, on_fault, probe.clone())?;
        Ok(Self {
            dir,
            gov,
            reg,
            probe,
            faults,
            whisper: Arc::new(whisper),
        })
    }

    fn stand_in(&self, name: &str, class: Class, mib: u64) -> Res {
        let spec = ModelSpec {
            id: ModelId::new(name),
            residency: Residency::Lazy,
            loader: Arc::new(StandIn { mib }),
        };
        Ok(self.reg.register_as(spec, class)?)
    }

    fn state(&self, name: &str) -> Option<ModelState> {
        self.reg.state(&ModelId::new(name))
    }

    /// Bytes of weights leases the governor holds for `name`.
    fn leased(&self, name: &str) -> u64 {
        self.gov
            .snapshot()
            .leases
            .iter()
            .filter(|l| l.model.as_str() == name && l.kind == LeaseKind::Weights)
            .map(|l| l.bytes)
            .sum()
    }

    /// Shuts the backend down and checks no fault was reported.
    fn finish(self) -> Res {
        self.whisper.shutdown(Duration::from_secs(60))?;
        assert_eq!(self.faults.load(Ordering::SeqCst), 0, "no device fault");
        Ok(())
    }
}

/// A job's results on a backend loaded once outside any registry.
fn solo(dir: &Path, spec: &[ot_engine_asr::WindowSpec]) -> Res<Vec<WindowResult>> {
    let config = NativeConfig {
        dir: dir.to_path_buf(),
        device: NativeDevice::Host,
        sizes: sizes(3),
        batcher: batcher(256),
        budget: Budget::default(),
        residence: NativeResidence::Fixed,
    };
    let whisper = NativeWhisper::start(descriptor()?, &config, Arc::new(|_| {}))?;
    let (pcm, _) = audio()?;
    let out = run(&whisper, &pcm, spec.to_vec())?;
    whisper.shutdown(Duration::from_secs(60))?;
    Ok(out)
}

fn segments(r: &[WindowResult]) -> Vec<ot_engine_asr::CheckedSegments> {
    r.iter().map(|w| w.segments.clone()).collect()
}

#[test]
fn a_lazy_model_loads_once_for_two_jobs_and_leases_its_whole_footprint() -> Res {
    bounded(|| {
        let w = World::new(Plan::new(1024), DeviceProbe::default())?;
        let (pcm, chunks) = audio()?;
        let (a, b) = (windows(&chunks, 1), windows(&chunks, 2));
        let (want_a, want_b) = (solo(w.dir.path(), &a)?, solo(w.dir.path(), &b)?);
        assert_eq!(w.state(WHISPER), Some(ModelState::Absent));
        assert_eq!((w.probe.builds(), w.leased(WHISPER)), (0, 0));
        let (ra, rb) = std::thread::scope(|s| {
            let ja = s.spawn(|| run(&w.whisper, &pcm, a).map_err(|e| e.to_string()));
            let jb = s.spawn(|| run(&w.whisper, &pcm, b).map_err(|e| e.to_string()));
            (ja.join(), jb.join())
        });
        let (Ok(Ok(ra)), Ok(Ok(rb))) = (ra, rb) else {
            return Err("a concurrent job failed".into());
        };
        assert_eq!(segments(&ra), segments(&want_a));
        assert_eq!(segments(&rb), segments(&want_b));
        assert_eq!(w.probe.builds(), 1, "one load for both jobs");
        assert_eq!(w.state(WHISPER), Some(ModelState::Ready));
        assert_eq!(w.leased(WHISPER), resident(w.dir.path(), 3)?);
        // The sizing config check reads from the export alone is the one the registry leased.
        let sized = slot_lease(w.dir.path(), sizes(3), false)?;
        assert_eq!(w.leased(WHISPER), sized.largest);
        assert!(sized.smallest < sized.largest && sized.weights < sized.smallest);
        w.finish()
    })
}

#[test]
fn an_idle_model_is_evicted_for_another_and_reloads_for_the_next_job() -> Res {
    bounded(|| {
        let w = World::new(Plan::new(STAND_IN_MIB - 1), DeviceProbe::default())?;
        w.stand_in("diar", Class::Bulk, STAND_IN_MIB)?;
        let (pcm, chunks) = audio()?;
        let job = windows(&chunks, 1);
        let want = solo(w.dir.path(), &job)?;
        assert_eq!(
            segments(&run(&w.whisper, &pcm, job.clone())?),
            segments(&want)
        );
        let diar = w
            .reg
            .acquire_waiting(&ModelId::new("diar"), w.reg.now(), POLL)?;
        assert_eq!(w.state(WHISPER), Some(ModelState::Absent));
        assert_eq!(w.leased(WHISPER), 0, "no Whisper lease after eviction");
        assert_eq!((w.probe.builds(), w.probe.drops()), (1, 1));
        drop(diar);
        assert_eq!(segments(&run(&w.whisper, &pcm, job)?), segments(&want));
        assert_eq!(w.probe.builds(), 2, "reloaded");
        assert_eq!(w.state("diar"), Some(ModelState::Absent));
        w.finish()
    })
}

#[test]
fn a_model_with_work_queued_or_in_flight_is_never_evicted() -> Res {
    bounded(|| {
        let clock = Arc::new(ManualClock::default());
        let plan = Plan {
            clock: clock.clone(),
            ..Plan::new(STAND_IN_MIB - 1)
        };
        let w = World::new(plan, DeviceProbe::default())?;
        w.stand_in("diar", Class::Bulk, STAND_IN_MIB)?;
        let (pcm, chunks) = audio()?;
        let job = windows(&chunks, 1);
        assert!(job.len() >= 2, "{job:?}");
        // A sink of one: the device thread holds the second window's result until it is read.
        let (ctx, _permit) = ot_engine_asr::testing::job_ctx(Default::default())?;
        let (sink, mut stream) = ot_engine_asr::window_channel(1);
        ot_engine_asr::AsrBackend::submit(
            &*w.whisper,
            &ctx,
            ot_engine_asr::PcmSource::Host(&*pcm),
            &native_support::options(),
            ot_engine_asr::Submission { windows: job, sink },
        )?;
        let first = stream.blocking_recv().ok_or("no first window")?;
        first?;
        assert_eq!(w.state(WHISPER), Some(ModelState::Ready));
        let since = clock.now();
        let diar = ModelId::new("diar");
        assert!(matches!(
            w.reg.acquire(&diar, since),
            Err(RegistryError::Wait { .. })
        ));
        clock.advance(Duration::from_secs(31));
        let exhausted = w.reg.acquire(&diar, since);
        assert!(
            matches!(exhausted, Err(RegistryError::ResourceExhausted { .. })),
            "{exhausted:?}"
        );
        assert_eq!(w.state(WHISPER), Some(ModelState::Ready));
        assert_eq!(w.probe.drops(), 0);
        let rest = collect(stream);
        assert!(rest.iter().all(Result::is_ok), "{rest:?}");
        drop(w.reg.acquire_waiting(&diar, w.reg.now(), POLL)?);
        assert_eq!(w.state(WHISPER), Some(ModelState::Absent));
        w.finish()
    })
}

#[test]
fn whisper_yields_before_a_backfill_model() -> Res {
    bounded(|| {
        let w = World::new(Plan::new(STAND_IN_MIB), DeviceProbe::default())?;
        w.stand_in("toxic", Class::Backfill, STAND_IN_MIB)?;
        w.stand_in("new", Class::Bulk, STAND_IN_MIB)?;
        let (pcm, chunks) = audio()?;
        run(&w.whisper, &pcm, windows(&chunks, 2))?;
        drop(
            w.reg
                .acquire_waiting(&ModelId::new("toxic"), w.reg.now(), POLL)?,
        );
        assert_eq!(w.state("toxic"), Some(ModelState::Ready));
        // A recognition model yields first (owner ruling 2026-12-21): the idle Whisper model
        // gives its room to the new load and the backfill model keeps its place. Its last
        // results are delivered off this thread, so wait until its work is counted done.
        let give_up = Instant::now() + Duration::from_secs(10);
        while !w.reg.is_idle(&ModelId::new(WHISPER)) {
            assert!(Instant::now() < give_up, "Whisper never went idle");
            std::thread::sleep(POLL);
        }
        drop(
            w.reg
                .acquire_waiting(&ModelId::new("new"), w.reg.now(), POLL)?,
        );
        assert_eq!(w.state("toxic"), Some(ModelState::Ready));
        assert_eq!(w.state(WHISPER), Some(ModelState::Absent));
        assert_eq!(w.probe.drops(), 1);
        w.finish()
    })
}

#[test]
fn a_failed_load_leaves_no_lease_fails_its_window_and_the_next_load_works() -> Res {
    bounded(|| {
        let probe = DeviceProbe::default();
        probe.fail_next_build("an injected build failure");
        let w = World::new(Plan::new(1024), probe)?;
        let (pcm, chunks) = audio()?;
        let one = windows(&chunks[..1], 1);
        let failed = collect(submit(&w.whisper, &pcm, one.clone(), (0, Class::Bulk))?);
        match failed.as_slice() {
            [Err(f)] => assert!(
                matches!(&f.error, AsrError::ModelMissing(m) if m.contains("injected")),
                "{f:?}"
            ),
            other => return Err(format!("expected one ModelMissing window, got {other:?}").into()),
        }
        assert_eq!(w.state(WHISPER), Some(ModelState::Absent));
        assert_eq!(w.gov.snapshot().leased_bytes(), 0, "no lease held");
        assert_eq!(w.probe.builds(), 0);
        assert_eq!(run(&w.whisper, &pcm, one)?.len(), 1);
        assert_eq!(w.probe.builds(), 1);
        w.finish()
    })
}

#[test]
fn jobs_and_evictions_churning_from_two_threads_never_deadlock() -> Res {
    // 200 rounds is the full soak; one round decodes a whole 30 s window on the FP32 host
    // reference and reloads the model, so 200 took 8 minutes on a loaded host. 50 rounds still
    // evict and reload Whisper tens of times under the stand-in's pressure.
    const ROUNDS: usize = 50;
    bounded(|| {
        let plan = Plan {
            clock: Arc::new(SystemClock),
            ..Plan::new(STAND_IN_MIB - 1)
        };
        let w = World::new(plan, DeviceProbe::default())?;
        w.stand_in("diar", Class::Bulk, STAND_IN_MIB)?;
        // Another Whisper model (the app's choice moving back and forth): each request for it
        // gives Whisper back when idle, and makes Whisper one the idle reaper may unload.
        w.reg.register_exclusive(
            ModelSpec {
                id: ModelId::new("whisper-other"),
                residency: Residency::Lazy,
                loader: Arc::new(StandIn { mib: 1 }),
            },
            Class::Interactive,
            WHISPER_GROUP,
        )?;
        let (pcm, chunks) = audio()?;
        let one = windows(&chunks[..1], 1);
        let stop = AtomicBool::new(false);
        let evictions = AtomicUsize::new(0);
        std::thread::scope(|s| -> Res {
            let churn = s.spawn(|| -> Result<(), String> {
                let diar = ModelId::new("diar");
                let other = ModelId::new("whisper-other");
                while !stop.load(Ordering::SeqCst) {
                    for id in [&diar, &other] {
                        let handle = w
                            .reg
                            .acquire_waiting(id, w.reg.now(), POLL)
                            .map_err(|e| e.to_string())?;
                        drop(handle);
                    }
                    let evicted = w.reg.evict_idle(Duration::ZERO);
                    evictions.fetch_add(evicted.len(), Ordering::SeqCst);
                }
                Ok(())
            });
            let mut jobs = Ok(());
            for _ in 0..ROUNDS {
                if let Err(e) = run(&w.whisper, &pcm, one.clone()) {
                    jobs = Err(e);
                    break;
                }
            }
            stop.store(true, Ordering::SeqCst);
            churn.join().map_err(|_| "the churn thread panicked")??;
            jobs
        })?;
        assert!(w.probe.builds() > 1, "Whisper was evicted and reloaded");
        assert!(evictions.load(Ordering::SeqCst) > 0);
        w.finish()
    })
}

#[test]
fn a_load_with_room_for_fewer_groups_builds_that_lane() -> Res {
    bounded(|| {
        // Room for Whisper at three groups only while "diar" is absent; "diar" in use leaves
        // room for a smaller lane.
        let w = World::new(Plan::new(STAND_IN_MIB - 1), DeviceProbe::default())?;
        let dir = w.dir.path();
        let room = (resident(dir, 3)?.div_ceil(MIB) - 1) * MIB;
        let groups = (1..3)
            .rev()
            .find(|g| resident(dir, *g).is_ok_and(|b| b <= room))
            .ok_or("not even one group fits beside diar")?;
        w.stand_in("diar", Class::Bulk, STAND_IN_MIB)?;
        let diar = w
            .reg
            .acquire_waiting(&ModelId::new("diar"), w.reg.now(), POLL)?;
        let (pcm, chunks) = audio()?;
        let job = windows(&chunks, 1);
        let want = solo(w.dir.path(), &job)?;
        assert_eq!(segments(&run(&w.whisper, &pcm, job)?), segments(&want));
        assert_eq!(w.leased(WHISPER), resident(w.dir.path(), groups)?);
        assert_eq!(w.probe.builds(), 1);
        drop(diar);
        w.finish()
    })
}

#[test]
fn a_load_that_never_finds_room_fails_its_window_busy() -> Res {
    bounded(|| {
        let plan = Plan {
            clock: Arc::new(SystemClock),
            load_wait: Duration::from_millis(300),
            ..Plan::new(STAND_IN_MIB - 1)
        };
        let w = World::new(plan, DeviceProbe::default())?;
        // In use, it leaves less than a lane of one group needs.
        let dir = w.dir.path();
        let shrinkable = (resident(dir, 3)? - resident(dir, 1)?).div_ceil(MIB);
        w.stand_in("diar", Class::Bulk, shrinkable + STAND_IN_MIB + 1)?;
        let diar = w
            .reg
            .acquire_waiting(&ModelId::new("diar"), w.reg.now(), POLL)?;
        let (pcm, chunks) = audio()?;
        let started = Instant::now();
        let out = collect(submit(
            &w.whisper,
            &pcm,
            windows(&chunks[..1], 1),
            (0, Class::Bulk),
        )?);
        match out.as_slice() {
            [Err(f)] => assert!(matches!(f.error, AsrError::NoRoom { .. }), "{f:?}"),
            other => return Err(format!("expected one NoRoom window, got {other:?}").into()),
        }
        assert!(started.elapsed() >= Duration::from_millis(300));
        assert_eq!(w.probe.builds(), 0);
        drop(diar);
        w.finish()
    })
}

#[test]
fn submit_does_not_block_the_async_runtime_while_the_model_loads() -> Res {
    bounded(|| {
        let probe = DeviceProbe::default();
        let release = probe.hold_next_build();
        let plan = Plan {
            clock: Arc::new(SystemClock),
            ..Plan::new(1024)
        };
        let w = World::new(plan, probe)?;
        let (pcm, chunks) = audio()?;
        let rt = tokio::runtime::Builder::new_current_thread()
            .enable_time()
            .build()?;
        let first = rt.block_on(async {
            let started = Instant::now();
            let first = submit(&w.whisper, &pcm, windows(&chunks[..1], 1), (1, Class::Bulk));
            (first, started.elapsed())
        });
        let (stream, took) = (first.0?, first.1);
        assert!(took < Duration::from_millis(50), "submit took {took:?}");
        let second = rt.block_on(async {
            let started = Instant::now();
            let second = submit(&w.whisper, &pcm, windows(&chunks[..1], 1), (2, Class::Bulk));
            (second, started.elapsed())
        });
        let (stream2, took) = (second.0?, second.1);
        assert!(took < Duration::from_millis(50), "submit took {took:?}");
        assert_eq!(w.probe.builds(), 0, "the load is still held");
        release.send(())?;
        assert!(collect(stream).iter().all(Result::is_ok));
        assert!(collect(stream2).iter().all(Result::is_ok));
        assert_eq!(w.probe.builds(), 1);
        w.finish()
    })
}

#[test]
fn an_interactive_window_takes_the_next_free_row_before_queued_backfill() -> Res {
    bounded(|| {
        let probe = DeviceProbe::default();
        let release = probe.hold_next_build();
        let plan = Plan {
            groups: 1,
            ..Plan::new(1024)
        };
        let w = World::new(plan, probe)?;
        let (pcm, chunks) = audio()?;
        let backfill = windows(&chunks, 1);
        let n = backfill.len();
        assert!(n >= 3, "{n} windows");
        // The first backfill window brings the model in; the rest queue behind it, then the
        // interactive one.
        let b = submit(&w.whisper, &pcm, backfill, (1, Class::Backfill))?;
        let i = submit(
            &w.whisper,
            &pcm,
            windows(&chunks[..1], 1),
            (2, Class::Interactive),
        )?;
        release.send(())?;
        let order = Mutex::new(Vec::new());
        std::thread::scope(|s| {
            for (name, mut stream) in [("backfill", b), ("interactive", i)] {
                let order = &order;
                s.spawn(move || {
                    while let Some(outcome) = stream.blocking_recv() {
                        let index = outcome.map_or(u32::MAX, |r| r.index);
                        order
                            .lock()
                            .unwrap_or_else(PoisonError::into_inner)
                            .push((name, index));
                    }
                });
            }
        });
        let order = order.into_inner().unwrap_or_else(PoisonError::into_inner);
        assert_eq!(order.len(), n + 1, "{order:?}");
        assert_eq!(
            order[..2],
            [("backfill", 0), ("interactive", 0)],
            "the interactive window takes the row the first backfill window frees: {order:?}"
        );
        w.finish()
    })
}

/// Dropping the backend frees the resident frame before the drop returns, not later on the
/// device thread while the process exits (the CUDA libraries' exit handlers raced that free and
/// crashed the engine after a clean drain).
#[test]
fn dropping_the_backend_frees_the_resident_frame_before_it_returns() -> Res {
    bounded(|| {
        let w = World::new(Plan::new(1024), DeviceProbe::default())?;
        let (pcm, chunks) = audio()?;
        run(&w.whisper, &pcm, windows(&chunks, 1))?;
        assert_eq!((w.probe.builds(), w.probe.drops()), (1, 0), "resident");
        let World {
            whisper,
            probe,
            faults,
            ..
        } = w;
        drop(whisper);
        assert_eq!(probe.drops(), 1, "the frame was freed by the drop itself");
        assert_eq!(faults.load(Ordering::SeqCst), 0, "no device fault");
        Ok(())
    })
}
