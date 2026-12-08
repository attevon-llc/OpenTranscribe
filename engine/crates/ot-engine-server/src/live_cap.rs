//! The live-open cap of this engine's card (L4-D1): the VRAM and slot-count admission that
//! sits in front of every live session, and the gate it drives on the card's model runners.
//! The cap itself is `ot_engine_gpu::sched`; this adapts it to `ot-engine-live`'s
//! [`SessionAdmission`], which cannot depend on the GPU crate.
//!
//! With `live.control = "aimd"` the card also runs the live control loop (L4-D2) beside the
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
#[cfg(any(test, feature = "parakeet"))]
use ot_engine_gpu::sched::LatencyRecorder;
use ot_engine_gpu::sched::{
    Adjust, Aimd, AimdConfig, ControlSink, LiveOpenCap, LiveOpenCapConfig, LiveRefusal, Signal,
    drive_control, drive_gates,
};
#[cfg(any(test, feature = "parakeet"))]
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

/// A live engine's tick observer: `record` (its latency histogram), and the control loop's
/// recorder when the loop watches this engine. Only the streaming engine reports a tick, and it
/// is built only with scriptrs.
#[cfg(any(test, feature = "parakeet"))]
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
                "whisper-large-v3-turbo",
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
                let model = *ModelLabel::ALL.iter().find(|l| l.as_str() == id)?;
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
    /// `live.stream_vram_mb` from `governor`.
    pub(crate) fn new(
        cfg: &LiveConfig,
        slots: &[(LiveEngineKind, u32)],
        governor: &Arc<dyn Governor>,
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
                },
                Arc::clone(governor),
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

impl SessionAdmission for CardCap {
    fn admit(&self) -> Result<Box<dyn Send + Sync>, BusyReason> {
        match self.cap.admit() {
            Ok(permit) => Ok(Box::new(permit)),
            Err(e) => {
                tracing::info!(code = e.code(), reason = %e, "live session refused");
                Err(match e {
                    LiveRefusal::NoVram(_) => BusyReason::Vram,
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

    #[test]
    fn the_cap_is_the_sum_of_the_slots_of_every_engine_kind_and_says_why_it_refuses() {
        let cfg = live(15);
        let cap = CardCap::new(&cfg, &slot_counts(&cfg, true), &governor(1_000));
        let held: Vec<_> = (0..3).map(|_| cap.admit().unwrap()).collect();
        assert!(matches!(cap.admit(), Err(BusyReason::LiveSlots)));
        drop(held);
        assert!(
            cap.admit().is_ok(),
            "a session that ended gave its slot back"
        );
    }

    #[test]
    fn a_session_the_card_cannot_hold_is_refused_for_its_memory() {
        // Three slots, but the budget holds one session of 40 MiB.
        let cfg = live(40);
        let cap = CardCap::new(&cfg, &slot_counts(&cfg, true), &governor(50));
        let _first = cap.admit().unwrap();
        assert!(matches!(cap.admit(), Err(BusyReason::Vram)));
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
        let cap = CardCap::new(&cfg, &slots, &governor(1_000));
        let held: Vec<_> = (0..2).map(|_| cap.admit().unwrap()).collect();
        assert!(matches!(cap.admit(), Err(BusyReason::LiveSlots)));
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
        let cap = CardCap::new(&config.live, &slot_counts(&config.live, true), &gov)
            .with_control(aimd, &config, &metrics);
        let _session = cap.admit().unwrap();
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
