//! Where the non-pattern recognizers sit in v0.7.0's registry, what the analyzer asks every
//! recognizer for, and which entities the port returns (`presidio.json`).

use std::collections::BTreeSet;

use serde::Deserialize;

use crate::Error;
use crate::ner::{RawNer, SpacyNer};

const PRESIDIO_JSON: &str = include_str!("../data/presidio.json");

#[derive(Deserialize)]
struct Named {
    name: String,
}

#[derive(Deserialize)]
struct Raw {
    registry_order: Vec<String>,
    recognizers: Vec<Named>,
    ner: RawNer,
    supported_entities: Vec<String>,
    app_entities: Vec<String>,
}

/// The registry facts the analyzer needs beyond the pattern recognizers.
#[derive(Debug)]
pub(crate) struct Registry {
    /// `SpacyRecognizer`.
    pub ner: SpacyNer,
    /// How many ported pattern recognizers run before `SpacyRecognizer` (`AnalyzerEngine`
    /// regroups results per recognizer in registry order before duplicate removal, whose
    /// "first of equal results" rule makes that order visible).
    pub ner_at: usize,
    /// `AnalyzerEngine.get_supported_entities("en")`: the `entities` every recognizer is asked
    /// for when `analyze` is called without a list, as the app calls it.
    pub supported: BTreeSet<String>,
    /// The entity types this port returns: `_ENTITY_MAP`'s keys. Every one of them comes only
    /// from a ported recognizer, so its rows are Presidio's; the rest (`DATE_TIME`, `URL`, ...)
    /// would need recognizers that are not ported, and the app drops them anyway.
    pub app: BTreeSet<String>,
}

fn data_error(detail: String) -> Error {
    Error::Data {
        file: "presidio.json",
        detail,
    }
}

impl Registry {
    pub(crate) fn load() -> Result<Self, Error> {
        let raw: Raw =
            serde_json::from_str(PRESIDIO_JSON).map_err(|e| data_error(e.to_string()))?;
        let ported: BTreeSet<&str> = raw.recognizers.iter().map(|r| r.name.as_str()).collect();
        let spacy = raw
            .registry_order
            .iter()
            .position(|n| *n == raw.ner.name())
            .ok_or_else(|| data_error("SpacyRecognizer is not in the registry".to_owned()))?;
        let ner_at = raw
            .registry_order
            .iter()
            .take(spacy)
            .filter(|n| ported.contains(n.as_str()))
            .count();
        Ok(Self {
            ner: SpacyNer::from_raw(raw.ner)?,
            ner_at,
            supported: raw.supported_entities.into_iter().collect(),
            app: raw.app_entities.into_iter().collect(),
        })
    }
}
