//! The NVIDIA streaming live engine of this process (FU-09): Nemotron Speech Streaming EN 0.6B on
//! scriptrs' `StreamingModel`, served by [`StreamingEngine`].
//!
//! The engine exists only when `live.max_streams` gives it slots **and** its model set is
//! provisioned: the NVIDIA Open Model License accepted, the set pulled, converted and verified
//! ([`provision::serve_status`] reads the acceptance first). Otherwise it is left out with the
//! reason in the log, and `auto` falls through to the re-decode engines; nothing advertises a
//! streaming slot that cannot be served.
//!
//! Docs: <https://docs.rs/scriptrs/0.5.1/scriptrs/struct.StreamingModel.html>,
//! <https://docs.rs/scriptrs/0.5.1/scriptrs/struct.StreamingConfig.html>.

use std::path::{Path, PathBuf};

use ot_engine_config::{EngineConfig, LiveStreamingPrecision};
use ot_engine_gpu::{Governor, Lease, ModelId, Residency};

use crate::models::provision::{self, State};

/// The model set the streaming engine serves.
pub const SET: &str = "nemotron-speech-streaming-en-0_6b";

const MIB: u64 = 1024 * 1024;

/// How the streaming model is loaded (`[live.streaming]`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StreamingSettings {
    /// The set directory: `<models root>/<set dir>/<revision>`.
    pub dir: PathBuf,
    /// Encoder frames of lookahead.
    pub lookahead: usize,
    /// Encoder GEMM precision.
    pub precision: LiveStreamingPrecision,
    /// Streams open at once: the engine's streaming slots.
    pub max_streams: usize,
    /// Most chunks in one batch.
    pub max_batch: usize,
    /// Device bytes the weights are leased for while the model is loaded.
    pub weights_bytes: u64,
}

/// The settings `[live.streaming]` gives, a stream per `live.max_streams` slot.
#[must_use]
pub fn settings(cfg: &EngineConfig) -> StreamingSettings {
    let s = &cfg.live.streaming;
    let max_streams = usize::try_from(cfg.live.max_streams).unwrap_or(usize::MAX);
    let max_batch = usize::try_from(s.max_batch).unwrap_or(usize::MAX);
    StreamingSettings {
        dir: PathBuf::from(&s.dir),
        lookahead: usize::try_from(s.lookahead).unwrap_or(usize::MAX),
        precision: s.precision,
        max_streams,
        max_batch: max_batch.min(max_streams.max(1)),
        weights_bytes: s.weights_mb.saturating_mul(MIB),
    }
}

/// Leases the model's weights from the card's governor before the model loads, pinned for the
/// engine's life: a card that cannot hold them leaves the engine off instead of failing an
/// allocation later. Each session's stream state is leased at admission by the live-open cap
/// (`live.stream_vram_mb`), so a full card answers `busy`.
///
/// # Errors
///
/// The governor's refusal, saying how much was asked.
pub fn lease_weights(
    governor: &dyn Governor,
    settings: &StreamingSettings,
) -> Result<Lease, String> {
    governor
        .lease_weights(
            &ModelId::new(SET),
            settings.weights_bytes,
            Residency::Pinned,
        )
        .map_err(|e| {
            format!(
                "the card cannot hold the {} weight bytes: {e}",
                settings.weights_bytes
            )
        })
}

/// Whether the set at `dir` may be served: accepted, pulled, converted and verified.
///
/// # Errors
///
/// The reason it may not, naming the command that fixes it.
pub fn provisioned(dir: &Path) -> Result<(), String> {
    let status = provision::serve_status(SET, "the streaming model directory", dir);
    match status.state {
        State::Verified => Ok(()),
        _ => Err(status.reason),
    }
}

#[cfg(feature = "parakeet")]
pub use backend::ScriptrsStreaming;

#[cfg(feature = "parakeet")]
mod backend {
    use ot_engine_asr::parakeet::words::Token;
    use ot_engine_config::LiveStreamingPrecision;
    use ot_engine_gpu::Lease;
    use ot_engine_live::asr::streaming::StreamingBackend;
    use ot_engine_live::error::LiveError;
    use ot_engine_live::protocol::BusyReason;
    use scriptrs::{Precision, Stream, StreamingConfig, StreamingModel, TranscriptionError};

    use super::StreamingSettings;

    /// scriptrs' streaming model as the live engine drives it.
    #[derive(Debug)]
    pub struct ScriptrsStreaming {
        model: StreamingModel,
        name: String,
        /// The governor's lease on the weights, held as long as the model.
        _weights: Option<Lease>,
    }

    impl ScriptrsStreaming {
        /// Loads the converted set at `settings.dir` on CUDA device 0 of this process, with room
        /// for `settings.max_streams` streams, at `settings.precision` (FP16 serves; FP32 gives
        /// NeMo's tokens exactly), holding `weights` (the governor's lease, when the process has
        /// one) for as long as the model.
        ///
        /// # Errors
        ///
        /// [`LiveError::Failed`] when the weights cannot be read or the device refuses them.
        pub fn load(
            settings: &StreamingSettings,
            weights: Option<Lease>,
        ) -> Result<Self, LiveError> {
            let config = StreamingConfig {
                lookahead: settings.lookahead,
                max_streams: settings.max_streams.max(1),
                max_batch: settings.max_batch.max(1),
                precision: match settings.precision {
                    LiveStreamingPrecision::Fp16 => Precision::Fp16,
                    LiveStreamingPrecision::Fp32 => Precision::Fp32,
                },
            };
            let model = StreamingModel::from_native_dir(&settings.dir, &config)
                .map_err(|e| LiveError::Failed(format!("{}: {e}", settings.dir.display())))?;
            Ok(Self {
                model,
                name: super::SET.to_owned(),
                _weights: weights,
            })
        }
    }

    fn failed(e: &TranscriptionError) -> LiveError {
        LiveError::Failed(e.to_string())
    }

    impl StreamingBackend for ScriptrsStreaming {
        type Stream = Stream;

        fn model(&self) -> &str {
            &self.name
        }

        fn chunk_samples(&self) -> usize {
            self.model.chunk_samples()
        }

        fn open_stream(&self) -> Result<Stream, LiveError> {
            // scriptrs refuses only when every slot is open (or the model is multilingual,
            // which this set is not): the session is told `busy`.
            self.model
                .open_stream()
                .map_err(|_| LiveError::Busy(BusyReason::LiveSlots))
        }

        fn push(&self, stream: &mut Stream, audio: &[f32]) -> Result<(), LiveError> {
            stream.push(audio).map_err(|e| failed(&e))
        }

        fn finish(&self, stream: &mut Stream) -> Result<(), LiveError> {
            stream.finish().map_err(|e| failed(&e))
        }

        fn process(&self, streams: &mut [&mut Stream]) -> Result<usize, LiveError> {
            self.model.process(streams).map_err(|e| failed(&e))
        }

        fn tokens(&self, stream: &Stream) -> Vec<Token> {
            stream
                .transcript()
                .tokens
                .into_iter()
                .map(|t| Token {
                    text: t.text,
                    start_s: t.start,
                    end_s: t.end,
                    confidence: t.confidence,
                })
                .collect()
        }

        fn failed(&self, stream: &Stream) -> bool {
            stream.is_failed()
        }
    }
}

#[cfg(test)]
mod tests {
    use ot_engine_config::{LoadInputs, MapEnv};

    use super::*;
    use crate::models::acceptance;
    use crate::models::manifest::Manifest;

    fn config(max_streams: u32) -> EngineConfig {
        let mut cfg = ot_engine_config::load(&LoadInputs {
            operator_file: None,
            env: &MapEnv::default(),
            gpu: None,
        })
        .unwrap()
        .config;
        cfg.live.max_streams = max_streams;
        cfg
    }

    #[test]
    fn the_default_settings_load_the_pinned_set_where_pull_puts_it() {
        let s = settings(&config(48));
        let manifest = Manifest::embedded().unwrap();
        let set = manifest.set(SET).unwrap();
        assert_eq!(s.dir, set.path_under(Path::new("/models/engine")));
        assert_eq!((s.lookahead, s.max_streams, s.max_batch), (6, 48, 32));
        assert_eq!(s.precision, LiveStreamingPrecision::Fp16);
        // The lease is the converted FP32 weights file's size, to the MiB.
        let weights = set
            .converted
            .iter()
            .find(|c| c.name == "model.safetensors")
            .unwrap()
            .size;
        assert_eq!(s.weights_bytes, 2_358 * MIB);
        assert!(weights.abs_diff(s.weights_bytes) < MIB, "{weights}");
        assert_eq!(settings(&config(4)).max_batch, 4);
    }

    #[test]
    fn the_settings_are_read_from_the_live_streaming_table() {
        let mut cfg = config(8);
        cfg.live.streaming = ot_engine_config::LiveStreamingConfig {
            dir: "/elsewhere/set".to_owned(),
            lookahead: 13,
            precision: LiveStreamingPrecision::Fp32,
            max_batch: 2,
            weights_mb: 1_000,
        };
        let s = settings(&cfg);
        assert_eq!(s.dir, Path::new("/elsewhere/set"));
        assert_eq!((s.lookahead, s.max_streams, s.max_batch), (13, 8, 2));
        assert_eq!(s.precision, LiveStreamingPrecision::Fp32);
        assert_eq!(s.weights_bytes, 1_000 * MIB);
    }

    /// A governor with `usable_mb` of budget over a card with room to spare.
    fn governor(usable_mb: u64) -> ot_engine_gpu::EvictingGovernor {
        let budget = ot_engine_gpu::VramBudget {
            vram_budget_mb: usable_mb,
            headroom_mb: 0,
            reserved_external_mb: 0,
            pcm_arena_mb: 0,
        };
        let gib = 1024 * 1024 * 1024;
        let probe = std::sync::Arc::new(ot_engine_gpu::fake::FakeProbe::new(64 * gib, 64 * gib));
        ot_engine_gpu::EvictingGovernor::new(budget, probe).unwrap()
    }

    #[test]
    fn the_weights_are_leased_pinned_for_the_engines_life_and_a_full_card_refuses_them() {
        let s = settings(&config(8));
        let small = governor(1_000);
        let err = lease_weights(&small, &s).unwrap_err();
        assert!(err.contains(&s.weights_bytes.to_string()), "{err}");
        assert_eq!(small.snapshot().leased_weights_bytes, 0);

        let card = governor(4_000);
        let lease = lease_weights(&card, &s).unwrap();
        assert_eq!(card.snapshot().leased_weights_bytes, s.weights_bytes);
        drop(lease);
        assert_eq!(
            card.snapshot().leased_weights_bytes,
            0,
            "an engine that ends gives it back"
        );
    }

    #[test]
    fn the_set_is_not_served_without_the_licence_accepted() {
        let root = tempfile::tempdir().unwrap();
        let manifest = Manifest::embedded().unwrap();
        let set = manifest.set(SET).unwrap();
        let dir = set.path_under(root.path());
        std::fs::create_dir_all(&dir).unwrap();
        let err = provisioned(&dir).unwrap_err();
        assert!(err.contains("nvidia-open-model-license"), "{err}");

        // With the current licence accepted the next gate is the verification of the files.
        let record = acceptance::Record::now(
            SET,
            set,
            acceptance::AcceptedBy::from_env(),
            acceptance::Method::Flag,
        )
        .unwrap();
        acceptance::append(root.path(), &record).unwrap();
        let err = provisioned(&dir).unwrap_err();
        assert!(err.contains("models verify"), "{err}");
    }
}
