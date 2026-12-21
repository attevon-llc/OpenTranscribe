//! The streaming model as a model of the card's registry: the same load, lease and eviction
//! path every batch model takes ([`ModelRegistry`]), so the streaming weights are counted by the
//! card's VRAM governor. Lazy (`live.streaming.residency`): loaded on first use and given back
//! when idle. Pinned: loaded when registered and never evicted.
//!
//! - A session **claims** the model when it opens ([`Claim`]): the registry's room check (a card
//!   that can never hold the weights answers `busy`, `vram`) and a [`WorkGuard`], so the model is
//!   never evicted while a session lives, between its utterances too. A model that is not loaded
//!   starts loading then, on the tokio blocking pool ([`ModelRegistry::acquire`], which makes room
//!   by evicting idle models first): the session task does not block, and the engine's thread,
//!   which every session of the lookahead shares, does not wait for the load either. One load
//!   runs at a time per model.
//! - Its first stream opens on the engine's thread and holds a [`ModelHandle`] while it is open.
//!   The thread never runs a load: while the model is not on the card the open starts its load on
//!   the session's runtime and answers `busy`, `model_loading`, and the session's audio waits for
//!   it. Only without a tokio runtime (tools, tests) does the first stream load the model there.
//! - Once no session holds it, a lazy model is given back at once ([`Release`],
//!   [`ModelRegistry::release_if_idle`]): live captions load it only while they are used.
//! - It offers sessions only while it has room ([`ModelRegistry::has_room`]) beside the chosen
//!   offline Whisper model the session names (`has_room_beside`, owner ruling 2026-12-21): without
//!   it the session runs on that Whisper model instead of waiting. A session waits for the model
//!   to load before `ready` (`loaded`); one whose room was taken meanwhile, or whose load failed,
//!   moves to Whisper too.

use std::any::Any;
use std::marker::PhantomData;
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant};

use ot_engine_asr::parakeet::words::Token;
use ot_engine_core::Class;
use ot_engine_gpu::{
    Group, IdleReaper, Keep, Lease, LoadError, LoadedModel, ModelHandle, ModelId, ModelLoader,
    ModelRegistry, ModelSpec, ModelState, RegistryError, Residency, WorkGuard,
};
use ot_engine_live::asr::LoadWait;
use ot_engine_live::asr::streaming::StreamingBackend;
use ot_engine_live::error::LiveError;
use ot_engine_live::protocol::BusyReason;
use tokio::sync::watch;

use super::{READY_LEAD_SAMPLES, StreamingSettings, chunk_samples, model_id};

/// The longest pause between two tries while a pinned model waits for room at start.
const PINNED_LOAD_POLL: Duration = Duration::from_millis(250);

/// The loader a model is opened with: blocking, on the thread that asked for it first.
type Load<M> = Box<dyn Fn() -> Result<M, LoadError> + Send + Sync>;

/// The registry's adapter: leases `bytes` for the weights and runs `load`.
struct StreamingLoader<M> {
    bytes: u64,
    load: Load<M>,
}

/// A loaded model, as the registry holds it.
struct Loaded<M>(M);

impl<M: Send + Sync + 'static> LoadedModel for Loaded<M> {
    fn as_any(&self) -> &dyn Any {
        self
    }
}

impl<M: Send + Sync + 'static> ModelLoader for StreamingLoader<M> {
    fn weights_bytes(&self) -> u64 {
        self.bytes
    }

    /// The streams' caches are allocated with the model (scriptrs sizes them by `max_streams`);
    /// each session's share is leased at admission (`live.stream_vram_mb`).
    fn workspace_bytes(&self, _class: u32) -> u64 {
        0
    }

    fn load(&self, _weights: &Lease) -> Result<Arc<dyn LoadedModel>, LoadError> {
        Ok(Arc::new(Loaded((self.load)()?)))
    }

    fn unload(&self, model: Arc<dyn LoadedModel>) {
        drop(model);
    }
}

/// The streaming model of one lookahead, registered lazily with the card's registry; the
/// [`StreamingBackend`] the live engine runs. `M` is the loaded model: scriptrs' in the server, a
/// fake in tests.
pub(crate) struct RegistryStreaming<M> {
    registry: ModelRegistry,
    id: ModelId,
    chunk: usize,
    name: String,
    /// The card's idle reaper, held while the engine runs; `None` when idle eviction is off.
    _reaper: Option<Arc<IdleReaper>>,
    /// The model's last load started here, which every claim waiting for the model joins.
    loading: Arc<Mutex<Option<LoadWatch>>>,
    _model: PhantomData<fn() -> M>,
}

impl<M> std::fmt::Debug for RegistryStreaming<M> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("RegistryStreaming")
            .field("id", &self.id)
            .finish_non_exhaustive()
    }
}

/// Registers the streaming model of `settings` (its lookahead, weights lease and residency) with
/// `registry`, in the live class, to be loaded by `load`. A lazy model loads nothing here; a pinned
/// one loads now, waiting for room like every other pinned model at start.
///
/// # Errors
///
/// The model of this lookahead is already registered, or a pinned one cannot be loaded.
pub(crate) fn register<M: Send + Sync + 'static>(
    registry: &ModelRegistry,
    settings: &StreamingSettings,
    reaper: Option<Arc<IdleReaper>>,
    load: impl Fn() -> Result<M, LoadError> + Send + Sync + 'static,
) -> Result<RegistryStreaming<M>, String> {
    let id = model_id(settings.set.name(), settings.lookahead);
    // A recognition model: its lookaheads are one exclusive group, which yields first to every
    // other model on the card (`ModelRegistry::register_exclusive`).
    registry
        .register_exclusive(
            ModelSpec {
                id: id.clone(),
                residency: settings.residency,
                loader: Arc::new(StreamingLoader {
                    bytes: settings.weights_bytes,
                    load: Box::new(load),
                }),
            },
            Class::Live,
            Group::new("live-streaming", Keep::WhileUsed),
        )
        .map_err(|e| e.to_string())?;
    if settings.residency == Residency::Pinned {
        registry
            .acquire_waiting(&id, registry.now(), PINNED_LOAD_POLL)
            .map_err(|e| format!("the pinned streaming model {id} did not load: {e}"))?;
    }
    tracing::info!(model = %id, weights_bytes = settings.weights_bytes, residency = ?settings.residency, "streaming model registered");
    Ok(RegistryStreaming {
        registry: registry.clone(),
        id,
        chunk: chunk_samples(settings.lookahead),
        name: settings.set.name().to_owned(),
        _reaper: reaper,
        loading: Arc::default(),
        _model: PhantomData,
    })
}

/// One load of the model, shared by every claim that waits for it: `None` while it runs, then its
/// outcome.
type LoadWatch = watch::Receiver<Option<Result<(), LiveError>>>;

/// A session's claim on the model: it keeps the model from eviction while the session lives.
pub(crate) struct Claim {
    /// When the session asked: bounds how long its first stream waits for room
    /// (`admission.load_wait_s`).
    since: Instant,
    /// The runtime the session claimed from: the engine's tick thread starts a load there and
    /// never runs one itself. `None` outside a runtime (tools, tests): the first stream loads.
    runtime: Option<tokio::runtime::Handle>,
    /// The load the claim started or joined; `None` when the model was on the card (or with no
    /// runtime).
    load: Option<LoadWatch>,
    _work: WorkGuard,
    /// Dropped after the work guard: the model goes when nothing else holds it.
    _release: Release,
}

/// A stream with the model it runs on, holding the model on the card while it is open.
pub(crate) struct Held<S, M> {
    stream: S,
    model: M,
    handle: ModelHandle,
    _release: Release,
}

/// Gives the model back once the last claim or stream on it ends, so it is loaded only while
/// live captions use it. The unload runs on the blocking pool when there is a tokio runtime (a
/// session task must not block), else on the dropping thread.
struct Release {
    registry: ModelRegistry,
    id: ModelId,
}

impl Drop for Release {
    fn drop(&mut self) {
        let (registry, id) = (self.registry.clone(), self.id.clone());
        let release = move || {
            if registry.release_if_idle(&id) {
                tracing::info!(model = %id, "the streaming model was given back: no live session uses it");
            }
        };
        match tokio::runtime::Handle::try_current() {
            Ok(runtime) => drop(runtime.spawn_blocking(release)),
            Err(_) => release(),
        }
    }
}

impl std::fmt::Debug for Claim {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Claim").finish_non_exhaustive()
    }
}

impl<S, M> std::fmt::Debug for Held<S, M> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Held")
            .field("model", self.handle.id())
            .finish_non_exhaustive()
    }
}

fn failed(e: &RegistryError) -> LiveError {
    LiveError::Failed(e.to_string())
}

impl<M> RegistryStreaming<M> {
    fn release(&self) -> Release {
        Release {
            registry: self.registry.clone(),
            id: self.id.clone(),
        }
    }

    /// Starts loading the model on `runtime`'s blocking pool unless it is on the card, or joins
    /// the load started here that still runs: one load per model, which every waiting claim shares
    /// (a second load would see the first one's eviction in progress as no room). The load waits
    /// out an unload of the model that runs elsewhere (a reconnect while the last session's
    /// release gives it back). The claim's [`WorkGuard`] keeps it loaded afterwards. Returns the
    /// load to wait for; `None` when the model is on the card.
    fn preload(&self, runtime: &tokio::runtime::Handle, since: Instant) -> Option<LoadWatch> {
        if self.registry.state(&self.id) == Some(ModelState::Ready) {
            return None;
        }
        let mut current = self.loading.lock().unwrap_or_else(PoisonError::into_inner);
        if let Some(running) = current.as_ref().filter(|w| w.borrow().is_none()) {
            return Some(running.clone());
        }
        let (done, watch) = watch::channel(None);
        *current = Some(watch.clone());
        drop(current);
        let (registry, id) = (self.registry.clone(), self.id.clone());
        drop(runtime.spawn_blocking(move || {
            let outcome = load(&registry, &id, since);
            if let Err(e) = &outcome {
                tracing::warn!(model = %id, error = %e, "the streaming model did not load at the claim");
            }
            done.send_replace(Some(outcome));
        }));
        Some(watch)
    }
}

/// Loads `id` on the calling thread (blocking) unless it is on the card, waiting out a load or an
/// unload of it that runs elsewhere. It is the model's one load in flight ([`RegistryStreaming::
/// preload`]), so a `Wait` while the model is absent is no room: it fails at once, and the session
/// runs on the chosen offline model instead of waiting; any other refusal is the registry's
/// answer. A load whose claims all ended meanwhile released nothing (a loading
/// model is not idle), so with no claim left the model goes as soon as it is loaded.
fn load(registry: &ModelRegistry, id: &ModelId, since: Instant) -> Result<(), LiveError> {
    loop {
        match registry.acquire(id, since) {
            Ok(handle) => {
                drop(handle);
                if registry.release_if_idle(id) {
                    tracing::info!(model = %id, "the streaming model was given back: its sessions ended while it loaded");
                }
                return Ok(());
            }
            Err(RegistryError::Wait { .. }) if registry.state(id) == Some(ModelState::Absent) => {
                return Err(LiveError::Failed(format!(
                    "{id} has no room beside the chosen offline model now"
                )));
            }
            Err(RegistryError::Wait { retry_after, .. }) => {
                std::thread::sleep(retry_after.min(PINNED_LOAD_POLL));
            }
            Err(e) => return Err(failed(&e)),
        }
    }
}

impl<M> RegistryStreaming<M>
where
    M: StreamingBackend<Hold = ()> + Clone,
{
    fn model_of(&self, handle: &ModelHandle) -> Result<M, LiveError> {
        let model = handle
            .model()
            .as_any()
            .downcast_ref::<Loaded<M>>()
            .map(|l| l.0.clone())
            .ok_or_else(|| LiveError::Failed(format!("{} is not a streaming model", self.id)))?;
        if model.chunk_samples() != self.chunk {
            return Err(LiveError::Failed(format!(
                "{} encodes chunks of {} samples, not the {} its lookahead gives",
                self.id,
                model.chunk_samples(),
                self.chunk
            )));
        }
        Ok(model)
    }
}

impl<M> StreamingBackend for RegistryStreaming<M>
where
    M: StreamingBackend<Hold = ()> + Clone,
{
    type Stream = Held<M::Stream, M>;
    type Hold = Claim;

    fn model(&self) -> &str {
        &self.name
    }

    fn chunk_samples(&self) -> usize {
        self.chunk
    }

    fn has_room(&self) -> bool {
        self.registry.has_room(&self.id)
    }

    /// The session names the deployment's chosen offline models (Whisper, and Parakeet on a
    /// Parakeet deployment): the card keeps them ([`ModelRegistry::keep`]), and the streaming
    /// model has room only beside them.
    fn has_room_beside(&self, chosen: &[String]) -> bool {
        for model in chosen {
            self.registry.keep(&ModelId::new(model));
        }
        self.registry.has_room(&self.id)
    }

    /// Waits for the claim's load (the one load of the model, [`Self::preload`]), so the session's
    /// `ready` names the engine that will run it. A claim made with no runtime loads here.
    fn loaded(&self, claim: &Claim) -> LoadWait {
        let (registry, id, since) = (self.registry.clone(), self.id.clone(), claim.since);
        let joined = claim.load.clone();
        Box::pin(async move {
            if let Some(mut watch) = joined {
                let outcome = watch.wait_for(Option::is_some).await.map(|o| o.clone());
                return outcome
                    .map_err(|_| LiveError::Failed("the streaming model's load stopped".into()))?
                    .unwrap_or(Ok(()));
            }
            if registry.state(&id) == Some(ModelState::Ready) {
                return Ok(());
            }
            tokio::task::spawn_blocking(move || load(&registry, &id, since))
                .await
                .map_err(|e| {
                    LiveError::Failed(format!("the streaming model's load stopped: {e}"))
                })?
        })
    }

    fn hold(&self) -> Result<Claim, LiveError> {
        self.registry.admit(&self.id).map_err(|e| match e {
            RegistryError::NoRoom { .. } => LiveError::Busy(BusyReason::Vram),
            e => failed(&e),
        })?;
        let work = self.registry.work(&self.id).map_err(|e| failed(&e))?;
        let since = self.registry.now();
        let runtime = tokio::runtime::Handle::try_current().ok();
        let load = runtime.as_ref().and_then(|r| self.preload(r, since));
        Ok(Claim {
            since,
            runtime,
            load,
            _work: work,
            _release: self.release(),
        })
    }

    /// Called on the engine's tick thread, which never runs a load: with the model not on the card
    /// the load starts on the session's runtime and the audio waits (`model_loading`). A claim
    /// keeps a loaded model on the card, so the acquire below only counts a stream on it.
    fn open_stream(&self, claim: &Claim, prompt: Option<&str>) -> Result<Self::Stream, LiveError> {
        if let Some(runtime) = &claim.runtime
            && self.registry.state(&self.id) != Some(ModelState::Ready)
        {
            drop(self.preload(runtime, claim.since));
            return Err(LiveError::Busy(BusyReason::ModelLoading));
        }
        let handle = self
            .registry
            .acquire(&self.id, claim.since)
            .map_err(|e| match e {
                // Loading on the blocking pool, or waiting for room: the audio waits.
                RegistryError::Wait { .. } => LiveError::Busy(BusyReason::ModelLoading),
                e => failed(&e),
            })?;
        let model = self.model_of(&handle)?;
        let stream = model.open_stream(&(), prompt)?;
        Ok(Held {
            stream,
            model,
            handle,
            _release: self.release(),
        })
    }

    fn push(&self, held: &mut Self::Stream, audio: &[f32]) -> Result<(), LiveError> {
        held.model.push(&mut held.stream, audio)
    }

    fn finish(&self, held: &mut Self::Stream) -> Result<(), LiveError> {
        held.model.finish(&mut held.stream)
    }

    /// Every open stream holds the model, so all of them run on the one loaded copy.
    fn process(&self, streams: &mut [&mut Self::Stream]) -> Result<usize, LiveError> {
        let Some(model) = streams.first().map(|h| h.model.clone()) else {
            return Ok(0);
        };
        let mut inner: Vec<&mut M::Stream> = streams.iter_mut().map(|h| &mut h.stream).collect();
        model.process(&mut inner)
    }

    fn tokens(&self, held: &Self::Stream) -> Vec<Token> {
        held.model.tokens(&held.stream)
    }

    fn failed(&self, held: &Self::Stream) -> bool {
        held.model.failed(&held.stream)
    }

    fn ready_lead_samples(&self) -> usize {
        READY_LEAD_SAMPLES
    }
}

#[cfg(test)]
mod tests {
    use std::path::PathBuf;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::time::Duration;

    use ot_engine_config::{LiveStreamingPrecision, LiveStreamingSet};
    use ot_engine_gpu::fake::FakeProbe;
    use ot_engine_gpu::{
        EvictingGovernor, Governor, ModelState, RegistrySettings, SystemClock, VramBudget,
    };

    use super::*;

    const MIB: u64 = 1024 * 1024;

    /// Every streaming model the card can load has a `model` label, so its loads reach
    /// `ot_engine_model_loaded` (the real-app run of 2026-12-08 never saw Nemotron there).
    #[test]
    fn every_streaming_model_has_a_metric_label() {
        for set in LiveStreamingSet::ALL {
            for &lookahead in set.lookaheads() {
                let id = model_id(set.name(), lookahead as usize);
                assert!(
                    ot_engine_core::metrics::ModelLabel::from_id(id.as_str()).is_some(),
                    "{id} has no model label"
                );
            }
        }
    }

    /// A loaded model that counts its streams.
    #[derive(Clone)]
    struct Fake {
        chunk: usize,
    }

    impl StreamingBackend for Fake {
        type Stream = ();
        type Hold = ();
        fn model(&self) -> &str {
            "fake"
        }
        fn chunk_samples(&self) -> usize {
            self.chunk
        }
        fn hold(&self) -> Result<(), LiveError> {
            Ok(())
        }
        fn open_stream(&self, (): &(), _prompt: Option<&str>) -> Result<(), LiveError> {
            Ok(())
        }
        fn push(&self, (): &mut (), _audio: &[f32]) -> Result<(), LiveError> {
            Ok(())
        }
        fn finish(&self, (): &mut ()) -> Result<(), LiveError> {
            Ok(())
        }
        fn process(&self, streams: &mut [&mut ()]) -> Result<usize, LiveError> {
            Ok(streams.len())
        }
        fn tokens(&self, (): &()) -> Vec<Token> {
            Vec::new()
        }
        fn failed(&self, (): &()) -> bool {
            false
        }
    }

    struct Card {
        governor: Arc<EvictingGovernor>,
        registry: ModelRegistry,
        loads: Arc<AtomicUsize>,
    }

    /// A card with `budget_mb` of VRAM and no minimum residency, so idle models go at once.
    fn card(budget_mb: u64) -> Card {
        let budget = VramBudget {
            vram_budget_mb: budget_mb,
            headroom_mb: 0,
            reserved_external_mb: 0,
            pcm_arena_mb: 0,
        };
        let probe = Arc::new(FakeProbe::new(64 * 1024 * MIB, 64 * 1024 * MIB));
        let governor = Arc::new(EvictingGovernor::new(budget, probe).unwrap());
        let registry = ModelRegistry::new(
            Arc::clone(&governor),
            Arc::new(SystemClock),
            RegistrySettings {
                min_residency: Duration::ZERO,
                load_wait: Duration::from_secs(1),
                load_order: Vec::new(),
            },
        );
        Card {
            governor,
            registry,
            loads: Arc::default(),
        }
    }

    fn settings(lookahead: usize, weights_mb: u64) -> StreamingSettings {
        StreamingSettings {
            set: LiveStreamingSet::NemotronEn,
            dir: PathBuf::from("/nowhere"),
            lookahead,
            precision: LiveStreamingPrecision::Fp16,
            max_streams: 4,
            max_batch: 4,
            weights_bytes: weights_mb * MIB,
            residency: Residency::Lazy,
        }
    }

    fn streaming(card: &Card, lookahead: usize, weights_mb: u64) -> RegistryStreaming<Fake> {
        let loads = Arc::clone(&card.loads);
        let chunk = chunk_samples(lookahead);
        register(
            &card.registry,
            &settings(lookahead, weights_mb),
            None,
            move || {
                loads.fetch_add(1, Ordering::SeqCst);
                Ok(Fake { chunk })
            },
        )
        .unwrap()
    }

    #[test]
    fn a_claim_loads_nothing_and_the_first_stream_loads_the_model_once_under_its_lease() {
        let card = card(4_000);
        let s = streaming(&card, 6, 2_358);
        assert_eq!(s.chunk_samples(), 8_960, "560 ms at lookahead 6");
        let claim = s.hold().unwrap();
        assert_eq!(card.loads.load(Ordering::SeqCst), 0);
        assert_eq!(
            card.registry
                .state(&model_id("nemotron-speech-streaming-en-0_6b", 6)),
            Some(ModelState::Absent)
        );
        assert_eq!(card.governor.snapshot().leased_weights_bytes, 0);

        let mut a = s.open_stream(&claim, None).unwrap();
        let mut b = s.open_stream(&s.hold().unwrap(), None).unwrap();
        assert_eq!(
            card.loads.load(Ordering::SeqCst),
            1,
            "one copy for every stream"
        );
        assert_eq!(card.governor.snapshot().leased_weights_bytes, 2_358 * MIB);
        assert_eq!(s.process(&mut [&mut a, &mut b]).unwrap(), 2);
    }

    /// A pinned model loads when it is registered, before any session, and no idle sweep takes it
    /// back; a model that cannot be held at start fails the registration instead of loading later.
    #[test]
    fn a_pinned_model_loads_at_registration_and_is_never_evicted() {
        let card = card(4_000);
        let loads = Arc::clone(&card.loads);
        let id = model_id("nemotron-speech-streaming-en-0_6b", 6);
        let pinned = StreamingSettings {
            residency: Residency::Pinned,
            ..settings(6, 2_358)
        };
        let s = register(&card.registry, &pinned, None, move || {
            loads.fetch_add(1, Ordering::SeqCst);
            Ok(Fake {
                chunk: chunk_samples(6),
            })
        })
        .unwrap();
        assert_eq!(
            card.loads.load(Ordering::SeqCst),
            1,
            "loaded before a claim"
        );
        assert_eq!(card.registry.state(&id), Some(ModelState::Ready));
        assert_eq!(card.governor.snapshot().leased_weights_bytes, 2_358 * MIB);
        assert!(card.registry.evict_idle(Duration::ZERO).is_empty());
        let claim = s.hold().unwrap();
        drop(s.open_stream(&claim, None).unwrap());
        drop(claim);
        assert!(card.registry.evict_idle(Duration::ZERO).is_empty());
        assert_eq!(
            card.loads.load(Ordering::SeqCst),
            1,
            "one copy, still loaded"
        );
    }

    /// In the server a session's claim starts the load on the blocking pool, so the model is
    /// loading while the session's first audio is still arriving, and the tick thread (which
    /// every session of the lookahead shares) never waits for the load.
    #[tokio::test]
    async fn a_claim_starts_the_load_off_the_session_task_before_any_stream_opens() {
        let card = card(4_000);
        let s = streaming(&card, 6, 2_358);
        let id = model_id("nemotron-speech-streaming-en-0_6b", 6);
        let claim = s.hold().unwrap();
        let give_up = Instant::now() + Duration::from_secs(5);
        while card.registry.state(&id) != Some(ModelState::Ready) {
            assert!(Instant::now() < give_up, "the claim did not load the model");
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
        assert_eq!(card.loads.load(Ordering::SeqCst), 1);
        // A second claim on the loaded model loads nothing, and the stream uses the one copy.
        let other = s.hold().unwrap();
        drop(s.open_stream(&claim, None).unwrap());
        drop(s.open_stream(&other, None).unwrap());
        assert_eq!(card.loads.load(Ordering::SeqCst), 1);
    }

    #[test]
    fn a_held_model_stays_between_streams_and_an_idle_one_gives_its_lease_back() {
        let card = card(4_000);
        let s = streaming(&card, 6, 2_358);
        let claim = s.hold().unwrap();
        drop(s.open_stream(&claim, None).unwrap());
        // Between two utterances the session still holds the model.
        assert!(card.registry.evict_idle(Duration::ZERO).is_empty());
        assert_eq!(
            card.registry
                .state(&model_id("nemotron-speech-streaming-en-0_6b", 6)),
            Some(ModelState::Ready)
        );
        // The session's end gives it back at once: live captions load it only while used.
        drop(claim);
        assert_eq!(
            card.registry
                .state(&model_id("nemotron-speech-streaming-en-0_6b", 6)),
            Some(ModelState::Absent)
        );
        assert_eq!(card.governor.snapshot().leased_weights_bytes, 0);
        // The next session loads it again.
        let claim = s.hold().unwrap();
        drop(s.open_stream(&claim, None).unwrap());
        assert_eq!(card.loads.load(Ordering::SeqCst), 2);
    }

    /// A session that ends while the model it claimed is still loading (the client went away)
    /// leaves no claim behind: the model is given back as soon as its load ends, not kept loaded
    /// for nobody until the idle reaper or another load takes it.
    #[tokio::test(flavor = "multi_thread")]
    async fn a_model_whose_last_claim_ended_while_it_loaded_is_given_back_once_loaded() {
        let card = card(4_000);
        let (go, wait) = std::sync::mpsc::channel::<()>();
        let wait = Mutex::new(wait);
        let s = register(&card.registry, &settings(6, 2_358), None, move || {
            // A closed channel (the test ended) also lets the load finish.
            let _ = wait.lock().unwrap_or_else(PoisonError::into_inner).recv();
            Ok(Fake {
                chunk: chunk_samples(6),
            })
        })
        .unwrap();
        let id = model_id("nemotron-speech-streaming-en-0_6b", 6);
        let until = |state: ModelState| {
            let registry = card.registry.clone();
            let id = id.clone();
            async move {
                let give_up = Instant::now() + Duration::from_secs(5);
                while registry.state(&id) != Some(state) {
                    if Instant::now() > give_up {
                        return false;
                    }
                    tokio::time::sleep(Duration::from_millis(5)).await;
                }
                true
            }
        };
        let claim = s.hold().unwrap();
        assert!(
            until(ModelState::Loading).await,
            "the claim started the load"
        );
        drop(claim);
        go.send(()).unwrap();
        assert!(
            until(ModelState::Absent).await,
            "the model is given back once its load ends: {:?}",
            card.registry.state(&id)
        );
        assert_eq!(card.governor.snapshot().leased_weights_bytes, 0);
    }

    /// A Whisper model of `mib` registered as the engine registers it, in the chosen group.
    fn whisper(card: &Card, mib: u64) -> ModelId {
        let id = ModelId::new("whisper-small");
        card.registry
            .register_exclusive(
                ModelSpec {
                    id: id.clone(),
                    residency: Residency::Lazy,
                    loader: Arc::new(StreamingLoader {
                        bytes: mib * MIB,
                        load: Box::new(|| Ok(())),
                    }),
                },
                Class::Interactive,
                Group::new("whisper", Keep::Chosen),
            )
            .unwrap();
        id
    }

    /// The session names the chosen Whisper model (`wm`): the streaming model has room only
    /// beside it, whether it is on the card or not, and the session's wait for its model fails at
    /// once when there is none, so the session runs on Whisper instead of waiting.
    #[tokio::test(flavor = "multi_thread")]
    async fn the_streaming_model_has_room_only_beside_the_chosen_whisper() {
        let card = card(4_000);
        let small = whisper(&card, 2_000);
        let s = streaming(&card, 6, 2_358);
        assert!(
            s.has_room_beside(&[]),
            "no chosen model named: the card is free"
        );
        assert!(
            !s.has_room_beside(&["whisper-small".to_owned()]),
            "2000 + 2358 > 4000"
        );
        drop(card.registry.acquire(&small, card.registry.now()).unwrap());
        assert!(
            !s.has_room_beside(&["whisper-small".to_owned()]),
            "loaded and idle, still kept"
        );
        let claim = s.hold().unwrap();
        let err = s.loaded(&claim).await.unwrap_err();
        assert!(err.to_string().contains("no room"), "{err}");
        assert_eq!(card.registry.state(&small), Some(ModelState::Ready));
    }

    /// Takes a quarter second to give its memory back, so another load runs into its eviction.
    struct SlowUnload(u64);

    impl ModelLoader for SlowUnload {
        fn weights_bytes(&self) -> u64 {
            self.0 * MIB
        }
        fn workspace_bytes(&self, _class: u32) -> u64 {
            0
        }
        fn load(&self, _weights: &Lease) -> Result<Arc<dyn LoadedModel>, LoadError> {
            Ok(Arc::new(Loaded(())))
        }
        fn unload(&self, model: Arc<dyn LoadedModel>) {
            std::thread::sleep(Duration::from_millis(250));
            drop(model);
        }
    }

    /// 12 GB-like: the streaming model has room only once an idle Parakeet model is given back.
    /// The claim's load evicts it; the session's wait for its model joins that one load instead of
    /// running a second one that sees the eviction in progress, reads it as no room and sends the
    /// session to Whisper while the first load finishes for nobody.
    #[tokio::test(flavor = "multi_thread")]
    async fn the_sessions_wait_joins_the_claims_load_through_an_eviction() {
        let card = card(4_000);
        let parakeet = ModelId::new("parakeet");
        card.registry
            .register_exclusive(
                ModelSpec {
                    id: parakeet.clone(),
                    residency: Residency::Lazy,
                    loader: Arc::new(SlowUnload(2_000)),
                },
                Class::Bulk,
                Group::new("parakeet", Keep::Idle),
            )
            .unwrap();
        drop(
            card.registry
                .acquire(&parakeet, card.registry.now())
                .unwrap(),
        );
        let s = streaming(&card, 6, 2_358);
        let claim = s.hold().unwrap();
        // The claim's load is giving the Parakeet model back when the session starts to wait.
        tokio::time::sleep(Duration::from_millis(50)).await;
        StreamingBackend::loaded(&s, &claim).await.unwrap();
        let id = model_id("nemotron-speech-streaming-en-0_6b", 6);
        assert_eq!(card.registry.state(&id), Some(ModelState::Ready));
        assert_eq!(card.registry.state(&parakeet), Some(ModelState::Absent));
        assert_eq!(card.loads.load(Ordering::SeqCst), 1, "one load");
    }

    /// With room, the session's wait ends once the model is loaded, and the claim keeps it.
    #[tokio::test(flavor = "multi_thread")]
    async fn a_session_waits_for_its_model_and_the_claim_keeps_it() {
        let card = card(4_000);
        let s = streaming(&card, 6, 2_358);
        let claim = s.hold().unwrap();
        s.loaded(&claim).await.unwrap();
        let id = model_id("nemotron-speech-streaming-en-0_6b", 6);
        assert_eq!(card.registry.state(&id), Some(ModelState::Ready));
        assert!(card.registry.evict_idle(Duration::ZERO).is_empty());
        assert_eq!(
            card.loads.load(Ordering::SeqCst),
            1,
            "one load, claim and wait together"
        );
    }

    /// The engine's tick thread, which every session of a lookahead shares, never runs a load
    /// itself: a session whose model is not on the card and not loading (its claim's load failed,
    /// or a reconnect found the model being given back) has the load started on the session's
    /// runtime, and its audio waits for it.
    #[tokio::test(flavor = "multi_thread")]
    async fn the_tick_thread_never_runs_a_load_itself() {
        let card = card(4_000);
        let (go, wait) = std::sync::mpsc::channel::<()>();
        let wait = Mutex::new(wait);
        let attempts = Arc::new(AtomicUsize::new(0));
        let tries = Arc::clone(&attempts);
        let s = Arc::new(
            register(&card.registry, &settings(6, 2_358), None, move || {
                if tries.fetch_add(1, Ordering::SeqCst) == 0 {
                    return Err(LoadError::Failed("the first load fails".into()));
                }
                let _ = wait.lock().unwrap_or_else(PoisonError::into_inner).recv();
                Ok(Fake {
                    chunk: chunk_samples(6),
                })
            })
            .unwrap(),
        );
        let id = model_id("nemotron-speech-streaming-en-0_6b", 6);
        let claim = Arc::new(s.hold().unwrap());
        let give_up = Instant::now() + Duration::from_secs(5);
        while attempts.load(Ordering::SeqCst) < 1
            || card.registry.state(&id) != Some(ModelState::Absent)
        {
            assert!(Instant::now() < give_up, "the claim's load did not run");
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
        // The tick thread: a plain OS thread with no runtime.
        let (tx, rx) = std::sync::mpsc::channel();
        let (tick, held) = (Arc::clone(&s), Arc::clone(&claim));
        std::thread::spawn(move || {
            let _ = tx.send(tick.open_stream(&held, None).map(drop));
        });
        let first = rx
            .recv_timeout(Duration::from_secs(2))
            .expect("the tick thread blocked on a load");
        assert!(
            matches!(first, Err(LiveError::Busy(BusyReason::ModelLoading))),
            "{first:?}"
        );
        go.send(()).unwrap();
        while card.registry.state(&id) != Some(ModelState::Ready) {
            assert!(
                Instant::now() < give_up + Duration::from_secs(5),
                "no load started"
            );
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
        drop(s.open_stream(&claim, None).unwrap());
        assert_eq!(attempts.load(Ordering::SeqCst), 2);
    }

    #[test]
    fn a_card_that_can_never_hold_the_weights_answers_busy_for_memory() {
        let card = card(1_000);
        let s = streaming(&card, 6, 2_358);
        assert!(matches!(s.hold(), Err(LiveError::Busy(BusyReason::Vram))));
        assert_eq!(card.loads.load(Ordering::SeqCst), 0);
    }

    #[test]
    fn each_lookahead_is_its_own_model_and_a_model_with_other_chunks_is_refused() {
        let card = card(8_000);
        let six = streaming(&card, 6, 1_000);
        let one = streaming(&card, 1, 1_000);
        assert_eq!(one.chunk_samples(), 2_560, "160 ms at lookahead 1");
        drop(six.open_stream(&six.hold().unwrap(), None).unwrap());
        drop(one.open_stream(&one.hold().unwrap(), None).unwrap());
        assert_eq!(card.loads.load(Ordering::SeqCst), 2);
        assert!(
            register(&card.registry, &settings(6, 1_000), None, || Ok(Fake {
                chunk: 1
            }))
            .is_err(),
            "a lookahead is registered once"
        );

        let wrong = register(&card.registry, &settings(13, 1_000), None, || {
            Ok(Fake { chunk: 1 })
        })
        .unwrap();
        let err = wrong.open_stream(&wrong.hold().unwrap(), None).unwrap_err();
        assert!(err.to_string().contains("17920"), "{err}");
    }
}
