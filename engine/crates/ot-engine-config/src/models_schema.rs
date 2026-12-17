//! The `[models]` tables of the engine configuration: each served model's runtime, batching and
//! VRAM lease (Whisper, Parakeet, speakrs, the gender classifier, the aligners). Same rules as the
//! rest of the schema: every struct rejects unknown keys and has no serde defaults.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use crate::resolvable::Resolvable;

/// Per-model tables. A model id is a field, so a misspelt id is an unknown key.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ModelsConfig {
    /// The speakrs diarization and embedding models.
    #[serde(rename = "speakrs-community1")]
    pub speakrs_community1: SpeakrsConfig,
    /// The speaker gender classifier (model set `gender`), run where speakrs runs.
    pub gender: GenderModelConfig,
    /// The word aligners (model sets `align-<language>`), run where Whisper runs.
    pub align: AlignModelsConfig,
    /// Whisper large-v3-turbo (the default Whisper model).
    #[serde(rename = "whisper-large-v3-turbo")]
    pub whisper_large_v3_turbo: WhisperModelConfig,
    /// Parakeet TDT 0.6B v3 (the default Parakeet model, 25 European languages).
    #[serde(rename = "parakeet-tdt-0_6b-v3")]
    pub parakeet_tdt_0_6b_v3: ParakeetModelConfig,
    /// Parakeet TDT 0.6B v2 (English only), served when it is named.
    #[serde(rename = "parakeet-tdt-0_6b-v2")]
    pub parakeet_tdt_0_6b_v2: ParakeetModelConfig,
    /// Parakeet TDT-CTC 110M (English only, the light Parakeet), served on its TDT head when this
    /// table is present. Absent by default: the table, the model's catalog row and its model set
    /// wait for the light-model measurement (S9), and an operator who provisioned the set
    /// (`OT_ENGINE_OPTIONAL_SETS=parakeet-tdt-ctc-110m`) adds the table to serve it.
    #[serde(
        default,
        rename = "parakeet-tdt-ctc-110m",
        skip_serializing_if = "Option::is_none"
    )]
    pub parakeet_tdt_ctc_110m: Option<ParakeetModelConfig>,
}

impl ModelsConfig {
    /// Every model table, with the id the registry knows the model by (the Whisper slot's is the
    /// model it serves, `native.model`): the registry's view of the config.
    #[must_use]
    pub fn placements(&self) -> Vec<(&str, Residency, &VramLease)> {
        let light = self
            .parakeet_tdt_ctc_110m
            .as_ref()
            .map(|m| ("parakeet-tdt-ctc-110m", m.residency, &m.vram));
        let mut all = vec![
            (
                "speakrs-community1",
                self.speakrs_community1.residency,
                &self.speakrs_community1.vram,
            ),
            ("gender", Residency::Pinned, &self.gender.vram),
            (
                self.whisper_large_v3_turbo.native.model.as_str(),
                self.whisper_large_v3_turbo.residency,
                &self.whisper_large_v3_turbo.vram,
            ),
            (
                "parakeet-tdt-0_6b-v3",
                self.parakeet_tdt_0_6b_v3.residency,
                &self.parakeet_tdt_0_6b_v3.vram,
            ),
            (
                "parakeet-tdt-0_6b-v2",
                self.parakeet_tdt_0_6b_v2.residency,
                &self.parakeet_tdt_0_6b_v2.vram,
            ),
        ];
        all.extend(light);
        all
    }
}

/// The runtime that serves an ASR model (`models.<id>.backend`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum AsrRuntime {
    /// The native Whisper runtime (track WN).
    Native,
    /// scriptrs (Parakeet).
    Scriptrs,
}

/// An ASR model table: placement and the VRAM the governor leases for it. The adapter lanes add
/// their runtime-specific sub-tables.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AsrModelConfig {
    /// Pinned or lazy.
    pub residency: Residency,
    /// The runtime that serves it.
    pub backend: AsrRuntime,
    /// VRAM this model holds.
    pub vram: VramLease,
    /// The model's dynamic batcher.
    pub batching: BatchingConfig,
}

/// A Whisper model table: what every ASR model has, and the native runtime's own sub-table.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct WhisperModelConfig {
    /// Pinned or lazy.
    pub residency: Residency,
    /// The runtime that serves it: `native`, the engine's own Whisper runtime.
    pub backend: AsrRuntime,
    /// VRAM this model holds.
    pub vram: VramLease,
    /// The model's dynamic batcher (the windows of every job queue here).
    pub batching: BatchingConfig,
    /// The native runtime (`backend = "native"`).
    pub native: NativeWhisperConfig,
}

/// The native Whisper runtime of a model: where its exported weights
/// are and the decode lane's geometry.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct NativeWhisperConfig {
    /// The engine id of the Whisper model the slot serves, as the model descriptors name it
    /// (`whisper-large-v3-turbo`, `whisper-tiny`, ...). The slot's table keeps its name whatever
    /// the model; the id is what provenance, `/healthz`, the metrics label and the registry use.
    pub model: String,
    /// The exported model (`ot-engine models export-whisper`): `manifest.json`,
    /// `weights.safetensors` and `tokenizer.json`.
    pub dir: String,
    /// Where the model runs.
    pub device: NativeDevice,
    /// The storage of the exported weights `dir` holds: FP16, or the INT8 encoder products.
    pub weights: NativeWeights,
    /// The volume the tuned GEMM algorithms persist under (`<volume>/engine/tune/`); it must be
    /// writable by the engine and survive a restart (`scratch.spool_dir`'s volume by default).
    /// Empty takes cuBLASLt's first heuristic at every start and stores nothing.
    pub tune_volume: String,
    /// Decode steps launched as captured CUDA graphs.
    pub graphs: bool,
    /// Decode steps between two host checks of the lane.
    pub steps_per_check: u32,
    /// The decode lane.
    pub lane: NativeLaneConfig,
    /// The other Whisper models this engine serves when a job names one, by engine id, each with
    /// its exported model's directory (as `dir`). On the card each is a lazy model of the card's
    /// registry: loaded with this slot's lane, device and batching when a job first names it,
    /// evicted when idle or when another model needs the room, refused with `device_bytes` when
    /// it cannot fit the budget. An entry whose export is missing is skipped and `/healthz` says
    /// why; the slot's own model is skipped. Not served on the CPU, which runs the slot's model.
    #[serde(default)]
    pub on_demand: BTreeMap<String, String>,
}

/// Where a native Whisper model runs.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum NativeDevice {
    /// The CUDA lane on the engine's card (FP16 weights, the GPU baseline's arithmetic).
    Cuda,
    /// The native CPU backend on the `[cpu]` budget's threads: hosts without a
    /// card and the CPU-only image.
    Cpu,
}

/// The weights of a native Whisper model on the CUDA lane.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum NativeWeights {
    /// Every tensor FP16 (the GPU baseline's arithmetic).
    F16,
    /// The encoder's linear layers W8A8 (INT8 weights with a scale per output row, activations
    /// quantized per row on the fly, INT32 products), everything else FP16. CUDA only: the host
    /// reference is FP32.
    I8,
}

/// The decode lane: `groups` windows decode at once, each on `width` rows.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct NativeLaneConfig {
    /// Windows in the lane at once.
    pub groups: u32,
    /// Rows per window: the widest beam a request may ask for.
    pub width: u32,
}

/// A Parakeet model table: what every ASR model has, scriptrs' own scheduler and the way a
/// recording is cut into slices.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ParakeetModelConfig {
    /// Pinned or lazy.
    pub residency: Residency,
    /// The runtime that serves it: `scriptrs`.
    pub backend: AsrRuntime,
    /// VRAM this model holds.
    pub vram: VramLease,
    /// scriptrs' scheduler batches the model's 30 s windows; `max_batch` and
    /// `max_queue_delay_us` are its `max_batch` and `batch_wait`.
    pub batching: BatchingConfig,
    /// scriptrs' scheduler and the files it loads.
    pub scriptrs: ScriptrsConfig,
    /// The slice planner and the in-flight bounds.
    pub slices: SlicesConfig,
}

/// scriptrs' `SchedulerConfig` and its model files (`models.<id>.scriptrs`).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ScriptrsConfig {
    /// The pinned model directory: `<models root>/<set dir>/<revision>`.
    pub dir: String,
    /// Windows the decoder works on at once; at least `batching.max_batch`.
    pub decoder_rows: u32,
    /// Mel frames one full encoder batch covers.
    pub frames_per_batch: u32,
    /// Fewest windows an encoder batch grows to.
    pub min_batch: u32,
    /// Threads that compute window features ahead of the model.
    pub feature_workers: u32,
    /// Unfinished slices the scheduler holds at once.
    pub max_requests: u32,
    /// Device memory each of scriptrs' two shape caches may hold, MB (U1's `CacheBudget`).
    pub cache_budget_mb: u32,
    /// The most 30 s windows of batch slices one encoder launch holds while a live session is
    /// open (U20's backlog cap); no cap while none is.
    pub live_open_launch_windows: u32,
}

/// How a recording becomes slices, and how many are in flight (`models.<id>.slices`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SlicesConfig {
    /// The length a cut prefers, seconds.
    pub target_s: u32,
    /// The earliest a cut may fall, seconds after the slice start.
    pub min_s: u32,
    /// The longest a slice may be, seconds (its host `f32` is `max_s` * 64 kB).
    pub max_s: u32,
    /// The shortest pause a cut may fall in, ms.
    pub min_cut_silence_ms: u32,
    /// Pauses longer than this are not submitted when the request's VAD is on, seconds.
    pub skip_silence_s: u32,
    /// Slices of one job queued or on the device at once.
    pub in_flight_per_job: u32,
    /// Slices on the device at once, over all jobs.
    pub max_in_flight: u32,
}

/// A per-model dynamic batcher, with Triton's semantics (`triton-inference-server/server/docs/user_guide/batcher.md`).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BatchingConfig {
    /// Batch sizes sent as soon as they can be formed, ascending; empty for none.
    pub preferred_batch_sizes: Resolvable<Vec<u32>>,
    /// Largest batch.
    pub max_batch: Resolvable<u32>,
    /// How long the oldest item may wait for a preferred batch, microseconds.
    pub max_queue_delay_us: Resolvable<u32>,
    /// Items each class may queue before a submission is refused.
    pub max_queue_size: u32,
    /// Largest batch while a live session is open (set by the live-open cap).
    pub live_open_max_batch: u32,
}

/// Placement of a model.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Residency {
    /// Loaded at start and never evicted.
    Pinned,
    /// Loaded on first use and evictable.
    Lazy,
}

/// speakrs execution mode.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum SpeakrsMode {
    /// CUDA.
    #[serde(rename = "cuda")]
    Cuda,
    /// CUDA with the fast path.
    #[serde(rename = "cuda-fast")]
    CudaFast,
    /// CPU.
    #[serde(rename = "cpu")]
    Cpu,
}

/// Matrix-multiply precision.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum MathMode {
    /// Full fp32.
    Fp32,
    /// TensorFloat-32.
    Tf32,
}

/// How an embedding window is cut.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum WindowRule {
    /// Tile short audio to 10 s.
    #[serde(rename = "tile_to_10s")]
    TileTo10s,
    /// Keep the native length.
    NativeLength,
}

/// The speakrs model table.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SpeakrsConfig {
    /// Pinned or lazy.
    pub residency: Residency,
    /// Directory of the model files.
    pub dir: String,
    /// Execution mode.
    pub mode: SpeakrsMode,
    /// Segmentation precision.
    pub segmentation_math: MathMode,
    /// Embedding precision.
    pub embedding_math: Resolvable<MathMode>,
    /// Whether CUDA graphs are captured.
    pub graphs: bool,
    /// speakrs tune file.
    pub tune_file: String,
    /// VRAM this model holds.
    pub vram: VramLease,
    /// Diarization batching.
    pub diar: DiarBatching,
    /// Embedding batching.
    pub embed: EmbedBatching,
}

/// The speaker gender classifier (`models.gender`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct GenderModelConfig {
    /// Directory of the model set: `<models root>/gender/<revision>`. Gender is served only once
    /// `ot-engine models verify --set gender` has verified the set there.
    pub dir: String,
    /// Longest clip of one speaker window the model sees, seconds (2 to 20).
    pub max_clip_seconds: f64,
    /// VRAM this model holds on the card (0 where it runs on the CPU). The engine refuses a set
    /// whose shapes need more than this to load.
    pub vram: VramLease,
}

/// The word aligners (`models.align`): wav2vec2 CTC models that re-time Whisper's words when a
/// job asks for it. One table per language with a
/// pinned set, so a misspelt language is an unknown key.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AlignModelsConfig {
    /// Longest chunk of audio one alignment pass sees, seconds (1 to 20, the encoder's limit):
    /// a segment longer than this is cut between words.
    pub max_chunk_seconds: f64,
    /// English: `facebook/wav2vec2-base-960h` (model set `align-en`).
    pub en: AlignModelConfig,
}

/// One language's aligner (`models.align.<language>`).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AlignModelConfig {
    /// Directory of the model set: `<models root>/align-<language>/<revision>`. The language is
    /// served only once `ot-engine models verify --set align-<language>` has verified it there.
    pub dir: String,
}

/// VRAM a pinned model holds; summed by the budget check.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct VramLease {
    /// Weights, MB.
    pub weights_mb: Resolvable<u64>,
    /// Workspace and activations, MB.
    pub workspace_mb: Resolvable<u64>,
}

/// Diarization batching.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DiarBatching {
    /// Files processed as one unit.
    pub max_files_per_unit: Resolvable<u32>,
    /// How long a unit waits to fill, microseconds.
    pub max_queue_delay_us: Resolvable<u32>,
    /// Queue capacity.
    pub queue_size: u32,
}

/// Embedding batching.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EmbedBatching {
    /// Window rule.
    pub window_rule: Resolvable<WindowRule>,
    /// Windows in one unit.
    pub max_windows_per_unit: Resolvable<u32>,
    /// Windows in one request.
    pub max_windows_per_request: u32,
    /// How long a unit waits to fill, microseconds.
    pub max_queue_delay_us: Resolvable<u32>,
    /// Queue capacity.
    pub queue_size: u32,
}
