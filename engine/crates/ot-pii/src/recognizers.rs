//! The recognizers v0.7.0's analyzer runs for the entities the app keeps (`_ENTITY_MAP` in
//! `v0.6.1:backend/app/services/redaction/detectors/pii_presidio.py`), in registry order.
//!
//! Their patterns, scores, context words and flags are data, `data/presidio.json`, recorded
//! from the app's own `_build_analyzer(use_gliner=False)` by `scripts/bench/pii_oracle/gen_data.py`
//! (Presidio is MIT-licensed; see NOTICE). What each recognizer does with a match (Luhn, IBAN,
//! SSN and IP rules, the email suffix check, phone matching) is code, chosen by name.

use std::sync::Arc;

use fancy_regex::Regex;
use serde::Deserialize;

use crate::context::{Enhancer, NlpArtifacts};
use crate::dedup::remove_duplicates;
use crate::email::Suffixes;
use crate::offsets::Offsets;
use crate::phone::Phone;
use crate::pyregex::{Dialect, Flags, Syntax};
use crate::unicode::{Unicode, in_ranges};
use crate::validators::{self, Iban};
use crate::{Error, RecognizerResult};

const PRESIDIO_JSON: &str = include_str!("../data/presidio.json");

#[derive(Deserialize)]
struct RawRecognizer {
    name: String,
    entities: Vec<String>,
    context: Vec<String>,
    flags: Option<i64>,
    patterns: Option<Vec<(String, String, f64)>>,
    regions: Option<Vec<String>>,
    leniency: Option<i64>,
    score: Option<f64>,
}

#[derive(Deserialize)]
struct RawEnhancer {
    context_similarity_factor: f64,
    min_score_with_context_similarity: f64,
    context_prefix_count: usize,
    context_suffix_count: usize,
    context_matching_mode: String,
}

#[derive(Deserialize)]
struct Raw {
    recognizers: Vec<RawRecognizer>,
    enhancer: RawEnhancer,
    default_score_threshold: f64,
    iban_regex_per_country: std::collections::BTreeMap<String, String>,
}

/// What a recognizer does with its regex matches.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Kind {
    CreditCard,
    Bank,
    Ssn,
    Email,
    Iban,
    Ip,
    Phone,
    /// The app's own `PatternRecognizer` for `US_SSN`: patterns only.
    Plain,
}

fn kind_of(name: &str) -> Result<Kind, Error> {
    Ok(match name {
        "CreditCardRecognizer" => Kind::CreditCard,
        "UsBankRecognizer" => Kind::Bank,
        "UsSsnRecognizer" => Kind::Ssn,
        "EmailRecognizer" => Kind::Email,
        "IbanRecognizer" => Kind::Iban,
        "IpRecognizer" => Kind::Ip,
        "PhoneRecognizer" => Kind::Phone,
        "PatternRecognizer" => Kind::Plain,
        other => {
            return Err(Error::Data {
                file: "presidio.json",
                detail: format!("recognizer {other} is not ported"),
            });
        }
    })
}

/// A Presidio pattern compiled twice: with the `regex` module's exact `\w`, `\d` and `\b`,
/// and with Rust's own (fast, and identical on a text `Unicode::native_safe` accepts).
#[derive(Debug)]
struct Pattern {
    name: String,
    exact: Regex,
    native: Regex,
    score: f64,
}

impl Pattern {
    fn regex(&self, native: bool) -> &Regex {
        if native { &self.native } else { &self.exact }
    }
}

/// One recognizer.
#[derive(Debug)]
pub(crate) struct Recognizer {
    pub name: String,
    pub entity: String,
    pub context: Vec<String>,
    kind: Kind,
    patterns: Vec<Pattern>,
    regions: Vec<String>,
    score: f64,
}

/// Every ported recognizer, the enhancer and the shared tables.
#[derive(Debug)]
pub(crate) struct Recognizers {
    unicode: Arc<Unicode>,
    pub list: Vec<Recognizer>,
    pub enhancer: Enhancer,
    pub default_score_threshold: f64,
    iban: Iban,
    suffixes: Suffixes,
    phone: Phone,
}

fn data_error(detail: String) -> Error {
    Error::Data {
        file: "presidio.json",
        detail,
    }
}

impl Recognizers {
    pub(crate) fn load(unicode: Arc<Unicode>) -> Result<Self, Error> {
        let raw: Raw =
            serde_json::from_str(PRESIDIO_JSON).map_err(|e| data_error(e.to_string()))?;
        let syntax = Syntax { unicode: &unicode };
        let mut list = Vec::new();
        for r in raw.recognizers {
            let kind = kind_of(&r.name)?;
            let entity = r
                .entities
                .first()
                .cloned()
                .ok_or_else(|| data_error(format!("{} has no entity", r.name)))?;
            let flags = Flags::from_bits(r.flags.unwrap_or(0));
            let patterns = r
                .patterns
                .unwrap_or_default()
                .into_iter()
                .map(|(name, source, score)| {
                    Ok(Pattern {
                        name,
                        exact: syntax.compile(&source, Dialect::Mrab, flags)?,
                        native: syntax.compile(&source, Dialect::Mrab, flags.native())?,
                        score,
                    })
                })
                .collect::<Result<Vec<_>, Error>>()?;
            if kind == Kind::Phone && r.leniency != Some(1) {
                return Err(data_error(
                    "PhoneRecognizer leniency is not 1 (VALID)".to_owned(),
                ));
            }
            list.push(Recognizer {
                name: r.name,
                entity,
                context: r.context,
                kind,
                patterns,
                regions: r.regions.unwrap_or_default(),
                score: r.score.unwrap_or(0.0),
            });
        }
        let e = raw.enhancer;
        if e.context_matching_mode != "substring" {
            return Err(data_error(format!(
                "context matching mode {}",
                e.context_matching_mode
            )));
        }
        let enhancer = Enhancer {
            similarity_factor: e.context_similarity_factor,
            min_score_with_context: e.min_score_with_context_similarity,
            prefix_count: e.context_prefix_count,
            suffix_count: e.context_suffix_count,
        };
        let per_country: Vec<(String, String)> = raw.iban_regex_per_country.into_iter().collect();
        let iban = Iban::new(&syntax, &per_country)?;
        let suffixes = Suffixes::load(&unicode);
        let phone = Phone::new(Arc::clone(&unicode))?;
        Ok(Self {
            unicode,
            list,
            enhancer,
            default_score_threshold: raw.default_score_threshold,
            iban,
            suffixes,
            phone,
        })
    }

    /// `recognizer.analyze(text, entities, nlp_artifacts)` for the recognizer at `index`.
    pub(crate) fn analyze(
        &self,
        rec: &Recognizer,
        text: &str,
        offsets: &Offsets,
    ) -> Result<Vec<RecognizerResult>, Error> {
        if !self.may_match(rec.kind, text) {
            return Ok(Vec::new());
        }
        let native = self.unicode.native_safe(text);
        match rec.kind {
            Kind::Phone => self.analyze_phone(rec, text, offsets),
            Kind::Iban => self.analyze_iban(rec, text, offsets, native),
            _ => self.analyze_patterns(rec, text, offsets, native),
        }
    }

    /// A necessary condition for any of the recognizer's patterns to match: the characters
    /// every match must contain (the fewest digits a pattern needs, its literal `@`, `.` or `:`).
    /// Most transcript chunks hold none, and skipping them changes no result.
    fn may_match(&self, kind: Kind, text: &str) -> bool {
        let ascii_digits = || text.bytes().filter(u8::is_ascii_digit).count();
        let digits = |table: &[(u32, u32)]| text.chars().filter(|&c| in_ranges(table, c)).count();
        match kind {
            // `(4\d{3})...[- ]?(\d{3,4})[- ]?(\d{3,4})[- ]?(\d{3,5})`: 13 `\d` at least.
            Kind::CreditCard => digits(&self.unicode.mrab_digit) >= 13,
            // `\d{3}-\d{2}-\d{4}` and `\d{3} \d{2} \d{4}`.
            Kind::Plain => digits(&self.unicode.mrab_digit) >= 9,
            Kind::Bank => ascii_digits() >= 8,
            Kind::Ssn => ascii_digits() >= 9,
            Kind::Email => text.contains('@'),
            Kind::Iban => ascii_digits() >= 2,
            Kind::Ip => text.contains(['.', ':']),
            // `_PATTERN` needs one `re` digit.
            Kind::Phone => digits(&self.unicode.re_digit) >= 1,
        }
    }

    fn result(
        rec: &Recognizer,
        offsets: &Offsets,
        start: usize,
        end: usize,
        score: f64,
    ) -> RecognizerResult {
        RecognizerResult {
            entity_type: rec.entity.clone(),
            start: offsets.cp(start),
            end: offsets.cp(end),
            score,
            recognizer: rec.name.clone(),
        }
    }

    /// `PatternRecognizer.__analyze_patterns`.
    fn analyze_patterns(
        &self,
        rec: &Recognizer,
        text: &str,
        offsets: &Offsets,
        native: bool,
    ) -> Result<Vec<RecognizerResult>, Error> {
        let mut out = Vec::new();
        for p in rec
            .patterns
            .iter()
            .filter(|p| ip_pattern_may_match(&p.name, text))
        {
            for m in p.regex(native).find_iter(text) {
                let m = m.map_err(|e| Error::Match(e.to_string()))?;
                let matched = m.as_str();
                if matched.is_empty() {
                    continue;
                }
                let mut score = p.score;
                let validation = match rec.kind {
                    Kind::CreditCard => Some(validators::luhn(&self.unicode, matched)?),
                    Kind::Email => Some(self.suffixes.has_fqdn(&self.unicode, matched)),
                    _ => None,
                };
                if let Some(valid) = validation {
                    score = if valid { 1.0 } else { 0.0 };
                }
                let invalid = match rec.kind {
                    Kind::Ssn => validators::ssn_invalid(matched),
                    Kind::Ip => !validators::is_ip_interface(matched),
                    _ => false,
                };
                if invalid {
                    score = 0.0;
                }
                if score > 0.0 {
                    out.push(Self::result(rec, offsets, m.start(), m.end(), score));
                }
            }
        }
        Ok(remove_duplicates(out))
    }

    /// `IbanRecognizer.__analyze_patterns`: the whole match, then without its trailing groups.
    fn analyze_iban(
        &self,
        rec: &Recognizer,
        text: &str,
        offsets: &Offsets,
        native: bool,
    ) -> Result<Vec<RecognizerResult>, Error> {
        let mut out = Vec::new();
        for p in &rec.patterns {
            for caps in p.regex(native).captures_iter(text) {
                let caps = caps.map_err(|e| Error::Match(e.to_string()))?;
                let Some(whole) = caps.get(0) else {
                    continue;
                };
                for group in (1..caps.len()).rev() {
                    let end = caps
                        .get(group)
                        .map(|g| g.end())
                        .filter(|&e| e > 0)
                        .unwrap_or(whole.end());
                    let current = text.get(whole.start()..end).unwrap_or_default();
                    if current.is_empty() {
                        continue;
                    }
                    let score = match self.iban.validate(current)? {
                        Some(true) => 1.0,
                        Some(false) => 0.0,
                        None => p.score,
                    };
                    if score > 0.0 {
                        out.push(Self::result(rec, offsets, whole.start(), end, score));
                        break;
                    }
                }
            }
        }
        Ok(out)
    }

    /// `PhoneRecognizer.analyze`.
    fn analyze_phone(
        &self,
        rec: &Recognizer,
        text: &str,
        offsets: &Offsets,
    ) -> Result<Vec<RecognizerResult>, Error> {
        let mut out = Vec::new();
        for region in &rec.regions {
            for (start, end) in self.phone.matches(text, region)? {
                out.push(Self::result(rec, offsets, start, end, rec.score));
            }
        }
        Ok(remove_duplicates(out))
    }

    /// The context enhancer over every result, each with its own recognizer's words: the
    /// pattern recognizer at that index, or none (spaCy's and GLiNER's results, whose
    /// recognizers have no context words).
    pub(crate) fn enhance(
        &self,
        nlp: &NlpArtifacts,
        results: Vec<(Option<usize>, RecognizerResult)>,
    ) -> Result<Vec<RecognizerResult>, Error> {
        results
            .into_iter()
            .map(|(i, mut r)| {
                let context: Vec<&str> = i
                    .and_then(|i| self.list.get(i))
                    .map(|rec| rec.context.iter().map(String::as_str).collect())
                    .unwrap_or_default();
                r.score = self.enhancer.enhance(nlp, r.start, r.score, &context)?;
                Ok(r)
            })
            .collect()
    }
}

/// The IP patterns' own necessary conditions (`IpRecognizer.PATTERNS`); `true` for any other
/// pattern. Transcripts are full of `.` and almost never hold a `:` or a dotted quad.
fn ip_pattern_may_match(name: &str, text: &str) -> bool {
    let dotted_quad = || {
        text.bytes().filter(|&b| b == b'.').count() >= 3
            && text.bytes().filter(u8::is_ascii_digit).count() >= 4
    };
    match name {
        "IPv4_mapped" | "IPv6_unspecified" => text.contains("::"),
        "IPv4_embedded" => text.contains(':') && dotted_quad(),
        "IPv4" => dotted_quad(),
        "IPv6" => text.contains(':'),
        _ => true,
    }
}

#[cfg(test)]
mod tests {
    use serde_json::Value;

    use super::*;

    /// The single-function vectors of `dump_patterns.py`: each validator against the Python
    /// function it ports, on the PII-ADV candidate lists.
    #[derive(Deserialize)]
    struct Vectors {
        luhn: Vec<(String, Value)>,
        iban: Vec<(String, Option<bool>)>,
        ssn_invalid: Vec<(String, bool)>,
        ip_interface: Vec<(String, bool)>,
        email: Vec<(String, bool)>,
    }

    #[test]
    fn validators_agree_with_their_python_functions() -> Result<(), Box<dyn std::error::Error>> {
        let v: Vectors = serde_json::from_str(include_str!("../tests/fixtures/validators.json"))?;
        let r = Recognizers::load(Arc::new(Unicode::load()?))?;
        for (value, want) in &v.luhn {
            let got = match validators::luhn(&r.unicode, value) {
                Ok(b) => Value::Bool(b),
                Err(_) => Value::String("ValueError".to_owned()),
            };
            assert_eq!(&got, want, "luhn {value:?}");
        }
        for (value, want) in &v.iban {
            assert_eq!(&r.iban.validate(value)?, want, "iban {value:?}");
        }
        for (value, want) in &v.ssn_invalid {
            assert_eq!(validators::ssn_invalid(value), *want, "ssn {value:?}");
        }
        for (value, want) in &v.ip_interface {
            assert_eq!(validators::is_ip_interface(value), *want, "ip {value:?}");
        }
        for (value, want) in &v.email {
            assert_eq!(
                r.suffixes.has_fqdn(&r.unicode, value),
                *want,
                "email {value:?}"
            );
        }
        Ok(())
    }

    #[test]
    fn registry_order_and_names_are_presidios() -> Result<(), Error> {
        let r = Recognizers::load(Arc::new(Unicode::load()?))?;
        let names: Vec<&str> = r.list.iter().map(|x| x.name.as_str()).collect();
        assert_eq!(
            names,
            [
                "CreditCardRecognizer",
                "UsBankRecognizer",
                "UsSsnRecognizer",
                "EmailRecognizer",
                "IbanRecognizer",
                "IpRecognizer",
                "PhoneRecognizer",
                "PatternRecognizer",
            ]
        );
        Ok(())
    }
}
