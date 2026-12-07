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
use ot_engine_live::protocol::BusyReason;
use ot_engine_live::service::SessionAdmission;
use tokio_util::sync::CancellationToken;
use tokio_util::task::TaskTracker;

const MIB: u64 = 1024 * 1024;

/// The cap over the card's governor, with the gate of its runners.
pub(crate) struct CardCap {
    cap: Arc<LiveOpenCap>,
    gate: Arc<Gate>,
}

impl CardCap {
    /// A cap admitting up to the configured slots in total, each leasing
    /// `live.stream_vram_mb` from `governor`.
    pub(crate) fn new(cfg: &LiveConfig, governor: &Arc<dyn Governor>) -> Self {
        let max_sessions = cfg
            .max_streams
            .saturating_add(cfg.max_redecode_sessions.parakeet)
            .saturating_add(cfg.max_redecode_sessions.whisper);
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
        let cap = CardCap::new(&live(15), &governor(1_000));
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
        let cap = CardCap::new(&live(40), &governor(50));
        let _first = cap.admit().unwrap();
        assert!(matches!(cap.admit(), Err(BusyReason::Vram)));
    }
}
