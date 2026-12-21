//! The NVIDIA streaming live engine of this process: the model set `live.streaming.set`
//! names, Nemotron Speech Streaming EN 0.6B or Nemotron 3.5 ASR Streaming 0.6B, on scriptrs'
//! `StreamingModel`, served by [`StreamingEngine`](ot_engine_live::asr::streaming::StreamingEngine).
//!
//! The engine exists only when `live.max_streams` gives it slots **and** a streaming model set is
//! provisioned: the set's licence accepted, the set pulled, converted and verified
//! (`provision::serve_status` reads the acceptance first). The set `live.streaming.set` names is
//! preferred; every provisioned set is served (`served_all`, the configured set first: English
//! sessions on the English model by default, the other languages on the multilingual one), so
//! installing either model is enough. Otherwise it is left out with the reason in the log, and
//! `auto` falls through to the re-decode engines; nothing advertises a streaming slot that cannot
//! be served.
//!
//! Each lookahead sessions run at is a model of the card's registry (`RegistryStreaming`), its
//! weights leased from the card's VRAM governor like every other model's. With
//! `live.streaming.residency = "lazy"` it loads when a session's first audio needs it and is given
//! back once no session holds it and it has been idle (the card's idle reaper, or another model
//! needing the room). With `"pinned"` the default set's model at the default lookahead loads at
//! start and stays, so a first session never waits for the load; other lookaheads and the other
//! set stay lazy.
//!
//! Docs: <https://docs.rs/scriptrs/0.5.1/scriptrs/struct.StreamingModel.html>,
//! <https://docs.rs/scriptrs/0.5.1/scriptrs/struct.StreamingConfig.html>.

use std::path::{Path, PathBuf};

use ot_engine_config::{EngineConfig, LiveStreamingPrecision, LiveStreamingSet};
use ot_engine_gpu::registry::residency;
use ot_engine_gpu::{ModelId, Residency};

use crate::models::manifest::Manifest;
use crate::models::provision::{self, State};

mod languages;
#[cfg(any(test, feature = "parakeet"))]
mod registry;
mod sets;

pub use languages::languages;

#[cfg(feature = "parakeet")]
pub(crate) use registry::register;
pub(crate) use sets::{StreamingHook, StreamingSets};

const MIB: u64 = 1024 * 1024;

/// The registry id of the streaming model of `set` at `lookahead` encoder frames: each lookahead a
/// session runs at is its own model on the card.
#[must_use]
pub(crate) fn model_id(set: &str, lookahead: usize) -> ModelId {
    ModelId::new(&format!("{set}-lookahead-{lookahead}"))
}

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
    /// `Pinned`: the model loads when it is registered and is never evicted. Only the default
    /// set (`served_all`) at its default lookahead is pinned (`for_lookahead`); the others a
    /// session may ask for stay lazy.
    pub residency: Residency,
}

/// The settings `[live.streaming]` gives, a stream per `live.max_streams` slot.
#[must_use]
pub(crate) fn settings(cfg: &EngineConfig) -> StreamingSettings {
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
        residency: residency(s.residency),
    }
}

impl StreamingSettings {
    /// These settings for the model of `lookahead`: pinned only when it is the default one, since
    /// each lookahead is its own copy of the weights and the budget commits one.
    #[cfg(any(test, feature = "parakeet"))]
    #[must_use]
    pub(crate) fn for_lookahead(&self, lookahead: usize) -> Self {
        Self {
            lookahead,
            residency: if lookahead == self.lookahead {
                self.residency
            } else {
                Residency::Lazy
            },
            ..self.clone()
        }
    }
}

/// Audio samples of one chunk at `lookahead`: `1 + lookahead` encoder frames of 80 ms at 16 kHz
/// (scriptrs `StreamingConfig::lookahead`), known before the model loads.
#[cfg(any(test, feature = "parakeet"))]
#[must_use]
pub(crate) const fn chunk_samples(lookahead: usize) -> usize {
    1_280 * (1 + lookahead)
}

/// How many samples before `k` whole chunks scriptrs 0.5.1 can already encode its `k`-th chunk,
/// less one mel hop of margin. Mel frame `i` is final once its centred 400-sample window has
/// arrived, at `160 * i + 200` samples (`src/frontend/stream.rs`), and a stream's first chunk is
/// 7 mel frames shorter than the rest (`first_mel = 8 * frames - 7`, `src/streaming.rs`
/// `next_chunk`), so the `k`-th chunk's last frame, `k * 8 * frames - 8`, is final at
/// `k * chunk - 1280 + 200 = k * chunk - 1080` samples (`chunk = 1280 * frames`). The margin of
/// one 160-sample hop keeps a rounding or a frontend change from running a chunk before it is
/// complete; it costs 10 ms.
#[cfg(any(test, feature = "parakeet"))]
pub(crate) const READY_LEAD_SAMPLES: usize = 1_080 - 160;

/// Whether `set` at `dir` may be served: accepted, pulled, converted and verified.
///
/// # Errors
///
/// The reason it may not, naming the command that fixes it.
pub(crate) fn provisioned(set: LiveStreamingSet, dir: &Path) -> Result<(), String> {
    let status = provision::serve_status(set.name(), "the streaming model directory", dir);
    match status.state {
        State::Verified => Ok(()),
        _ => Err(status.reason),
    }
}

/// The settings of the set this engine serves: the configured set where `[live.streaming]` puts it
/// when it is provisioned there; otherwise the first pinned streaming set, the configured one
/// first, provisioned under the same models root (`dir` less its last two parts) at the directory
/// `ot-engine models pull` fills (`<root>/<set dir>/<revision>`), leased for its converted weights
/// file (rounded up to the MiB), at the configured lookahead or the nearest one that set offers.
///
/// # Errors
///
/// The configured set's reason when no streaming set may be served.
pub(crate) fn served(cfg: &EngineConfig) -> Result<StreamingSettings, String> {
    served_all(cfg)?
        .into_iter()
        .next()
        .ok_or_else(|| "no streaming set is installed".to_owned())
}

/// The settings of every set this engine serves, in [`served`]'s order: the configured set first
/// (the English model by default), then the other one when it is provisioned too. Each is a model
/// of its own, loaded on the first session that needs it (`StreamingSets`).
///
/// # Errors
///
/// The configured set's reason when no streaming set may be served.
pub(crate) fn served_all(cfg: &EngineConfig) -> Result<Vec<StreamingSettings>, String> {
    let configured = settings(cfg);
    let configured_reason = provisioned(configured.set, &configured.dir).err();
    let mut found = Vec::new();
    if configured_reason.is_none() {
        found.push(configured.clone());
    }
    let reason = configured_reason.unwrap_or_default();
    let Some(root) = configured.dir.ancestors().nth(2) else {
        return if found.is_empty() {
            Err(reason)
        } else {
            Ok(found)
        };
    };
    let manifest = Manifest::embedded().map_err(|e| e.to_string())?;
    let others = LiveStreamingSet::ALL
        .into_iter()
        .filter(|s| *s != configured.set);
    for set in std::iter::once(configured.set).chain(others) {
        let Ok(pinned) = manifest.set(set.name()) else {
            continue;
        };
        let dir = pinned.path_under(root);
        if dir == configured.dir
            || found.iter().any(|f: &StreamingSettings| f.set == set)
            || provisioned(set, &dir).is_err()
        {
            continue;
        }
        let weights_bytes = pinned
            .converted
            .iter()
            .find(|c| c.name == "model.safetensors")
            .map_or(configured.weights_bytes, |c| c.size.div_ceil(MIB) * MIB);
        // Only the set the engine runs by default, the first served, keeps the configured pin:
        // each set is its own copy of the weights and the budget commits one.
        let residency = if found.is_empty() {
            configured.residency
        } else {
            Residency::Lazy
        };
        found.push(StreamingSettings {
            set,
            dir,
            lookahead: nearest_lookahead(set, configured.lookahead),
            weights_bytes,
            residency,
            ..configured.clone()
        });
    }
    if found.is_empty() {
        Err(reason)
    } else {
        Ok(found)
    }
}

/// `lookahead` when `set` was trained with it, else the nearest value it was (the smaller on a tie).
fn nearest_lookahead(set: LiveStreamingSet, lookahead: usize) -> usize {
    set.lookaheads()
        .iter()
        .map(|&l| usize::try_from(l).unwrap_or(usize::MAX))
        .min_by_key(|&l| l.abs_diff(lookahead))
        .unwrap_or(lookahead)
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
            residency: ot_engine_config::Residency::Pinned,
            batch_window_ms: 0,
            tick_deadline_ms: 500,
        };
        let s = settings(&cfg);
        assert_eq!(s.set, LiveStreamingSet::Nemotron35);
        assert_eq!(s.dir, Path::new("/elsewhere/set"));
        assert_eq!((s.lookahead, s.max_streams, s.max_batch), (13, 8, 2));
        assert_eq!(s.residency, Residency::Pinned);
        assert_eq!(s.precision, LiveStreamingPrecision::Fp32);
        assert_eq!(s.weights_bytes, 1_000 * MIB);
    }

    /// Makes `set` provisioned under `root` (`provision::test_support`).
    fn provision(root: &Path, set: LiveStreamingSet) {
        provision::test_support::provisioned_for_test(root, set.name());
    }

    /// The shipped table pointed at `root`: the English set at the directory `pull` fills there.
    fn config_under(root: &Path) -> EngineConfig {
        let mut cfg = config(4);
        let manifest = Manifest::embedded().unwrap();
        let en = manifest.set(LiveStreamingSet::NemotronEn.name()).unwrap();
        cfg.live.streaming.dir = en.path_under(root).to_string_lossy().into_owned();
        cfg
    }

    #[test]
    fn the_configured_set_is_served_when_it_is_installed() {
        let root = tempfile::tempdir().unwrap();
        provision(root.path(), LiveStreamingSet::NemotronEn);
        provision(root.path(), LiveStreamingSet::Nemotron35);
        let cfg = config_under(root.path());
        assert_eq!(served(&cfg).unwrap(), settings(&cfg));
    }

    #[test]
    fn healthz_names_the_streaming_model_only_when_one_can_be_served() {
        let root = tempfile::tempdir().unwrap();
        let none = crate::live_capacity::live_object(&config_under(root.path()));
        assert!(none.get("streaming_model").is_none(), "{none}");
        provision(root.path(), LiveStreamingSet::Nemotron35);
        let cfg = config_under(root.path());
        let live = crate::live_capacity::live_object(&cfg);
        let want = model_id(LiveStreamingSet::Nemotron35.name(), 6).to_string();
        assert_eq!(live["streaming_model"], want.as_str(), "{live}");
        assert!(live["capacity_source"].is_string(), "{live}");
    }

    /// An operator who installed only the multilingual model gets it, with no `[live.streaming]`
    /// edit: its directory, its weights lease and the shipped lookahead (6, which it also offers).
    #[test]
    fn only_the_other_set_installed_serves_the_other_set() {
        let root = tempfile::tempdir().unwrap();
        provision(root.path(), LiveStreamingSet::Nemotron35);
        let s = served(&config_under(root.path())).unwrap();
        let manifest = Manifest::embedded().unwrap();
        let pinned = manifest.set(LiveStreamingSet::Nemotron35.name()).unwrap();
        assert_eq!(s.set, LiveStreamingSet::Nemotron35);
        assert_eq!(s.dir, pinned.path_under(root.path()));
        // The lease the defaults' comment documents for this set: 2434 MiB.
        assert_eq!(s.weights_bytes, 2_434 * MIB);
        assert_eq!((s.lookahead, s.max_streams), (6, 4));
    }

    /// Both sets installed: both are served, the configured English one first (the default a
    /// session runs on), the multilingual one for the other languages.
    #[test]
    fn both_sets_installed_are_both_served_english_first() {
        let root = tempfile::tempdir().unwrap();
        provision(root.path(), LiveStreamingSet::NemotronEn);
        provision(root.path(), LiveStreamingSet::Nemotron35);
        let all = served_all(&config_under(root.path())).unwrap();
        let sets: Vec<LiveStreamingSet> = all.iter().map(|s| s.set).collect();
        assert_eq!(
            sets,
            [LiveStreamingSet::NemotronEn, LiveStreamingSet::Nemotron35]
        );
        assert_eq!(all[1].weights_bytes, 2_434 * MIB);
        let one = tempfile::tempdir().unwrap();
        provision(one.path(), LiveStreamingSet::NemotronEn);
        assert_eq!(served_all(&config_under(one.path())).unwrap().len(), 1);
    }

    /// `live.streaming.residency = "pinned"` pins the set the engine runs by default, the first
    /// served, and no other: each set is its own copy of the weights and the budget commits one.
    #[test]
    fn with_both_sets_installed_only_the_default_set_is_pinned() {
        let root = tempfile::tempdir().unwrap();
        provision(root.path(), LiveStreamingSet::NemotronEn);
        provision(root.path(), LiveStreamingSet::Nemotron35);
        let mut cfg = config_under(root.path());
        cfg.live.streaming.residency = ot_engine_config::Residency::Pinned;
        let all = served_all(&cfg).unwrap();
        let pinned: Vec<(LiveStreamingSet, Residency)> =
            all.iter().map(|s| (s.set, s.residency)).collect();
        assert_eq!(
            pinned,
            [
                (LiveStreamingSet::NemotronEn, Residency::Pinned),
                (LiveStreamingSet::Nemotron35, Residency::Lazy),
            ]
        );
    }

    /// The set named by the environment alone (the table's `dir` still the English one's) is found
    /// where `pull` puts it.
    #[test]
    fn a_set_named_without_its_dir_is_found_where_pull_puts_it() {
        let root = tempfile::tempdir().unwrap();
        provision(root.path(), LiveStreamingSet::NemotronEn);
        provision(root.path(), LiveStreamingSet::Nemotron35);
        let mut cfg = config_under(root.path());
        cfg.live.streaming.set = LiveStreamingSet::Nemotron35;
        assert_eq!(served(&cfg).unwrap().set, LiveStreamingSet::Nemotron35);
    }

    #[test]
    fn a_lookahead_the_other_set_lacks_becomes_its_nearest() {
        let root = tempfile::tempdir().unwrap();
        provision(root.path(), LiveStreamingSet::Nemotron35);
        let mut cfg = config_under(root.path());
        cfg.live.streaming.lookahead = 1;
        assert_eq!(served(&cfg).unwrap().lookahead, 0);
        cfg.live.streaming.lookahead = 2;
        assert_eq!(served(&cfg).unwrap().lookahead, 3);
    }

    #[test]
    fn with_no_set_installed_the_configured_reason_is_given() {
        let root = tempfile::tempdir().unwrap();
        let err = served(&config_under(root.path())).unwrap_err();
        assert!(err.contains("nvidia-open-model-license"), "{err}");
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
    /// Only the default lookahead's model is pinned: each lookahead is its own copy of the weights
    /// and the budget commits one.
    #[test]
    fn only_the_default_lookahead_keeps_the_configured_pin() {
        let mut cfg = config(4);
        cfg.live.streaming.residency = ot_engine_config::Residency::Pinned;
        let s = settings(&cfg);
        assert_eq!(s.residency, Residency::Pinned);
        assert_eq!(s.for_lookahead(s.lookahead).residency, Residency::Pinned);
        assert_eq!(s.for_lookahead(0).residency, Residency::Lazy);
        assert_eq!(s.for_lookahead(0).lookahead, 0);
    }
}
