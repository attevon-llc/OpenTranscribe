//! The subset of spaCy's token `Matcher` that `en_core_web_sm`'s attribute ruler uses.
//!
//! `attribute_ruler/patterns` of the 3.8.0 package holds 179 rules with 181 token patterns of
//! one or two tokens, no operators (`OP`), and these token keys only: `TAG`, `LOWER`, `DEP`,
//! `IS_SPACE` (plus `ORTH`, which costs nothing). A value is a string or a bool (equality), or a
//! dict with `IN`, `NOT_IN` or `REGEX`. Anything else is refused at load with
//! [`Error::Pattern`], so a different package cannot be matched with silently wrong semantics.
//!
//! Semantics, from `spacy/matcher/matcher.pyx`:
//! - equality compares the token attribute's id with `get_string_id(value)`, and a bool as 0/1
//!   (`_get_attr_values`); comparing strings is the same test, since a string id is a function
//!   of the string and `""` is id 0 (an unset `TAG` or `DEP`).
//! - `IN` / `NOT_IN`: membership of the token's id in the set of the values' ids
//!   (`_SetPredicate`, `matcher.pyx:945-1015`).
//! - `REGEX`: `re.compile(value).search(token string)` (`_RegexPredicate`, `:923-942`), here
//!   through `PyRegex` with Python's `$`.
//! - without operators a pattern of `n` tokens matches at every start where each of its `n`
//!   tokens satisfies every key of its spec.

use std::collections::HashSet;

use serde_json::Value;

use crate::Error;
use crate::regex_compat::{Mode, PyRegex};

/// The token attributes a pattern may read.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Key {
    /// `ORTH`.
    Orth,
    /// `LOWER`.
    Lower,
    /// `TAG`.
    Tag,
    /// `DEP`.
    Dep,
    /// `IS_SPACE`.
    IsSpace,
}

impl Key {
    fn from_name(name: &str) -> Option<Self> {
        Some(match name {
            "ORTH" => Self::Orth,
            "LOWER" => Self::Lower,
            "TAG" => Self::Tag,
            "DEP" => Self::Dep,
            "IS_SPACE" => Self::IsSpace,
            _ => return None,
        })
    }
}

/// What the matcher reads of one token.
#[derive(Debug, Clone, Copy)]
pub(crate) struct TokenView<'a> {
    /// `ORTH` text.
    pub orth: &'a str,
    /// `LOWER` text.
    pub lower: &'a str,
    /// `IS_SPACE`.
    pub is_space: bool,
    /// `TAG` text (`""` when unset).
    pub tag: &'a str,
    /// `DEP` text (`""` when unset).
    pub dep: &'a str,
}

enum Field<'a> {
    Text(&'a str),
    Flag(bool),
}

impl TokenView<'_> {
    fn field(&self, key: Key) -> Field<'_> {
        match key {
            Key::Orth => Field::Text(self.orth),
            Key::Lower => Field::Text(self.lower),
            Key::Tag => Field::Text(self.tag),
            Key::Dep => Field::Text(self.dep),
            Key::IsSpace => Field::Flag(self.is_space),
        }
    }
}

#[derive(Debug)]
enum Predicate {
    Text(String),
    Flag(bool),
    In(HashSet<String>),
    NotIn(HashSet<String>),
    Regex(PyRegex),
}

impl Predicate {
    fn holds(&self, field: &Field<'_>) -> Result<bool, Error> {
        Ok(match (self, field) {
            (Self::Text(want), Field::Text(got)) => want == got,
            (Self::Flag(want), Field::Flag(got)) => want == got,
            (Self::In(set), Field::Text(got)) => set.contains(*got),
            (Self::NotIn(set), Field::Text(got)) => !set.contains(*got),
            (Self::Regex(re), Field::Text(got)) => re.find(got)?.is_some(),
            // Load refuses these combinations (see `parse_value`).
            _ => false,
        })
    }
}

/// One token of a pattern: every key must hold.
#[derive(Debug)]
pub(crate) struct TokenSpec {
    checks: Vec<(Key, Predicate)>,
}

impl TokenSpec {
    fn matches(&self, token: &TokenView<'_>) -> Result<bool, Error> {
        for (key, predicate) in &self.checks {
            if !predicate.holds(&token.field(*key))? {
                return Ok(false);
            }
        }
        Ok(true)
    }
}

/// A token pattern: consecutive tokens, one spec each.
pub(crate) type Pattern = Vec<TokenSpec>;

fn bad(detail: impl Into<String>) -> Error {
    Error::Pattern(detail.into())
}

fn string_set(values: &Value) -> Result<HashSet<String>, Error> {
    values
        .as_array()
        .ok_or_else(|| bad(format!("IN / NOT_IN needs a list, got {values}")))?
        .iter()
        .map(|v| {
            v.as_str()
                .map(str::to_owned)
                .ok_or_else(|| bad(format!("set member {v} is not a string")))
        })
        .collect()
}

fn parse_value(key: Key, value: &Value) -> Result<Predicate, Error> {
    let text_key = key != Key::IsSpace;
    match value {
        Value::String(s) if text_key => Ok(Predicate::Text(s.clone())),
        Value::Bool(b) if !text_key => Ok(Predicate::Flag(*b)),
        Value::Object(map) if text_key && map.len() == 1 => {
            let Some((op, arg)) = map.iter().next() else {
                return Err(bad("empty predicate"));
            };
            match op.as_str() {
                "IN" => Ok(Predicate::In(string_set(arg)?)),
                "NOT_IN" => Ok(Predicate::NotIn(string_set(arg)?)),
                "REGEX" => {
                    let source = arg
                        .as_str()
                        .ok_or_else(|| bad(format!("REGEX needs a string, got {arg}")))?;
                    Ok(Predicate::Regex(PyRegex::compile(source, Mode::Search)?))
                }
                other => Err(bad(format!("predicate {other} is not supported"))),
            }
        }
        other => Err(bad(format!("value {other} for {key:?} is not supported"))),
    }
}

/// Parse one token pattern (a list of `{KEY: value}` dicts).
///
/// # Errors
///
/// [`Error::Pattern`] for a key, operator or value outside the supported subset, and
/// [`Error::Regex`] for a `REGEX` that does not compile.
pub(crate) fn parse_pattern(pattern: &Value) -> Result<Pattern, Error> {
    let specs = pattern
        .as_array()
        .filter(|a| !a.is_empty())
        .ok_or_else(|| bad(format!("a pattern must be a non-empty list, got {pattern}")))?;
    specs
        .iter()
        .map(|spec| {
            let map = spec
                .as_object()
                .ok_or_else(|| bad(format!("a token spec must be a dict, got {spec}")))?;
            let checks = map
                .iter()
                .map(|(name, value)| {
                    let key = Key::from_name(name)
                        .ok_or_else(|| bad(format!("token key {name} is not supported")))?;
                    Ok((key, parse_value(key, value)?))
                })
                .collect::<Result<Vec<_>, Error>>()?;
            Ok(TokenSpec { checks })
        })
        .collect()
}

/// Every `(start, end)` where `pattern` matches `tokens`, in start order.
///
/// # Errors
///
/// [`Error::Regex`] when a `REGEX` hits its backtracking limit.
pub(crate) fn find(
    pattern: &Pattern,
    tokens: &[TokenView<'_>],
) -> Result<Vec<(usize, usize)>, Error> {
    let len = pattern.len();
    let mut out = Vec::new();
    if len == 0 || tokens.len() < len {
        return Ok(out);
    }
    'start: for start in 0..=tokens.len() - len {
        for (spec, token) in pattern.iter().zip(&tokens[start..start + len]) {
            if !spec.matches(token)? {
                continue 'start;
            }
        }
        out.push((start, start + len));
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn tok<'a>(lower: &'a str, tag: &'a str, dep: &'a str) -> TokenView<'a> {
        TokenView {
            orth: lower,
            lower,
            is_space: lower.trim().is_empty(),
            tag,
            dep,
        }
    }

    #[test]
    fn predicates_follow_the_matcher() -> Result<(), Error> {
        let doc = [
            tok("i", "PRP", "nsubj"),
            tok("ai", "VBP", "aux"),
            tok("n't", "RB", "neg"),
            tok(" ", "_SP", ""),
        ];
        let p = parse_pattern(&json!([{"LOWER": "i", "DEP": "nsubj"}]))?;
        assert_eq!(find(&p, &doc)?, [(0, 1)]);
        let p = parse_pattern(&json!([
            {"TAG": {"IN": ["VBP", "VBZ"]}, "LOWER": "ai"},
            {"LOWER": {"REGEX": "^n'?t$"}}
        ]))?;
        assert_eq!(find(&p, &doc)?, [(1, 3)]);
        let p = parse_pattern(&json!([{"DEP": {"NOT_IN": [""]}, "IS_SPACE": false}]))?;
        assert_eq!(find(&p, &doc)?, [(0, 1), (1, 2), (2, 3)]);
        let p = parse_pattern(&json!([{"IS_SPACE": true}]))?;
        assert_eq!(find(&p, &doc)?, [(3, 4)]);
        Ok(())
    }

    #[test]
    fn unsupported_patterns_are_refused() {
        for p in [
            json!([{"LOWER": "a", "OP": "+"}]),
            json!([{"POS": "NOUN"}]),
            json!([{"LOWER": {"FUZZY": "a"}}]),
            json!([{"IS_SPACE": "yes"}]),
            json!([{"TAG": true}]),
            json!([]),
        ] {
            assert!(parse_pattern(&p).is_err(), "{p}");
        }
    }
}
