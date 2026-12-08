//! The live-session metrics of Wave 4 plan §3.8 that the session layer feeds (L4-A). The lanes
//! that own the other rows of that table (ASR latencies, speaker labels, voiceprints) add their
//! families here when they first feed them.
//!
//! Label values are closed enums, declared with the engine's other labels in
//! `metric_labels.rs`; every series is initialised to zero at start.

use prometheus_client::metrics::counter::Counter;
use prometheus_client::metrics::family::Family;
use prometheus_client::metrics::gauge::Gauge;
use prometheus_client::metrics::histogram::{Histogram, exponential_buckets};
use prometheus_client::registry::Registry;

use crate::metric_labels::{
    BusyLabel, BusyLabels, EngineLabels, LiveEngine, ModelLabels, PhaseLabels, SchedAdjustLabels,
    SchedDirection, SlotLabels, SlotState, StartPhase,
};

fn live_buckets() -> Histogram {
    // 1 ms .. ~16 s, doubling: covers the ingress (ms) and start (≤ 200 ms) targets.
    Histogram::new(exponential_buckets(0.001, 2.0, 15))
}

type HistFamily<L> = Family<L, Histogram, fn() -> Histogram>;

/// The live families. Each field clones to the same series.
#[derive(Debug)]
pub struct LiveMetrics {
    /// `ot_engine_live_sessions{engine}`: open sessions.
    pub sessions: Family<EngineLabels, Gauge>,
    /// `ot_engine_live_slots{engine,state}`.
    pub slots: Family<SlotLabels, Gauge>,
    /// `ot_engine_live_busy_total{reason}`.
    pub busy: Family<BusyLabels, Counter>,
    /// `ot_engine_live_session_start_seconds{phase}`.
    pub session_start_seconds: HistFamily<PhaseLabels>,
    /// `ot_engine_live_ingress_seconds`: ring write − (client send + clock offset).
    pub ingress_seconds: Histogram,
    /// `ot_engine_live_voiceprint_lookup_seconds`: one batched index lookup.
    pub voiceprint_lookup_seconds: Histogram,
    /// `ot_engine_live_voiceprint_sync_seconds`: Python's publish of a change to its application.
    pub voiceprint_sync_seconds: Histogram,
    /// `ot_engine_live_voiceprint_index_bytes`: memory of every held index.
    pub voiceprint_index_bytes: Gauge,
    /// `ot_engine_live_voiceprint_profiles`: profiles in every held index.
    pub voiceprint_profiles: Gauge,
    /// `ot_engine_live_voiceprint_ticks_dropped_total`: ticks the matcher was too far behind to
    /// queue.
    pub voiceprint_ticks_dropped: Counter,
    /// `ot_engine_live_chunk_latency_seconds{engine}`: one batched step of a live engine over
    /// every session's due audio (the streaming engine's tick: one `process` call; a re-decode
    /// engine's window: from when it was queued to its answer, the wait included).
    pub chunk_latency_seconds: HistFamily<EngineLabels>,
    /// `ot_engine_live_diar_tick_seconds`: one online diarization tick that ran windows (both
    /// model calls and the clustering of every session).
    pub diar_tick_seconds: Histogram,
    /// `ot_engine_sched_adjust_total{direction}`: changes the live control loop made to the batch
    /// share (`live.control = "aimd"`).
    pub sched_adjust: Family<SchedAdjustLabels, Counter>,
    /// `ot_engine_sched_batch_cap{model}`: the largest batch a model may form while a live
    /// session is open, after the control loop's share.
    pub sched_batch_cap: Family<ModelLabels, Gauge>,
}

impl Default for LiveMetrics {
    fn default() -> Self {
        Self {
            sessions: Family::default(),
            slots: Family::default(),
            busy: Family::default(),
            session_start_seconds: Family::new_with_constructor(live_buckets),
            ingress_seconds: live_buckets(),
            voiceprint_lookup_seconds: Histogram::new(exponential_buckets(0.000_05, 2.0, 14)),
            voiceprint_sync_seconds: live_buckets(),
            voiceprint_index_bytes: Gauge::default(),
            voiceprint_profiles: Gauge::default(),
            voiceprint_ticks_dropped: Counter::default(),
            diar_tick_seconds: live_buckets(),
            chunk_latency_seconds: Family::new_with_constructor(live_buckets),
            sched_adjust: Family::default(),
            sched_batch_cap: Family::default(),
        }
    }
}

impl LiveMetrics {
    pub(crate) fn register(&self, r: &mut Registry) {
        r.register("live_sessions", "Open live sessions", self.sessions.clone());
        r.register(
            "live_slots",
            "Live sequence slots by engine and state",
            self.slots.clone(),
        );
        r.register(
            "live_busy",
            "Live sessions refused for lack of capacity",
            self.busy.clone(),
        );
        r.register(
            "live_session_start_seconds",
            "Seconds from handshake to session ready, by phase",
            self.session_start_seconds.clone(),
        );
        r.register(
            "live_ingress_seconds",
            "Seconds from the client's send stamp to the ring write",
            self.ingress_seconds.clone(),
        );
        r.register(
            "live_voiceprint_lookup_seconds",
            "Seconds of one batched voiceprint index lookup",
            self.voiceprint_lookup_seconds.clone(),
        );
        r.register(
            "live_voiceprint_sync_seconds",
            "Seconds from Python publishing a voiceprint change to the engine applying it",
            self.voiceprint_sync_seconds.clone(),
        );
        r.register(
            "live_voiceprint_index_bytes",
            "Bytes held by the voiceprint indexes",
            self.voiceprint_index_bytes.clone(),
        );
        r.register(
            "live_voiceprint_profiles",
            "Profiles held by the voiceprint indexes",
            self.voiceprint_profiles.clone(),
        );
        r.register(
            "live_voiceprint_ticks_dropped",
            "Speaker ticks dropped because the voiceprint matcher was behind",
            self.voiceprint_ticks_dropped.clone(),
        );
        r.register(
            "live_chunk_latency_seconds",
            "Seconds of one batched step of a live engine over every session's due audio, or of one re-decode window from queued to answered",
            self.chunk_latency_seconds.clone(),
        );
        r.register(
            "live_diar_tick_seconds",
            "Seconds of one online diarization tick that ran windows",
            self.diar_tick_seconds.clone(),
        );
        r.register(
            "sched_adjust",
            "Changes the live control loop made to the batch share while live sessions are open",
            self.sched_adjust.clone(),
        );
        r.register(
            "sched_batch_cap",
            "Largest batch a model may form while a live session is open",
            self.sched_batch_cap.clone(),
        );
    }

    pub(crate) fn prefill(&self) {
        for &engine in LiveEngine::ALL {
            drop(self.sessions.get_or_create(&EngineLabels { engine }));
            drop(
                self.chunk_latency_seconds
                    .get_or_create(&EngineLabels { engine }),
            );
            for &state in SlotState::ALL {
                drop(self.slots.get_or_create(&SlotLabels { engine, state }));
            }
        }
        for &direction in SchedDirection::ALL {
            drop(
                self.sched_adjust
                    .get_or_create(&SchedAdjustLabels { direction }),
            );
        }
        for &reason in BusyLabel::ALL {
            drop(self.busy.get_or_create(&BusyLabels { reason }));
        }
        for &phase in StartPhase::ALL {
            drop(
                self.session_start_seconds
                    .get_or_create(&PhaseLabels { phase }),
            );
        }
    }
}
