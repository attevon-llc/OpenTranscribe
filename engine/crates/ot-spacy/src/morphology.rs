//! Morphological analyses as spaCy normalizes and prints them (`spacy/morphology.pyx`).
//!
//! An analysis is stored under the hash of its normalized UD FEATS string
//! (`Morphology.add`, `morphology.pyx:37-76`): fields sorted, the values of one field sorted and
//! joined by `,` (`normalize_attrs`, `:105-128`), features joined by `|` (`normalize_features`,
//! `:78-103`), and the empty analysis spelled `_` (`EMPTY_MORPH`, `:24-26`) so that "set to
//! empty" differs from "never set". `str(token.morph)` prints the empty analysis as `""`
//! (`MorphAnalysis.to_json`, `tokens/morphanalysis.pyx:74-81`).

use std::collections::BTreeMap;

use crate::Error;

/// `Morphology.EMPTY_MORPH`.
pub(crate) const EMPTY: &str = "_";

const FEATURE_SEP: char = '|';
const FIELD_SEP: char = '=';
const VALUE_SEP: char = ',';

/// `Morphology.feats_to_dict`: field to its sorted, comma-joined values. Like Python's dict
/// comprehension, a repeated field keeps its last value.
///
/// # Errors
///
/// [`Error::Morph`] for a feature that is not exactly `Field=Value` (Python raises a
/// `ValueError` unpacking it).
pub(crate) fn feats_to_dict(feats: &str) -> Result<BTreeMap<String, String>, Error> {
    let mut out = BTreeMap::new();
    if feats.is_empty() || feats == EMPTY {
        return Ok(out);
    }
    for feat in feats.split(FEATURE_SEP) {
        let parts: Vec<&str> = feat.split(FIELD_SEP).collect();
        let [field, values] = parts.as_slice() else {
            return Err(Error::Morph {
                feats: feats.to_owned(),
                detail: format!("feature {feat:?} is not Field=Value"),
            });
        };
        out.insert((*field).to_owned(), sorted_values(values));
    }
    Ok(out)
}

fn sorted_values(values: &str) -> String {
    let mut parts: Vec<&str> = values.split(VALUE_SEP).collect();
    parts.sort_unstable();
    parts.join(",")
}

/// `Morphology.normalize_features` of a FEATS string: the key string of the analysis, with
/// [`EMPTY`] for no features.
///
/// # Errors
///
/// [`Error::Morph`] as [`feats_to_dict`], and for a `POS` field, which spaCy moves out of the
/// features (`normalize_attrs`) and no `en_core_web_sm` analysis carries.
pub(crate) fn normalize(feats: &str) -> Result<String, Error> {
    let dict = feats_to_dict(feats)?;
    if dict.keys().any(|k| k.eq_ignore_ascii_case("POS")) {
        return Err(Error::Morph {
            feats: feats.to_owned(),
            detail: "a POS field inside MORPH is not supported".to_owned(),
        });
    }
    let mut parts: Vec<String> = dict
        .into_iter()
        .map(|(field, values)| format!("{field}{FIELD_SEP}{values}"))
        .collect();
    parts.sort_unstable();
    let joined = parts.join("|");
    Ok(if joined.is_empty() {
        EMPTY.to_owned()
    } else {
        joined
    })
}

/// `str(token.morph)` of a stored key string (`None` when the token has no analysis).
pub(crate) fn display(key: Option<&str>) -> &str {
    match key {
        None | Some(EMPTY) => "",
        Some(feats) => feats,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalizes_like_spacy() -> Result<(), Error> {
        assert_eq!(normalize("Number=Sing|Case=Nom")?, "Case=Nom|Number=Sing");
        assert_eq!(normalize("PronType=Rel,Int")?, "PronType=Int,Rel");
        assert_eq!(normalize("")?, EMPTY);
        assert_eq!(normalize(EMPTY)?, EMPTY);
        assert_eq!(normalize("A=1|A=2")?, "A=2");
        assert!(normalize("Case").is_err());
        assert!(normalize("Case=Nom=Acc").is_err());
        assert!(normalize("POS=NOUN").is_err());
        Ok(())
    }

    #[test]
    fn displays_the_empty_analysis_as_nothing() {
        assert_eq!(display(None), "");
        assert_eq!(display(Some(EMPTY)), "");
        assert_eq!(display(Some("Case=Nom")), "Case=Nom");
    }
}
