//! The backend traits of every `Text` capability, and what they return.
//!
//! A backend is synchronous: the dispatcher runs it on Tokio's blocking pool, one call per
//! queued request, so a backend never sees the runtime. A model call carries its admission
//! class, so a model shared by several calls orders and accounts them consistently.
//! The real backends arrive later
//! (`ot-encoder` on the device for Classify, Rerank, EmbedText and Ner; `ot-spacy` + `ot-pii` on
//! the CPU for DetectPii; Punkt for Sentences); the fakes of `crate::fake` stand in for them in
//! tests. Every offset a backend returns is in Unicode code points ([`crate::offsets`]).

use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;

use ot_engine_core::{Class, EngineError};

use crate::roles::Role;

/// A loaded model: the id a request names and the revision a reply reports.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ModelInfo {
    /// The model id requests name: the Hugging Face repository id.
    pub id: String,
    /// The pinned revision (the manifest set's commit).
    pub revision: String,
}

/// Every label's score for one text, after the model's own activation.
pub(crate) type LabelScores = BTreeMap<String, f64>;

/// One span of one text. `start..end` are code point offsets into that text.
#[derive(Debug, Clone, PartialEq)]
pub struct TextSpan {
    /// First code point.
    pub start: u32,
    /// One past the last code point.
    pub end: u32,
    /// The entity, as the model or recognizer names it (Presidio's names are returned raw).
    pub entity: String,
    /// Confidence, 0 to 1.
    pub score: f64,
    /// What produced it (a Presidio recognizer name, or the model id).
    pub recognizer: String,
}

/// A code point range of one text.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct CodePointRange {
    /// First code point.
    pub start: u32,
    /// One past the last code point.
    pub end: u32,
}

/// Span NER settings (GLiNER's `predict_entities` arguments).
#[derive(Debug, Clone, PartialEq)]
pub struct NerOptions {
    /// The entity labels to look for.
    pub labels: Vec<String>,
    /// Lowest score returned.
    pub threshold: f64,
    /// No overlapping spans.
    pub flat_ner: bool,
    /// A span may carry more than one label.
    pub multi_label: bool,
}

/// The vectors of one embedding call.
#[derive(Debug, Clone, PartialEq)]
pub struct Embeddings {
    /// One vector per input, in input order.
    pub vectors: Vec<Vec<f32>>,
    /// Tokens the model read (OpenAI's `usage.prompt_tokens`).
    pub prompt_tokens: u64,
}

/// What an embedder reports about itself (TEI's `GET /info` fields).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EmbedderInfo {
    /// Vector width.
    pub dimension: usize,
    /// Tokens the model reads before it truncates.
    pub max_input_tokens: usize,
    /// Element type of the weights the vectors come from (`float32`, `float16`).
    pub dtype: String,
}

/// Sequence classification.
pub trait Classifier: Send + Sync + 'static {
    /// The loaded model.
    fn model(&self) -> &ModelInfo;
    /// One score map per text, in order.
    ///
    /// # Errors
    ///
    /// The failure, as the status the client should see.
    fn classify(&self, class: Class, texts: &[String]) -> Result<Vec<LabelScores>, EngineError>;
}

/// Cross-encoder reranking.
pub trait Reranker: Send + Sync + 'static {
    /// The loaded model.
    fn model(&self) -> &ModelInfo;
    /// The raw logit of each `(query, passage)` pair, in passage order.
    ///
    /// # Errors
    ///
    /// The failure, as the status the client should see.
    fn rerank(
        &self,
        class: Class,
        query: &str,
        passages: &[String],
    ) -> Result<Vec<f64>, EngineError>;
}

/// Sentence embeddings.
pub trait Embedder: Send + Sync + 'static {
    /// The loaded model.
    fn model(&self) -> &ModelInfo;
    /// Width, input limit and dtype.
    fn info(&self) -> &EmbedderInfo;
    /// One vector per text, in order.
    ///
    /// # Errors
    ///
    /// The failure, as the status the client should see.
    fn embed(&self, class: Class, texts: &[String]) -> Result<Embeddings, EngineError>;
}

/// Span NER.
pub trait SpanNer: Send + Sync + 'static {
    /// The loaded model.
    fn model(&self) -> &ModelInfo;
    /// The spans of each text, in order.
    ///
    /// # Errors
    ///
    /// The failure, as the status the client should see.
    fn ner(
        &self,
        class: Class,
        texts: &[String],
        options: &NerOptions,
    ) -> Result<Vec<Vec<TextSpan>>, EngineError>;
}

/// Presidio-compatible PII analysis.
pub trait PiiDetector: Send + Sync + 'static {
    /// The analyzer's revision (`pii_revision`).
    fn revision(&self) -> &str;
    /// The raw Presidio results of each text, in order. `ner` is the span model the request
    /// named for `use_ner`, when it did (shared, so the analyzer can hold it as its GLiNER
    /// model for the call).
    ///
    /// # Errors
    ///
    /// The failure, as the status the client should see.
    fn detect(
        &self,
        class: Class,
        texts: &[String],
        language: &str,
        ner: Option<&Arc<dyn SpanNer>>,
    ) -> Result<Vec<Vec<TextSpan>>, EngineError>;
}

/// Sentence splitting.
pub trait SentenceSplitter: Send + Sync + 'static {
    /// The splitter's revision.
    fn revision(&self) -> &str;
    /// The sentences of each text, in order.
    ///
    /// # Errors
    ///
    /// The failure, as the status the client should see.
    fn split(
        &self,
        texts: &[String],
        language: &str,
    ) -> Result<Vec<Vec<CodePointRange>>, EngineError>;
}

/// Snowball stemming, stopword lists and word tokens: the lexical tools search highlighting,
/// topic extraction and the ingest digests used from NLTK.
pub trait Lexical: Send + Sync + 'static {
    /// The revision of the stemmer, the lists and the tokenizer.
    fn revision(&self) -> &str;
    /// The Snowball stem of each word (lowercased first), by the language's English name.
    ///
    /// # Errors
    ///
    /// `INVALID_ARGUMENT` for a language with no stemmer.
    fn stem(&self, language: &str, words: &[String]) -> Result<Vec<String>, EngineError>;
    /// The stopword list of a language by its corpus name, in the list's order.
    ///
    /// # Errors
    ///
    /// `INVALID_ARGUMENT` for a language with no list.
    fn stopwords(&self, language: &str) -> Result<Vec<String>, EngineError>;
    /// The English word tokens of each text, in order.
    ///
    /// # Errors
    ///
    /// The failure, as the status the client should see.
    fn word_tokens(&self, texts: &[String]) -> Result<Vec<Vec<String>>, EngineError>;
}

/// The backends a build loaded. A role is available when it has at least one backend.
#[derive(Default, Clone)]
pub struct Backends {
    /// Classification models.
    pub classifiers: Vec<Arc<dyn Classifier>>,
    /// Rerank models.
    pub rerankers: Vec<Arc<dyn Reranker>>,
    /// Embedding models.
    pub embedders: Vec<Arc<dyn Embedder>>,
    /// Span NER models. `DetectPii` may use one for `use_ner` whether or not `text.ner` is a
    /// served role.
    pub ners: Vec<Arc<dyn SpanNer>>,
    /// The PII analyzer.
    pub pii: Option<Arc<dyn PiiDetector>>,
    /// The sentence splitter.
    pub sentences: Option<Arc<dyn SentenceSplitter>>,
    /// The lexical tools.
    pub lexical: Option<Arc<dyn Lexical>>,
}

impl std::fmt::Debug for Backends {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Backends")
            .field("classifiers", &self.classifiers.len())
            .field("rerankers", &self.rerankers.len())
            .field("embedders", &self.embedders.len())
            .field("ners", &self.ners.len())
            .field("pii", &self.pii.is_some())
            .field("sentences", &self.sentences.is_some())
            .field("lexical", &self.lexical.is_some())
            .finish()
    }
}

impl Backends {
    /// The roles these backends can serve.
    #[must_use]
    pub fn roles(&self) -> BTreeSet<Role> {
        let mut roles = BTreeSet::new();
        for (role, present) in [
            (Role::Classify, !self.classifiers.is_empty()),
            (Role::Rerank, !self.rerankers.is_empty()),
            (Role::Embed, !self.embedders.is_empty()),
            (Role::Ner, !self.ners.is_empty()),
            (Role::Pii, self.pii.is_some()),
            (Role::Sentences, self.sentences.is_some()),
            (Role::Lexical, self.lexical.is_some()),
        ] {
            if present {
                roles.insert(role);
            }
        }
        roles
    }
}
