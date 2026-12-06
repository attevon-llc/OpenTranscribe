//! Presidio's `PhoneRecognizer`: python-phonenumbers' `PhoneNumberMatcher` at leniency VALID
//! over each supported region.
//!
//! Ported rather than taken from the `phonenumber` crate: that crate has no matcher, carries
//! libphonenumber metadata 9.0.33 where the app runs 9.0.43, and its parser is a separate
//! implementation whose edge cases are not phonenumbers'. Exact parity needs the matcher, the
//! parser and the validity checks of phonenumbers itself, over its own metadata
//! (`data/phone_metadata.json`), so those are ported here.

mod matcher;
mod metadata;
mod parse;

use std::sync::Arc;

use fancy_regex::{Match, Regex};

use crate::Error;
use crate::pyregex::{Dialect, Flags, Syntax};
use crate::unicode::Unicode;

pub(crate) use metadata::Metadata;

/// `pattern.search(text, pos)`.
pub(crate) fn py_find<'t>(
    re: &Regex,
    text: &'t str,
    pos: usize,
) -> Result<Option<Match<'t>>, Error> {
    re.find_from_pos(text, pos)
        .map_err(|e| Error::Match(e.to_string()))
}

/// The module-level patterns, compiled.
#[derive(Debug)]
struct Compiled {
    pattern: Regex,
    matching_brackets_full: Regex,
    pub_pages: Regex,
    slash_separated_dates: Regex,
    time_stamps: Regex,
    time_stamps_suffix_prefix: Regex,
    lead_prefix: Regex,
    second_number_start: Regex,
    unwanted_end_char: Regex,
    valid_start_char: Regex,
    plus_chars_prefix: Regex,
    capturing_digit: Regex,
    extn: Regex,
    valid_phone_number_full: Regex,
    valid_alpha_phone_full: Regex,
    inner_matches: Vec<Regex>,
}

/// phonenumbers, as far as the recognizer reaches into it.
#[derive(Debug)]
pub(crate) struct Phone {
    unicode: Arc<Unicode>,
    meta: Metadata,
    re: Compiled,
}

impl Phone {
    pub(crate) fn new(unicode: Arc<Unicode>) -> Result<Self, Error> {
        let meta = Metadata::load()?;
        let syntax = Syntax { unicode: &unicode };
        let p = &meta.patterns;
        let search = |(s, f): &(String, i64)| syntax.compile(s, Dialect::Re, Flags::from_bits(*f));
        let prefix =
            |(s, f): &(String, i64)| syntax.compile_prefix(s, Dialect::Re, Flags::from_bits(*f));
        let full =
            |(s, f): &(String, i64)| syntax.compile_full(s, Dialect::Re, Flags::from_bits(*f));
        let re = Compiled {
            pattern: search(&p.pattern)?,
            matching_brackets_full: full(&p.matching_brackets)?,
            pub_pages: search(&p.pub_pages)?,
            slash_separated_dates: search(&p.slash_separated_dates)?,
            time_stamps: search(&p.time_stamps)?,
            time_stamps_suffix_prefix: prefix(&p.time_stamps_suffix)?,
            lead_prefix: prefix(&p.lead_pattern)?,
            second_number_start: search(&p.second_number_start_pattern)?,
            unwanted_end_char: search(&p.unwanted_end_char_pattern)?,
            valid_start_char: search(&p.valid_start_char_pattern)?,
            plus_chars_prefix: prefix(&p.plus_chars_pattern)?,
            capturing_digit: search(&p.capturing_digit_pattern)?,
            extn: search(&p.extn_pattern)?,
            valid_phone_number_full: full(&p.valid_phone_number_pattern)?,
            valid_alpha_phone_full: full(&p.valid_alpha_phone_pattern)?,
            inner_matches: p
                .inner_matches
                .iter()
                .map(search)
                .collect::<Result<_, _>>()?,
        };
        Ok(Self { unicode, meta, re })
    }

    fn syntax(&self) -> Syntax<'_> {
        Syntax {
            unicode: &self.unicode,
        }
    }

    /// The byte spans `PhoneNumberMatcher(text, region, leniency=1)` yields, in order.
    pub(crate) fn matches(&self, text: &str, region: &str) -> Result<Vec<(usize, usize)>, Error> {
        matcher::Run::new(self, text, region).all()
    }

    /// Compile every metadata pattern (a test: the app compiles them lazily too).
    #[cfg(test)]
    pub(crate) fn compile_all(&self) -> Result<usize, Error> {
        let syntax = self.syntax();
        let all = self.meta.all_patterns();
        for p in &all {
            p.get(&syntax)?;
        }
        Ok(all.len())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_metadata_pattern_compiles() -> Result<(), Error> {
        let phone = Phone::new(Arc::new(Unicode::load()?))?;
        assert!(phone.compile_all()? > 3000);
        Ok(())
    }

    #[test]
    fn finds_phone_numbers_like_phonenumbers() -> Result<(), Error> {
        let phone = Phone::new(Arc::new(Unicode::load()?))?;
        let text = "Call me at +1 425 882-8080 for details, or (650) 253-0000.";
        assert_eq!(phone.matches(text, "US")?, vec![(11, 26), (43, 57)]);
        assert_eq!(
            phone.matches("my number is 212-555-5555", "US")?,
            vec![(13, 25)]
        );
        assert!(
            phone
                .matches("dated 3/10/2011 at 2012-01-02 08:00", "US")?
                .is_empty()
        );
        Ok(())
    }
}

#[cfg(test)]
mod vectors {
    use std::collections::BTreeMap;

    use serde::Deserialize;

    use super::*;
    use crate::offsets::Offsets;

    #[derive(Deserialize)]
    struct Case {
        text: String,
        matches: BTreeMap<String, Vec<(usize, usize)>>,
    }

    /// `PhoneNumberMatcher(text, region, leniency=1)` per region on the PII-ADV phone texts.
    #[test]
    fn matcher_agrees_with_phonenumbers_per_region() -> Result<(), Box<dyn std::error::Error>> {
        let cases: Vec<Case> =
            serde_json::from_str(include_str!("../../tests/fixtures/phone.json"))?;
        let phone = Phone::new(Arc::new(Unicode::load()?))?;
        let mut failures = Vec::new();
        for case in &cases {
            let offsets = Offsets::new(&case.text);
            for (region, want) in &case.matches {
                let got: Vec<(usize, usize)> = phone
                    .matches(&case.text, region)?
                    .into_iter()
                    .map(|(s, e)| (offsets.cp(s), offsets.cp(e)))
                    .collect();
                if &got != want {
                    failures.push(format!(
                        "{region} {:?}: want {want:?} got {got:?}",
                        case.text
                    ));
                }
            }
        }
        assert!(
            failures.is_empty(),
            "{} differ:\n{}",
            failures.len(),
            failures.join("\n")
        );
        Ok(())
    }
}
