//! The live-open cap of this engine's card (L4-D1): the VRAM and slot-count admission that
//! sits in front of every live session, and the gate it drives on the card's model runners.
//! The cap itself is `ot_engine_gpu::sched`; this adapts it to `ot-engine-live`'s
//! [`SessionAdmission`], which cannot depend on the GPU crate.

use std::sync::Arc;

use ot_engine_config::LiveConfig;
use ot_engine_gpu::ModelId;
use ot_engine_gpu::governor::Governor;
use ot_engine_gpu::runner::Gate;
use ot_engine_gpu::sched::{LiveOpenCap, LiveOpenCapConfig, LiveRefusal, drive_gates};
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
        }
    }

    /// Keeps the card's runner gate open exactly while a session is, until `stop`.
    pub(crate) fn spawn_gate(&self, tasks: &TaskTracker, stop: &CancellationToken) {
        let drive = drive_gates(self.cap.subscribe(), vec![Arc::clone(&self.gate)]);
        let stop = stop.clone();
        tasks.spawn(async move {
            tokio::select! {
                () = drive => {}
                () = stop.cancelled() => {}
            }
        });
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
}
