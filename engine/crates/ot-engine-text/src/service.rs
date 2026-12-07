//! `TextService`: the served roles, their lanes, and every capability's call path.
//!
//! Each call is checked before it is queued (bounds, model id, options), queued on its role's
//! lane in its admission class, run on the blocking pool, and its result is checked before it
//! leaves (one result per input, spans inside their text, vectors of the model's width). The
//! gRPC service and the OpenAI-compatible route call the same methods.

use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;

use ot_engine_core::{Class, EngineError, FairnessKey, Readiness, ReadyState};
use tokio_util::sync::{CancellationToken, DropGuard};

use crate::backend::{
    Backends, CodePointRange, Embedder, Embeddings, LabelScores, Lexical, NerOptions, TextSpan,
};
use crate::checks::{check_ner_options, checked_spans, find, internal, same_count, spans_inside};
use crate::error::TextError;
use crate::lane::{AudioBacklog, Lane, LaneConfig, NoAudio};
use crate::limits::{check_documents, check_text, check_texts, check_words};
use crate::roles::{MissingRoles, Role, RoleSelection};

/// Who a call is for: its admission class and fairness key.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Admit {
    /// Admission class.
    pub class: Class,
    /// Round-robin key inside the class.
    pub key: FairnessKey,
}

/// A reply with the revision of the model (or analyzer) that produced it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Revised<T> {
    /// The model revision, `pii_revision` or the splitter's revision.
    pub revision: String,
    /// The per-input results, in input order.
    pub items: T,
}

/// The `Text` service of one engine process.
#[derive(Debug)]
pub struct TextService {
    backends: Backends,
    lanes: BTreeMap<Role, Arc<Lane>>,
    readiness: Readiness,
    _stop: DropGuard,
}

impl TextService {
    /// Starts the lanes of the selected roles on the current Tokio runtime. Backends of roles
    /// that are not served are dropped, except the span models `DetectPii` may use.
    ///
    /// # Errors
    ///
    /// [`MissingRoles`] when `text.roles` names a role these backends cannot serve.
    pub fn start(
        backends: Backends,
        selection: &RoleSelection,
        cfg: LaneConfig,
        readiness: Readiness,
    ) -> Result<Self, MissingRoles> {
        Self::start_with(backends, selection, cfg, readiness, Arc::new(NoAudio))
    }

    /// [`Self::start`], with backfill calls throttled while `backlog` reports audio work
    /// ([`crate::lane`]).
    ///
    /// # Errors
    ///
    /// As [`Self::start`].
    pub fn start_with(
        mut backends: Backends,
        selection: &RoleSelection,
        cfg: LaneConfig,
        readiness: Readiness,
        backlog: Arc<dyn AudioBacklog>,
    ) -> Result<Self, MissingRoles> {
        let roles = selection.resolve(&backends.roles())?;
        if !roles.contains(&Role::Classify) {
            backends.classifiers.clear();
        }
        if !roles.contains(&Role::Rerank) {
            backends.rerankers.clear();
        }
        if !roles.contains(&Role::Embed) {
            backends.embedders.clear();
        }
        if !roles.contains(&Role::Ner) && !roles.contains(&Role::Pii) {
            backends.ners.clear();
        }
        if !roles.contains(&Role::Pii) {
            backends.pii = None;
        }
        if !roles.contains(&Role::Sentences) {
            backends.sentences = None;
        }
        if !roles.contains(&Role::Lexical) {
            backends.lexical = None;
        }
        let stop = CancellationToken::new();
        let lanes = roles
            .iter()
            .map(|r| (*r, Lane::start(*r, cfg, Arc::clone(&backlog), &stop)))
            .collect();
        Ok(Self {
            backends,
            lanes,
            readiness,
            _stop: stop.drop_guard(),
        })
    }

    /// The served roles.
    #[must_use]
    pub fn roles(&self) -> BTreeSet<Role> {
        self.lanes.keys().copied().collect()
    }

    /// The features to advertise in `AdminService.Capacity` and `/healthz`.
    #[must_use]
    pub fn features(&self) -> Vec<&'static str> {
        self.lanes.keys().map(|r| r.feature()).collect()
    }

    /// The model ids loaded for the served roles.
    #[must_use]
    pub fn loaded_models(&self) -> Vec<String> {
        let b = &self.backends;
        let mut ids: Vec<String> = b
            .classifiers
            .iter()
            .map(|m| m.model().id.clone())
            .chain(b.rerankers.iter().map(|m| m.model().id.clone()))
            .chain(b.embedders.iter().map(|m| m.model().id.clone()))
            .chain(b.ners.iter().map(|m| m.model().id.clone()))
            .collect();
        ids.sort();
        ids.dedup();
        ids
    }

    /// The served embedders (for TEI's `GET /info`).
    #[must_use]
    pub fn embedders(&self) -> &[Arc<dyn Embedder>] {
        &self.backends.embedders
    }

    /// Calls waiting in `class` on `role`'s lane; 0 for a role that is not served.
    #[must_use]
    pub fn queue_depth(&self, role: Role, class: Class) -> usize {
        self.lanes.get(&role).map_or(0, |l| l.depth(class))
    }

    /// The engine's readiness now (a status reads its reason from it).
    #[must_use]
    pub fn readiness_state(&self) -> ReadyState {
        self.readiness.state()
    }

    fn lane(&self, role: Role) -> Result<&Lane, TextError> {
        let lane = self
            .lanes
            .get(&role)
            .ok_or(TextError::RoleNotServed(role))?;
        match self.readiness.state() {
            ReadyState::Ready => Ok(lane),
            ReadyState::Draining => {
                Err(EngineError::Unavailable("the engine is draining".into()).into())
            }
            ReadyState::Starting => {
                Err(EngineError::Unavailable("the engine is not ready".into()).into())
            }
            ReadyState::Faulted(r) => Err(EngineError::Unavailable(r).into()),
        }
    }

    /// `Text.Classify`: every label's score for each text.
    ///
    /// # Errors
    ///
    /// [`TextError`]: bounds, role, model, admission or the backend.
    pub async fn classify(
        &self,
        admit: Admit,
        model_id: &str,
        texts: Vec<String>,
    ) -> Result<Revised<Vec<LabelScores>>, TextError> {
        let lane = self.lane(Role::Classify)?;
        let cost = check_texts("texts", &texts)?;
        let model = find(&self.backends.classifiers, Role::Classify, model_id, |m| {
            m.model()
        })?;
        let revision = model.model().revision.clone();
        let items = lane
            .run(admit.class, admit.key, cost, move || {
                let scores = model.classify(admit.class, &texts)?;
                same_count("classify", &scores, texts.len())?;
                Ok(scores)
            })
            .await?;
        Ok(Revised { revision, items })
    }

    /// `Text.Rerank`: the raw logit of each `(query, passage)` pair.
    ///
    /// # Errors
    ///
    /// [`TextError`]: bounds, role, model, admission or the backend.
    pub async fn rerank(
        &self,
        admit: Admit,
        model_id: &str,
        query: String,
        passages: Vec<String>,
    ) -> Result<Revised<Vec<f64>>, TextError> {
        let lane = self.lane(Role::Rerank)?;
        let cost = check_text("query", &query)? + check_texts("passages", &passages)?;
        let model = find(&self.backends.rerankers, Role::Rerank, model_id, |m| {
            m.model()
        })?;
        let revision = model.model().revision.clone();
        let items = lane
            .run(admit.class, admit.key, cost, move || {
                let logits = model.rerank(admit.class, &query, &passages)?;
                same_count("rerank", &logits, passages.len())?;
                Ok(logits)
            })
            .await?;
        Ok(Revised { revision, items })
    }

    /// `Text.EmbedText` and `POST /v1/embeddings`: one vector per text.
    ///
    /// # Errors
    ///
    /// [`TextError`]: bounds, role, model, admission or the backend.
    pub async fn embed(
        &self,
        admit: Admit,
        model_id: &str,
        texts: Vec<String>,
    ) -> Result<Revised<Embeddings>, TextError> {
        let lane = self.lane(Role::Embed)?;
        let cost = check_texts("texts", &texts)?;
        let model = find(&self.backends.embedders, Role::Embed, model_id, |m| {
            m.model()
        })?;
        let revision = model.model().revision.clone();
        let items = lane
            .run(admit.class, admit.key, cost, move || {
                let out = model.embed(admit.class, &texts)?;
                same_count("embed", &out.vectors, texts.len())?;
                let width = model.info().dimension;
                if let Some(v) = out.vectors.iter().find(|v| v.len() != width) {
                    return Err(internal(format!(
                        "the embed backend returned a {}-wide vector; the model is {width} wide",
                        v.len()
                    )));
                }
                Ok(out)
            })
            .await?;
        Ok(Revised { revision, items })
    }

    /// `Text.Ner`: the spans of each text.
    ///
    /// # Errors
    ///
    /// [`TextError`]: bounds, options, role, model, admission or the backend.
    pub async fn ner(
        &self,
        admit: Admit,
        model_id: &str,
        texts: Vec<String>,
        options: NerOptions,
    ) -> Result<Revised<Vec<Vec<TextSpan>>>, TextError> {
        let lane = self.lane(Role::Ner)?;
        let cost = check_texts("texts", &texts)?;
        check_ner_options(&options)?;
        let model = find(&self.backends.ners, Role::Ner, model_id, |m| m.model())?;
        let revision = model.model().revision.clone();
        let items = lane
            .run(admit.class, admit.key, cost, move || {
                let spans = model.ner(admit.class, &texts, &options)?;
                checked_spans("ner", &texts, spans)
            })
            .await?;
        Ok(Revised { revision, items })
    }

    /// `Text.DetectPii`: Presidio's raw results for each text. `ner_model` is the span model
    /// for `use_ner`, `None` without it.
    ///
    /// # Errors
    ///
    /// [`TextError`]: bounds, role, model, admission or the backend.
    pub async fn detect_pii(
        &self,
        admit: Admit,
        texts: Vec<String>,
        language: String,
        ner_model: Option<&str>,
    ) -> Result<Revised<Vec<Vec<TextSpan>>>, TextError> {
        let lane = self.lane(Role::Pii)?;
        let cost = check_texts("texts", &texts)?;
        let detector = self
            .backends
            .pii
            .clone()
            .ok_or(TextError::RoleNotServed(Role::Pii))?;
        let ner = ner_model
            .map(|id| find(&self.backends.ners, Role::Ner, id, |m| m.model()))
            .transpose()?;
        let revision = detector.revision().to_owned();
        let items = lane
            .run(admit.class, admit.key, cost, move || {
                let spans = detector.detect(admit.class, &texts, &language, ner.as_ref())?;
                checked_spans("pii", &texts, spans)
            })
            .await?;
        Ok(Revised { revision, items })
    }

    /// `Text.Sentences`: the sentence ranges of each text.
    ///
    /// # Errors
    ///
    /// [`TextError`]: bounds, role, admission or the backend.
    pub async fn sentences(
        &self,
        admit: Admit,
        texts: Vec<String>,
        language: String,
    ) -> Result<Revised<Vec<Vec<CodePointRange>>>, TextError> {
        let lane = self.lane(Role::Sentences)?;
        let cost = check_documents("texts", &texts)?;
        let splitter = self
            .backends
            .sentences
            .clone()
            .ok_or(TextError::RoleNotServed(Role::Sentences))?;
        let revision = splitter.revision().to_owned();
        let items = lane
            .run(admit.class, admit.key, cost, move || {
                let out = splitter.split(&texts, &language)?;
                same_count("sentences", &out, texts.len())?;
                spans_inside(&texts, &out)?;
                Ok(out)
            })
            .await?;
        Ok(Revised { revision, items })
    }

    /// `Text.Stem`: the Snowball stem of each word.
    ///
    /// # Errors
    ///
    /// [`TextError`]: bounds, role, admission or the backend.
    pub async fn stem(
        &self,
        admit: Admit,
        language: String,
        words: Vec<String>,
    ) -> Result<Revised<Vec<String>>, TextError> {
        let lane = self.lane(Role::Lexical)?;
        let cost = check_words("words", &words)?;
        let lexical = self.lexical()?;
        let revision = lexical.revision().to_owned();
        let items = lane
            .run(admit.class, admit.key, cost, move || {
                let out = lexical.stem(&language, &words)?;
                same_count("stem", &out, words.len())?;
                Ok(out)
            })
            .await?;
        Ok(Revised { revision, items })
    }

    /// `Text.Stopwords`: the stopword list of a language.
    ///
    /// # Errors
    ///
    /// [`TextError`]: role, admission or an unknown language.
    pub async fn stopwords(
        &self,
        admit: Admit,
        language: String,
    ) -> Result<Revised<Vec<String>>, TextError> {
        let lane = self.lane(Role::Lexical)?;
        check_text("language", &language)?;
        let lexical = self.lexical()?;
        let revision = lexical.revision().to_owned();
        let items = lane
            .run(admit.class, admit.key, 1, move || {
                lexical.stopwords(&language)
            })
            .await?;
        Ok(Revised { revision, items })
    }

    /// `Text.WordTokens`: the English word tokens of each text.
    ///
    /// # Errors
    ///
    /// [`TextError`]: bounds, role, admission or the backend.
    pub async fn word_tokens(
        &self,
        admit: Admit,
        texts: Vec<String>,
    ) -> Result<Revised<Vec<Vec<String>>>, TextError> {
        let lane = self.lane(Role::Lexical)?;
        let cost = check_documents("texts", &texts)?;
        let lexical = self.lexical()?;
        let revision = lexical.revision().to_owned();
        let items = lane
            .run(admit.class, admit.key, cost, move || {
                let out = lexical.word_tokens(&texts)?;
                same_count("word_tokens", &out, texts.len())?;
                Ok(out)
            })
            .await?;
        Ok(Revised { revision, items })
    }

    fn lexical(&self) -> Result<Arc<dyn Lexical>, TextError> {
        self.backends
            .lexical
            .clone()
            .ok_or(TextError::RoleNotServed(Role::Lexical))
    }
}
