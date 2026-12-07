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
