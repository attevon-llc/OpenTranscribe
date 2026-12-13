//! The live-open cap of this engine's card: the VRAM and slot-count admission that
//! sits in front of every live session, and the gate it drives on the card's model runners.
//! The cap itself is `ot_engine_gpu::sched`; this adapts it to `ot-engine-live`'s
//! [`SessionAdmission`], which cannot depend on the GPU crate.
//!
//! Up to `live.reserved_streams` sessions are admitted from the governor's live reserve whatever
//! batch work holds; a session beyond it on a full card makes the card's batch work give way
//! (idle models evicted, batch caps halved, a bounded wait for a unit to end) before it is refused
//! `busy` (vram) (`ot_engine_gpu::sched`'s `yielding` module).
//!
//! With `live.control = "aimd"` the card also runs the live control loop beside the
//! gate: it shrinks the batch share while live latency is over its budget, fed by the live
//! engines' tick latencies ([`observe_tick`]), and reports to `ot_engine_sched_*`.

use std::sync::Arc;
use std::time::Duration;

use ot_engine_config::{EngineConfig, LiveConfig, LiveControl};
use ot_engine_core::metrics::{
    EngineMetrics, ModelLabel, ModelLabels, SchedAdjustLabels, SchedDirection,
};
use ot_engine_gpu::ModelId;
use ot_engine_gpu::batcher::LiveShare;
use ot_engine_gpu::governor::Governor;
use ot_engine_gpu::runner::Gate;
use ot_engine_gpu::sched::{
    Adjust, Aimd, AimdConfig, BatchYield, ControlSink, LatencyRecorder, LiveOpenCap,
    LiveOpenCapConfig, LiveRefusal, Signal, drive_control, drive_gates,
};
use ot_engine_live::asr::streaming::TickObserver;
use ot_engine_live::protocol::{BusyReason, LiveEngineKind};
use ot_engine_live::service::SessionAdmission;
use tokio_util::sync::CancellationToken;
use tokio_util::task::TaskTracker;

const MIB: u64 = 1024 * 1024;

/// The slots of each engine kind this engine serves: the configured counts, except that the
/// NVIDIA streaming engine's `live.max_streams` count only while that engine runs
/// (`streaming`). A set that is not provisioned leaves it out, and its slots must then be neither
/// offered nor counted against the card.
pub(crate) fn slot_counts(cfg: &LiveConfig, streaming: bool) -> [(LiveEngineKind, u32); 3] {
    [
        (
            LiveEngineKind::NvidiaStreaming,
            if streaming { cfg.max_streams } else { 0 },
        ),
        (LiveEngineKind::Parakeet, cfg.max_redecode_sessions.parakeet),
        (LiveEngineKind::Whisper, cfg.max_redecode_sessions.whisper),
    ]
}

/// The live reserve for the slots this engine serves ([`slot_counts`]): `live.reserved_streams`
/// sessions (`max_streams` when unset), never more than those slots, of `live.stream_vram_mb`.
pub(crate) fn reserve_bytes(cfg: &LiveConfig, slots: &[(LiveEngineKind, u32)]) -> u64 {
    let served = slots
        .iter()
        .fold(0_u32, |sum, (_, n)| sum.saturating_add(*n));
    u64::from(cfg.reserved_sessions().min(served))
        .saturating_mul(cfg.stream_vram_mb)
        .saturating_mul(MIB)
}

/// The cap over the card's governor, with the gate of its runners.
pub(crate) struct CardCap {
    cap: Arc<LiveOpenCap>,
    gate: Arc<Gate>,
    control: Option<(Arc<Aimd>, Arc<dyn ControlSink>)>,
}

/// The control loop `live.control` asks for: `None` for "static".
///
/// # Errors
///
/// Settings the loop cannot run with (validation refuses them first).
pub(crate) fn control(cfg: &LiveConfig) -> Result<Option<Arc<Aimd>>, String> {
    if cfg.control == LiveControl::Static {
        return Ok(None);
    }
    let a = &cfg.aimd;
    Aimd::new(AimdConfig {
        window: Duration::from_millis(a.window_ms),
        steps: a.steps,
        recover_windows: a.recover_windows,
        min_samples: a.min_samples,
        signals: a
            .budget_ms
            .iter()
            .map(|(name, &ms)| Signal {
                name: name.clone(),
                budget: Duration::from_millis(ms),
            })
            .collect(),
    })
    .map(Some)
    .map_err(|e| format!("live.aimd: {e}"))
}

/// A live engine's latency observer (the streaming engine's tick, a re-decode engine's window):
/// `record` (its latency histogram), and the control loop's recorder when the loop watches this
/// engine.
pub(crate) fn observe_tick(
    record: impl Fn(Duration) + Send + Sync + 'static,
    loop_latency: Option<LatencyRecorder>,
) -> TickObserver {
    Arc::new(move |d| {
        record(d);
        if let Some(r) = &loop_latency {
            r.record(d);
        }
    })
}

/// The loop's metrics: `ot_engine_sched_adjust_total{direction}` and
/// `ot_engine_sched_batch_cap{model}` for every labelled model with a live-open cap.
struct SchedMetrics {
    metrics: Arc<EngineMetrics>,
    models: Vec<(ModelLabels, u32)>,
}

impl SchedMetrics {
    fn new(config: &EngineConfig, metrics: &Arc<EngineMetrics>) -> Self {
        let m = &config.models;
        let mut caps = vec![
            (
                m.whisper_large_v3_turbo.native.model.as_str(),
                m.whisper_large_v3_turbo.batching.live_open_max_batch,
            ),
            (
                "parakeet-tdt-0_6b-v3",
                m.parakeet_tdt_0_6b_v3.batching.live_open_max_batch,
            ),
            (
                "parakeet-tdt-0_6b-v2",
                m.parakeet_tdt_0_6b_v2.batching.live_open_max_batch,
            ),
        ];
        caps.extend(
            m.parakeet_tdt_ctc_110m
                .as_ref()
                .map(|l| ("parakeet-tdt-ctc-110m", l.batching.live_open_max_batch)),
        );
        // A model no lane has given a label is left out rather than recorded under a free string.
        let models = caps
            .into_iter()
            .filter_map(|(id, cap)| {
                let model = ModelLabel::from_id(id)?;
                Some((ModelLabels { model }, cap))
            })
            .collect();
        Self {
            metrics: Arc::clone(metrics),
            models,
        }
    }
}

impl ControlSink for SchedMetrics {
    fn share(&self, share: LiveShare) {
        for (labels, cap) in &self.models {
            self.metrics
                .live
                .sched_batch_cap
                .get_or_create(labels)
                .set(i64::from(share.of(*cap)));
        }
    }

    fn adjusted(&self, adjust: Adjust) {
        let direction = match adjust {
            Adjust::Shrink { .. } => SchedDirection::Shrink,
            Adjust::Grow { .. } => SchedDirection::Grow,
        };
        self.metrics
            .live
            .sched_adjust
            .get_or_create(&SchedAdjustLabels { direction })
            .inc();
    }
}

impl CardCap {
    /// A cap admitting up to `slots` sessions in total ([`slot_counts`]), each leasing
    /// `live.stream_vram_mb` from `governor` (from its live reserve first); `batch` (the card's
    /// model registry) gives way to a session beyond the reserve.
    pub(crate) fn new(
        cfg: &LiveConfig,
        slots: &[(LiveEngineKind, u32)],
        governor: &Arc<dyn Governor>,
        batch: Option<Arc<dyn BatchYield>>,
    ) -> Self {
        let max_sessions = slots
            .iter()
            .fold(0_u32, |sum, (_, n)| sum.saturating_add(*n));
        Self {
            cap: LiveOpenCap::new(
                LiveOpenCapConfig {
                    max_sessions,
                    session_bytes: cfg.stream_vram_mb.saturating_mul(MIB),
                    model: ModelId::new("live-session"),
                    yield_wait: Duration::from_millis(cfg.yield_wait_ms),
                },
                Arc::clone(governor),
                batch,
            ),
            gate: governor.live_gate(),
            control: None,
        }
    }

    /// Runs `aimd` on this card's gate, reporting to `metrics`.
    pub(crate) fn with_control(
        mut self,
        aimd: Arc<Aimd>,
        config: &EngineConfig,
        metrics: &Arc<EngineMetrics>,
    ) -> Self {
        self.control = Some((aimd, Arc::new(SchedMetrics::new(config, metrics))));
        self
    }

    /// Keeps the card's runner gate open exactly while a session is, and runs the control loop
    /// when there is one, until `stop`.
    pub(crate) fn spawn_gate(&self, tasks: &TaskTracker, stop: &CancellationToken) {
        let drive = drive_gates(self.cap.subscribe(), vec![Arc::clone(&self.gate)]);
        let gate_stop = stop.clone();
        tasks.spawn(async move {
            tokio::select! {
                () = drive => {}
                () = gate_stop.cancelled() => {}
            }
        });
        if let Some((aimd, sink)) = &self.control {
            let run = drive_control(
                Arc::clone(aimd),
                self.cap.subscribe(),
                vec![Arc::clone(&self.gate)],
                Arc::clone(sink),
            );
            let stop = stop.clone();
            tasks.spawn(async move {
                tokio::select! {
                    () = run => {}
                    () = stop.cancelled() => {}
                }
            });
        }
    }
}

#[async_trait::async_trait]
impl SessionAdmission for CardCap {
    async fn admit(&self) -> Result<Box<dyn Send + Sync>, BusyReason> {
        match self.cap.admit().await {
            Ok(permit) => Ok(Box::new(permit)),
            Err(e) => {
                tracing::info!(code = e.code(), reason = %e, "live session refused");
                Err(match e {
                    LiveRefusal::NoVram { .. } => BusyReason::Vram,
                    _ => BusyReason::LiveSlots,
                })
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use ot_engine_config::{LoadInputs, MapEnv};
    use ot_engine_gpu::fake::FakeProbe;
    use ot_engine_gpu::{EvictingGovernor, VramBudget};

    use super::*;

    const GIB: u64 = 1024 * MIB;

    /// The shipped `[live]` section with one slot of each kind.
    fn live(stream_vram_mb: u64) -> LiveConfig {
        let mut live = ot_engine_config::load(&LoadInputs {
            operator_file: None,
            env: &MapEnv::default(),
            gpu: None,
        })
        .unwrap()
        .config
        .live;
        live.max_streams = 1;
        live.max_redecode_sessions.parakeet = 1;
        live.max_redecode_sessions.whisper = 1;
        live.stream_vram_mb = stream_vram_mb;
        live
    }

    /// A governor with `usable_mb` of budget (no headroom) over a card with room to spare.
    fn governor(usable_mb: u64) -> Arc<dyn Governor> {
        let budget = VramBudget {
            vram_budget_mb: usable_mb,
            headroom_mb: 0,
            reserved_external_mb: 0,
            pcm_arena_mb: 0,
        };
        let probe = Arc::new(FakeProbe::new(64 * GIB, 64 * GIB));
        Arc::new(EvictingGovernor::new(budget, probe).unwrap())
    }

    #[tokio::test]
    async fn the_cap_is_the_sum_of_the_slots_of_every_engine_kind_and_says_why_it_refuses() {
        let cfg = live(15);
        let cap = CardCap::new(&cfg, &slot_counts(&cfg, true), &governor(1_000), None);
        let mut held = Vec::new();
        for _ in 0..3 {
            held.push(cap.admit().await.unwrap());
        }
        assert!(matches!(cap.admit().await, Err(BusyReason::LiveSlots)));
        drop(held);
        assert!(
            cap.admit().await.is_ok(),
            "a session that ended gave its slot back"
        );
    }

    #[tokio::test]
    async fn a_session_the_card_cannot_hold_is_refused_for_its_memory() {
        // Three slots, no reserve, but the budget holds one session of 40 MiB.
        let mut cfg = live(40);
        cfg.reserved_streams = Some(0);
        let cap = CardCap::new(&cfg, &slot_counts(&cfg, true), &governor(50), None);
        let _first = cap.admit().await.unwrap();
        assert!(matches!(cap.admit().await, Err(BusyReason::Vram)));
    }

    /// The reserve covers the slots this engine serves: `reserved_streams` (`max_streams` when
    /// unset), at most every served slot.
    #[test]
    fn the_reserve_follows_the_served_slots() {
        let mut cfg = live(15);
        cfg.max_streams = 4;
        assert_eq!(reserve_bytes(&cfg, &slot_counts(&cfg, true)), 4 * 15 * MIB);
        // No streaming set: two re-decode slots served, so two sessions reserved.
        assert_eq!(reserve_bytes(&cfg, &slot_counts(&cfg, false)), 2 * 15 * MIB);
        cfg.reserved_streams = Some(1);
        assert_eq!(reserve_bytes(&cfg, &slot_counts(&cfg, true)), 15 * MIB);
        cfg.reserved_streams = Some(0);
        assert_eq!(reserve_bytes(&cfg, &slot_counts(&cfg, true)), 0);
    }

    /// The wave's refusal (RTX 3080 Ti, Dec 13): batch leases filled the budget and the NVML
    /// sampler shrank it under them. A session inside the reserve is still admitted.
    #[tokio::test]
    async fn a_reserved_session_is_admitted_beside_a_full_batch_load() {
        let cfg = live(15);
        let slots = slot_counts(&cfg, true);
        let budget = VramBudget {
            vram_budget_mb: 1_000,
            headroom_mb: 0,
            reserved_external_mb: 0,
            pcm_arena_mb: 0,
        };
        let gov = Arc::new(
            EvictingGovernor::new(budget, Arc::new(FakeProbe::new(64 * GIB, 64 * GIB))).unwrap(),
        );
        gov.set_live_reserve(reserve_bytes(&cfg, &slots));
        let _batch = gov
            .lease_workspace(&ModelId::new("batch"), gov.available_bytes())
            .unwrap();
        gov.observe_external(100 * MIB);
        let dyn_gov: Arc<dyn Governor> = gov.clone();
        let cap = CardCap::new(&cfg, &slots, &dyn_gov, None);
        let _reserved = cap.admit().await.unwrap();
        assert!(matches!(cap.admit().await, Err(BusyReason::Vram)));
    }

    #[test]
    fn streaming_slots_count_only_while_the_streaming_engine_runs() {
        let cfg = live(15);
        assert_eq!(
            slot_counts(&cfg, true),
            [
                (LiveEngineKind::NvidiaStreaming, 1),
                (LiveEngineKind::Parakeet, 1),
                (LiveEngineKind::Whisper, 1),
            ]
        );
        // `max_streams` set but the set not provisioned: no streaming slot is offered or counted.
        let slots = slot_counts(&cfg, false);
        assert_eq!(slots[0], (LiveEngineKind::NvidiaStreaming, 0));
        let cap = CardCap::new(&cfg, &slots, &governor(1_000), None);
        let rt = tokio::runtime::Builder::new_current_thread()
            .build()
            .unwrap();
        let held: Vec<_> = (0..2).map(|_| rt.block_on(cap.admit()).unwrap()).collect();
        assert!(matches!(
            rt.block_on(cap.admit()),
            Err(BusyReason::LiveSlots)
        ));
        drop(held);
    }

    /// The shipped configuration with one streaming slot and the control loop on.
    fn with_aimd() -> EngineConfig {
        let mut c = ot_engine_config::load(&LoadInputs {
            operator_file: None,
            env: &MapEnv::default(),
            gpu: None,
        })
        .unwrap()
        .config;
        c.live.max_streams = 1;
        c.live.control = LiveControl::Aimd;
        c
    }

    #[test]
    fn the_control_loop_runs_only_when_live_control_asks_for_it() {
        assert!(control(&live(15)).unwrap().is_none(), "static by default");
        let aimd = control(&with_aimd().live).unwrap().unwrap();
        assert!(aimd.recorder("nvidia_streaming").is_some());
        assert!(
            aimd.recorder("whisper").is_none(),
            "only budgeted engines are watched"
        );
        assert_eq!(aimd.window(), Duration::from_secs(2));
    }

    #[test]
    fn a_tick_feeds_its_histogram_and_the_control_loop() {
        use std::sync::atomic::{AtomicU64, Ordering};

        let aimd = control(&with_aimd().live).unwrap().unwrap();
        let seen = Arc::new(AtomicU64::new(0));
        let counted = Arc::clone(&seen);
        let observe = observe_tick(
            move |_| {
                counted.fetch_add(1, Ordering::Relaxed);
            },
            aimd.recorder("nvidia_streaming"),
        );
        for _ in 0..10 {
            observe(Duration::from_millis(400));
        }
        assert_eq!(seen.load(Ordering::Relaxed), 10);
        assert_eq!(
            aimd.judge(),
            Some(Adjust::Shrink { from: 16, to: 8 }),
            "ticks over the 150 ms budget reached the loop"
        );
        let plain = observe_tick(|_| {}, None);
        plain(Duration::from_millis(400));
    }

    /// The card's gate shrinks when the streaming tick is over budget, and the change is counted
    /// and exported. A real clock with a short window, every wait bounded.
    #[tokio::test]
    async fn the_loop_shrinks_the_card_gate_and_reports_it() {
        let mut config = with_aimd();
        config.live.aimd.window_ms = 20;
        config
            .models
            .whisper_large_v3_turbo
            .batching
            .live_open_max_batch = 8;
        let gov = governor(1_000);
        let metrics = Arc::new(EngineMetrics::default());
        let aimd = control(&config.live).unwrap().unwrap();
        let rec = aimd.recorder("nvidia_streaming").unwrap();
        let cap = CardCap::new(&config.live, &slot_counts(&config.live, true), &gov, None)
            .with_control(aimd, &config, &metrics);
        let _session = cap.admit().await.unwrap();
        for _ in 0..10 {
            rec.record(Duration::from_millis(400));
        }
        let tasks = TaskTracker::new();
        let stop = CancellationToken::new();
        cap.spawn_gate(&tasks, &stop);
        let gate = gov.live_gate();
        let half = LiveShare::of_steps(8, 16);
        for _ in 0..200 {
            if gate.live_share() == half {
                break;
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
        assert_eq!(gate.live_share(), half);
        let shrinks = metrics
            .live
            .sched_adjust
            .get_or_create(&SchedAdjustLabels {
                direction: SchedDirection::Shrink,
            })
            .get();
        assert_eq!(shrinks, 1);
        let whisper = ModelLabels {
            model: ModelLabel::WhisperLargeV3Turbo,
        };
        assert_eq!(
            metrics.live.sched_batch_cap.get_or_create(&whisper).get(),
            4,
            "half of a live-open cap of 8"
        );
        stop.cancel();
        tasks.close();
        tokio::time::timeout(Duration::from_secs(5), tasks.wait())
            .await
            .unwrap();
    }
}
