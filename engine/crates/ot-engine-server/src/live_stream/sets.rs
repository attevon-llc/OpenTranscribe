//! Every installed streaming model set served by one live engine kind: the English model is the
//! default and the multilingual one serves the languages it adds. A session runs on the first set,
//! the configured one first (English unless `live.streaming.set` names the other), that serves its
//! language at its lookahead, so choosing another language (or `auto`) in the app selects the
//! multilingual model and loads it on demand like any lazy model; the two are one exclusive group
//! of the card's registry, so the idle one is given back when the other loads.

use std::sync::Arc;

use ot_engine_live::asr::{AsrInfo, AsrSession, AsrSessionCfg, LiveAsr};
use ot_engine_live::error::LiveError;
use ot_engine_live::protocol::LiveEngineKind;
use ot_engine_live::slots::SlotLease;

/// The streaming engines of the installed sets, in the order a session tries them.
pub(crate) struct StreamingSets {
    default: Arc<dyn LiveAsr>,
    engines: Vec<Arc<dyn LiveAsr>>,
}

impl StreamingSets {
    /// The sets' engines, the default first; `None` for an empty list.
    pub(crate) fn new(engines: Vec<Arc<dyn LiveAsr>>) -> Option<Self> {
        let default = Arc::clone(engines.first()?);
        Some(Self { default, engines })
    }

    /// The engine a session in `language` at `lookahead` runs on.
    pub(crate) fn pick(&self, language: &str, lookahead: Option<u32>) -> Option<&Arc<dyn LiveAsr>> {
        self.engines
            .iter()
            .find(|e| e.serves(language) && lookahead.is_none_or(|l| e.offers_lookahead(l)))
    }
}

impl LiveAsr for StreamingSets {
    fn kind(&self) -> LiveEngineKind {
        LiveEngineKind::NvidiaStreaming
    }

    fn info(&self) -> AsrInfo {
        self.default.info()
    }

    fn session_info(&self, cfg: &AsrSessionCfg) -> AsrInfo {
        self.pick(&cfg.language, cfg.lookahead)
            .map_or_else(|| self.info(), |e| e.session_info(cfg))
    }

    fn serves(&self, language: &str) -> bool {
        self.engines.iter().any(|e| e.serves(language))
    }

    fn offers_lookahead(&self, lookahead: u32) -> bool {
        self.engines.iter().any(|e| e.offers_lookahead(lookahead))
    }

    fn has_room(&self) -> bool {
        self.engines.iter().any(|e| e.has_room())
    }

    fn open(
        &self,
        cfg: &AsrSessionCfg,
        lease: &SlotLease<LiveEngineKind>,
    ) -> Result<Box<dyn AsrSession>, LiveError> {
        self.pick(&cfg.language, cfg.lookahead)
            .ok_or_else(|| {
                LiveError::Failed(format!(
                    "no installed streaming model serves {} at that lookahead",
                    cfg.language
                ))
            })?
            .open(cfg, lease)
    }
}

#[cfg(test)]
mod tests {
    use std::sync::Arc;

    use ot_engine_live::asr::{AsrInfo, AsrSession, AsrSessionCfg, LiveAsr};
    use ot_engine_live::error::LiveError;
    use ot_engine_live::protocol::{CommitPolicy, LatencyClass, LiveEngineKind};
    use ot_engine_live::slots::SlotLease;

    use super::StreamingSets;

    /// A streaming set that serves `languages` at `lookaheads`.
    struct Set {
        name: &'static str,
        languages: &'static [&'static str],
        lookaheads: &'static [u32],
    }

    impl LiveAsr for Set {
        fn kind(&self) -> LiveEngineKind {
            LiveEngineKind::NvidiaStreaming
        }
        fn info(&self) -> AsrInfo {
            AsrInfo {
                model: self.name.to_owned(),
                tick_ms: 160,
                commit_policy: CommitPolicy::Streaming,
                latency_class: LatencyClass::Low,
            }
        }
        fn serves(&self, language: &str) -> bool {
            self.languages.contains(&language)
        }
        fn offers_lookahead(&self, lookahead: u32) -> bool {
            self.lookaheads.contains(&lookahead)
        }
        fn open(
            &self,
            _cfg: &AsrSessionCfg,
            _lease: &SlotLease<LiveEngineKind>,
        ) -> Result<Box<dyn AsrSession>, LiveError> {
            Err(LiveError::Failed(self.name.to_owned()))
        }
    }

    fn sets() -> StreamingSets {
        let english: Arc<dyn LiveAsr> = Arc::new(Set {
            name: "en",
            languages: &["en"],
            lookaheads: &[0, 1, 6, 13],
        });
        let multilingual: Arc<dyn LiveAsr> = Arc::new(Set {
            name: "multi",
            languages: &["en", "de", "auto"],
            lookaheads: &[0, 3, 6, 13],
        });
        StreamingSets::new(vec![english, multilingual]).unwrap_or_else(|| unreachable!())
    }

    fn picked(sets: &StreamingSets, language: &str, lookahead: Option<u32>) -> Option<String> {
        sets.pick(language, lookahead).map(|e| e.info().model)
    }

    /// English is the default model; another language, `auto` or a lookahead only the
    /// multilingual model was trained with selects the multilingual one.
    #[test]
    fn english_runs_on_the_english_model_and_other_languages_on_the_multilingual_one() {
        let s = sets();
        assert_eq!(picked(&s, "en", None).as_deref(), Some("en"));
        assert_eq!(picked(&s, "en", Some(6)).as_deref(), Some("en"));
        assert_eq!(picked(&s, "de", None).as_deref(), Some("multi"));
        assert_eq!(picked(&s, "auto", None).as_deref(), Some("multi"));
        assert_eq!(picked(&s, "en", Some(3)).as_deref(), Some("multi"));
        assert_eq!(picked(&s, "ja", None), None);
        assert!(s.serves("de") && s.offers_lookahead(3) && s.offers_lookahead(1));
        assert_eq!(s.info().model, "en", "the default set reports first");
    }
}
