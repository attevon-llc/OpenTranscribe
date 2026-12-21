//! Every installed streaming model set served by one live engine kind: the English model is the
//! default and the multilingual one serves the languages it adds. A session runs on the first set,
//! the configured one first (English unless `live.streaming.set` names the other), that serves its
//! language at its lookahead, so choosing another language (or `auto`) in the app selects the
//! multilingual model and loads it on demand like any lazy model; the two are one exclusive group
//! of the card's registry, so the idle one is given back when the other loads.
//!
//! A set installed from the model library while the engine runs is added through the installer's
//! activation hook ([`StreamingHook`]), the path the offline models take: the next session that
//! needs it loads it, and the engine's advertised features name it at once.

use std::sync::{Arc, PoisonError, RwLock};

use ot_engine_config::LiveStreamingSet;
use ot_engine_live::asr::{AsrInfo, AsrSession, AsrSessionCfg, LiveAsr, RoomAsk};
use ot_engine_live::error::LiveError;
use ot_engine_live::protocol::{CommitPolicy, LatencyClass, LiveEngineKind};
use ot_engine_live::slots::SlotLease;

use crate::models::install::Activate;

/// Builds the streaming engine of a set (the server's scriptrs engine; a fake in tests).
pub(crate) type MakeSet =
    Box<dyn Fn(LiveStreamingSet) -> Result<Arc<dyn LiveAsr>, String> + Send + Sync>;

struct Inner {
    engines: RwLock<Vec<(LiveStreamingSet, Arc<dyn LiveAsr>)>>,
    make: MakeSet,
}

/// The streaming engines of the installed sets, in the order a session tries them. Cheap to
/// clone; clones share the list.
#[derive(Clone)]
pub(crate) struct StreamingSets(Arc<Inner>);

impl StreamingSets {
    /// The sets' engines, the default first (the list may start empty), and how to build the
    /// engine of a set installed later.
    #[cfg_attr(
        not(any(test, feature = "parakeet")),
        expect(
            dead_code,
            reason = "only the streaming (scriptrs) build makes the sets"
        )
    )]
    pub(crate) fn new(engines: Vec<(LiveStreamingSet, Arc<dyn LiveAsr>)>, make: MakeSet) -> Self {
        Self(Arc::new(Inner {
            engines: RwLock::new(engines),
            make,
        }))
    }

    /// The engines of `sets`, the default first, built by `make`, which also builds a set
    /// installed later. A set whose engine does not start is left out, with the reason in the log.
    #[cfg_attr(
        not(any(test, feature = "parakeet")),
        expect(
            dead_code,
            reason = "only the streaming (scriptrs) build makes the sets"
        )
    )]
    pub(crate) fn start(sets: Vec<LiveStreamingSet>, make: MakeSet) -> Self {
        let mut engines = Vec::new();
        for set in sets {
            // One set that does not start (its pinned model did not load) leaves the others serving.
            match make(set) {
                Ok(engine) => engines.push((set, engine)),
                Err(e) => {
                    tracing::error!(set = set.name(), error = %e, "a streaming model set is not served");
                }
            }
        }
        Self::new(engines, make)
    }

    fn engines(&self) -> Vec<(LiveStreamingSet, Arc<dyn LiveAsr>)> {
        self.0
            .engines
            .read()
            .unwrap_or_else(PoisonError::into_inner)
            .clone()
    }

    /// The sets served now, the default first.
    pub(crate) fn sets(&self) -> Vec<LiveStreamingSet> {
        self.engines().into_iter().map(|(set, _)| set).collect()
    }

    /// Serves `set` from now on: `Ok(false)` when it already was.
    ///
    /// # Errors
    ///
    /// Why its engine could not be built.
    pub(crate) fn add(&self, set: LiveStreamingSet) -> Result<bool, String> {
        if self.sets().contains(&set) {
            return Ok(false);
        }
        let engine = (self.0.make)(set)?;
        let mut engines = self
            .0
            .engines
            .write()
            .unwrap_or_else(PoisonError::into_inner);
        if engines.iter().any(|(s, _)| *s == set) {
            return Ok(false);
        }
        engines.push((set, engine));
        Ok(true)
    }

    /// The engine a session in `language` at `lookahead` runs on.
    pub(crate) fn pick(&self, language: &str, lookahead: Option<u32>) -> Option<Arc<dyn LiveAsr>> {
        self.engines()
            .into_iter()
            .map(|(_, e)| e)
            .find(|e| e.serves(language) && lookahead.is_none_or(|l| e.offers_lookahead(l)))
    }
}

impl LiveAsr for StreamingSets {
    fn kind(&self) -> LiveEngineKind {
        LiveEngineKind::NvidiaStreaming
    }

    fn info(&self) -> AsrInfo {
        self.engines().first().map_or_else(
            || AsrInfo {
                model: String::new(),
                tick_ms: 0,
                commit_policy: CommitPolicy::Streaming,
                latency_class: LatencyClass::Low,
            },
            |(_, e)| e.info(),
        )
    }

    fn session_info(&self, cfg: &AsrSessionCfg) -> AsrInfo {
        self.pick(&cfg.language, cfg.lookahead)
            .map_or_else(|| self.info(), |e| e.session_info(cfg))
    }

    fn serves(&self, language: &str) -> bool {
        self.engines().iter().any(|(_, e)| e.serves(language))
    }

    fn offers_lookahead(&self, lookahead: u32) -> bool {
        self.engines()
            .iter()
            .any(|(_, e)| e.offers_lookahead(lookahead))
    }

    /// No set served yet: no room, so the kind offers no slot until one is installed. Any set's
    /// room offers the kind's slots; a session is placed on it only with room for its own set
    /// ([`Self::has_room_for`]).
    fn has_room(&self) -> bool {
        self.engines().iter().any(|(_, e)| e.has_room())
    }

    /// The room of the set and lookahead the session would open on, not any set's: a German
    /// session is not placed on streaming because the English model has room.
    fn has_room_for(&self, ask: &RoomAsk<'_>) -> bool {
        self.pick(ask.language, ask.lookahead)
            .is_some_and(|e| e.has_room_for(ask))
    }

    fn as_any(&self) -> Option<&dyn std::any::Any> {
        Some(self)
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

/// The installer's hook for a streaming set: a verified set is served at once.
pub(crate) struct StreamingHook(pub(crate) StreamingSets);

impl Activate for StreamingHook {
    fn activate(&self, set: &str) -> Result<Option<String>, String> {
        let Some(set) = LiveStreamingSet::ALL.into_iter().find(|s| s.name() == set) else {
            return Ok(None);
        };
        self.0.add(set)?;
        tracing::info!(set = set.name(), "a streaming model set is served now");
        Ok(Some(set.name().to_owned()))
    }

    /// Live sessions may hold a served set at any time, so it stays while the engine runs.
    fn deactivate(&self, set: &str) -> Result<Option<String>, String> {
        let served = self.0.sets().into_iter().any(|s| s.name() == set);
        if served {
            return Err(format!(
                "`{set}` serves live sessions, so it stays while the engine runs"
            ));
        }
        Ok(None)
    }
}

#[cfg(test)]
mod tests {
    use std::sync::Arc;

    use ot_engine_live::asr::{AsrInfo, AsrSession, AsrSessionCfg, LiveAsr};
    use ot_engine_live::error::LiveError;
    use ot_engine_live::protocol::{CommitPolicy, LatencyClass, LiveEngineKind};
    use ot_engine_live::slots::SlotLease;

    use ot_engine_config::LiveStreamingSet::{Nemotron35, NemotronEn};

    use super::{StreamingHook, StreamingSets};
    use crate::models::install::Activate;

    /// A streaming set that serves `languages` at `lookaheads`.
    struct Set {
        name: &'static str,
        languages: &'static [&'static str],
        lookaheads: &'static [u32],
        room: bool,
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
        fn has_room(&self) -> bool {
            self.room
        }
        fn open(
            &self,
            _cfg: &AsrSessionCfg,
            _lease: &SlotLease<LiveEngineKind>,
        ) -> Result<Box<dyn AsrSession>, LiveError> {
            Err(LiveError::Failed(self.name.to_owned()))
        }
    }

    fn english() -> Arc<dyn LiveAsr> {
        Arc::new(Set {
            name: "en",
            languages: &["en"],
            lookaheads: &[0, 1, 6, 13],
            room: true,
        })
    }

    fn multilingual() -> Arc<dyn LiveAsr> {
        Arc::new(Set {
            name: "multi",
            languages: &["en", "de", "auto"],
            lookaheads: &[0, 3, 6, 13],
            room: true,
        })
    }

    /// Builds the multilingual engine only, as the server builds a set installed after start.
    fn make() -> super::MakeSet {
        Box::new(|set| match set {
            Nemotron35 => Ok(multilingual()),
            NemotronEn => Err("not in this test".to_owned()),
        })
    }

    fn sets() -> StreamingSets {
        StreamingSets::new(
            vec![(NemotronEn, english()), (Nemotron35, multilingual())],
            make(),
        )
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

    /// A streaming set installed while the engine runs is served at once through the
    /// installer's hook, the path the offline models take: German sessions then run on it, the
    /// served sets name it (the advertised features follow them), and it stays while it serves.
    #[test]
    fn a_set_installed_while_the_engine_runs_is_served_without_a_restart() {
        let sets = StreamingSets::new(vec![(NemotronEn, english())], make());
        let hook = StreamingHook(sets.clone());
        assert!(!sets.serves("de"));
        assert_eq!(hook.activate("whisper-small-native").unwrap(), None);
        assert_eq!(
            hook.activate(Nemotron35.name()).unwrap().as_deref(),
            Some(Nemotron35.name())
        );
        assert!(sets.serves("de"));
        assert_eq!(sets.sets(), [NemotronEn, Nemotron35]);
        assert_eq!(
            sets.pick("en", None).map(|e| e.info().model).as_deref(),
            Some("en")
        );
        // Installing it again changes nothing; a served set stays while the engine runs.
        assert_eq!(
            hook.activate(Nemotron35.name()).unwrap().as_deref(),
            Some(Nemotron35.name())
        );
        assert_eq!(sets.sets().len(), 2);
        assert!(hook.deactivate(Nemotron35.name()).is_err());
    }

    #[test]
    fn with_no_set_at_start_the_kind_has_no_room_until_one_is_installed() {
        let sets = StreamingSets::new(Vec::new(), make());
        assert!(!sets.has_room() && !sets.serves("de"));
        StreamingHook(sets.clone())
            .activate(Nemotron35.name())
            .unwrap();
        assert!(sets.has_room() && sets.serves("de"));
    }

    /// The kind's slots are offered while any set has room, but a session is placed on streaming
    /// only when its own set (by language and lookahead) has room: a German session is not
    /// admitted because the English model has room, and then left without captions.
    #[test]
    fn a_session_is_placed_on_the_room_of_its_own_set() {
        let full = Arc::new(Set {
            name: "multi",
            languages: &["en", "de", "auto"],
            lookaheads: &[0, 3, 6, 13],
            room: false,
        });
        let sets = StreamingSets::new(vec![(NemotronEn, english()), (Nemotron35, full)], make());
        let ask = |language, lookahead| super::RoomAsk {
            language,
            lookahead,
            whisper_model: None,
        };
        assert!(
            sets.has_room(),
            "the English set's room offers the kind's slots"
        );
        assert!(sets.has_room_for(&ask("en", None)));
        assert!(
            !sets.has_room_for(&ask("de", None)),
            "the multilingual set has none"
        );
        assert!(
            !sets.has_room_for(&ask("en", Some(3))),
            "only the multilingual set runs 3"
        );
        assert!(!sets.has_room_for(&ask("ja", None)), "no set serves it");
    }

    /// A set whose engine does not start (a pinned model that did not load) is left out with the
    /// reason in the log; the other set still serves, so one failed load does not turn streaming
    /// off.
    #[test]
    fn a_set_that_does_not_start_leaves_the_other_serving() {
        let sets = StreamingSets::start(vec![NemotronEn, Nemotron35], make());
        assert_eq!(sets.sets(), [Nemotron35]);
        assert!(sets.serves("de"));
    }
}
