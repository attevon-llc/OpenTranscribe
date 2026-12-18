//! The live-session metrics that the session layer and the live engines feed. A family is added
//! here only together with what feeds it: a gate row that reads an unfed series judges nothing.
//!
//! Label values are closed enums, declared with the engine's other labels in
//! `metric_labels.rs`; every series is initialised to zero at start.
//!
//! The latency histograms share `LATENCY_BUCKETS_MS`: steps of at most 1.5x from 4 ms to 1 s,
//! where the live bounds sit, so a quantile read from them is within one such step (Prometheus,
//! "Histograms and summaries": the error of `histogram_quantile` is bounded by the width of the
//! bucket the quantile falls in). With doubling buckets a 150 ms bound sat inside 128-256 ms.
//!
//! Docs: <https://docs.rs/prometheus-client/0.26.0/prometheus_client/metrics/histogram/struct.Histogram.html>
//! (`Histogram::new` takes the upper bounds), <https://prometheus.io/docs/practices/histograms/>.

use prometheus_client::metrics::counter::Counter;
use prometheus_client::metrics::family::Family;
use prometheus_client::metrics::gauge::Gauge;
use prometheus_client::metrics::histogram::{Histogram, exponential_buckets};
use prometheus_client::registry::Registry;

use crate::metric_labels::{
    BusyLabel, BusyLabels, EngineLabels, LiveEngine, ModelLabels, PhaseLabels, SchedAdjustLabels,
    SchedDirection, SlotLabels, SlotState, StartPhase, TickLabels, TickPhase, WordKind, WordLabels,
};

/// Upper bounds of every live latency histogram, milliseconds.
pub(crate) const LATENCY_BUCKETS_MS: [u32; 23] = [
    1, 2, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128, 192, 256, 384, 512, 768, 1024, 2048, 4096,
    8192, 16384,
];

fn live_buckets() -> Histogram {
    Histogram::new(LATENCY_BUCKETS_MS.iter().map(|&ms| f64::from(ms) / 1000.0))
}

fn chunk_buckets() -> Histogram {
    // 1 .. 64 chunks in one call: a tick that caught up after a stall runs several per stream.
    Histogram::new(exponential_buckets(1.0, 2.0, 7))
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
    /// every session's due audio (the streaming engine's tick: one `process` call that ran at
    /// least one chunk; a re-decode engine's window: from when it was queued to its answer, the
    /// wait included). The live control loop reads the same span.
    pub chunk_latency_seconds: HistFamily<EngineLabels>,
    /// `ot_engine_live_tick_seconds{engine,phase}`: one streaming tick that ran at least one
    /// chunk, by phase (feed, the `process` call, answer).
    pub tick_seconds: HistFamily<TickLabels>,
    /// `ot_engine_live_tick_chunks{engine}`: chunks one such tick's `process` call ran.
    pub tick_chunks: HistFamily<EngineLabels>,
    /// `ot_engine_live_window_queue_seconds{engine}`: a re-decode window from queued to its
    /// batch's dispatch.
    pub window_queue_seconds: HistFamily<EngineLabels>,
    /// `ot_engine_live_window_compute_seconds{engine}`: a re-decode window's batch from dispatch
    /// to its answers.
    pub window_compute_seconds: HistFamily<EngineLabels>,
    /// `ot_engine_live_word_latency_seconds{engine,kind}`: a word's event leaving the engine,
    /// minus the arrival of the audio frame holding the word's end (`kind="partial"`: the first
    /// event showing the word's position; `"final"`: the one committing it).
    pub word_latency_seconds: HistFamily<WordLabels>,
    /// `ot_engine_live_eou_latency_seconds{engine}`: an utterance's last `final`, minus the
    /// arrival of the frame holding its last word's end.
    pub eou_latency_seconds: HistFamily<EngineLabels>,
    /// `ot_engine_live_speaker_label_seconds`: a new speaker number's event, minus the arrival of
    /// the frame holding its first-heard sample.
    pub speaker_label_seconds: Histogram,
    /// `ot_engine_live_identity_seconds`: a speaker's first identity or suggestion, minus the
    /// arrival of the frame holding its first-heard sample.
    pub identity_seconds: Histogram,
    /// `ot_engine_live_vad_seconds`: one live endpointer push of the VAD model (a batch scan is
    /// `ot_engine_stage_seconds{stage="vad"}`).
    pub vad_seconds: Histogram,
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
            tick_seconds: Family::new_with_constructor(live_buckets),
            tick_chunks: Family::new_with_constructor(chunk_buckets),
            window_queue_seconds: Family::new_with_constructor(live_buckets),
            window_compute_seconds: Family::new_with_constructor(live_buckets),
            word_latency_seconds: Family::new_with_constructor(live_buckets),
            eou_latency_seconds: Family::new_with_constructor(live_buckets),
            speaker_label_seconds: live_buckets(),
            identity_seconds: live_buckets(),
            vad_seconds: live_buckets(),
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
        self.register_latency(r);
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

    /// The rows that split a live engine's latency into its parts (plan 6.1 M1).
    fn register_latency(&self, r: &mut Registry) {
        r.register(
            "live_tick_seconds",
            "Seconds of one phase of a streaming tick that ran at least one chunk",
            self.tick_seconds.clone(),
        );
        r.register(
            "live_tick_chunks",
            "Chunks one streaming tick's model call ran",
            self.tick_chunks.clone(),
        );
        r.register(
            "live_window_queue_seconds",
            "Seconds a re-decode window waited from queued to its batch's dispatch",
            self.window_queue_seconds.clone(),
        );
        r.register(
            "live_window_compute_seconds",
            "Seconds of a re-decode window's batch from dispatch to its answers",
            self.window_compute_seconds.clone(),
        );
        r.register(
            "live_word_latency_seconds",
            "Seconds from the arrival of a word's last audio frame to the event showing or committing it",
            self.word_latency_seconds.clone(),
        );
        r.register(
            "live_eou_latency_seconds",
            "Seconds from the arrival of an utterance's last word to its last final",
            self.eou_latency_seconds.clone(),
        );
        r.register(
            "live_speaker_label_seconds",
            "Seconds from the arrival of a new speaker's first-heard audio to its speaker event",
            self.speaker_label_seconds.clone(),
        );
        r.register(
            "live_identity_seconds",
            "Seconds from the arrival of a speaker's first-heard audio to its first identity or suggestion",
            self.identity_seconds.clone(),
        );
        r.register(
            "live_vad_seconds",
            "Seconds of one live endpointer push of the VAD model",
            self.vad_seconds.clone(),
        );
    }

    pub(crate) fn prefill(&self) {
        for &engine in LiveEngine::ALL {
            drop(self.sessions.get_or_create(&EngineLabels { engine }));
            drop(
                self.chunk_latency_seconds
                    .get_or_create(&EngineLabels { engine }),
            );
            drop(
                self.eou_latency_seconds
                    .get_or_create(&EngineLabels { engine }),
            );
            for &kind in WordKind::ALL {
                drop(
                    self.word_latency_seconds
                        .get_or_create(&WordLabels { engine, kind }),
                );
            }
            // The tick rows belong to the streaming engine, the window rows to the re-decode ones.
            if engine == LiveEngine::NvidiaStreaming {
                drop(self.tick_chunks.get_or_create(&EngineLabels { engine }));
                for &phase in TickPhase::ALL {
                    drop(
                        self.tick_seconds
                            .get_or_create(&TickLabels { engine, phase }),
                    );
                }
            } else {
                drop(
                    self.window_queue_seconds
                        .get_or_create(&EngineLabels { engine }),
                );
                drop(
                    self.window_compute_seconds
                        .get_or_create(&EngineLabels { engine }),
                );
            }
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
