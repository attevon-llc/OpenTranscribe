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

use ot_engine_config::EngineConfig;

use crate::models::manifest::Manifest;
use crate::models::provision::{self, State};

/// The model set the streaming engine serves.
pub const SET: &str = "nemotron-speech-streaming-en-0_6b";
/// The models root `ot-engine models pull` fills in the shipped images.
const MODELS_ROOT: &str = "/models/engine";
/// Encoder frames of lookahead: 560 ms chunks, one of the English model's trained values (0, 1, 6,
/// 13; scriptrs `StreamingConfig::lookahead`).
const LOOKAHEAD: usize = 6;
/// Most chunks encoded together (scriptrs' default `max_batch`).
const MAX_BATCH: usize = 32;

/// How the streaming model is loaded.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StreamingSettings {
    /// The set directory: `<models root>/<set dir>/<revision>`.
    pub dir: PathBuf,
    /// Encoder frames of lookahead.
    pub lookahead: usize,
    /// Streams open at once: the engine's streaming slots.
    pub max_streams: usize,
    /// Most chunks in one batch.
    pub max_batch: usize,
}

/// The settings for `cfg`: the pinned set under the models root, the shipped lookahead, a stream
/// per `live.max_streams` slot.
///
/// # Errors
///
/// The embedded manifest is unreadable or has no streaming set.
pub fn settings(cfg: &EngineConfig) -> Result<StreamingSettings, String> {
    let manifest = Manifest::embedded().map_err(|e| e.to_string())?;
    let set = manifest.set(SET).map_err(|e| e.to_string())?;
    let max_streams = usize::try_from(cfg.live.max_streams).unwrap_or(usize::MAX);
    Ok(StreamingSettings {
        dir: set.path_under(Path::new(MODELS_ROOT)),
        lookahead: LOOKAHEAD,
        max_streams,
        max_batch: MAX_BATCH.min(max_streams.max(1)),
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
    }

    impl ScriptrsStreaming {
        /// Loads the converted set at `settings.dir` on CUDA device 0 of this process, with room
        /// for `settings.max_streams` streams, at `precision` (FP16 serves; FP32 gives NeMo's
        /// tokens exactly).
        ///
        /// # Errors
        ///
        /// [`LiveError::Failed`] when the weights cannot be read or the device refuses them.
        pub fn load(settings: &StreamingSettings, precision: Precision) -> Result<Self, LiveError> {
            let config = StreamingConfig {
                lookahead: settings.lookahead,
                max_streams: settings.max_streams.max(1),
                max_batch: settings.max_batch.max(1),
                precision,
            };
            let model = StreamingModel::from_native_dir(&settings.dir, &config)
                .map_err(|e| LiveError::Failed(format!("{}: {e}", settings.dir.display())))?;
            Ok(Self {
                model,
                name: super::SET.to_owned(),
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
    fn the_settings_point_at_the_pinned_set_with_a_stream_per_slot() {
        let s = settings(&config(48)).unwrap();
        assert_eq!(
            s.dir,
            Path::new(
                "/models/engine/nemotron-speech-streaming-en-0_6b/ebe59e5a817142986528bbbee5dba8db7b38ed50"
            )
        );
        assert_eq!((s.lookahead, s.max_streams, s.max_batch), (6, 48, 32));
        assert_eq!(settings(&config(4)).unwrap().max_batch, 4);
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
