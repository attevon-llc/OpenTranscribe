//! `Text.DetectPii` on the Presidio port: `ot_pii::Pipeline` (`en_core_web_sm` on `ot-spacy`
//! and the analyzer of RF-P1/RF-P2), as v0.7.0's `pii_presidio.detect_pii` calls Presidio.
//!
//! - **Chunking.** Each text is cut by [`ot_pii::chunks`] (2,000 code points, each piece with its
//!   base offset), `AnalyzerEngine.analyze(chunk, language="en")` runs per piece and the rows
//!   come back shifted by the base. A `Text` call's texts are at most 2,000 code points, so this
//!   is one piece per text today; the cut stays the app's own rule if the bound moves.
//! - **Raw rows.** Every row Presidio returns, its entity name and recognizer unchanged; the
//!   app's `keep_entities` / `min_score` filters and the `_ENTITY_MAP` relabelling stay the
//!   caller's, as in the app.
//! - **CPU pool.** Every piece of the call is analysed on threads of the bounded [`super::CpuPool`]
//!   (`Pipeline` is `Sync`).
//! - **Fail closed.** Any piece that fails fails the whole call: a text that was not examined
//!   must never read as clean.
//! - **GLiNER.** With `use_ner`, the request's span model is wrapped as an `ot_pii::SpanModel`
//!   and registered as `GLiNERRecognizer` (v0.7.0's `use_gliner=True` settings). The span model
//!   is RF-E4's ([`crate::gliner::GlinerModel`]); any [`SpanNer`] plugs in.
//! - **English.** The app analyses every text as English (`language="en"`); so does this.

use std::sync::Arc;

use ot_engine_core::{Class, EngineError};
use ot_pii::{
    GlinerConfig, GlinerRecognizer, RecognizerResult, SpanModel, SpanOptions, SpanPrediction,
};

use super::spacy::{SpacyNlp, span_u32};
use crate::backend::{NerOptions, PiiDetector, SpanNer, TextSpan};

/// A [`SpanNer`] as Presidio's GLiNER model, calling it in the request's class.
struct SpanNerModel {
    ner: Arc<dyn SpanNer>,
    class: Class,
}

impl SpanModel for SpanNerModel {
    fn predict_entities(
        &self,
        text: &str,
        labels: &[String],
        options: &SpanOptions,
    ) -> Result<Vec<SpanPrediction>, ot_pii::Error> {
        Ok(self
            .predict_batch(&[text], labels, options)?
            .pop()
            .unwrap_or_default())
    }

    /// The pieces GLiNER's recognizer cuts a long text into, as one call (one batch on a
    /// batching model).
    fn predict_batch(
        &self,
        texts: &[&str],
        labels: &[String],
        options: &SpanOptions,
    ) -> Result<Vec<Vec<SpanPrediction>>, ot_pii::Error> {
        let options = NerOptions {
            labels: labels.to_vec(),
            threshold: options.threshold,
            flat_ner: options.flat_ner,
            multi_label: options.multi_label,
        };
        let texts: Vec<String> = texts.iter().map(|t| (*t).to_owned()).collect();
        let found = self
            .ner
            .ner(self.class, &texts, &options)
            .map_err(|e| ot_pii::Error::Model(e.to_string()))?;
        if found.len() != texts.len() {
            return Err(ot_pii::Error::Model(format!(
                "{} span lists for {} texts",
                found.len(),
                texts.len()
            )));
        }
        Ok(found
            .into_iter()
            .map(|spans| {
                spans
                    .into_iter()
                    .map(|s| SpanPrediction {
                        label: s.entity,
                        start: s.start as usize,
                        end: s.end as usize,
                        score: s.score,
                    })
                    .collect()
            })
            .collect())
    }
}

/// A row of a piece at code point `base` of its text, as the contract's span.
fn span(base: usize, r: RecognizerResult) -> Result<TextSpan, EngineError> {
    Ok(TextSpan {
        start: span_u32(base + r.start)?,
        end: span_u32(base + r.end)?,
        entity: r.entity_type,
        score: r.score,
        recognizer: r.recognizer,
    })
}

/// Presidio's analyzer over the shared spaCy load.
#[derive(Debug, Clone)]
pub struct PresidioPii(pub Arc<SpacyNlp>);

impl PiiDetector for PresidioPii {
    fn revision(&self) -> &str {
        ot_pii::PII_REVISION
    }

    fn detect(
        &self,
        class: Class,
        texts: &[String],
        _language: &str,
        ner: Option<&Arc<dyn SpanNer>>,
    ) -> Result<Vec<Vec<TextSpan>>, EngineError> {
        let gliner = ner
            .map(|ner| {
                let model = SpanNerModel {
                    ner: Arc::clone(ner),
                    class,
                };
                GlinerRecognizer::new(GlinerConfig::app(), Box::new(model))
            })
            .transpose()
            .map_err(|e| EngineError::Internal(format!("GLiNER recognizer: {e}")))?;
        let pieces: Vec<(usize, usize, &str)> = texts
            .iter()
            .enumerate()
            .flat_map(|(i, t)| {
                ot_pii::chunks(t)
                    .into_iter()
                    .map(move |(base, piece)| (i, base, piece))
            })
            .collect();
        let pipeline = self.0.pipeline();
        let analysed = self.0.pool().map(&pieces, |&(_, _, piece)| {
            pipeline.analyze(piece, gliner.as_ref())
        });
        let mut out: Vec<Vec<TextSpan>> = vec![Vec::new(); texts.len()];
        for (&(i, base, _), rows) in pieces.iter().zip(analysed) {
            let rows = rows.map_err(|e| match e {
                ot_pii::Error::Spacy(s) => super::spacy::status(&s),
                other => EngineError::Internal(format!("PII analysis: {other}")),
            })?;
            let spans = out
                .get_mut(i)
                .ok_or_else(|| EngineError::Internal("a piece of no text".into()))?;
            for r in rows {
                spans.push(span(base, r)?);
            }
        }
        Ok(out)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::backend::ModelInfo;

    /// Every occurrence of a label's text, score 0.9.
    struct Echo(ModelInfo);

    impl SpanNer for Echo {
        fn model(&self) -> &ModelInfo {
            &self.0
        }
        fn ner(
            &self,
            class: Class,
            texts: &[String],
            options: &NerOptions,
        ) -> Result<Vec<Vec<TextSpan>>, EngineError> {
            assert_eq!(class, Class::Backfill);
            assert!(!options.flat_ner && options.multi_label);
            assert!((options.threshold - 0.30).abs() < 1e-12);
            Ok(texts
                .iter()
                .map(|t| {
                    let chars: Vec<char> = t.chars().collect();
                    options
                        .labels
                        .iter()
                        .filter_map(|l| {
                            let needle: Vec<char> = l.chars().collect();
                            let at = chars.windows(needle.len()).position(|w| w == needle)?;
                            Some(TextSpan {
                                start: u32::try_from(at).ok()?,
                                end: u32::try_from(at + needle.len()).ok()?,
                                entity: l.clone(),
                                score: 0.9,
                                recognizer: "echo".into(),
                            })
                        })
                        .collect()
                })
                .collect())
        }
    }

    #[test]
    fn a_span_ner_answers_as_presidios_span_model_in_the_calls_class() {
        let model = SpanNerModel {
            ner: Arc::new(Echo(ModelInfo {
                id: "echo".into(),
                revision: "1".into(),
            })),
            class: Class::Backfill,
        };
        let options = GlinerConfig::app().options;
        let got = model
            .predict_entities("Zoë met a person", &["person".into()], &options)
            .unwrap_or_default();
        assert_eq!(
            got,
            [SpanPrediction {
                label: "person".into(),
                start: 10,
                end: 16,
                score: 0.9,
            }]
        );
    }

    /// Records how many texts each call carried; no spans.
    struct Batches(ModelInfo, std::sync::Mutex<Vec<usize>>);

    impl SpanNer for Batches {
        fn model(&self) -> &ModelInfo {
            &self.0
        }
        fn ner(
            &self,
            _class: Class,
            texts: &[String],
            _options: &NerOptions,
        ) -> Result<Vec<Vec<TextSpan>>, EngineError> {
            self.1
                .lock()
                .unwrap_or_else(std::sync::PoisonError::into_inner)
                .push(texts.len());
            Ok(vec![Vec::new(); texts.len()])
        }
    }

    #[test]
    fn the_pieces_of_a_long_text_reach_the_span_ner_in_one_call() {
        let ner = Arc::new(Batches(
            ModelInfo {
                id: "batches".into(),
                revision: "1".into(),
            },
            std::sync::Mutex::default(),
        ));
        let model = SpanNerModel {
            ner: Arc::clone(&ner) as Arc<dyn SpanNer>,
            class: Class::Backfill,
        };
        let options = GlinerConfig::app().options;
        let got = model
            .predict_batch(&["a", "b", "c"], &["person".into()], &options)
            .unwrap_or_default();
        assert_eq!(got.len(), 3);
        let calls = ner
            .1
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .clone();
        assert_eq!(calls, [3]);
    }

    #[test]
    fn a_pieces_rows_are_shifted_by_its_base_in_code_points() {
        let r = RecognizerResult {
            entity_type: "EMAIL_ADDRESS".into(),
            start: 3,
            end: 10,
            score: 1.0,
            recognizer: "EmailRecognizer".into(),
        };
        let s = span(2000, r).unwrap_or_else(|e| panic!("{e}"));
        assert_eq!((s.start, s.end), (2003, 2010));
        assert_eq!(s.entity, "EMAIL_ADDRESS");
        assert_eq!(s.recognizer, "EmailRecognizer");
    }
}
