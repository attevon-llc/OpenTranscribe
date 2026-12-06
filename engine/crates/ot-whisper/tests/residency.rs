//! Whisper under the engine's one VRAM governor (WN plan section 5.10; [MP §3.3, §3.4]), on
//! L2-C's governor, registry and fakes (`ot-engine-gpu`, `test-support`):
//!
//! - a lane leases its parts before it allocates; a refused lease or an out-of-memory build
//!   shrinks it to half the groups and retries once, and a failure leaves no lease;
//! - a failed load leaves no lease;
//! - Whisper and a second model (a diarization stand-in) are resident together under one
//!   governor; concurrent requests to each share its single loaded instance, and eviction
//!   follows the registry's order (idle workspaces first, then the least recently used lazy
//!   model, never a pinned one).
//!
//! The adapters here (`GovernorLeases`, `WhisperLoader`) are what the engine's native backend
//! puts over `ot-whisper`; their shape is the contract LN-D wires.

use std::any::Any;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use ot_engine_gpu::fake::{FakeProbe, ManualClock};
use ot_engine_gpu::{
    Clock, EvictingGovernor, Governor, Lease, LeaseKind, LoadError, LoadedModel, ModelHandle,
    ModelId, ModelLoader, ModelRegistry, ModelSpec, ModelState, RegistryError, RegistrySettings,
    Residency, UnitError, VramBudget,
};
use ot_whisper::cuda::DeviceError;
use ot_whisper::cuda::footprint::LaneFootprint;
use ot_whisper::lane::state::LaneShape;
use ot_whisper::manifest::Dims;
use ot_whisper::residency::{
    Build, LaneLeaseError, LeasePart, Leases, LoadFailed, LoadStage, LoadSteps, Refused,
    lease_lane, load, mel_bytes, resident_bytes, weights_bytes,
};

/// A test result; errors cross the request threads.
type R<T = ()> = Result<T, Box<dyn std::error::Error + Send + Sync>>;

const MIB: u64 = 1024 * 1024;
const GIB: u64 = 1024 * MIB;

fn turbo() -> Dims {
    Dims {
        num_mel_bins: 128,
        vocab_size: 51_866,
        d_model: 1280,
        encoder_layers: 32,
        encoder_attention_heads: 20,
        encoder_ffn_dim: 5120,
        decoder_layers: 4,
        decoder_attention_heads: 20,
        decoder_ffn_dim: 5120,
        max_source_positions: 1500,
        max_target_positions: 448,
    }
}

/// A beam-5 lane of `groups` groups that aligns every group.
fn shape(groups: usize) -> LaneShape {
    let d = turbo();
    let mut s = LaneShape {
        groups,
        width: 5,
        positions: d.max_target_positions,
        layers: d.decoder_layers,
        d_model: d.d_model,
        capture_heads: 6,
        frames: d.max_source_positions,
        replay_rows: 0,
        patience: 1.0,
    };
    s.replay_rows = s.replay_rows_needed();
    s
}

fn footprint(s: &LaneShape) -> Result<LaneFootprint, DeviceError> {
    LaneFootprint::of(&turbo(), s, true)
}

fn governor(budget_mb: u64) -> R<Arc<EvictingGovernor>> {
    let budget = VramBudget {
        vram_budget_mb: budget_mb,
        headroom_mb: 0,
        reserved_external_mb: 0,
        pcm_arena_mb: 0,
    };
    let probe = Arc::new(FakeProbe::new(64 * GIB, 64 * GIB));
    Ok(Arc::new(EvictingGovernor::new(budget, probe)?))
}

/// `ot-whisper`'s [`Leases`] over the engine governor, as workspace of one model.
struct GovernorLeases<'a> {
    gov: &'a EvictingGovernor,
    model: ModelId,
}

impl Leases for GovernorLeases<'_> {
    type Lease = Lease;

    fn lease(&self, part: LeasePart, bytes: u64) -> Result<Lease, Refused> {
        self.gov
            .lease_workspace(&self.model, bytes)
            .map_err(|e| Refused {
                part,
                bytes,
                reason: e.to_string(),
            })
    }
}

fn workspace_leased(gov: &EvictingGovernor) -> u64 {
    gov.snapshot().leased_workspace_bytes
}

#[test]
fn a_refused_lease_shrinks_the_lane_to_half_the_groups_and_retries_once() -> R {
    let (eight, four) = (footprint(&shape(8))?.total(), footprint(&shape(4))?.total());
    // Room for a lane of four groups, not eight.
    let gov = governor((four + eight) / 2 / MIB)?;
    let leases = GovernorLeases {
        gov: &gov,
        model: ModelId::new("whisper-turbo"),
    };
    let mut tried = Vec::new();
    let leased = lease_lane(&leases, shape(8), footprint, |s| {
        tried.push(s.groups);
        Ok::<_, Build<DeviceError>>(s.groups)
    })?;
    assert_eq!(leased.shape.groups, 4);
    assert_eq!(leased.shape.replay_rows, shape(4).replay_rows);
    // The refusal came before any allocation: only the smaller lane was built.
    assert_eq!(tried, [4]);
    assert_eq!(workspace_leased(&gov), four);
    drop(leased);
    assert_eq!(workspace_leased(&gov), 0);
    Ok(())
}

#[test]
fn an_out_of_memory_build_shrinks_once_and_a_second_failure_leaves_no_lease() -> R {
    let gov = governor(64 * 1024)?;
    let leases = GovernorLeases {
        gov: &gov,
        model: ModelId::new("whisper-turbo"),
    };
    let mut tried = Vec::new();
    let result = lease_lane(&leases, shape(8), footprint, |s| {
        tried.push(s.groups);
        Err::<(), _>(Build::<DeviceError>::OutOfMemory)
    });
    assert!(matches!(
        result,
        Err(LaneLeaseError::OutOfMemory { groups: 4 })
    ));
    assert_eq!(tried, [8, 4], "one retry, at half the groups");
    assert_eq!(workspace_leased(&gov), 0, "a failed lane holds no lease");

    // A lane of one group has nothing to shrink.
    let mut tried = Vec::new();
    let one = lease_lane(&leases, shape(1), footprint, |s| {
        tried.push(s.groups);
        Err::<(), _>(Build::<DeviceError>::OutOfMemory)
    });
    assert!(one.is_err());
    assert_eq!(tried, [1]);
    Ok(())
}

/// Leases its lane during the upload and fails at `fail_at`.
struct Steps<'a> {
    leases: GovernorLeases<'a>,
    held: Vec<Lease>,
    fail_at: Option<LoadStage>,
    ran: Vec<LoadStage>,
}

impl LoadSteps for Steps<'_> {
    type Ready = Vec<Lease>;

    fn run(&mut self, stage: LoadStage) -> Result<(), String> {
        self.ran.push(stage);
        if stage == LoadStage::Upload {
            let bytes = footprint(&shape(8)).map_err(|e| e.to_string())?.lane;
            let lease = self
                .leases
                .lease(LeasePart::Lane, bytes)
                .map_err(|e| e.to_string())?;
            self.held.push(lease);
        }
        if self.fail_at == Some(stage) {
            return Err(format!("{stage:?} failed"));
        }
        Ok(())
    }

    fn ready(self) -> Vec<Lease> {
        self.held
    }
}

#[test]
fn a_failed_load_leaves_no_lease_and_a_good_one_runs_every_stage_in_order() -> R {
    let gov = governor(64 * 1024)?;
    let steps = |fail_at| Steps {
        leases: GovernorLeases {
            gov: &gov,
            model: ModelId::new("whisper-turbo"),
        },
        held: Vec::new(),
        fail_at,
        ran: Vec::new(),
    };
    let failed = load(steps(Some(LoadStage::Golden)));
    assert_eq!(
        failed.err(),
        Some(LoadFailed {
            stage: LoadStage::Golden,
            reason: "Golden failed".into()
        })
    );
    assert!(
        gov.snapshot().leases.is_empty(),
        "a failed load left a lease"
    );

    let ready = load(steps(None))?;
    assert_eq!(ready.len(), 1);
    assert!(workspace_leased(&gov) > 0);
    Ok(())
}

/// A model on the card: the instance every request must share.
struct Instance {
    name: &'static str,
}

impl LoadedModel for Instance {
    fn as_any(&self) -> &dyn Any {
        self
    }
}

/// The registry's view of a model: its weights and per-class workspace, a load counter.
struct Loader {
    name: &'static str,
    weights: u64,
    workspace: Box<dyn Fn(u32) -> u64 + Send + Sync>,
    loads: AtomicUsize,
    unloads: Arc<Mutex<Vec<&'static str>>>,
}

impl ModelLoader for Loader {
    fn weights_bytes(&self) -> u64 {
        self.weights
    }
    fn workspace_bytes(&self, class: u32) -> u64 {
        (self.workspace)(class)
    }
    fn load(&self, _weights: &Lease) -> Result<Arc<dyn LoadedModel>, LoadError> {
        self.loads.fetch_add(1, Ordering::SeqCst);
        // Long enough for every other thread to arrive while it loads.
        std::thread::sleep(Duration::from_millis(30));
        Ok(Arc::new(Instance { name: self.name }))
    }
    fn unload(&self, _model: Arc<dyn LoadedModel>) {
        self.unloads
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .push(self.name);
    }
}

/// Whisper as the registry sees it: the manifest's FP16 weights, and a lane of `class` groups
/// of five with its encoder, front end and replay rows as the unit's workspace.
fn whisper_loader(unloads: &Arc<Mutex<Vec<&'static str>>>) -> Arc<Loader> {
    Arc::new(Loader {
        name: "whisper",
        weights: weights_bytes(&turbo()),
        workspace: Box::new(|class| {
            footprint(&shape(class.max(1) as usize)).map_or(u64::MAX, |f| f.total())
        }),
        loads: AtomicUsize::new(0),
        unloads: Arc::clone(unloads),
    })
}

fn diar_loader(unloads: &Arc<Mutex<Vec<&'static str>>>) -> Arc<Loader> {
    Arc::new(Loader {
        name: "diar",
        weights: 600 * MIB,
        workspace: Box::new(|class| u64::from(class) * 32 * MIB),
        loads: AtomicUsize::new(0),
        unloads: Arc::clone(unloads),
    })
}

/// Acquires `id`, waiting out the registry's `Wait` while another request loads it.
fn acquire(reg: &ModelRegistry, clock: &ManualClock, id: &ModelId) -> R<ModelHandle> {
    for _ in 0..10_000 {
        match reg.acquire(id, clock.now()) {
            Ok(h) => return Ok(h),
            Err(RegistryError::Wait { .. }) => std::thread::sleep(Duration::from_millis(1)),
            Err(e) => return Err(e.into()),
        }
    }
    Err(format!("{id} never became ready").into())
}

/// Runs one unit of `class` on `id`: the name and address of the instance it ran on.
fn unit(
    reg: &ModelRegistry,
    clock: &ManualClock,
    id: &ModelId,
    class: u32,
) -> R<(&'static str, usize)> {
    let handle = acquire(reg, clock, id)?;
    let ran = reg.run_unit(&handle, class, |model, workspace| {
        if workspace.bytes() == 0 {
            return Err(UnitError::Failed("a unit without a workspace"));
        }
        let instance = model
            .as_any()
            .downcast_ref::<Instance>()
            .ok_or(UnitError::Failed("not an instance"))?;
        Ok((instance.name, std::ptr::from_ref(instance) as usize))
    });
    ran.map_err(|e| e.to_string().into())
}

struct Card {
    clock: Arc<ManualClock>,
    gov: Arc<EvictingGovernor>,
    reg: ModelRegistry,
    whisper: Arc<Loader>,
    diar: Arc<Loader>,
    unloads: Arc<Mutex<Vec<&'static str>>>,
}

const WHISPER: &str = "whisper-turbo";
const DIAR: &str = "diar";

fn card(budget_mb: u64, whisper_residency: Residency) -> R<Card> {
    let clock = Arc::new(ManualClock::default());
    let gov = governor(budget_mb)?;
    let settings = RegistrySettings {
        min_residency: Duration::from_secs(60),
        load_wait: Duration::from_secs(30),
        load_order: Vec::new(),
    };
    let reg = ModelRegistry::new(
        Arc::clone(&gov),
        Arc::clone(&clock) as Arc<dyn Clock>,
        settings,
    );
    let unloads = Arc::new(Mutex::new(Vec::new()));
    let (whisper, diar) = (whisper_loader(&unloads), diar_loader(&unloads));
    for (id, residency, loader) in [
        (WHISPER, whisper_residency, &whisper),
        (DIAR, Residency::Lazy, &diar),
    ] {
        reg.register(ModelSpec {
            id: ModelId::new(id),
            residency,
            loader: Arc::clone(loader) as Arc<dyn ModelLoader>,
        })?;
    }
    Ok(Card {
        clock,
        gov,
        reg,
        whisper,
        diar,
        unloads,
    })
}

#[test]
fn concurrent_requests_share_one_loaded_instance_of_each_model() -> R {
    let c = card(8 * 1024, Residency::Lazy)?;
    let (whisper, diar) = (ModelId::new(WHISPER), ModelId::new(DIAR));
    let seen: Vec<(String, (&str, usize))> = std::thread::scope(|scope| -> R<_> {
        let threads: Vec<_> = (0..16)
            .map(|i| {
                let (reg, clock) = (&c.reg, &c.clock);
                let (id, class) = if i % 2 == 0 {
                    (&whisper, 4)
                } else {
                    (&diar, 8)
                };
                scope.spawn(move || -> R<_> { Ok((id.to_string(), unit(reg, clock, id, class)?)) })
            })
            .collect();
        threads
            .into_iter()
            .map(|t| t.join().map_err(|_| "a request panicked")?)
            .collect()
    })?;
    assert_eq!(
        c.whisper.loads.load(Ordering::SeqCst),
        1,
        "Whisper loaded twice"
    );
    assert_eq!(
        c.diar.loads.load(Ordering::SeqCst),
        1,
        "diarization loaded twice"
    );
    for id in [WHISPER, DIAR] {
        let expected = if id == WHISPER { "whisper" } else { "diar" };
        let ran: Vec<(&str, usize)> = seen
            .iter()
            .filter(|(m, _)| m == id)
            .map(|(_, r)| *r)
            .collect();
        assert_eq!(ran.len(), 8);
        assert!(ran.iter().all(|(name, _)| *name == expected));
        let mut addresses: Vec<usize> = ran.iter().map(|(_, a)| *a).collect();
        addresses.sort_unstable();
        addresses.dedup();
        assert_eq!(
            addresses.len(),
            1,
            "{id}: requests ran on {} instances",
            addresses.len()
        );
    }
    // Both resident under the one governor: one weights lease each, Whisper's at its
    // manifest size.
    let weights: Vec<(String, u64)> = c
        .gov
        .snapshot()
        .leases
        .iter()
        .filter(|l| l.kind == LeaseKind::Weights)
        .map(|l| (l.model.to_string(), l.bytes))
        .collect();
    assert_eq!(weights.len(), 2, "weights leases: {weights:?}");
    assert!(weights.contains(&(WHISPER.to_owned(), weights_bytes(&turbo()))));
    assert_eq!(c.reg.state(&whisper), Some(ModelState::Ready));
    assert_eq!(c.reg.state(&diar), Some(ModelState::Ready));
    Ok(())
}

/// Runs a unit of `order[0]`, then of `order[1]`, then asks for a third model whose weights fit
/// only once the idle workspaces are gone and one of the two is evicted.
fn crowd_out(c: &Card, order: [&str; 2]) -> R<ModelState> {
    for id in order {
        let class = if id == WHISPER { 4 } else { 8 };
        unit(&c.reg, &c.clock, &ModelId::new(id), class)?;
        c.clock.advance(Duration::from_secs(5));
    }
    c.clock.advance(Duration::from_secs(120));
    let snapshot = c.gov.snapshot();
    let free_after_workspaces = snapshot.usable_bytes - snapshot.leased_weights_bytes;
    let third = Arc::new(Loader {
        name: "encoder",
        weights: free_after_workspaces + 300 * MIB,
        workspace: Box::new(|_| MIB),
        loads: AtomicUsize::new(0),
        unloads: Arc::clone(&c.unloads),
    });
    let id = ModelId::new("encoder");
    c.reg.register(ModelSpec {
        id: id.clone(),
        residency: Residency::Lazy,
        loader: third,
    })?;
    drop(acquire(&c.reg, &c.clock, &id)?);
    Ok(c.reg.state(&id).unwrap_or(ModelState::Absent))
}

#[test]
fn eviction_takes_idle_workspaces_then_the_least_recently_used_lazy_model() -> R {
    let c = card(4 * 1024, Residency::Lazy)?;
    assert_eq!(crowd_out(&c, [DIAR, WHISPER])?, ModelState::Ready);
    // Diarization ran first, so it went; Whisper kept its weights.
    assert_eq!(c.reg.state(&ModelId::new(DIAR)), Some(ModelState::Absent));
    assert_eq!(c.reg.state(&ModelId::new(WHISPER)), Some(ModelState::Ready));
    assert_eq!(
        *c.unloads.lock().unwrap_or_else(PoisonError::into_inner),
        ["diar"]
    );
    // The workspaces went before any weights: none is left cached.
    let snapshot = c.gov.snapshot();
    assert_eq!(snapshot.leased_workspace_bytes, 0);
    assert!(
        snapshot
            .leases
            .iter()
            .any(|l| l.model.as_str() == WHISPER && l.kind == LeaseKind::Weights)
    );
    Ok(())
}

#[test]
fn a_pinned_whisper_is_never_evicted_even_when_used_least_recently() -> R {
    let c = card(4 * 1024, Residency::Pinned)?;
    let (whisper, diar) = (ModelId::new(WHISPER), ModelId::new(DIAR));
    // Whisper first this time: by recency it would go, but it is pinned.
    assert_eq!(crowd_out(&c, [WHISPER, DIAR])?, ModelState::Ready);
    assert_eq!(c.reg.state(&whisper), Some(ModelState::Ready));
    assert_eq!(c.reg.state(&diar), Some(ModelState::Absent));
    Ok(())
}

#[test]
fn a_resident_model_leases_its_weights_both_lanes_and_a_log_mel_batch() -> R {
    let d = turbo();
    let (decode, detect) = (shape(8), LaneShape::of_model(&d, 1, 1));
    let host = resident_bytes(&d, (&decode, &detect), false, 16)?;
    let lanes = LaneFootprint::of(&d, &decode, false)?.total()
        + LaneFootprint::of(&d, &detect, false)?.total();
    assert_eq!(host, weights_bytes(&d) + lanes + mel_bytes(128, 16));
    // One log-mel batch: 16 pages of 30 s s16 PCM and 16 windows of FP16 features at least.
    assert!(mel_bytes(128, 16) > 16 * (480_000 * 2 + 128 * 3000 * 2));
    assert!(mel_bytes(128, 16) > mel_bytes(128, 1));
    // The device front end of the decode lane is resident too.
    let device = resident_bytes(&d, (&decode, &detect), true, 16)?;
    assert_eq!(
        device - host,
        footprint(&decode)?.total() - LaneFootprint::of(&d, &decode, false)?.total()
    );
    assert!(device > host);
    Ok(())
}
