//! The whole `en_core_web_sm` 3.8.0 pipeline: `nlp(text)` and `nlp.pipe(texts)` in Rust.
//!
//! `Language.__call__` (`spacy/language.py:1020-1061`) makes the `Doc` with the tokenizer
//! (`make_doc`, `:1114-1124`, which refuses a text longer than `max_length`, 1,000,000 code
//! points by default, E088) and runs each enabled component in `meta.json`'s `pipeline` order:
//! `tok2vec`, `tagger`, `parser`, `attribute_ruler`, `lemmatizer`, `ner` (`senter` is shipped
//! disabled). The four model components run in `ot-spacy-nn`; the NER reads only its own
//! tok2vec, `IS_SPACE` and the parser's sentence starts, none of which the attribute ruler or
//! the lemmatizer writes, so running it together with the other model components and the two
//! rule components after it gives exactly the order's result. The ruler, though, does overwrite
//! the tagger's `TAG` and the parser's `DEP` on some tokens, so the final tags and labels are
//! read after it.
//!
//! [`Language::pipe`] spreads documents over threads; each document is processed alone, as
//! `nlp(text)` does, so the result does not depend on the thread count.

use std::path::Path;
use std::sync::Mutex;
use std::sync::atomic::{AtomicUsize, Ordering};

use ot_spacy_nn::{NnPipeline, TokenFeatures};

use crate::Error;
use crate::annotation::Annotation;
use crate::attribute_ruler::AttributeRuler;
use crate::lemmatizer::Lemmatizer;
use crate::package::Package;
use crate::tokenizer::{Doc, Tokenizer};

/// `Language.max_length`'s default (`spacy/language.py`, `max_length=10**6`).
pub(crate) const MAX_LENGTH: usize = 1_000_000;

/// The enabled components, in order, that this port reproduces.
pub(crate) const PIPELINE: [&str; 6] = [
    "tok2vec",
    "tagger",
    "parser",
    "attribute_ruler",
    "lemmatizer",
    "ner",
];

/// A named entity (`doc.ents`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Entity {
    /// First token.
    pub start: usize,
    /// One past the last token.
    pub end: usize,
    /// `Span.label_`.
    pub label: String,
    /// `Span.start_char`, in code points.
    pub start_char: usize,
    /// `Span.end_char`, in code points.
    pub end_char: usize,
}

/// A processed document: the tokens, their annotations and the entities.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Document {
    /// The tokenizer's output (text, offsets, lexeme attributes: `is_stop`, `is_punct`, ...).
    pub doc: Doc,
    /// Per token, what the components set.
    pub annotations: Vec<Annotation>,
    /// The entities, in order.
    pub ents: Vec<Entity>,
    /// What the attribute ruler received from the model components (tags and the
    /// deprojectivized parse), for stage-by-stage parity.
    pub model_output: ModelOutput,
}

/// The model components' annotations, before the rule components ran.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct ModelOutput {
    /// The tagger's tags.
    pub tags: Vec<String>,
    /// Heads after `deprojectivize`.
    pub heads: Vec<usize>,
    /// Labels after `deprojectivize`.
    pub deps: Vec<String>,
}

/// The loaded pipeline.
#[derive(Debug)]
pub struct Language {
    tokenizer: Tokenizer,
    nn: NnPipeline,
    ruler: AttributeRuler,
    lemmatizer: Lemmatizer,
}

/// The token features `Doc.to_array` gives the model components.
pub(crate) fn token_features(doc: &Doc) -> Vec<TokenFeatures> {
    doc.tokens
        .iter()
        .map(|t| TokenFeatures {
            norm: t.norm(),
            prefix: t.lex.prefix.id,
            suffix: t.lex.suffix.id,
            shape: t.lex.shape.id,
            spacy: t.spacy,
            is_space: t.lex.is_space,
        })
        .collect()
}

fn check_config(package: &Package) -> Result<(), Error> {
    let meta = package.meta();
    if meta.pipeline != PIPELINE {
        return Err(Error::Pipeline(format!(
            "meta.json enables {:?}, this port runs {PIPELINE:?}",
            meta.pipeline
        )));
    }
    let cfg = package.config();
    for (section, key, want) in [
        ("components.lemmatizer", "mode", serde_json::json!("rule")),
        (
            "components.lemmatizer",
            "overwrite",
            serde_json::json!(false),
        ),
        ("components.tagger", "overwrite", serde_json::json!(false)),
        (
            "components.attribute_ruler",
            "validate",
            serde_json::json!(false),
        ),
    ] {
        let got = cfg.value(section, key)?;
        if got != want {
            return Err(Error::Pipeline(format!(
                "config.cfg [{section}] {key} = {got}, this port expects {want}"
            )));
        }
    }
    Ok(())
}

impl Language {
    /// Load an `en_core_web_sm-3.8.0` package directory or the pinned wheel.
    ///
    /// # Errors
    ///
    /// The package's read and decode errors, [`Error::UnsupportedModel`] for another model,
    /// [`Error::Pipeline`] when the enabled components or their settings differ from 3.8.0's,
    /// and [`Error::Model`] when a model file does not load.
    pub fn load(path: &Path) -> Result<Self, Error> {
        Self::from_package(&Package::open(path)?)
    }

    /// Build the pipeline from an opened package.
    ///
    /// # Errors
    ///
    /// As [`Language::load`].
    pub(crate) fn from_package(package: &Package) -> Result<Self, Error> {
        check_config(package)?;
        let nn = NnPipeline::load_with(|rel| {
            package
                .read(rel)
                .map_err(|e| ot_spacy_nn::Error::ModelBytes(e.to_string()))
        })?;
        Ok(Self {
            tokenizer: Tokenizer::from_package(package)?,
            nn,
            ruler: AttributeRuler::from_bytes(&package.read("attribute_ruler/patterns")?)?,
            lemmatizer: Lemmatizer::from_bytes(&package.read("lemmatizer/lookups/lookups.bin")?)?,
        })
    }

    /// The tokenizer.
    pub fn tokenizer(&self) -> &Tokenizer {
        &self.tokenizer
    }

    /// `nlp(text)`.
    ///
    /// # Errors
    ///
    /// [`Error::TooLong`] past `MAX_LENGTH` code points (E088), and the tokenizer's and the
    /// rule components' errors.
    pub fn call(&self, text: &str) -> Result<Document, Error> {
        let length = text.chars().count();
        if length > MAX_LENGTH {
            return Err(Error::TooLong {
                length,
                max_length: MAX_LENGTH,
            });
        }
        let doc = self.tokenizer.tokenize(text)?;
        let nn = self.nn.run(&token_features(&doc));
        let model_output = ModelOutput {
            tags: nn.tags,
            heads: nn.heads,
            deps: nn.deps,
        };
        let annotations = apply_rules(
            &self.ruler,
            &self.lemmatizer,
            &doc,
            &model_output,
            nn.sent_starts,
        )?;
        let ents = nn
            .ents
            .into_iter()
            .map(|e| entity(&doc, e.start, e.end, e.label))
            .collect();
        Ok(Document {
            doc,
            annotations,
            ents,
            model_output,
        })
    }

    /// `nlp.pipe(texts)`: every text processed as `nlp(text)`, on up to `threads` threads,
    /// results in input order. Threads take the longest texts first (cost is linear in tokens),
    /// so one long transcript does not finish alone at the end.
    pub fn pipe<S: AsRef<str> + Sync>(
        &self,
        texts: &[S],
        threads: usize,
    ) -> Vec<Result<Document, Error>> {
        let slots: Vec<Mutex<Option<Result<Document, Error>>>> =
            texts.iter().map(|_| Mutex::new(None)).collect();
        let mut order: Vec<usize> = (0..texts.len()).collect();
        order.sort_by_key(|&i| std::cmp::Reverse(texts.get(i).map_or(0, |t| t.as_ref().len())));
        let next = AtomicUsize::new(0);
        let workers = threads.clamp(1, texts.len().max(1));
        std::thread::scope(|scope| {
            for _ in 0..workers {
                scope.spawn(|| {
                    while let Some(&i) = order.get(next.fetch_add(1, Ordering::Relaxed)) {
                        let (Some(text), Some(slot)) = (texts.get(i), slots.get(i)) else {
                            break;
                        };
                        let result = self.call(text.as_ref());
                        if let Ok(mut slot) = slot.lock() {
                            *slot = Some(result);
                        }
                    }
                });
            }
        });
        slots
            .into_iter()
            .map(|slot| {
                slot.into_inner()
                    .ok()
                    .flatten()
                    .unwrap_or_else(|| Err(Error::Pipeline("a worker thread failed".into())))
            })
            .collect()
    }
}

/// The attribute ruler, then the lemmatizer, on a tokenized document with its model
/// annotations: the rule half of the pipeline (also tested alone, without the model weights).
///
/// # Errors
///
/// The rule components' errors.
pub fn apply_rules(
    ruler: &AttributeRuler,
    lemmatizer: &Lemmatizer,
    doc: &Doc,
    model: &ModelOutput,
    sent_starts: Vec<i8>,
) -> Result<Vec<Annotation>, Error> {
    let mut annotations = annotations_from(
        model.tags.clone(),
        model.heads.clone(),
        model.deps.clone(),
        sent_starts,
    );
    ruler.apply(doc, &mut annotations)?;
    lemmatizer.apply(doc, &mut annotations)?;
    Ok(annotations)
}

fn annotations_from(
    tags: Vec<String>,
    heads: Vec<usize>,
    deps: Vec<String>,
    sent_starts: Vec<i8>,
) -> Vec<Annotation> {
    tags.into_iter()
        .zip(heads)
        .zip(deps)
        .zip(sent_starts)
        .map(|(((tag, head), dep), sent_start)| Annotation {
            tag,
            head,
            dep,
            sent_start,
            ..Annotation::default()
        })
        .collect()
}

/// An entity over tokens `start..end` with its code-point offsets.
pub(crate) fn entity(doc: &Doc, start: usize, end: usize, label: String) -> Entity {
    let start_char = doc.tokens.get(start).map_or(0, |t| t.idx);
    let end_char = end
        .checked_sub(1)
        .and_then(|last| doc.tokens.get(last))
        .map_or(start_char, |t| t.idx + t.text().chars().count());
    Entity {
        start,
        end,
        label,
        start_char,
        end_char,
    }
}
