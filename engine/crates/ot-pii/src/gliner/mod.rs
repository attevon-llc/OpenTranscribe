//! The optional GLiNER path: Presidio 2.2.366's `GLiNERRecognizer`
//! (`predefined_recognizers/ner/gliner_recognizer.py`) around a span model.
//!
//! The model itself (`GLiNER.predict_entities`) plugs in through [`SpanModel`] (the
//! native model is `ot_engine_text::gliner`). Everything Presidio does around it is here: the label list, the 250/50
//! character chunker and the overlap de-duplication (`crate::chunker`), the label mapping and
//! the entity filter. The analyzer then treats its results as one more recognizer's, the last
//! in the registry (`AnalyzerEngine.analyze`): context, threshold and `remove_duplicates` with
//! spaCy's and the pattern recognizers' results.
//!
//! GLiNER's own CPU steps around its network live here too, for the span model to call:
//! [`words`], the whitespace word splitter its prompt and offsets are built on, and [`decode`],
//! the span decoder over the network's probabilities.

pub mod decode;
pub mod words;

use std::collections::BTreeSet;

use crate::chunker::{self, Chunk};
use crate::{Error, RecognizerResult};

/// One predicted span (an item of `GLiNER.predict_entities`).
#[derive(Debug, Clone, PartialEq)]
pub struct SpanPrediction {
    /// The label as asked for (`person`, `PHONE_NUMBER`, ...).
    pub label: String,
    /// Start offset in code points of the text the model was given.
    pub start: usize,
    /// End offset (exclusive) in code points.
    pub end: usize,
    /// The model's score.
    pub score: f64,
}

/// `predict_entities`' options, as `GLiNERRecognizer` passes them.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SpanOptions {
    /// `flat_ner`: no nested spans.
    pub flat_ner: bool,
    /// `threshold`: the lowest score returned.
    pub threshold: f64,
    /// `multi_label`: one span may carry several labels.
    pub multi_label: bool,
}

/// A GLiNER-style span model.
pub trait SpanModel: Send + Sync {
    /// `GLiNER.predict_entities(text, labels, flat_ner, threshold, multi_label)`.
    ///
    /// # Errors
    ///
    /// Whatever stopped the model; the analysis fails with it (a chunk that was not examined
    /// must never read as clean).
    fn predict_entities(
        &self,
        text: &str,
        labels: &[String],
        options: &SpanOptions,
    ) -> Result<Vec<SpanPrediction>, Error>;

    /// [`SpanModel::predict_entities`] for each of `texts`, in order: a model that batches
    /// (the native GLiNER) runs them together; each text's result must not depend on the others.
    ///
    /// # Errors
    ///
    /// As [`SpanModel::predict_entities`].
    fn predict_batch(
        &self,
        texts: &[&str],
        labels: &[String],
        options: &SpanOptions,
    ) -> Result<Vec<Vec<SpanPrediction>>, Error> {
        texts
            .iter()
            .map(|t| self.predict_entities(t, labels, options))
            .collect()
    }
}

/// A shared model (one set of weights behind several recognizers or threads).
impl<T: SpanModel + ?Sized> SpanModel for std::sync::Arc<T> {
    fn predict_entities(
        &self,
        text: &str,
        labels: &[String],
        options: &SpanOptions,
    ) -> Result<Vec<SpanPrediction>, Error> {
        (**self).predict_entities(text, labels, options)
    }

    fn predict_batch(
        &self,
        texts: &[&str],
        labels: &[String],
        options: &SpanOptions,
    ) -> Result<Vec<Vec<SpanPrediction>>, Error> {
        (**self).predict_batch(texts, labels, options)
    }
}

/// `GLiNERRecognizer`'s settings.
#[derive(Debug, Clone, PartialEq)]
pub struct GlinerConfig {
    /// The recognizer name results carry.
    pub name: String,
    /// `entity_mapping`: model label to Presidio entity, in order.
    pub entity_mapping: Vec<(String, String)>,
    /// What the model is asked with.
    pub options: SpanOptions,
    /// `chunk_size` of the character chunker.
    pub chunk_size: usize,
    /// `chunk_overlap` of the character chunker.
    pub chunk_overlap: usize,
}

impl GlinerConfig {
    /// v0.7.0's recognizer (`pii_presidio._build_analyzer(use_gliner=True)`: the mapping,
    /// `flat_ner=False`, `multi_label=True`), with Presidio's defaults for the rest
    /// (`threshold=0.30`, `chunk_size=250`, `chunk_overlap=50`).
    pub fn app() -> Self {
        let mapping = [
            ("person", "PERSON"),
            ("name", "PERSON"),
            ("organization", "ORGANIZATION"),
            ("address", "ADDRESS"),
            ("location", "LOCATION"),
        ];
        Self {
            name: "GLiNERRecognizer".to_owned(),
            entity_mapping: mapping
                .iter()
                .map(|(k, v)| ((*k).to_owned(), (*v).to_owned()))
                .collect(),
            options: SpanOptions {
                flat_ner: false,
                threshold: 0.30,
                multi_label: true,
            },
            chunk_size: 250,
            chunk_overlap: 50,
        }
    }

    /// `supported_entities`: the mapping's values.
    pub(crate) fn entities(&self) -> BTreeSet<String> {
        self.entity_mapping.iter().map(|(_, v)| v.clone()).collect()
    }
}

/// `GLiNERRecognizer` over a [`SpanModel`].
pub struct GlinerRecognizer {
    config: GlinerConfig,
    model: Box<dyn SpanModel>,
}

impl std::fmt::Debug for GlinerRecognizer {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("GlinerRecognizer")
            .field("config", &self.config)
            .finish_non_exhaustive()
    }
}

impl GlinerRecognizer {
    /// The recognizer with `config` around `model`.
    ///
    /// # Errors
    ///
    /// [`Error::Data`] when the chunk overlap is not below the chunk size, or the size is 0
    /// (Presidio raises `ValueError`).
    pub fn new(config: GlinerConfig, model: Box<dyn SpanModel>) -> Result<Self, Error> {
        if config.chunk_size == 0 || config.chunk_overlap >= config.chunk_size {
            return Err(Error::Data {
                file: "GlinerConfig",
                detail: "chunk_size must be > 0 and chunk_overlap below it".to_owned(),
            });
        }
        Ok(Self { config, model })
    }

    /// The settings.
    pub(crate) fn config(&self) -> &GlinerConfig {
        &self.config
    }

    /// `__create_input_labels(entities)`: the mapping's labels, then every requested entity
    /// the mapping neither names nor produces.
    ///
    /// Presidio appends those in `AnalyzerEngine.get_supported_entities` order, which is
    /// `list(set(...))`: string-hash order, different in every Python process. They are sorted
    /// here, so the model sees one fixed prompt.
    pub(crate) fn labels(&self, requested: &BTreeSet<String>) -> Vec<String> {
        let mut labels: Vec<String> = Vec::new();
        for (label, _) in &self.config.entity_mapping {
            if !labels.contains(label) {
                labels.push(label.clone());
            }
        }
        let produced = self.config.entities();
        let named: BTreeSet<String> = labels.iter().cloned().collect();
        labels.extend(
            requested
                .iter()
                .filter(|e| !produced.contains(*e) && !named.contains(*e))
                .cloned(),
        );
        labels
    }

    /// `GLiNERRecognizer.analyze(text, requested)`: offsets in code points.
    ///
    /// # Errors
    ///
    /// The model's error.
    pub(crate) fn analyze(
        &self,
        text: &str,
        requested: &BTreeSet<String>,
    ) -> Result<Vec<RecognizerResult>, Error> {
        let labels = self.labels(requested);
        let chars: Vec<char> = text.chars().collect();
        let chunks = chunker::chunk(&chars, self.config.chunk_size, self.config.chunk_overlap);
        match chunks.as_slice() {
            [] => Ok(Vec::new()),
            [_] => self.predict(text, &labels, requested),
            _ => {
                let pieces: Vec<String> = chunks
                    .iter()
                    .map(|c| {
                        chars
                            .get(c.start..c.end)
                            .unwrap_or_default()
                            .iter()
                            .collect()
                    })
                    .collect();
                let texts: Vec<&str> = pieces.iter().map(String::as_str).collect();
                let predicted = self
                    .model
                    .predict_batch(&texts, &labels, &self.config.options)?;
                let mut all = Vec::new();
                let mut at_edge = Vec::new();
                for (idx, (&Chunk { start, end }, predictions)) in
                    chunks.iter().zip(predicted).enumerate()
                {
                    let piece = chars.get(start..end).unwrap_or_default();
                    for mut r in self.results(predictions, requested) {
                        at_edge.push(chunker::edges(piece, idx, chunks.len(), r.start, r.end));
                        r.start += start;
                        r.end += start;
                        all.push(r);
                    }
                }
                Ok(chunker::deduplicate(all, &at_edge))
            }
        }
    }

    fn predict(
        &self,
        text: &str,
        labels: &[String],
        requested: &BTreeSet<String>,
    ) -> Result<Vec<RecognizerResult>, Error> {
        let predictions = self
            .model
            .predict_entities(text, labels, &self.config.options)?;
        Ok(self.results(predictions, requested))
    }

    /// `predict_func`'s conversion: the label mapped to its entity, the requested entities kept.
    fn results(
        &self,
        predictions: Vec<SpanPrediction>,
        requested: &BTreeSet<String>,
    ) -> Vec<RecognizerResult> {
        predictions
            .into_iter()
            .filter_map(|p| {
                let entity = self
                    .config
                    .entity_mapping
                    .iter()
                    .find(|(k, _)| *k == p.label)
                    .map_or(p.label, |(_, v)| v.clone());
                (requested.is_empty() || requested.contains(&entity)).then(|| RecognizerResult {
                    entity_type: entity,
                    start: p.start,
                    end: p.end,
                    score: p.score,
                    recognizer: self.config.name.clone(),
                })
            })
            .collect()
    }
}
