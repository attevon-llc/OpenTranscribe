//! The live-session metrics of Wave 4 plan §3.8 that the session layer feeds (L4-A). The lanes
//! that own the other rows of that table (ASR latencies, speaker labels, voiceprints) add their
//! families here when they first feed them.
//!
//! Label values are closed enums, as in [`crate::metrics`]; every series is initialised to zero
//! at start.

use prometheus_client::encoding::{EncodeLabelSet, EncodeLabelValue, LabelValueEncoder};
use prometheus_client::metrics::counter::Counter;
use prometheus_client::metrics::family::Family;
use prometheus_client::metrics::gauge::Gauge;
use prometheus_client::metrics::histogram::{Histogram, exponential_buckets};
use prometheus_client::registry::Registry;

/// Defines a fieldless label enum with `ALL` and `as_str`.
macro_rules! live_label {
    ($(#[$doc:meta])* $name:ident { $($(#[$vdoc:meta])* $v:ident => $s:literal),+ $(,)? }) => {
        $(#[$doc])*
        #[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
        pub enum $name { $($(#[$vdoc])* $v),+ }

        impl $name {
            /// Every value.
            pub const ALL: &'static [Self] = &[$(Self::$v),+];

            /// The label value.
            #[must_use]
            pub const fn as_str(self) -> &'static str {
                match self { $(Self::$v => $s),+ }
            }
        }

        impl EncodeLabelValue for $name {
            fn encode(&self, encoder: &mut LabelValueEncoder<'_>) -> Result<(), std::fmt::Error> {
                std::fmt::Write::write_str(encoder, self.as_str())
            }
        }
    };
}

live_label!(
    /// The `engine` label: a live ASR engine kind.
    LiveEngine {
        /// The NVIDIA streaming model.
        NvidiaStreaming => "nvidia_streaming",
        /// Parakeet re-decode.
        Parakeet => "parakeet",
        /// Whisper re-decode.
        Whisper => "whisper",
    }
);
live_label!(
    /// The `state` label of `ot_engine_live_slots`.
    SlotState {
        /// Held by a session.
        Held => "held",
        /// Free.
        Free => "free",
    }
);
live_label!(
    /// The `phase` label of `ot_engine_live_session_start_seconds`.
    StartPhase {
        /// Token signature, claims and `jti` burn.
        Verify => "verify",
        /// Slot reservation and opening the parts.
        Slot => "slot",
        /// Voiceprint index load (L4-G).
        Index => "index",
    }
);
live_label!(
    /// The `reason` label of `ot_engine_live_busy_total`.
    BusyLabel {
        /// No free sequence slot.
        LiveSlots => "live_slots",
        /// No VRAM.
        Vram => "vram",
        /// Model still loading.
        ModelLoading => "model_loading",
    }
);

/// `{engine}`.
#[derive(Debug, Clone, PartialEq, Eq, Hash, EncodeLabelSet)]
pub struct EngineLabels {
    /// Label.
    pub engine: LiveEngine,
}

/// `{engine,state}`.
#[derive(Debug, Clone, PartialEq, Eq, Hash, EncodeLabelSet)]
pub struct SlotLabels {
    /// Label.
    pub engine: LiveEngine,
    /// Label.
    pub state: SlotState,
}

/// `{phase}`.
#[derive(Debug, Clone, PartialEq, Eq, Hash, EncodeLabelSet)]
pub struct PhaseLabels {
    /// Label.
    pub phase: StartPhase,
}

/// `{reason}`.
#[derive(Debug, Clone, PartialEq, Eq, Hash, EncodeLabelSet)]
pub struct BusyLabels {
    /// Label.
    pub reason: BusyLabel,
}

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
    /// `ot_engine_live_diar_tick_seconds`: one online diarization tick that ran windows (both
    /// model calls and the clustering of every session).
    pub diar_tick_seconds: Histogram,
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
            "live_diar_tick_seconds",
            "Seconds of one online diarization tick that ran windows",
            self.diar_tick_seconds.clone(),
        );
    }

    pub(crate) fn prefill(&self) {
        for &engine in LiveEngine::ALL {
            drop(self.sessions.get_or_create(&EngineLabels { engine }));
            for &state in SlotState::ALL {
                drop(self.slots.get_or_create(&SlotLabels { engine, state }));
            }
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
