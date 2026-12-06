//! Native Whisper's lazy load and eviction on a real card (plan
//! `v080_whisper_loader_and_batch_invariance` section 9, leg A-2; WN N3 criterion 5): the real
//! turbo export is loaded on its first job through the card's registry and evicted again, N
//! times over, and each cycle must show:
//!
//! - the memory NVML attributes to this process is back at the floor (what it held before the
//!   first load) within [`FLOOR_TOLERANCE`] once the model is evicted;
//! - the first job after every reload has exactly the first run's output (segments, words,
//!   timings, scores and language: the type is compared whole, so a byte of drift fails);
//! - the load's cost is recorded: the first-use wall of the job less a warm job's wall, and the
//!   wall of every later reload, printed.
//!
//! Needs the `native-kernels` feature (the embedded CUDA kernels) and a card; ignored everywhere
//! else. Run it on GPU 1 only, with the weights exported for the native runtime and the
//! tokenizer of the same model:
//!
//!   CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_ENGINE_TEST_GPU_ORDINAL=0 \
//!   OT_ENGINE_TEST_GPU_HOST_INDEX=1 \
//!   OT_ENGINE_TEST_WHISPER_DIR=<dir with manifest.json and weights.safetensors> \
//!   OT_ENGINE_TEST_WHISPER_TOKENIZER=<tokenizer.json> \
//!     cargo test --release -p ot-engine-asr --features native-kernels --test native_registry_gpu \
//!     -- --include-ignored --nocapture
//!
//! Optional: `OT_ENGINE_TEST_CYCLES` (default 50), `OT_ENGINE_TEST_BUDGET_MB` (the governor's
//! budget, default 5120). Selection refuses host card 0 exactly as the engine does, and a missing
//! variable fails the test: a skip is never silent.

// Shared by several test binaries; this one runs the real export, not the synthetic Whisper
// (`model`).
#[expect(dead_code, reason = "helpers of the other native tests")]
mod native_support;

use std::os::unix::fs::symlink;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::{Duration, Instant};

use native_support::{Res, audio, batcher, descriptor, run, windows};
use ot_engine_asr::testing::FakePcm;
use ot_engine_asr::whisper::native::{
    Budget, LaneSizes, NativeConfig, NativeDevice, NativeResidence, NativeWhisper, OnFault,
    TOKENIZER_FILE,
};
use ot_engine_asr::{WindowResult, WindowSpec};
use ot_engine_core::Class;
use ot_engine_gpu::{
    CudaDevice, DeviceSelection, EvictingGovernor, ModelId, ModelRegistry, ModelState, NvmlLib,
    NvmlSource, RegistrySettings, Residency, SystemClock, VramBudget, VramProbe,
};

const MIB: u64 = 1024 * 1024;
const MODEL: &str = "whisper-large-v3-turbo";
const PENDING: &str = "pending wave: needs a real GPU, the turbo export and its tokenizer";
/// How far the process's device memory may sit from the floor once the model is evicted (WN N3
/// criterion 5).
const FLOOR_TOLERANCE: u64 = 64 * MIB;
/// The longest one eviction may take to be possible and to finish.
const EVICT_WAIT: Duration = Duration::from_secs(60);

fn var(name: &str) -> Res<String> {
    std::env::var(name).map_err(|_| format!("{PENDING}: set {name}").into())
}

fn number(name: &str, default: u64) -> Res<u64> {
    match std::env::var(name) {
        Ok(v) => v.parse().map_err(|e| format!("{name}={v}: {e}").into()),
        Err(_) => Ok(default),
    }
}

/// The native export and the tokenizer side by side, as the backend loads them: the weights stay
/// where they are, linked into a scratch directory.
fn model_dir() -> Res<tempfile::TempDir> {
    let src = PathBuf::from(var("OT_ENGINE_TEST_WHISPER_DIR")?);
    let tokenizer = PathBuf::from(var("OT_ENGINE_TEST_WHISPER_TOKENIZER")?);
    let dir = tempfile::tempdir()?;
    for name in ["manifest.json", "weights.safetensors"] {
        symlink(src.join(name), dir.path().join(name))?;
    }
    symlink(tokenizer, dir.path().join(TOKENIZER_FILE))?;
    Ok(dir)
}

/// The card, selected as the engine selects it (host card 0 refused), and how much of it this
/// process holds according to NVML.
struct Card {
    device: Arc<CudaDevice>,
    nvml: NvmlLib,
    uuid: String,
}

impl Card {
    fn open() -> Res<Self> {
        let ordinal = u32::try_from(number("OT_ENGINE_TEST_GPU_ORDINAL", u64::MAX)?)
            .map_err(|_| format!("{PENDING}: set OT_ENGINE_TEST_GPU_ORDINAL"))?;
        let mut selection = DeviceSelection::new(ordinal);
        if let Ok(host) = std::env::var("OT_ENGINE_TEST_GPU_HOST_INDEX") {
            selection.declared = Some(ot_engine_gpu::CardRef::HostIndex(host.parse()?));
        }
        let selected = selection.resolve_system()?;
        eprintln!("card: {}", selected.card());
        let device = Arc::new(CudaDevice::open(&selected)?);
        let uuid = device.uuid()?;
        let nvml = NvmlLib::load()?.ok_or("NVML is present where CUDA is")?;
        Ok(Self { device, nvml, uuid })
    }

    /// Device memory NVML lists for this process.
    fn own_bytes(&self) -> Res<u64> {
        let reading = self.nvml.reading(&self.uuid, std::process::id())?;
        reading
            .own_bytes
            .ok_or_else(|| "NVML does not list this process (a container?)".into())
    }
}

/// Everything of a result that is the model's answer, in window order; the timings of the run
/// (`stats`) are left out.
type Answers = Vec<WindowResult>;

fn answers(mut results: Vec<WindowResult>) -> Answers {
    for r in &mut results {
        r.stats = Default::default();
    }
    results.sort_by_key(|r| r.index);
    results
}

fn mib(bytes: u64) -> f64 {
    bytes as f64 / MIB as f64
}

/// The engine's pieces on the real card: lazy native Whisper registered on a registry over the
/// card's governor, and the job every cycle runs.
struct Rig {
    card: Card,
    whisper: NativeWhisper,
    registry: ModelRegistry,
    id: ModelId,
    pcm: Arc<FakePcm>,
    job: Vec<WindowSpec>,
    _dir: tempfile::TempDir,
}

impl Rig {
    fn start() -> Res<Self> {
        let card = Card::open()?;
        let dir = model_dir()?;
        let budget = VramBudget {
            vram_budget_mb: number("OT_ENGINE_TEST_BUDGET_MB", 5120)?,
            headroom_mb: 256,
            reserved_external_mb: 0,
            pcm_arena_mb: 0,
        };
        let probe: Arc<dyn VramProbe> = card.device.clone();
        let registry = ModelRegistry::new(
            Arc::new(EvictingGovernor::new(budget, probe)?),
            Arc::new(SystemClock),
            RegistrySettings {
                min_residency: Duration::ZERO,
                load_wait: Duration::from_secs(60),
                load_order: Vec::new(),
            },
        );
        let on_fault: OnFault = Arc::new(|reason| eprintln!("FAULT: {reason}"));
        let whisper = NativeWhisper::start(
            descriptor()?,
            &NativeConfig {
                dir: dir.path().to_path_buf(),
                device: NativeDevice::Cuda { graphs: true },
                sizes: LaneSizes {
                    groups: 4,
                    width: 5,
                    steps_per_check: 8,
                },
                batcher: batcher(256),
                budget: Budget::default(),
                residence: NativeResidence::Registry {
                    registry: registry.clone(),
                    residency: Residency::Lazy,
                    class: Class::Interactive,
                },
            },
            on_fault,
        )?;
        let (pcm, chunks) = audio()?;
        Ok(Self {
            card,
            whisper,
            registry,
            id: ModelId::new(MODEL),
            pcm,
            job: windows(&chunks, 2),
            _dir: dir,
        })
    }

    fn state(&self) -> Option<ModelState> {
        self.registry.state(&self.id)
    }

    /// Runs the job; returns its answers and wall time.
    fn run_job(&self) -> Res<(Answers, Duration)> {
        let started = Instant::now();
        let results = run(&self.whisper, &self.pcm, self.job.clone())?;
        Ok((answers(results), started.elapsed()))
    }

    /// Evicts the model once its work has drained.
    fn evict(&self) -> Res {
        let started = Instant::now();
        while self.state() != Some(ModelState::Absent) {
            if started.elapsed() > EVICT_WAIT {
                return Err(format!("still {:?} after {EVICT_WAIT:?}", self.state()).into());
            }
            self.registry.evict_idle(Duration::ZERO);
            std::thread::sleep(Duration::from_millis(5));
        }
        Ok(())
    }
}

/// The first use: the cold job, a warm one for the load's share of the wall, and the answer every
/// reload must reproduce.
fn first_use(rig: &Rig) -> Res<Answers> {
    let (first, cold) = rig.run_job()?;
    assert_eq!(rig.state(), Some(ModelState::Ready));
    let resident = rig.card.own_bytes()?;
    let (warm, warm_wall) = rig.run_job()?;
    assert_eq!(warm, first, "a warm job differs from the first");
    eprintln!(
        "first use: job wall {cold:.2?}, warm job {warm_wall:.2?}, load latency {:.2?}, resident \
         {:.1} MiB",
        cold.saturating_sub(warm_wall),
        mib(resident)
    );
    Ok(first)
}

#[test]
#[ignore = "pending wave: needs a real GPU, the turbo export and its tokenizer"]
fn fifty_lazy_load_evict_cycles_return_to_the_floor_with_identical_output() -> Res {
    let cycles = number("OT_ENGINE_TEST_CYCLES", 50)?;
    let rig = Rig::start()?;
    assert_eq!(rig.state(), Some(ModelState::Absent), "lazy");
    let floor = rig.card.own_bytes()?;
    eprintln!("floor before the first load: {:.1} MiB", mib(floor));

    let mut first = None;
    let mut reload_walls = Vec::new();
    for cycle in 0..cycles {
        let wall = match &first {
            None => {
                first = Some(first_use(&rig)?);
                Duration::ZERO
            }
            Some(expected) => {
                let (got, wall) = rig.run_job()?;
                assert_eq!(
                    &got, expected,
                    "cycle {cycle}: output differs from the first run's"
                );
                reload_walls.push(wall);
                wall
            }
        };
        rig.evict()?;
        let after = rig.card.own_bytes()?;
        eprintln!(
            "cycle {cycle}: reload wall {wall:.2?}, after evict {:.1} MiB ({:+.1} MiB from the \
             floor)",
            mib(after),
            mib(after) - mib(floor)
        );
        assert!(
            after.abs_diff(floor) <= FLOOR_TOLERANCE,
            "cycle {cycle}: {:.1} MiB held after the eviction, floor {:.1} MiB, tolerance {:.0} MiB",
            mib(after),
            mib(floor),
            mib(FLOOR_TOLERANCE)
        );
    }
    reload_walls.sort();
    eprintln!(
        "{} reloads: wall min {:.2?} median {:.2?} max {:.2?}",
        reload_walls.len(),
        reload_walls.first().copied().unwrap_or_default(),
        reload_walls
            .get(reload_walls.len() / 2)
            .copied()
            .unwrap_or_default(),
        reload_walls.last().copied().unwrap_or_default()
    );
    rig.whisper.shutdown(Duration::from_secs(60))?;
    Ok(())
}
