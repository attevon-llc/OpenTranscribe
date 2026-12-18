//! Deterministic fake backends (feature `test-fakes`): the contract, admission and role tests
//! run on these. Each fake's output is a simple function of its input, so a test can state the
//! expected reply exactly. [`tiny`] runs the real native backends on tiny models instead.

pub mod tiny;

use std::sync::{Arc, Condvar, Mutex, PoisonError};

use ot_engine_core::{Class, EngineError, UserMessage};

use crate::backend::{
    Backends, Classifier, CodePointRange, Embedder, EmbedderInfo, Embeddings, LabelScores, Lexical,
    ModelInfo, NerOptions, PiiDetector, Reranker, SentenceSplitter, SpanNer, TextSpan,
};
use crate::offsets::CodePointIndex;

fn info(id: &str) -> ModelInfo {
    ModelInfo {
        id: id.to_owned(),
        revision: format!("rev-{id}"),
    }
}

/// A gate a fake blocks on until it is opened (to fill a queue deterministically).
#[derive(Debug, Default)]
pub struct Gate {
    open: Mutex<bool>,
    changed: Condvar,
}

impl Gate {
    /// A closed gate.
    #[must_use]
    pub fn closed() -> Arc<Self> {
        Arc::new(Self::default())
    }

    /// Opens the gate for every waiter, now and later.
    pub fn open(&self) {
        *self.open.lock().unwrap_or_else(PoisonError::into_inner) = true;
        self.changed.notify_all();
    }

    fn wait(&self) {
        let mut open = self.open.lock().unwrap_or_else(PoisonError::into_inner);
        while !*open {
            open = self
                .changed
                .wait(open)
                .unwrap_or_else(PoisonError::into_inner);
        }
    }
}

/// Classifier: `toxic` = share of `!` among the code points; `clean` = 1 - toxic.
#[derive(Debug)]
pub struct FakeClassifier {
    model: ModelInfo,
    gate: Option<Arc<Gate>>,
}

impl FakeClassifier {
    /// The fake under model id `id`.
    #[must_use]
    pub fn new(id: &str) -> Self {
        Self {
            model: info(id),
            gate: None,
        }
    }

    /// The fake, holding every call until `gate` opens.
    #[must_use]
    pub fn gated(id: &str, gate: Arc<Gate>) -> Self {
        Self {
            model: info(id),
            gate: Some(gate),
        }
    }
}

impl Classifier for FakeClassifier {
    fn model(&self) -> &ModelInfo {
        &self.model
    }

    fn classify(&self, _class: Class, texts: &[String]) -> Result<Vec<LabelScores>, EngineError> {
        if let Some(g) = &self.gate {
            g.wait();
        }
        Ok(texts
            .iter()
            .map(|t| {
                let n = t.chars().count().max(1);
                let bangs = t.chars().filter(|c| *c == '!').count();
                #[expect(clippy::cast_precision_loss, reason = "test texts are short")]
                let toxic = bangs as f64 / n as f64;
                LabelScores::from([("toxic".into(), toxic), ("clean".into(), 1.0 - toxic)])
            })
            .collect())
    }
}

/// Reranker: logit = how many whitespace words of the query the passage contains.
#[derive(Debug)]
pub(crate) struct FakeReranker(ModelInfo);

impl FakeReranker {
    /// The fake under model id `id`.
    #[must_use]
    pub(crate) fn new(id: &str) -> Self {
        Self(info(id))
    }
}

impl Reranker for FakeReranker {
    fn model(&self) -> &ModelInfo {
        &self.0
    }

    fn rerank(
        &self,
        _class: Class,
        query: &str,
        passages: &[String],
    ) -> Result<Vec<f64>, EngineError> {
        Ok(passages
            .iter()
            .map(|p| {
                let hits = query.split_whitespace().filter(|w| p.contains(w)).count();
                f64::from(u32::try_from(hits).unwrap_or(u32::MAX))
            })
            .collect())
    }
}

/// Embedder, 4 wide: `[code points, ASCII code points, other code points, 1]`; tokens = words.
#[derive(Debug)]
pub struct FakeEmbedder {
    model: ModelInfo,
    info: EmbedderInfo,
    gate: Option<Arc<Gate>>,
}

impl FakeEmbedder {
    /// The fake under model id `id`.
    #[must_use]
    pub fn new(id: &str) -> Self {
        Self {
            model: info(id),
            info: EmbedderInfo {
                dimension: 4,
                max_input_tokens: 128,
                dtype: "float32".into(),
            },
            gate: None,
        }
    }

    /// The fake, holding every call until `gate` opens.
    #[must_use]
    pub fn gated(id: &str, gate: Arc<Gate>) -> Self {
        Self {
            gate: Some(gate),
            ..Self::new(id)
        }
    }
}

impl Embedder for FakeEmbedder {
    fn model(&self) -> &ModelInfo {
        &self.model
    }

    fn info(&self) -> &EmbedderInfo {
        &self.info
    }

    #[expect(clippy::cast_precision_loss, reason = "test texts are short")]
    fn embed(&self, _class: Class, texts: &[String]) -> Result<Embeddings, EngineError> {
        if let Some(g) = &self.gate {
            g.wait();
        }
        let vectors = texts
            .iter()
            .map(|t| {
                let all = t.chars().count() as f32;
                let ascii = t.chars().filter(char::is_ascii).count() as f32;
                vec![all, ascii, all - ascii, 1.0]
            })
            .collect();
        let words: usize = texts.iter().map(|t| t.split_whitespace().count()).sum();
        Ok(Embeddings {
            vectors,
            prompt_tokens: u64::try_from(words).unwrap_or(u64::MAX),
        })
    }
}

/// Every occurrence of `needle` in `text` as code point ranges (through [`CodePointIndex`], the
/// conversion every real span producer uses).
fn occurrences(text: &str, needle: &str) -> Vec<(u32, u32)> {
    if needle.is_empty() {
        return Vec::new();
    }
    let ix = CodePointIndex::new(text);
    text.match_indices(needle)
        .filter_map(|(b, m)| ix.span(b..b + m.len()))
        .filter_map(|r| Some((u32::try_from(r.start).ok()?, u32::try_from(r.end).ok()?)))
        .collect()
}

/// Span NER: every occurrence of a label's text is a span of that label, score 0.9.
#[derive(Debug)]
pub(crate) struct FakeNer(ModelInfo);

impl FakeNer {
    /// The fake under model id `id`.
    #[must_use]
    pub(crate) fn new(id: &str) -> Self {
        Self(info(id))
    }
}

impl SpanNer for FakeNer {
    fn model(&self) -> &ModelInfo {
        &self.0
    }

    fn ner(
        &self,
        _class: Class,
        texts: &[String],
        options: &NerOptions,
    ) -> Result<Vec<Vec<TextSpan>>, EngineError> {
        Ok(texts
            .iter()
            .map(|t| {
                options
                    .labels
                    .iter()
                    .flat_map(|label| {
                        occurrences(t, label)
                            .into_iter()
                            .map(|(start, end)| TextSpan {
                                start,
                                end,
                                entity: label.clone(),
                                score: 0.9,
                                recognizer: self.0.id.clone(),
                            })
                    })
                    .filter(|s| s.score >= options.threshold)
                    .collect()
            })
            .collect())
    }
}

/// PII: each whitespace word containing `@` is an `EMAIL_ADDRESS` (score 1.0); with a span
/// model, its spans for the label `person` are added as `PERSON`.
#[derive(Debug)]
pub(crate) struct FakePii;

impl PiiDetector for FakePii {
    fn revision(&self) -> &str {
        "fake-pii-1"
    }

    fn detect(
        &self,
        class: Class,
        texts: &[String],
        _language: &str,
        ner: Option<&Arc<dyn SpanNer>>,
    ) -> Result<Vec<Vec<TextSpan>>, EngineError> {
        let mut out: Vec<Vec<TextSpan>> = texts
            .iter()
            .map(|t| {
                t.split_whitespace()
                    .filter(|w| w.contains('@'))
                    .flat_map(|w| occurrences(t, w))
                    .map(|(start, end)| TextSpan {
                        start,
                        end,
                        entity: "EMAIL_ADDRESS".into(),
                        score: 1.0,
                        recognizer: "EmailRecognizer".into(),
                    })
                    .collect()
            })
            .collect();
        if let Some(ner) = ner {
            let options = NerOptions {
                labels: vec!["person".into()],
                threshold: 0.5,
                flat_ner: true,
                multi_label: false,
            };
            for (spans, found) in out.iter_mut().zip(ner.ner(class, texts, &options)?) {
                spans.extend(found.into_iter().map(|s| TextSpan {
                    entity: "PERSON".into(),
                    ..s
                }));
            }
        }
        Ok(out)
    }
}

/// Sentences: split after each `. `; the last sentence runs to the end.
#[derive(Debug)]
pub(crate) struct FakeSentences;

impl SentenceSplitter for FakeSentences {
    fn revision(&self) -> &str {
        "fake-punkt-1"
    }

    fn split(
        &self,
        texts: &[String],
        _language: &str,
    ) -> Result<Vec<Vec<CodePointRange>>, EngineError> {
        Ok(texts
            .iter()
            .map(|t| {
                let len = u32::try_from(t.chars().count()).unwrap_or(u32::MAX);
                let mut out = Vec::new();
                let mut start = 0;
                for (_, end) in occurrences(t, ". ") {
                    out.push(CodePointRange {
                        start,
                        end: end - 1,
                    });
                    start = end;
                }
                if start < len {
                    out.push(CodePointRange { start, end: len });
                }
                out
            })
            .collect())
    }
}

/// Lexical tools: a stem drops one trailing `s`, the only stopwords are `a` and `the`, a word
/// token is a whitespace-separated piece.
#[derive(Debug)]
pub(crate) struct FakeLexical;

impl Lexical for FakeLexical {
    fn revision(&self) -> &str {
        "fake-lexical-1"
    }

    fn stem(&self, language: &str, words: &[String]) -> Result<Vec<String>, EngineError> {
        if language != "english" {
            return Err(EngineError::InvalidArgument(UserMessage(format!(
                "no stemmer for {language}"
            ))));
        }
        Ok(words
            .iter()
            .map(|w| {
                let w = w.to_lowercase();
                w.strip_suffix('s').map_or_else(|| w.clone(), str::to_owned)
            })
            .collect())
    }

    fn stopwords(&self, language: &str) -> Result<Vec<String>, EngineError> {
        if language != "english" {
            return Err(EngineError::InvalidArgument(UserMessage(format!(
                "no stopword list for {language}"
            ))));
        }
        Ok(vec!["a".into(), "the".into()])
    }

    fn word_tokens(&self, texts: &[String]) -> Result<Vec<Vec<String>>, EngineError> {
        Ok(texts
            .iter()
            .map(|t| t.split_whitespace().map(str::to_owned).collect())
            .collect())
    }
}

/// One fake of every capability: classify `fake/toxic`, rerank `fake/rerank`, embed
/// `fake/embed`, NER `fake/ner`, PII, sentences and lexical.
#[must_use]
pub fn all() -> Backends {
    Backends {
        classifiers: vec![Arc::new(FakeClassifier::new("fake/toxic"))],
        rerankers: vec![Arc::new(FakeReranker::new("fake/rerank"))],
        embedders: vec![Arc::new(FakeEmbedder::new("fake/embed"))],
        ners: vec![Arc::new(FakeNer::new("fake/ner"))],
        pii: Some(Arc::new(FakePii)),
        sentences: Some(Arc::new(FakeSentences)),
        lexical: Some(Arc::new(FakeLexical)),
    }
}
