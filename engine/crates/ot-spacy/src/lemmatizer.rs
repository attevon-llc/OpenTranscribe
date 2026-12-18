//! spaCy's English rule lemmatizer (`spacy/pipeline/lemmatizer.py` in `rule` mode with
//! `spacy/lang/en/lemmatizer.py`'s `is_base_form`), over the package's
//! `lemmatizer/lookups/lookups.bin`.
//!
//! The file is `Lookups.to_bytes`: a msgpack map of table name to `dict(Table.items())`
//! (`spacy/lookups.py:131-143,258-278`), and a `Table` keys its entries by the string id of the
//! key (`Table.__setitem__` / `get` hash with `get_string_id`), so the POS keys are ids. Rule
//! mode needs `lemma_rules` and optionally reads `lemma_exc` and `lemma_index`
//! (`Lemmatizer.get_lookups_config`, `lemmatizer.py:36-49`).
//!
//! `Lemmatizer.__call__` (`:97-114`) sets `token.lemma_` to the first form of `rule_lemmatize`
//! for every token whose lemma is unset (`overwrite = false` in this package's config), so a
//! lemma the attribute ruler set is kept. The memo of `rule_lemmatize` (`self.cache`, keyed by
//! orth, POS and morphology) only saves time and is not reproduced.

use std::collections::{HashMap, HashSet};

use serde::Deserialize;

use crate::Error;
use crate::annotation::Annotation;
use crate::morphology::feats_to_dict;
use crate::strings::string_id;
use crate::tokenizer::Doc;
use crate::unicode::{is_alpha, lower};

#[derive(Deserialize)]
struct Tables {
    lemma_rules: HashMap<u64, Vec<(String, String)>>,
    #[serde(default)]
    lemma_exc: HashMap<u64, HashMap<String, Vec<String>>>,
    #[serde(default)]
    lemma_index: HashMap<u64, Vec<String>>,
}

/// The English rule lemmatizer.
#[derive(Debug, Clone)]
pub struct Lemmatizer {
    rules: HashMap<u64, Vec<(String, String)>>,
    exc: HashMap<u64, HashMap<String, Vec<String>>>,
    index: HashMap<u64, HashSet<String>>,
}

impl Lemmatizer {
    /// Read `lemmatizer/lookups/lookups.bin`.
    ///
    /// # Errors
    ///
    /// [`Error::Msgpack`] when the file is not three tables of this shape, or lacks
    /// `lemma_rules` (spaCy's E1004).
    pub fn from_bytes(bytes: &[u8]) -> Result<Self, Error> {
        let tables: Tables = rmp_serde::from_slice(bytes).map_err(|source| Error::Msgpack {
            path: "lemmatizer/lookups/lookups.bin".to_owned(),
            source,
        })?;
        Ok(Self {
            rules: tables.lemma_rules,
            exc: tables.lemma_exc,
            index: tables
                .lemma_index
                .into_iter()
                .map(|(pos, words)| (pos, words.into_iter().collect()))
                .collect(),
        })
    }

    /// `Lemmatizer.__call__`: lemmatize every token without a lemma.
    ///
    /// # Errors
    ///
    /// [`Error::Morph`] when a token's analysis does not parse (it was normalized when set, so
    /// this does not happen for analyses this crate wrote).
    pub(crate) fn apply(&self, doc: &Doc, tokens: &mut [Annotation]) -> Result<(), Error> {
        for (token, ann) in doc.tokens.iter().zip(tokens.iter_mut()) {
            if ann.lemma.is_none() {
                let forms = self.rule_lemmatize(token.text(), &ann.pos, ann.morph_str())?;
                ann.lemma = forms.into_iter().next();
            }
        }
        Ok(())
    }

    /// `rule_lemmatize` (`lemmatizer.py:172-240`) for a token's text, `pos_` and
    /// `str(morph)`: every candidate lemma, best first (never empty).
    ///
    /// # Errors
    ///
    /// [`Error::Morph`] when `morph` does not parse.
    pub(crate) fn rule_lemmatize(
        &self,
        text: &str,
        pos: &str,
        morph: &str,
    ) -> Result<Vec<String>, Error> {
        let univ_pos = lower(pos);
        if matches!(univ_pos.as_str(), "" | "eol" | "space") {
            return Ok(vec![lower(text)]);
        }
        if is_base_form(&univ_pos, morph)? {
            return Ok(vec![lower(text)]);
        }
        let key = string_id(&univ_pos);
        let index = self.index.get(&key).filter(|t| !t.is_empty());
        let exceptions = self.exc.get(&key).filter(|t| !t.is_empty());
        let rules = self.rules.get(&key).filter(|t| !t.is_empty());
        if index.is_none() && exceptions.is_none() && rules.is_none() {
            return Ok(vec![if univ_pos == "propn" {
                text.to_owned()
            } else {
                lower(text)
            }]);
        }
        let string = lower(text);
        let mut forms: Vec<String> = Vec::new();
        let mut oov_forms: Vec<String> = Vec::new();
        for (old, new) in rules.into_iter().flatten() {
            let Some(stem) = string.strip_suffix(old.as_str()) else {
                continue;
            };
            let form = format!("{stem}{new}");
            if form.is_empty() {
                continue;
            }
            if index.is_some_and(|i| i.contains(&form)) {
                forms.insert(0, form);
            } else if !py_isalpha(&form) {
                forms.push(form);
            } else {
                oov_forms.push(form);
            }
        }
        // `list(dict.fromkeys(forms))`: drop repeats, keep the first.
        let mut seen = HashSet::new();
        forms.retain(|f| seen.insert(f.clone()));
        if let Some(exc) = exceptions.and_then(|e| e.get(&string)) {
            for form in exc {
                if !forms.contains(form) {
                    forms.insert(0, form.clone());
                }
            }
        }
        if forms.is_empty() {
            forms = oov_forms;
        }
        if forms.is_empty() {
            forms.push(text.to_owned());
        }
        Ok(forms)
    }
}

/// `str.isalpha()`: non-empty and every character alphabetic.
fn py_isalpha(s: &str) -> bool {
    !s.is_empty() && s.chars().all(is_alpha)
}

/// `EnglishLemmatizer.is_base_form` (`spacy/lang/en/lemmatizer.py:8-40`).
///
/// # Errors
///
/// [`Error::Morph`] when `morph` does not parse.
pub(crate) fn is_base_form(univ_pos: &str, morph: &str) -> Result<bool, Error> {
    let feats = feats_to_dict(morph)?;
    let get = |field: &str| feats.get(field).map(String::as_str);
    Ok((univ_pos == "noun" && get("Number") == Some("Sing"))
        || (univ_pos == "verb" && get("VerbForm") == Some("Inf"))
        || (univ_pos == "verb"
            && get("VerbForm") == Some("Fin")
            && get("Tense") == Some("Pres")
            && get("Number").is_none())
        || (univ_pos == "adj" && get("Degree") == Some("Pos"))
        || get("VerbForm") == Some("Inf")
        || get("VerbForm") == Some("None")
        || get("Degree") == Some("Pos"))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tiny() -> Lemmatizer {
        let noun = string_id("noun");
        let verb = string_id("verb");
        let mut rules = HashMap::new();
        rules.insert(
            noun,
            vec![("s".into(), String::new()), ("ies".into(), "y".into())],
        );
        rules.insert(
            verb,
            vec![("ed".into(), String::new()), ("ed".into(), "e".into())],
        );
        let mut exc = HashMap::new();
        exc.insert(
            verb,
            HashMap::from([("ran".to_owned(), vec!["run".to_owned()])]),
        );
        let mut index = HashMap::new();
        index.insert(noun, HashSet::from(["city".to_owned()]));
        index.insert(verb, HashSet::from(["bake".to_owned()]));
        Lemmatizer { rules, exc, index }
    }

    #[test]
    fn rules_index_and_exceptions_rank_as_spacy() -> Result<(), Error> {
        let l = tiny();
        assert_eq!(l.rule_lemmatize("Cities", "NOUN", "Number=Plur")?, ["city"]);
        // Not in the index and alphabetic: out-of-vocabulary forms, used only as a fallback.
        assert_eq!(l.rule_lemmatize("dogs", "NOUN", "Number=Plur")?, ["dog"]);
        assert_eq!(l.rule_lemmatize("baked", "VERB", "")?, ["bake"]);
        assert_eq!(l.rule_lemmatize("hopped", "VERB", "")?, ["hopp", "hoppe"]);
        assert_eq!(l.rule_lemmatize("ran", "VERB", "Tense=Past")?, ["run"]);
        // A non-alphabetic form is a form.
        assert_eq!(l.rule_lemmatize("x-2s", "NOUN", "")?, ["x-2"]);
        // Base forms, no tables, proper nouns, spaces.
        assert_eq!(l.rule_lemmatize("Dogs", "NOUN", "Number=Sing")?, ["dogs"]);
        assert_eq!(l.rule_lemmatize("Quickly", "ADV", "")?, ["quickly"]);
        assert_eq!(l.rule_lemmatize("Acme", "PROPN", "")?, ["Acme"]);
        assert_eq!(l.rule_lemmatize("\n", "SPACE", "")?, ["\n"]);
        assert_eq!(l.rule_lemmatize("Xyz", "", "")?, ["xyz"]);
        Ok(())
    }

    #[test]
    fn base_forms_follow_english() -> Result<(), Error> {
        assert!(is_base_form("verb", "Tense=Pres|VerbForm=Fin")?);
        assert!(!is_base_form(
            "verb",
            "Number=Sing|Tense=Pres|VerbForm=Fin"
        )?);
        assert!(is_base_form("adv", "Degree=Pos")?);
        assert!(!is_base_form("noun", "Number=Plur")?);
        Ok(())
    }
}
