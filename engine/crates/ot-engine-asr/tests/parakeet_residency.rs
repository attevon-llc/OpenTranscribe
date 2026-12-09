//! The Parakeet backend's memory on the card's books, beside another model it shares the card
//! with (the R6a gate run of 2026-12-09 on the 12 GB card, `whisper-large-v3-turbo` loaded and
//! then "unloaded, reason: workspace" 64 times).
//!
//! scriptrs holds its shape caches (`scriptrs.cache_budget_mb`) from the model's first slice until
//! the model is unloaded. Booked as an elastic per-unit workspace, they were given back on the
//! books whenever another model's load wanted room, while the device still held them; Parakeet's
//! next slice then leased them again and evicted the model that had just loaded into them.

#![expect(
    clippy::unwrap_used,
    clippy::expect_used,
    reason = "the helpers of a test file assert by panicking, as its tests do"
)]

use std::any::Any;
use std::ops::Range;
use std::sync::Arc;
use std::sync::mpsc;
use std::time::Duration;

use ot_engine_asr::parakeet::config::ParakeetConfig;
use ot_engine_asr::parakeet::scheduler::{
    PendingSlice, SchedulerFactory, SliceError, SliceScheduler,
};
use ot_engine_asr::parakeet::words::Token;
use ot_engine_asr::parakeet::{ParakeetBackend, ParakeetDeps};
use ot_engine_asr::testing::{FakePcm, fake_descriptor, job_ctx_for};
use ot_engine_asr::{
    AsrBackend, AsrOptions, Family, LanguageSet, ModelDescriptor, Runtime, Submission, Tier,
    WindowSpec, window_channel,
};
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_core::{Class, FairnessKey};
use ot_engine_gpu::fake::{FakeProbe, ModelEvent, RecordingEvents};
use ot_engine_gpu::{
    EvictReason, EvictingGovernor, Fit, Governor, Lease, LoadError, LoadedModel, ModelId,
    ModelLoader, ModelRegistry, ModelSpec, ModelState, RegistrySettings, Residency, SystemClock,
    VramBudget,
};
use tokio_util::sync::CancellationToken;

const MIB: u64 = 1 << 20;
const RATE: u64 = 16_000;
const WAIT: Duration = Duration::from_secs(20);
const PARAKEET: &str = "parakeet-tdt-0_6b-v3";
/// `parakeet-tdt-0_6b-v3.vram.weights_mb` and the shipped `scriptrs.cache_budget_mb`.
const PARAKEET_WEIGHTS_MB: u64 = 1200;
const PARAKEET_CACHE_MB: u64 = 1024;
/// The other model: Whisper's lease at eight groups, served for the interactive class.
const OTHER: &str = "whisper-large-v3-turbo";
const OTHER_MB: u64 = 3000;
/// Room for the other model beside Parakeet's weights, not beside its caches too.
const BUDGET_MB: u64 = 5000;

/// A scheduler that answers every slice at once with one word.
struct Answering;

struct Done;

impl PendingSlice for Done {
    fn wait(self: Box<Self>) -> Result<Vec<Token>, SliceError> {
        Ok(vec![Token {
            text: " hello".to_owned(),
            start_s: 0.2,
            end_s: 0.3,
            confidence: 0.9,
        }])
    }
}

impl SliceScheduler for Answering {
    fn submit(
        &self,
        _audio: Arc<[f32]>,
        _urgent: bool,
    ) -> Result<Box<dyn PendingSlice>, SliceError> {
        Ok(Box::new(Done))
    }

    fn cap_batch_launch(&self, _windows: Option<std::num::NonZeroU32>) {}
}

struct Factory;

impl SchedulerFactory for Factory {
    fn start(&self, _weights: &Lease) -> Result<Arc<dyn SliceScheduler>, LoadError> {
        Ok(Arc::new(Answering))
    }
}

/// The other model: no workspace, loads and unloads at once. Served at its largest size or, as
/// native Whisper's lane, at any of `sizes_mb` (largest first) that fits.
struct Other {
    sizes_mb: Vec<u64>,
}

struct Loaded;

impl LoadedModel for Loaded {
    fn as_any(&self) -> &dyn Any {
        self
    }
}

impl ModelLoader for Other {
    fn weights_bytes(&self) -> u64 {
        self.sizes_mb.first().copied().unwrap_or(0) * MIB
    }
    fn min_weights_bytes(&self) -> u64 {
        self.sizes_mb.last().copied().unwrap_or(0) * MIB
    }
    fn fit(&self, room: u64) -> Option<Fit> {
        let bytes = self
            .sizes_mb
            .iter()
            .map(|mb| mb * MIB)
            .find(|b| *b <= room)?;
        Some(Fit { bytes, batch: None })
    }
    fn workspace_bytes(&self, _class: u32) -> u64 {
        0
    }
    fn load(&self, _weights: &Lease) -> Result<Arc<dyn LoadedModel>, LoadError> {
        Ok(Arc::new(Loaded))
    }
    fn unload(&self, _model: Arc<dyn LoadedModel>) {}
}

struct Card {
    gov: Arc<EvictingGovernor>,
    events: Arc<RecordingEvents>,
    registry: ModelRegistry,
    backend: ParakeetBackend,
    /// Leases nothing on the card gives back (speakrs, the text encoders' arena).
    _fixed: Vec<Lease>,
}

fn card() -> Card {
    let budget = VramBudget {
        vram_budget_mb: BUDGET_MB,
        headroom_mb: 0,
        reserved_external_mb: 0,
        pcm_arena_mb: 0,
    };
    card_on(
        budget,
        Other {
            sizes_mb: vec![OTHER_MB],
        },
        &[],
        &[],
    )
}

/// A card of `budget` with `other` registered for the interactive class, the `fixed` leases
/// taken and the `lazy` one-size models of the bulk class registered and loaded, then Parakeet.
fn card_on(budget: VramBudget, other: Other, fixed: &[(&str, u64)], lazy: &[(&str, u64)]) -> Card {
    let events = Arc::new(RecordingEvents::default());
    let gov = Arc::new(
        EvictingGovernor::new(budget, Arc::new(FakeProbe::new(64 << 30, 64 << 30)))
            .unwrap()
            .with_events(Arc::clone(&events) as _),
    );
    let registry = ModelRegistry::new(
        Arc::clone(&gov),
        Arc::new(SystemClock),
        RegistrySettings {
            min_residency: Duration::ZERO,
            load_wait: Duration::from_secs(30),
            load_order: vec![],
        },
    );
    registry
        .register_as(
            ModelSpec {
                id: ModelId::new(OTHER),
                residency: Residency::Lazy,
                loader: Arc::new(other),
            },
            Class::Interactive,
        )
        .unwrap();
    let fixed = fixed
        .iter()
        .map(|(id, mb)| gov.lease_fixed(&ModelId::new(id), mb * MIB).unwrap())
        .collect();
    for (id, mb) in lazy {
        registry
            .register(ModelSpec {
                id: ModelId::new(id),
                residency: Residency::Lazy,
                loader: Arc::new(Other {
                    sizes_mb: vec![*mb],
                }),
            })
            .unwrap();
        drop(registry.acquire(&ModelId::new(id), registry.now()).unwrap());
    }
    let mut config = ParakeetConfig::new("/m".into(), "/s".into(), PARAKEET_WEIGHTS_MB);
    config.scheduler.cache_budget_mb = u32::try_from(PARAKEET_CACHE_MB).unwrap();
    let backend = ParakeetBackend::start(
        descriptor(),
        config,
        ParakeetDeps {
            registry: registry.clone(),
            residency: Residency::Lazy,
            factory: Arc::new(Factory),
            metrics: Arc::new(EngineMetrics::default()),
        },
    )
    .unwrap();
    Card {
        gov,
        events,
        registry,
        backend,
        _fixed: fixed,
    }
}

fn descriptor() -> ModelDescriptor {
    ModelDescriptor {
        engine_id: PARAKEET.to_owned(),
        family: Family::Parakeet,
        runtimes: vec![Runtime::Scriptrs],
        tier: Tier::Default,
        languages: LanguageSet::Codes(vec!["en".to_owned()]),
        english_only: false,
        timestamp_grid_ms: 80,
        ..fake_descriptor()
    }
}

/// One job of one one-second slice through Parakeet, to its window's answer.
fn transcribe(card: &Card, id: u128) {
    let (ctx, _permit) = job_ctx_for(
        id,
        Class::Bulk,
        FairnessKey([1; 16]),
        CancellationToken::new(),
    )
    .unwrap();
    let pcm = Arc::new(FakePcm::complete(vec![0.01; RATE as usize]));
    let windows = vec![WindowSpec {
        index: 0,
        spans: vec![Range {
            start: 0,
            end: RATE,
        }],
    }];
    let (sink, mut stream) = window_channel(4);
    card.backend
        .submit_shared(
            &ctx,
            pcm,
            &AsrOptions::default(),
            Submission { windows, sink },
        )
        .unwrap();
    let (tx, rx) = mpsc::channel();
    std::thread::spawn(move || {
        let _ = tx.send(stream.blocking_recv());
    });
    let outcome = rx.recv_timeout(WAIT).expect("no window result in time");
    outcome.expect("the window channel closed").unwrap();
}

/// Bytes the governor's books hold for `model`.
fn booked(card: &Card, model: &str) -> u64 {
    card.gov
        .snapshot()
        .leases
        .iter()
        .filter(|l| l.model.as_str() == model)
        .map(|l| l.bytes)
        .sum()
}

#[test]
fn parakeet_keeps_its_caches_on_the_books_while_it_is_on_the_card() {
    let card = card();
    transcribe(&card, 1);
    assert_eq!(
        card.registry.state(&ModelId::new(PARAKEET)),
        Some(ModelState::Ready)
    );
    drop(
        card.registry
            .acquire(&ModelId::new(OTHER), card.registry.now())
            .unwrap(),
    );
    // Either Parakeet made room by leaving the card, or the books still hold what it holds.
    if card.registry.state(&ModelId::new(PARAKEET)) == Some(ModelState::Ready) {
        assert!(
            booked(&card, PARAKEET) >= (PARAKEET_WEIGHTS_MB + PARAKEET_CACHE_MB) * MIB,
            "Parakeet is on the card with {} MiB booked, its caches are off the books",
            booked(&card, PARAKEET) / MIB
        );
    }
}

#[test]
fn a_parakeet_slice_never_evicts_the_model_loaded_beside_it_for_a_workspace() {
    let card = card();
    transcribe(&card, 1);
    drop(
        card.registry
            .acquire(&ModelId::new(OTHER), card.registry.now())
            .unwrap(),
    );
    transcribe(&card, 2);
    let for_workspace: Vec<ModelEvent> = card
        .events
        .events()
        .into_iter()
        .filter(|e| matches!(e, ModelEvent::Evicted(_, EvictReason::Workspace)))
        .collect();
    assert!(for_workspace.is_empty(), "{for_workspace:?}");
}

/// A live session holds Parakeet from open to close ([`AsrBackend::hold`]): between two of its
/// windows a load of a higher class waits instead of evicting it, and once the hold is dropped the
/// same load evicts it.
#[test]
fn a_held_parakeet_stays_on_the_card_until_its_hold_is_dropped() {
    let card = card();
    transcribe(&card, 1);
    let hold = card.backend.hold().unwrap();
    let other = ModelId::new(OTHER);
    assert!(
        card.registry.acquire(&other, card.registry.now()).is_err(),
        "the other model loaded by evicting a held Parakeet"
    );
    assert_eq!(
        card.registry.state(&ModelId::new(PARAKEET)),
        Some(ModelState::Ready)
    );
    drop(hold);
    drop(card.registry.acquire(&other, card.registry.now()).unwrap());
    assert_eq!(
        card.registry.state(&ModelId::new(PARAKEET)),
        Some(ModelState::Absent)
    );
}

/// The coordinator's sequence on the 12 GB profile (2026-12-09 ~16:50Z, no live session): ordinary
/// batch jobs routed to Parakeet v3, then a Whisper batch job, then Parakeet again, with speakrs
/// and the text encoders' arena on the card and `embed-minilm-l6` resident. Before the fix every
/// Whisper load took Parakeet's caches off the books and the next Parakeet slice evicted Whisper
/// "for workspace"; the refusals that followed came back for hours.
#[test]
fn parakeet_and_whisper_batch_jobs_take_turns_on_the_12_gb_profile_without_a_workspace_eviction() {
    // `rtx3080ti-12g`: vram_budget_mb 11908, headroom_mb 928, pcm_arena_mb 512.
    let budget = VramBudget {
        vram_budget_mb: 11_908,
        headroom_mb: 928,
        reserved_external_mb: 0,
        pcm_arena_mb: 512,
    };
    // Whisper's resident lease at 8, 4, 2 and 1 groups (GPUM rows: 3049 at the slot's 8 groups).
    let whisper = Other {
        sizes_mb: vec![3049, 2567, 2167, 1960],
    };
    // speakrs-community1 (33 + 4125) and the text arena, from the R6a run's books (1362 MiB
    // fixed beside speakrs, less embed-minilm-l6's own 44).
    let fixed = [("speakrs-community1", 4158), ("text-arena", 1318)];
    let card = card_on(budget, whisper, &fixed, &[("embed-minilm-l6", 44)]);
    let whisper = ModelId::new(OTHER);
    for round in 0..3u128 {
        transcribe(&card, round * 2 + 1);
        let handle = card
            .registry
            .acquire(&whisper, card.registry.now())
            .unwrap_or_else(|e| panic!("round {round}: Whisper was refused: {e}"));
        drop(handle);
        if card.registry.state(&ModelId::new(PARAKEET)) == Some(ModelState::Ready) {
            assert!(
                booked(&card, PARAKEET) >= (PARAKEET_WEIGHTS_MB + PARAKEET_CACHE_MB) * MIB,
                "round {round}: Parakeet on the card with its caches off the books"
            );
        }
    }
    let for_workspace: Vec<ModelEvent> = card
        .events
        .events()
        .into_iter()
        .filter(|e| matches!(e, ModelEvent::Evicted(_, EvictReason::Workspace)))
        .collect();
    assert!(for_workspace.is_empty(), "{for_workspace:?}");
}
