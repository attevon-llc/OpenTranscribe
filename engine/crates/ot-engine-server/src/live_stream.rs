//! The NVIDIA streaming live engine of this process (FU-09): the model set `live.streaming.set`
//! names, Nemotron Speech Streaming EN 0.6B or Nemotron 3.5 ASR Streaming 0.6B, on scriptrs'
//! `StreamingModel`, served by [`StreamingEngine`](ot_engine_live::asr::streaming::StreamingEngine).
//!
//! The engine exists only when `live.max_streams` gives it slots **and** its model set is
//! provisioned: the set's licence accepted, the set pulled, converted and verified
//! ([`provision::serve_status`] reads the acceptance first). Otherwise it is left out with the
//! reason in the log, and `auto` falls through to the re-decode engines; nothing advertises a
//! streaming slot that cannot be served.
//!
//! Each lookahead sessions run at is a lazy model of the card's registry ([`RegistryStreaming`]):
//! it loads when a session's first audio needs it, its weights leased from the card's VRAM
//! governor like every other model's, and is given back once no session holds it and it has been
//! idle (the card's idle reaper, or another model needing the room).
//!
//! Docs: <https://docs.rs/scriptrs/0.5.1/scriptrs/struct.StreamingModel.html>,
//! <https://docs.rs/scriptrs/0.5.1/scriptrs/struct.StreamingConfig.html>.

use std::path::{Path, PathBuf};

use ot_engine_config::{EngineConfig, LiveStreamingPrecision, LiveStreamingSet};

use crate::models::provision::{self, State};

mod languages;
mod registry;

pub use languages::languages;
pub use registry::{Claim, Held, RegistryStreaming, model_id, register};

const MIB: u64 = 1024 * 1024;

/// How the streaming model is loaded (`[live.streaming]`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StreamingSettings {
    /// The model set.
    pub set: LiveStreamingSet,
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
        set: s.set,
        dir: PathBuf::from(&s.dir),
        lookahead: usize::try_from(s.lookahead).unwrap_or(usize::MAX),
        precision: s.precision,
        max_streams,
        max_batch: max_batch.min(max_streams.max(1)),
        weights_bytes: s.weights_mb.saturating_mul(MIB),
    }
}

/// Audio samples of one chunk at `lookahead`: `1 + lookahead` encoder frames of 80 ms at 16 kHz
/// (scriptrs `StreamingConfig::lookahead`), known before the model loads.
#[must_use]
pub const fn chunk_samples(lookahead: usize) -> usize {
    1_280 * (1 + lookahead)
}

/// Whether `set` at `dir` may be served: accepted, pulled, converted and verified.
///
/// # Errors
///
/// The reason it may not, naming the command that fixes it.
pub fn provisioned(set: LiveStreamingSet, dir: &Path) -> Result<(), String> {
    let status = provision::serve_status(set.name(), "the streaming model directory", dir);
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
    use ot_engine_live::asr::streaming::StreamingBackend;
    use ot_engine_live::error::LiveError;
    use ot_engine_live::protocol::BusyReason;
    use scriptrs::{Precision, Stream, StreamingConfig, StreamingModel, TranscriptionError};

    use super::StreamingSettings;

    /// scriptrs' streaming model as the live engine drives it; the card's registry loads it
    /// ([`super::RegistryStreaming`]) and clones share the one model.
    #[derive(Debug, Clone)]
    pub struct ScriptrsStreaming {
        model: StreamingModel,
        name: String,
    }

    impl ScriptrsStreaming {
        /// Loads the converted set at `settings.dir` on CUDA device 0 of this process, with room
        /// for `settings.max_streams` streams, at `settings.lookahead` and `settings.precision`
        /// (FP16 serves; FP32 gives NeMo's tokens exactly). Blocking.
        ///
        /// # Errors
        ///
        /// [`LiveError::Failed`] when the weights cannot be read or the device refuses them.
        pub fn load(settings: &StreamingSettings) -> Result<Self, LiveError> {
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
                name: settings.set.name().to_owned(),
            })
        }
    }

    fn failed(e: &TranscriptionError) -> LiveError {
        LiveError::Failed(e.to_string())
    }

    impl StreamingBackend for ScriptrsStreaming {
        type Stream = Stream;
        type Hold = ();

        fn model(&self) -> &str {
            &self.name
        }

        fn chunk_samples(&self) -> usize {
            self.model.chunk_samples()
        }

        fn hold(&self) -> Result<(), LiveError> {
            Ok(())
        }

        fn open_stream(&self, (): &(), prompt: Option<&str>) -> Result<Stream, LiveError> {
            let opened = match prompt {
                Some(tag) if !self.model.languages().any(|l| l == tag) => {
                    return Err(LiveError::Failed(format!(
                        "{} has no `{tag}` language prompt",
                        self.name
                    )));
                }
                Some(tag) => self.model.open_stream_in(tag),
                None => self.model.open_stream(),
            };
            // With the prompt checked, scriptrs refuses only when every slot is open (or a
            // multilingual model is opened without a prompt, which its set never is): the session
            // is told `busy`.
            opened.map_err(|_| LiveError::Busy(BusyReason::LiveSlots))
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
        assert_eq!(s.set, LiveStreamingSet::NemotronEn);
        let set = manifest.set(s.set.name()).unwrap();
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

    /// The multilingual set's lines the defaults' `[live.streaming]` comment gives (`dir`,
    /// `weights_mb`) load the set where `pull` puts it, leased for its converted weights file.
    #[test]
    fn the_documented_multilingual_settings_load_the_pinned_set() {
        let text = include_str!("../../../config/defaults.toml");
        let line = |key: &str| {
            text.lines()
                .find_map(|l| l.strip_prefix(&format!("#   {key} = ")))
                .unwrap()
                .trim_matches('"')
                .to_owned()
        };
        assert_eq!(line("set"), LiveStreamingSet::Nemotron35.name());
        let manifest = Manifest::embedded().unwrap();
        let set = manifest.set(LiveStreamingSet::Nemotron35.name()).unwrap();
        assert_eq!(
            Path::new(&line("dir")),
            set.path_under(Path::new("/models/engine"))
        );
        let weights = set
            .converted
            .iter()
            .find(|c| c.name == "model.safetensors")
            .unwrap()
            .size;
        let leased = line("weights_mb").parse::<u64>().unwrap() * MIB;
        assert!(weights <= leased && leased - weights < MIB, "{weights}");
    }

    #[test]
    fn the_settings_are_read_from_the_live_streaming_table() {
        let mut cfg = config(8);
        cfg.live.streaming = ot_engine_config::LiveStreamingConfig {
            set: LiveStreamingSet::Nemotron35,
            dir: "/elsewhere/set".to_owned(),
            lookahead: 13,
            precision: LiveStreamingPrecision::Fp32,
            max_batch: 2,
            weights_mb: 1_000,
        };
        let s = settings(&cfg);
        assert_eq!(s.set, LiveStreamingSet::Nemotron35);
        assert_eq!(s.dir, Path::new("/elsewhere/set"));
        assert_eq!((s.lookahead, s.max_streams, s.max_batch), (13, 8, 2));
        assert_eq!(s.precision, LiveStreamingPrecision::Fp32);
        assert_eq!(s.weights_bytes, 1_000 * MIB);
    }

    /// Each set is gated on its own licence: accepting one does not serve the other.
    #[test]
    fn a_set_is_not_served_without_its_own_licence_accepted() {
        let root = tempfile::tempdir().unwrap();
        let manifest = Manifest::embedded().unwrap();
        for (set, licence) in [
            (LiveStreamingSet::NemotronEn, "nvidia-open-model-license"),
            (LiveStreamingSet::Nemotron35, "openmdw-1.1"),
        ] {
            let pinned = manifest.set(set.name()).unwrap();
            let dir = pinned.path_under(root.path());
            std::fs::create_dir_all(&dir).unwrap();
            let err = provisioned(set, &dir).unwrap_err();
            assert!(err.contains(licence), "{err}");

            // With the current licence accepted the next gate is the verification of the files.
            let record = acceptance::Record::now(
                set.name(),
                pinned,
                acceptance::AcceptedBy::from_env(),
                acceptance::Method::Flag,
            )
            .unwrap();
            acceptance::append(root.path(), &record).unwrap();
            let err = provisioned(set, &dir).unwrap_err();
            assert!(err.contains("models verify"), "{err}");
        }
    }
}
