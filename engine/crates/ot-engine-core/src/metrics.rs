//! The engine's Prometheus registry: every engine metric, with typed label sets.
//!
//! Label values are Rust enums (never free strings), the discipline of
//! `backend/app/core/stage_timing.py`. The one exception is
//! `ot_engine_config_info`, an info metric whose labels are the profile name, the config hash
//! and the version (a single series, set once at start).
//!
//! Families with a small label space are initialised to zero for every value at start, so a
//! dashboard sees a series before the first event (Prometheus "Instrumentation" best practices,
//! "Avoid missing metrics"). Edge and PCIe-copy families are created when a pipeline or a
//! transfer site first uses them.
//!
//! Docs: prometheus-client 0.26.0 (`Registry`, `Family`, `EncodeLabelSet`,
//! `encoding::prometheus_text::encode`); <https://prometheus.io/docs/practices/instrumentation/>.

use std::collections::BTreeSet;
use std::sync::atomic::{AtomicI64, AtomicU64};
use std::sync::{Arc, Mutex, PoisonError};

use prometheus_client::metrics::counter::Counter;
use prometheus_client::metrics::family::{Family, MetricConstructor};
use prometheus_client::metrics::gauge::Gauge;
/// The histogram type every `*_seconds` family holds, for crates that keep a series handle.
pub use prometheus_client::metrics::histogram::Histogram;
use prometheus_client::metrics::histogram::exponential_buckets;
use prometheus_client::metrics::info::Info;
use prometheus_client::registry::Registry;

use crate::admission::RejectReason;
use crate::class::Class;
use crate::live_metrics::LiveMetrics;
use crate::stage::StageName;
use crate::transfer::TransferKind;

pub use crate::metric_labels::*;

/// A histogram constructor with a fixed bucket set (a `fn` pointer, so families stay `Clone`).
#[derive(Debug, Clone, Copy)]
pub struct Buckets(fn() -> Histogram);

impl MetricConstructor<Histogram> for Buckets {
    fn new_metric(&self) -> Histogram {
        (self.0)()
    }
}

fn seconds_buckets() -> Histogram {
    // 5 ms .. ~11 min, doubling.
    Histogram::new(exponential_buckets(0.005, 2.0, 18))
}
fn fast_seconds_buckets() -> Histogram {
    // 0.5 ms .. ~16 s, doubling.
    Histogram::new(exponential_buckets(0.0005, 2.0, 16))
}
fn first_audio_buckets() -> Histogram {
    // 10 ms .. ~20 s, doubling.
    Histogram::new(exponential_buckets(0.01, 2.0, 12))
}
fn rtf_buckets() -> Histogram {
    // 1x .. 8192x real time.
    Histogram::new(exponential_buckets(1.0, 2.0, 14))
}
fn batch_buckets() -> Histogram {
    // 1 .. 512 items.
    Histogram::new(exponential_buckets(1.0, 2.0, 10))
}

type HistFamily<L> = Family<L, Histogram, Buckets>;
type FloatGauge = Gauge<f64, AtomicU64>;
type FloatCounter = Counter<f64, AtomicU64>;

/// One model's row of `/healthz` `vram_leases`: what the card's ledger holds for it and, where
/// the engine knows it, what it measured the model to take.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LeaseRow {
    /// The registry id (`cuda-context` for the process's own context, which no lease holds).
    pub model: String,
    /// The precision it runs in, when the configuration says.
    pub precision: Option<String>,
    /// What its leases sum to, MiB (0 for the context).
    pub leased_mib: u64,
    /// What it was measured to take, MiB. `None` where the engine has no measurement: only
    /// speakrs (the lease watch) and the CUDA context (at start) are measured.
    pub measured_mib: Option<u64>,
}

/// Where `/healthz` reads the lease table from: the card's ledger, registered once it opens.
#[derive(Clone)]
struct LeaseSource(Arc<dyn Fn() -> Vec<LeaseRow> + Send + Sync>);

impl std::fmt::Debug for LeaseSource {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("LeaseSource")
    }
}

/// Every engine metric. Cheap to share behind an `Arc`; each field is a
/// handle that clones to the same series.
#[derive(Debug)]
pub struct EngineMetrics {
    registry: Registry,
    /// `ot_engine_jobs_total{outcome}`.
    pub jobs: Family<OutcomeLabels, Counter>,
    /// `ot_engine_stage_seconds{stage}`.
    pub stage_seconds: HistFamily<StageLabels>,
    /// `ot_engine_stage_inflight{stage}`.
    pub stage_inflight: Family<StageLabels, Gauge>,
    /// `ot_engine_edge_depth{edge}`.
    pub edge_depth: Family<EdgeLabels, Gauge>,
    /// `ot_engine_edge_blocked_seconds_total{edge}`.
    pub edge_blocked_seconds: Family<EdgeLabels, FloatCounter>,
    /// `ot_engine_queue_depth{class}`.
    pub queue_depth: Family<ClassLabels, Gauge>,
    /// `ot_engine_admission_rejections_total{reason}`.
    pub admission_rejections: Family<ReasonLabels, Counter>,
    /// `ot_engine_inflight_audio_seconds`.
    pub inflight_audio_seconds: FloatGauge,
    /// `ot_engine_deferred_release_audio_seconds`.
    pub deferred_release_audio_seconds: FloatGauge,
    /// `ot_engine_job_rtf{kind}`.
    pub job_rtf: HistFamily<JobKindLabels>,
    /// `ot_engine_h2d_bytes_total{kind}`.
    pub h2d_bytes: Family<TransferLabels, Counter>,
    /// `ot_engine_d2h_bytes_total{kind}`.
    pub d2h_bytes: Family<TransferLabels, Counter>,
    /// `ot_engine_pcie_copies_total{direction,stage,memory}`.
    pub pcie_copies: Family<CopyLabels, Counter>,
    /// `ot_engine_host_pcm_bytes{format}`.
    pub host_pcm_bytes: Family<FormatLabels, Gauge>,
    /// `ot_engine_decode_first_audio_seconds{container}`.
    pub decode_first_audio_seconds: HistFamily<ContainerLabels>,
    /// `ot_engine_decode_read_bytes_total`.
    pub decode_read_bytes: Counter,
    /// `ot_engine_decode_object_bytes_total`.
    pub decode_object_bytes: Counter,
    /// `ot_engine_decode_failures_total{reason}`.
    pub decode_failures: Family<DecodeFailureLabels, Counter>,
    /// `ot_engine_decode_unreaped_children`: decoder children that outlived their session and
    /// are still running; above 0 the engine is degraded (their capacity stays held).
    pub decode_unreaped_children: Gauge,
    /// `ot_engine_vad_busy_seconds`: a batch VAD scan's computing time (its blocks' pushes,
    /// without the waits for the decoder).
    pub vad_busy_seconds: Histogram,
    /// `ot_engine_vad_cpu_seconds`: a batch VAD scan's CPU time, every thread's that worked on it;
    /// far below `vad_busy_seconds` means the scan waited for a CPU.
    pub vad_cpu_seconds: Histogram,
    /// `ot_engine_vad_thread_nice`: the niceness the VAD's own threads run at.
    pub vad_thread_nice: Gauge,
    /// `ot_engine_vad_thread_cpus`: the CPUs the VAD's threads may run on (their affinity mask).
    pub vad_thread_cpus: Gauge,
    /// `ot_engine_decode_audio_seconds_total`.
    pub decode_audio_seconds: FloatCounter,
    /// `ot_engine_decode_wall_seconds_total`.
    pub decode_wall_seconds: FloatCounter,
    /// `ot_engine_model_queue_seconds{model,class}`.
    pub model_queue_seconds: HistFamily<ModelClassLabels>,
    /// `ot_engine_model_compute_seconds{model,op,phase}`.
    pub model_compute_seconds: HistFamily<ModelOpPhaseLabels>,
    /// `ot_engine_model_batch_size{model,op}`.
    pub model_batch_size: HistFamily<ModelOpLabels>,
    /// `ot_engine_model_inference_count_total{model,op}`.
    pub model_inference_count: Family<ModelOpLabels, Counter>,
    /// `ot_engine_model_exec_count_total{model,op}`.
    pub model_exec_count: Family<ModelOpLabels, Counter>,
    /// `ot_engine_model_pending{model,class}`.
    pub model_pending: Family<ModelClassLabels, Gauge>,
    /// `ot_engine_model_request_total{model,outcome}`.
    pub model_request: Family<ModelOutcomeLabels, Counter>,
    /// `ot_engine_model_loaded{model}`.
    pub model_loaded: Family<ModelLabels, Gauge>,
    /// `ot_engine_model_load_failures_total{model,reason}`: loads that did not succeed.
    pub model_load_failures: Family<ModelFailureLabels, Counter>,
    /// `ot_engine_model_load_seconds{model}`: how long each load took.
    pub model_load_seconds: HistFamily<ModelLabels>,
    /// `ot_engine_model_evictions_total{model,reason}`: unloads to give memory back.
    pub model_evictions: Family<ModelEvictionLabels, Counter>,
    /// `ot_engine_registry_wait_seconds{model}`: how long a request waited for room before its
    /// model's load started (or before it was refused).
    pub registry_wait_seconds: HistFamily<ModelLabels>,
    /// `ot_engine_whisper_lane_group_steps_total{model,kind}`: group-steps a Whisper decode
    /// lane's groups spent prompting and searching (`kind="replay"`, the retired stepwise alignment,
    /// stays at 0).
    pub whisper_lane_group_steps: Family<WhisperStepLabels, Counter>,
    /// `ot_engine_whisper_check_seconds{model,phase}`: a Whisper model's device-thread time
    /// around its lane checks, by phase.
    pub whisper_check_seconds: HistFamily<WhisperCheckLabels>,
    /// `ot_engine_tune_file_total{model,outcome}`: how a model's persisted GEMM tune file was
    /// found at load. A `stale` file means the algorithms were chosen again.
    pub tune_file: Family<TuneFileLabels, Counter>,
    /// The models on the card now, by registry id (`/healthz` `resident_models`).
    resident: Mutex<BTreeSet<String>>,
    /// The ledger's lease table (`/healthz` `vram_leases`); none until a card is open.
    lease_source: Mutex<Option<LeaseSource>>,
    /// `ot_engine_role_state{role,state}`: 1 for the state each configured role is in, 0 for
    /// the others (a state set, as kube-state-metrics' `*_status_phase`).
    pub role_state: Family<RoleStateLabels, Gauge>,
    /// `ot_engine_vram_bytes{kind}`.
    pub vram_bytes: Family<VramLabels, Gauge>,
    /// `ot_engine_vram_lease_error_bytes{model}`.
    pub vram_lease_error_bytes: Family<ModelLabels, Gauge>,
    /// `ot_engine_vram_overrun_total{model}`: an external allocator held more than 10% over
    /// its declared lease.
    pub vram_overrun: Family<ModelLabels, Counter>,
    /// `ot_engine_gpu_utilization_ratio` (0.0–1.0).
    pub gpu_utilization_ratio: FloatGauge,
    /// `ot_engine_gpu_memory_used_bytes`.
    pub gpu_memory_used_bytes: Gauge<i64, AtomicI64>,
    /// `ot_engine_playback_sessions_total{path}`.
    pub playback_sessions: Family<PlaybackPathLabels, Counter>,
    /// `ot_engine_playback_restarts_total`: jobs replaced by one at another segment (seeks).
    pub playback_restarts: Counter,
    /// `ot_engine_playback_init_mismatches_total`: restarted jobs whose init did not match.
    pub playback_init_mismatches: Counter,
    /// `ot_engine_playback_cache_requests_total{result}`.
    pub playback_cache_requests: Family<CacheResultLabels, Counter>,
    /// `ot_engine_playback_cache_evictions_total`: file directories the sweeper evicted.
    pub playback_cache_evictions: Counter,
    /// `ot_engine_playback_refusals_total{reason}`.
    pub playback_refusals: Family<PlaybackRefusalLabels, Counter>,
    /// `ot_engine_playback_gpu_fallbacks_total{reason}`.
    pub playback_gpu_fallbacks: Family<PlaybackFallbackLabels, Counter>,
    /// The `ot_engine_live_*` families.
    pub live: LiveMetrics,
}

impl EngineMetrics {
    /// Registers every metric under `ot_engine_` and sets `ot_engine_config_info`.
    #[must_use]
    pub fn new(info: ConfigInfo) -> Self {
        let mut registry = Registry::with_prefix("ot_engine");
        let m = Self::unregistered();
        m.register(&mut registry, info);
        m.prefill();
        Self { registry, ..m }
    }

    fn unregistered() -> Self {
        Self {
            registry: Registry::default(),
            jobs: Family::default(),
            stage_seconds: Family::new_with_constructor(Buckets(seconds_buckets)),
            stage_inflight: Family::default(),
            edge_depth: Family::default(),
            edge_blocked_seconds: Family::default(),
            queue_depth: Family::default(),
            admission_rejections: Family::default(),
            inflight_audio_seconds: FloatGauge::default(),
            deferred_release_audio_seconds: FloatGauge::default(),
            job_rtf: Family::new_with_constructor(Buckets(rtf_buckets)),
            h2d_bytes: Family::default(),
            d2h_bytes: Family::default(),
            pcie_copies: Family::default(),
            host_pcm_bytes: Family::default(),
            decode_first_audio_seconds: Family::new_with_constructor(Buckets(first_audio_buckets)),
            decode_read_bytes: Counter::default(),
            decode_object_bytes: Counter::default(),
            decode_failures: Family::default(),
            decode_unreaped_children: Gauge::default(),
            vad_busy_seconds: seconds_buckets(),
            vad_cpu_seconds: seconds_buckets(),
            vad_thread_nice: Gauge::default(),
            vad_thread_cpus: Gauge::default(),
            decode_audio_seconds: FloatCounter::default(),
            decode_wall_seconds: FloatCounter::default(),
            model_queue_seconds: Family::new_with_constructor(Buckets(fast_seconds_buckets)),
            model_compute_seconds: Family::new_with_constructor(Buckets(fast_seconds_buckets)),
            model_batch_size: Family::new_with_constructor(Buckets(batch_buckets)),
            model_inference_count: Family::default(),
            model_exec_count: Family::default(),
            model_pending: Family::default(),
            model_request: Family::default(),
            model_loaded: Family::default(),
            model_load_failures: Family::default(),
            model_load_seconds: Family::new_with_constructor(Buckets(seconds_buckets)),
            model_evictions: Family::default(),
            registry_wait_seconds: Family::new_with_constructor(Buckets(seconds_buckets)),
            whisper_lane_group_steps: Family::default(),
            tune_file: Family::default(),
            whisper_check_seconds: Family::new_with_constructor(Buckets(fast_seconds_buckets)),
            resident: Mutex::default(),
            lease_source: Mutex::default(),
            role_state: Family::default(),
            vram_bytes: Family::default(),
            vram_lease_error_bytes: Family::default(),
            vram_overrun: Family::default(),
            gpu_utilization_ratio: FloatGauge::default(),
            gpu_memory_used_bytes: Gauge::default(),
            playback_sessions: Family::default(),
            playback_restarts: Counter::default(),
            playback_init_mismatches: Counter::default(),
            playback_cache_requests: Family::default(),
            playback_cache_evictions: Counter::default(),
            playback_refusals: Family::default(),
            playback_gpu_fallbacks: Family::default(),
            live: LiveMetrics::default(),
        }
    }

    fn register(&self, r: &mut Registry, info: ConfigInfo) {
        self.register_pipeline(r);
        self.register_decode(r);
        self.register_models(r);
        self.register_gpu(r);
        self.register_playback(r);
        self.live.register(r);
        r.register(
            "config",
            "Active profile, config hash and engine version",
            Info::new(info),
        );
    }

    fn register_pipeline(&self, r: &mut Registry) {
        r.register("jobs", "Jobs ended, by outcome", self.jobs.clone());
        r.register(
            "stage_seconds",
            "Seconds spent in each pipeline stage",
            self.stage_seconds.clone(),
        );
        r.register(
            "stage_inflight",
            "Envelopes being processed by each stage",
            self.stage_inflight.clone(),
        );
        r.register(
            "edge_depth",
            "Items waiting on each pipeline edge",
            self.edge_depth.clone(),
        );
        r.register(
            "edge_blocked_seconds",
            "Seconds producers spent blocked on a full edge",
            self.edge_blocked_seconds.clone(),
        );
        r.register(
            "queue_depth",
            "Jobs waiting in the admission queue, by class",
            self.queue_depth.clone(),
        );
        r.register(
            "admission_rejections",
            "Requests refused by admission, by reason",
            self.admission_rejections.clone(),
        );
        r.register(
            "inflight_audio_seconds",
            "Audio-seconds admitted and not yet released",
            self.inflight_audio_seconds.clone(),
        );
        r.register(
            "deferred_release_audio_seconds",
            "Audio-seconds of ended jobs still held by an uninterruptible unit",
            self.deferred_release_audio_seconds.clone(),
        );
        r.register(
            "job_rtf",
            "Real-time factor of finished jobs (audio seconds per wall second)",
            self.job_rtf.clone(),
        );
        r.register(
            "h2d_bytes",
            "Bytes copied host to device, by kind",
            self.h2d_bytes.clone(),
        );
        r.register(
            "d2h_bytes",
            "Bytes copied device to host, by kind",
            self.d2h_bytes.clone(),
        );
        r.register(
            "pcie_copies",
            "PCIe copies issued, by direction, stage and host memory",
            self.pcie_copies.clone(),
        );
        r.register(
            "host_pcm_bytes",
            "Host PCM bytes held, by sample format",
            self.host_pcm_bytes.clone(),
        );
    }

    fn register_decode(&self, r: &mut Registry) {
        r.register(
            "decode_first_audio_seconds",
            "Seconds from job start to the first decoded audio",
            self.decode_first_audio_seconds.clone(),
        );
        r.register(
            "decode_read_bytes",
            "Source bytes read by the decoder",
            self.decode_read_bytes.clone(),
        );
        r.register(
            "decode_object_bytes",
            "Total size of the source objects decoded",
            self.decode_object_bytes.clone(),
        );
        r.register(
            "decode_failures",
            "Decoder children that failed, by reason",
            self.decode_failures.clone(),
        );
        r.register(
            "decode_unreaped_children",
            "Decoder children still running after their session ended",
            self.decode_unreaped_children.clone(),
        );
        r.register(
            "vad_busy_seconds",
            "Seconds a batch VAD scan spent computing, without its waits for the decoder",
            self.vad_busy_seconds.clone(),
        );
        r.register(
            "vad_cpu_seconds",
            "CPU seconds of a batch VAD scan, every thread that worked on it",
            self.vad_cpu_seconds.clone(),
        );
        r.register(
            "vad_thread_nice",
            "Niceness of the VAD's own threads",
            self.vad_thread_nice.clone(),
        );
        r.register(
            "vad_thread_cpus",
            "CPUs the VAD's threads may run on",
            self.vad_thread_cpus.clone(),
        );
        r.register(
            "decode_audio_seconds",
            "Audio seconds decoded",
            self.decode_audio_seconds.clone(),
        );
        r.register(
            "decode_wall_seconds",
            "Wall seconds spent decoding",
            self.decode_wall_seconds.clone(),
        );
    }

    fn register_models(&self, r: &mut Registry) {
        r.register(
            "model_queue_seconds",
            "Seconds a model request waited in its batcher",
            self.model_queue_seconds.clone(),
        );
        r.register(
            "model_compute_seconds",
            "Seconds of one model execution, by phase",
            self.model_compute_seconds.clone(),
        );
        r.register(
            "model_batch_size",
            "Items per model execution",
            self.model_batch_size.clone(),
        );
        r.register(
            "model_inference_count",
            "Items a model has processed",
            self.model_inference_count.clone(),
        );
        r.register(
            "model_exec_count",
            "Model executions (batches)",
            self.model_exec_count.clone(),
        );
        r.register(
            "model_pending",
            "Model requests waiting, by class",
            self.model_pending.clone(),
        );
        r.register(
            "model_request",
            "Model requests ended, by outcome",
            self.model_request.clone(),
        );
        r.register(
            "model_loaded",
            "1 when the model is loaded and ready",
            self.model_loaded.clone(),
        );
        r.register(
            "model_load_failures",
            "Model loads that did not succeed, by reason",
            self.model_load_failures.clone(),
        );
        r.register(
            "model_load_seconds",
            "Seconds each model load took",
            self.model_load_seconds.clone(),
        );
        r.register(
            "model_evictions",
            "Models unloaded to give their memory back, by reason (room, idle, workspace)",
            self.model_evictions.clone(),
        );
        r.register(
            "registry_wait_seconds",
            "Seconds a request waited for room before its model's load started or it was refused",
            self.registry_wait_seconds.clone(),
        );
        r.register(
            "whisper_lane_group_steps",
            "Group-steps a Whisper decode lane spent, by kind (prompt, search; replay is retired and reads 0)",
            self.whisper_lane_group_steps.clone(),
        );
        r.register(
            "tune_file",
            "How a model's persisted GEMM tune file was found at load (loaded, missing, stale)",
            self.tune_file.clone(),
        );
        r.register(
            "whisper_check_seconds",
            "Seconds of a Whisper model's device thread around its lane checks, by phase",
            self.whisper_check_seconds.clone(),
        );
        r.register(
            "role_state",
            "1 for the state each configured role is in (ready, degraded, unavailable)",
            self.role_state.clone(),
        );
    }

    fn register_gpu(&self, r: &mut Registry) {
        r.register("vram_bytes", "VRAM bytes, by kind", self.vram_bytes.clone());
        r.register(
            "vram_lease_error_bytes",
            "Measured VRAM minus leased VRAM, per model",
            self.vram_lease_error_bytes.clone(),
        );
        r.register(
            "vram_overrun",
            "External allocators that held more than 10% over their declared VRAM, per model",
            self.vram_overrun.clone(),
        );
        r.register(
            "gpu_utilization_ratio",
            "GPU utilisation from NVML, 0 to 1",
            self.gpu_utilization_ratio.clone(),
        );
        r.register(
            "gpu_memory_used_bytes",
            "GPU memory used from NVML",
            self.gpu_memory_used_bytes.clone(),
        );
    }

    fn register_playback(&self, r: &mut Registry) {
        r.register(
            "playback_sessions",
            "Playback sessions started, by where their picture comes from",
            self.playback_sessions.clone(),
        );
        r.register(
            "playback_restarts",
            "Playback jobs replaced by one at another segment",
            self.playback_restarts.clone(),
        );
        r.register(
            "playback_init_mismatches",
            "Restarted playback jobs whose init segment did not match the cached one",
            self.playback_init_mismatches.clone(),
        );
        r.register(
            "playback_cache_requests",
            "Playback segment requests, by whether the segment was cached",
            self.playback_cache_requests.clone(),
        );
        r.register(
            "playback_cache_evictions",
            "Playback cache file directories evicted",
            self.playback_cache_evictions.clone(),
        );
        r.register(
            "playback_refusals",
            "Playback requests answered busy, by what ran out",
            self.playback_refusals.clone(),
        );
        r.register(
            "playback_gpu_fallbacks",
            "Playback sessions that ran a step on the CPU instead of the card, by reason",
            self.playback_gpu_fallbacks.clone(),
        );
    }

    /// Creates the zero series of every small label space (module docs).
    fn prefill(&self) {
        self.live.prefill();
        for &outcome in JobOutcome::ALL {
            drop(self.jobs.get_or_create(&OutcomeLabels { outcome }));
        }
        for &stage in StageName::ALL {
            drop(self.stage_seconds.get_or_create(&StageLabels { stage }));
            drop(self.stage_inflight.get_or_create(&StageLabels { stage }));
        }
        for class in Class::ALL {
            drop(self.queue_depth.get_or_create(&ClassLabels { class }));
        }
        for &reason in RejectReason::ALL {
            drop(
                self.admission_rejections
                    .get_or_create(&ReasonLabels { reason }),
            );
        }
        for &kind in JobKind::ALL {
            drop(self.job_rtf.get_or_create(&JobKindLabels { kind }));
        }
        for &kind in TransferKind::ALL {
            drop(self.h2d_bytes.get_or_create(&TransferLabels { kind }));
            drop(self.d2h_bytes.get_or_create(&TransferLabels { kind }));
        }
        for &format in PcmFormatLabel::ALL {
            drop(self.host_pcm_bytes.get_or_create(&FormatLabels { format }));
        }
        for &reason in DecodeFailure::ALL {
            drop(
                self.decode_failures
                    .get_or_create(&DecodeFailureLabels { reason }),
            );
        }
        for &kind in VramKind::ALL {
            drop(self.vram_bytes.get_or_create(&VramLabels { kind }));
        }
        self.prefill_playback();
        self.prefill_models();
    }

    fn prefill_playback(&self) {
        for &path in PlaybackPath::ALL {
            drop(
                self.playback_sessions
                    .get_or_create(&PlaybackPathLabels { path }),
            );
        }
        for &result in CacheResult::ALL {
            drop(
                self.playback_cache_requests
                    .get_or_create(&CacheResultLabels { result }),
            );
        }
        for &reason in PlaybackRefusal::ALL {
            drop(
                self.playback_refusals
                    .get_or_create(&PlaybackRefusalLabels { reason }),
            );
        }
        for &reason in PlaybackFallback::ALL {
            drop(
                self.playback_gpu_fallbacks
                    .get_or_create(&PlaybackFallbackLabels { reason }),
            );
        }
    }

    fn prefill_models(&self) {
        for &model in ModelLabel::ALL {
            drop(self.model_loaded.get_or_create(&ModelLabels { model }));
            drop(self.vram_overrun.get_or_create(&ModelLabels { model }));
            for &reason in EvictionReasonLabel::ALL {
                drop(
                    self.model_evictions
                        .get_or_create(&ModelEvictionLabels { model, reason }),
                );
            }
            for &reason in LoadFailureLabel::ALL {
                drop(
                    self.model_load_failures
                        .get_or_create(&ModelFailureLabels { model, reason }),
                );
            }
            for &outcome in ModelOutcome::ALL {
                drop(
                    self.model_request
                        .get_or_create(&ModelOutcomeLabels { model, outcome }),
                );
            }
            for &op in ModelOp::ALL {
                drop(
                    self.model_inference_count
                        .get_or_create(&ModelOpLabels { model, op }),
                );
                drop(
                    self.model_exec_count
                        .get_or_create(&ModelOpLabels { model, op }),
                );
            }
            for class in Class::ALL {
                drop(
                    self.model_pending
                        .get_or_create(&ModelClassLabels { model, class }),
                );
            }
        }
    }

    /// Records that the model `id` (its registry id) was loaded or unloaded: the
    /// `ot_engine_model_loaded` gauge of its label, when it has one, and the resident list.
    pub fn model_residency(&self, id: &str, loaded: bool) {
        let mut resident = self.resident.lock().unwrap_or_else(PoisonError::into_inner);
        if loaded {
            resident.insert(id.to_owned());
        } else {
            resident.remove(id);
        }
        if let Some(model) = ModelLabel::from_id(id) {
            self.model_loaded
                .get_or_create(&ModelLabels { model })
                .set(i64::from(loaded));
        }
    }

    /// The models on the card now, by registry id, sorted: every model whose load or unload
    /// went through [`Self::model_residency`].
    #[must_use]
    pub fn resident_models(&self) -> Vec<String> {
        self.resident
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .iter()
            .cloned()
            .collect()
    }

    /// Registers where `/healthz` reads the per-model lease table from (the card's ledger).
    pub fn set_lease_source(&self, source: impl Fn() -> Vec<LeaseRow> + Send + Sync + 'static) {
        *self
            .lease_source
            .lock()
            .unwrap_or_else(PoisonError::into_inner) = Some(LeaseSource(Arc::new(source)));
    }

    /// The lease table now, one row per model the ledger holds memory for; empty without a card.
    #[must_use]
    pub fn lease_rows(&self) -> Vec<LeaseRow> {
        let source = self
            .lease_source
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .clone();
        source.map_or_else(Vec::new, |s| (s.0)())
    }

    /// Renders the Prometheus text exposition format (version 0.0.4).
    ///
    /// # Errors
    ///
    /// Only when formatting into the `String` fails, which the encoder reports as
    /// [`std::fmt::Error`].
    pub fn render(&self) -> Result<String, std::fmt::Error> {
        let mut out = String::new();
        prometheus_client::encoding::prometheus_text::encode(&mut out, &self.registry)?;
        Ok(out)
    }

    /// The `Content-Type` of [`Self::render`]'s output.
    pub const CONTENT_TYPE: &'static str =
        prometheus_client::encoding::prometheus_text::CONTENT_TYPE;
}

impl Default for EngineMetrics {
    fn default() -> Self {
        Self::new(ConfigInfo {
            profile: String::new(),
            config_sha256: String::new(),
            engine_version: env!("CARGO_PKG_VERSION").to_owned(),
        })
    }
}
