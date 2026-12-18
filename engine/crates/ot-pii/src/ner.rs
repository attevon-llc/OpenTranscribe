//! spaCy's named entities as Presidio 2.2.366 reports them: the entity step of
//! `SpacyNlpEngine._doc_to_nlp_artifact` (`nlp_engine/spacy_nlp_engine.py`,
//! `_get_scores_for_entities` and `_get_updated_entities`) and `SpacyRecognizer.analyze`
//! (`predefined_recognizers/nlp_engine_recognizers/spacy_recognizer.py`).
//!
//! The app builds its `SpacyNlpEngine` without a `ner_model_configuration`, so Presidio's
//! `NerModelConfiguration()` defaults apply: no label is ignored, `MODEL_TO_PRESIDIO_ENTITY_MAPPING`
//! renames (`GPE` and `LOC` to `LOCATION`, `ORG` to `ORGANIZATION`, `NORP` to `NRP`, `DATE` and
//! `TIME` to `DATE_TIME`), an unmapped label (`CARDINAL`, `FAC`, `MONEY`, ...) is kept under its
//! own name and then dropped by `SpacyRecognizer`, whose supported entities are the mapping's
//! values, and every entity scores `default_score` (0.85). The configuration is data, recorded
//! from the app's analyzer by `scripts/bench/pii_oracle/gen_data.py` (`presidio.json`, key `ner`).

use std::collections::{BTreeMap, BTreeSet, HashMap};

use serde::Deserialize;

use crate::{Error, RecognizerResult};

/// One spaCy entity (`doc.ents`): the model's own label and code-point offsets.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct NerEntity {
    /// `Span.label_` as the model emits it (`PERSON`, `GPE`, `ORG`, ...).
    pub label: String,
    /// `Span.start_char`, in code points.
    pub start: usize,
    /// `Span.end_char`, in code points.
    pub end: usize,
}

#[derive(Debug, Deserialize)]
pub(crate) struct RawNer {
    name: String,
    supported_entities: Vec<String>,
    context: Vec<String>,
    score_thresholds: BTreeMap<String, f64>,
    default_score: f64,
    labels_to_ignore: Vec<String>,
    mapping: Vec<(String, String)>,
    low_score_entity_names: Vec<String>,
    low_confidence_score_multiplier: f64,
}

impl RawNer {
    pub(crate) fn name(&self) -> &str {
        &self.name
    }
}

/// `SpacyRecognizer` with its engine's `NerModelConfiguration`.
#[derive(Debug)]
pub(crate) struct SpacyNer {
    pub name: String,
    supported: BTreeSet<String>,
    default_score: f64,
    ignore: BTreeSet<String>,
    mapping: HashMap<String, String>,
    low_score: BTreeSet<String>,
    multiplier: f64,
}

impl SpacyNer {
    /// The recorded configuration. A context list or per-entity thresholds would need the
    /// enhancer and the threshold step to treat this recognizer specially; neither is
    /// configured, and a data file that sets them is refused rather than half-honoured.
    pub(crate) fn from_raw(raw: RawNer) -> Result<Self, Error> {
        if !raw.context.is_empty() || !raw.score_thresholds.is_empty() {
            return Err(Error::Data {
                file: "presidio.json",
                detail: format!(
                    "{} has context words or score thresholds, which this port does not apply",
                    raw.name
                ),
            });
        }
        Ok(Self {
            name: raw.name,
            supported: raw.supported_entities.into_iter().collect(),
            default_score: raw.default_score,
            ignore: raw.labels_to_ignore.into_iter().collect(),
            mapping: raw.mapping.into_iter().collect(),
            low_score: raw.low_score_entity_names.into_iter().collect(),
            multiplier: raw.low_confidence_score_multiplier,
        })
    }

    /// `_get_updated_entities` over `doc.ents`, then `SpacyRecognizer.analyze(text, requested,
    /// nlp_artifacts)`: the results in entity order.
    pub(crate) fn analyze(
        &self,
        ents: &[NerEntity],
        requested: &BTreeSet<String>,
    ) -> Vec<RecognizerResult> {
        let mut out = Vec::new();
        for ent in ents {
            if self.ignore.contains(&ent.label) {
                continue;
            }
            let label = self.mapping.get(&ent.label).unwrap_or(&ent.label);
            if self.ignore.contains(label) {
                continue;
            }
            let mut score = self.default_score;
            if self.low_score.contains(label) {
                score *= self.multiplier;
            }
            if !requested.contains(label) || !self.supported.contains(label) {
                continue;
            }
            out.push(RecognizerResult {
                entity_type: label.clone(),
                start: ent.start,
                end: ent.end,
                score,
                recognizer: self.name.clone(),
            });
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ent(label: &str, start: usize, end: usize) -> NerEntity {
        NerEntity {
            label: label.to_owned(),
            start,
            end,
        }
    }

    fn ner(ignore: &[&str], low: &[&str]) -> Result<SpacyNer, Error> {
        SpacyNer::from_raw(RawNer {
            name: "SpacyRecognizer".into(),
            supported_entities: ["PERSON", "LOCATION", "DATE_TIME", "NRP"]
                .map(String::from)
                .to_vec(),
            context: Vec::new(),
            score_thresholds: BTreeMap::new(),
            default_score: 0.85,
            labels_to_ignore: ignore.iter().map(|s| (*s).to_owned()).collect(),
            mapping: [("GPE", "LOCATION"), ("PERSON", "PERSON"), ("NORP", "NRP")]
                .map(|(a, b)| (a.to_owned(), b.to_owned()))
                .to_vec(),
            low_score_entity_names: low.iter().map(|s| (*s).to_owned()).collect(),
            low_confidence_score_multiplier: 0.4,
        })
    }

    #[test]
    fn maps_labels_and_drops_unsupported_ones() -> Result<(), Error> {
        let requested: BTreeSet<String> =
            ["PERSON", "LOCATION", "CARDINAL"].map(String::from).into();
        let got = ner(&[], &[])?.analyze(
            &[ent("GPE", 0, 5), ent("CARDINAL", 6, 9), ent("NORP", 10, 15)],
            &requested,
        );
        // CARDINAL is unmapped and unsupported; NRP is supported but was not requested.
        assert_eq!(got.len(), 1);
        assert_eq!(
            got.first().map(|r| (r.entity_type.as_str(), r.score)),
            Some(("LOCATION", 0.85))
        );
        Ok(())
    }

    #[test]
    fn ignores_before_and_after_mapping_and_lowers_weak_entities() -> Result<(), Error> {
        let requested: BTreeSet<String> = ["PERSON", "LOCATION", "NRP"].map(String::from).into();
        let ents = [ent("GPE", 0, 5), ent("PERSON", 6, 9), ent("NORP", 10, 15)];
        let got = ner(&["GPE", "NRP"], &["PERSON"])?.analyze(&ents, &requested);
        assert_eq!(got.len(), 1);
        assert_eq!(got.first().map(|r| r.score), Some(0.85 * 0.4));
        Ok(())
    }

    #[test]
    fn refuses_a_context_list() {
        let raw = RawNer {
            name: "SpacyRecognizer".into(),
            supported_entities: Vec::new(),
            context: vec!["name".into()],
            score_thresholds: BTreeMap::new(),
            default_score: 0.85,
            labels_to_ignore: Vec::new(),
            mapping: Vec::new(),
            low_score_entity_names: Vec::new(),
            low_confidence_score_multiplier: 0.4,
        };
        assert!(SpacyNer::from_raw(raw).is_err());
    }
}
