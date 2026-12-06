//! spaCy's `AttributeRuler` as `en_core_web_sm` 3.8.0 uses it (`spacy/pipeline/attributeruler.py`).
//!
//! The component holds rules `{patterns, attrs, index}` read from `attribute_ruler/patterns`
//! (msgpack, `from_disk`, `attributeruler.py:313-333`). For a document it
//! 1. runs every pattern over the tokens **as they are before any rule applies**
//!    (`match`, `:137-145`, then `set_annotations`, `:147-167`), so a rule that sets `TAG` or
//!    `DEP` never changes what another rule of the same call matches;
//! 2. sorts the matches by rule number, then start and end (the match key is the rule number
//!    as a string, `add`, `:229-236`, and `match` sorts `(int(key), key, start, end)`), so a later
//!    rule overwrites an earlier one on the same token;
//! 3. sets the rule's attributes on `span[index]` (a negative index counts from the end; out of
//!    range raises E1001, here [`Error::Pattern`]) through `set_token_attrs`
//!    (`tokens/_retokenize.pyx:459-474`). For `TAG`, `POS`, `MORPH`, `LEMMA` and `DEP` that is
//!    the token only; `Lexeme.set_struct_attr` ignores those ids (`lexeme.pxd:38-54`), so no
//!    state leaks into later documents.
//!
//! `MORPH` values are normalized once, at load (`normalize_token_attrs`,
//! `_retokenize.pyx:443-456`, through `Morphology.add`).

use serde_json::Value;

use crate::Error;
use crate::annotation::Annotation;
use crate::matcher::{Pattern, TokenView, find, parse_pattern};
use crate::morphology;
use crate::tokenizer::Doc;

/// The universal POS names (`spacy/parts_of_speech.pyx`, `IDS` without the empty `NO_TAG`).
pub const UNIVERSAL_POS: [&str; 20] = [
    "ADJ", "ADP", "ADV", "AUX", "CONJ", "CCONJ", "DET", "INTJ", "NOUN", "NUM", "PART", "PRON",
    "PROPN", "PUNCT", "SCONJ", "SYM", "VERB", "X", "EOL", "SPACE",
];

/// The attributes one rule sets.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct RuleAttrs {
    /// `TAG`.
    pub tag: Option<String>,
    /// `POS` (a universal POS name).
    pub pos: Option<String>,
    /// `MORPH`, normalized (`_` for the empty analysis).
    pub morph: Option<String>,
    /// `LEMMA`.
    pub lemma: Option<String>,
    /// `DEP`.
    pub dep: Option<String>,
}

impl RuleAttrs {
    fn parse(attrs: &Value) -> Result<Self, Error> {
        let map = attrs
            .as_object()
            .ok_or_else(|| Error::Pattern(format!("attrs must be a dict, got {attrs}")))?;
        let mut out = Self::default();
        for (name, value) in map {
            let text = value
                .as_str()
                .ok_or_else(|| Error::Pattern(format!("attribute {name} is not a string")))?
                .to_owned();
            let slot = match name.as_str() {
                "TAG" => &mut out.tag,
                "POS" => {
                    if !UNIVERSAL_POS.contains(&text.as_str()) {
                        return Err(Error::Pattern(format!("POS {text} is not universal")));
                    }
                    &mut out.pos
                }
                "MORPH" => {
                    out.morph = Some(morphology::normalize(&text)?);
                    continue;
                }
                "LEMMA" => &mut out.lemma,
                "DEP" => &mut out.dep,
                other => {
                    return Err(Error::Pattern(format!("setting {other} is not supported")));
                }
            };
            *slot = Some(text);
        }
        Ok(out)
    }

    fn apply(&self, token: &mut Annotation) {
        if let Some(tag) = &self.tag {
            token.tag.clone_from(tag);
        }
        if let Some(pos) = &self.pos {
            token.pos.clone_from(pos);
        }
        if let Some(morph) = &self.morph {
            token.morph = Some(morph.clone());
        }
        if let Some(lemma) = &self.lemma {
            token.lemma = Some(lemma.clone());
        }
        if let Some(dep) = &self.dep {
            token.dep.clone_from(dep);
        }
    }
}

/// One rule: alternative patterns, the attributes to set, and which matched token gets them.
#[derive(Debug)]
pub struct Rule {
    patterns: Vec<Pattern>,
    /// What the rule sets.
    pub attrs: RuleAttrs,
    /// Index into the matched span; negative counts from the end.
    pub index: i64,
}

/// The attribute ruler.
#[derive(Debug)]
pub struct AttributeRuler {
    rules: Vec<Rule>,
}

impl AttributeRuler {
    /// Read `attribute_ruler/patterns`: a msgpack list of `{patterns, attrs, index}`.
    ///
    /// # Errors
    ///
    /// [`Error::Msgpack`] when the file does not decode, [`Error::Pattern`] or [`Error::Regex`]
    /// when a rule is outside what this port supports, [`Error::Morph`] for a bad `MORPH`.
    pub fn from_bytes(bytes: &[u8]) -> Result<Self, Error> {
        let path = "attribute_ruler/patterns";
        let raw: Value = rmp_serde::from_slice(bytes).map_err(|source| Error::Msgpack {
            path: path.to_owned(),
            source,
        })?;
        let entries = raw
            .as_array()
            .ok_or_else(|| Error::Pattern(format!("{path} is not a list")))?;
        let rules = entries
            .iter()
            .map(|entry| {
                let patterns = entry["patterns"]
                    .as_array()
                    .ok_or_else(|| Error::Pattern(format!("rule without patterns: {entry}")))?
                    .iter()
                    .map(parse_pattern)
                    .collect::<Result<Vec<_>, Error>>()?;
                let index = match entry.get("index") {
                    None => 0,
                    Some(v) => v
                        .as_i64()
                        .ok_or_else(|| Error::Pattern(format!("index {v} is not an integer")))?,
                };
                Ok(Rule {
                    patterns,
                    attrs: RuleAttrs::parse(&entry["attrs"])?,
                    index,
                })
            })
            .collect::<Result<Vec<_>, Error>>()?;
        Ok(Self { rules })
    }

    /// The rules, in file order.
    pub fn rules(&self) -> &[Rule] {
        &self.rules
    }

    /// Run the ruler on one document whose tags and parse are in `tokens`.
    ///
    /// # Errors
    ///
    /// [`Error::Pattern`] when a rule's index falls outside its match (spaCy's E1001), and
    /// [`Error::Regex`] when a `REGEX` hits its backtracking limit.
    pub fn apply(&self, doc: &Doc, tokens: &mut [Annotation]) -> Result<(), Error> {
        let views: Vec<TokenView<'_>> = doc
            .tokens
            .iter()
            .zip(tokens.iter())
            .map(|(t, a)| TokenView {
                orth: t.text(),
                lower: &t.lex.lower.text,
                is_space: t.lex.is_space,
                tag: &a.tag,
                dep: &a.dep,
            })
            .collect();
        let mut matches = Vec::new();
        for (number, rule) in self.rules.iter().enumerate() {
            for pattern in &rule.patterns {
                for (start, end) in find(pattern, &views)? {
                    matches.push((number, start, end));
                }
            }
        }
        drop(views);
        matches.sort_unstable();
        for (number, start, end) in matches {
            let Some(rule) = self.rules.get(number) else {
                continue;
            };
            let target = span_index(start, end, rule.index).ok_or_else(|| {
                Error::Pattern(format!(
                    "rule {number}: index {} is outside the match {start}..{end} (E1001)",
                    rule.index
                ))
            })?;
            if let Some(token) = tokens.get_mut(target) {
                rule.attrs.apply(token);
            }
        }
        Ok(())
    }
}

/// `Span.__getitem__`'s bounds for one index into `start..end`.
fn span_index(start: usize, end: usize, index: i64) -> Option<usize> {
    let len = i64::try_from(end - start).ok()?;
    let at = if index < 0 { len + index } else { index };
    if (0..len).contains(&at) {
        usize::try_from(at).ok().map(|at| start + at)
    } else {
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn span_indices_follow_python() {
        assert_eq!(span_index(3, 5, 0), Some(3));
        assert_eq!(span_index(3, 5, 1), Some(4));
        assert_eq!(span_index(3, 5, -1), Some(4));
        assert_eq!(span_index(3, 5, -2), Some(3));
        assert_eq!(span_index(3, 5, 2), None);
        assert_eq!(span_index(3, 5, -3), None);
    }

    #[test]
    fn attrs_are_validated_and_normalized() -> Result<(), Error> {
        let a = RuleAttrs::parse(&serde_json::json!({"POS": "AUX", "MORPH": "B=2|A=1"}))?;
        assert_eq!(a.pos.as_deref(), Some("AUX"));
        assert_eq!(a.morph.as_deref(), Some("A=1|B=2"));
        assert!(RuleAttrs::parse(&serde_json::json!({"POS": "NOPE"})).is_err());
        assert!(RuleAttrs::parse(&serde_json::json!({"NORM": "x"})).is_err());
        Ok(())
    }
}
