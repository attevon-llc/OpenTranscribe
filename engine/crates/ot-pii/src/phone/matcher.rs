//! `PhoneNumberMatcher` at `Leniency.VALID` (phonenumbers `phonenumbermatcher.py`).
//!
//! Offsets are byte offsets into the searched text; Python's are code points, and every place
//! Python adds a length or steps by one, this steps by the same characters.

use super::parse::{ParseError, PhoneNumber, Source};
use super::{Phone, py_find};
use crate::Error;

/// `PhoneNumberMatcher(text, region, leniency=VALID, max_tries=65535)`.
pub(crate) struct Run<'p, 't> {
    phone: &'p Phone,
    text: &'t str,
    region: &'t str,
    max_tries: u32,
}

/// `MatchType`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum MatchType {
    NotANumber,
    NoMatch,
    ShortNsnMatch,
    NsnMatch,
    ExactMatch,
}

/// The byte length of the character at `at`, or 1 past the end (Python's `pos + 1`).
fn step(s: &str, at: usize) -> usize {
    s.get(at..)
        .and_then(|r| r.chars().next())
        .map_or(1, char::len_utf8)
}

impl<'p, 't> Run<'p, 't> {
    pub(crate) fn new(phone: &'p Phone, text: &'t str, region: &'t str) -> Self {
        Self {
            phone,
            text,
            region,
            max_tries: 65535,
        }
    }

    /// Iterate `has_next` / `next` to the end.
    pub(crate) fn all(mut self) -> Result<Vec<(usize, usize)>, Error> {
        let mut out = Vec::new();
        let mut index = 0;
        while let Some((start, end)) = self.find(index)? {
            out.push((start, end));
            index = end;
        }
        Ok(out)
    }

    /// `_find`.
    fn find(&mut self, mut index: usize) -> Result<Option<(usize, usize)>, Error> {
        let re = &self.phone.re;
        let mut m = py_find(&re.pattern, self.text, index)?;
        while self.max_tries > 0 {
            let Some(found) = m else {
                break;
            };
            let start = found.start();
            let mut candidate = found.as_str();
            if let Some(cut) = py_find(&re.second_number_start, candidate, 0)? {
                candidate = candidate.get(..cut.start()).unwrap_or_default();
            }
            if !candidate.is_empty() {
                if let Some(hit) = self.extract_match(candidate, start)? {
                    return Ok(Some(hit));
                }
                self.max_tries -= 1;
            }
            index = start + candidate.len();
            m = py_find(&re.pattern, self.text, index)?;
        }
        Ok(None)
    }

    /// `_extract_match`.
    fn extract_match(
        &mut self,
        candidate: &str,
        offset: usize,
    ) -> Result<Option<(usize, usize)>, Error> {
        let re = &self.phone.re;
        if py_find(&re.slash_separated_dates, candidate, 0)?.is_some() {
            return Ok(None);
        }
        if py_find(&re.time_stamps, candidate, 0)?.is_some() {
            let following = self
                .text
                .get(offset + candidate.len()..)
                .unwrap_or_default();
            if py_find(&re.time_stamps_suffix_prefix, following, 0)?.is_some() {
                return Ok(None);
            }
        }
        if let Some(hit) = self.parse_and_verify(candidate, offset)? {
            return Ok(Some(hit));
        }
        self.extract_inner_match(candidate, offset)
    }

    /// `_trim_after_first_match(_UNWANTED_END_CHAR_PATTERN, s)`.
    fn trim_unwanted_end<'s>(&self, s: &'s str) -> Result<&'s str, Error> {
        Ok(match py_find(&self.phone.re.unwanted_end_char, s, 0)? {
            Some(m) => s.get(..m.start()).unwrap_or_default(),
            None => s,
        })
    }

    /// `_extract_inner_match`.
    fn extract_inner_match(
        &mut self,
        candidate: &str,
        offset: usize,
    ) -> Result<Option<(usize, usize)>, Error> {
        let phone = self.phone;
        for inner in &phone.re.inner_matches {
            let mut caps = inner
                .captures_from_pos(candidate, 0)
                .map_err(|e| Error::Match(e.to_string()))?;
            let mut first = true;
            while self.max_tries > 0 {
                let Some(c) = caps else {
                    break;
                };
                let whole_start = c.get(0).map_or(0, |g| g.start());
                if first {
                    let head = candidate.get(..whole_start).unwrap_or_default();
                    let group = self.trim_unwanted_end(head)?;
                    if let Some(hit) = self.parse_and_verify(group, offset)? {
                        return Ok(Some(hit));
                    }
                    self.max_tries -= 1;
                    first = false;
                }
                if let Some(g1) = c.get(1) {
                    let group = self.trim_unwanted_end(g1.as_str())?;
                    if let Some(hit) = self.parse_and_verify(group, offset + g1.start())? {
                        return Ok(Some(hit));
                    }
                }
                self.max_tries -= 1;
                let next = whole_start + step(candidate, whole_start);
                caps = if next > candidate.len() {
                    None
                } else {
                    inner
                        .captures_from_pos(candidate, next)
                        .map_err(|e| Error::Match(e.to_string()))?
                };
            }
        }
        Ok(None)
    }

    /// `_parse_and_verify` at leniency VALID.
    fn parse_and_verify(
        &self,
        candidate: &str,
        offset: usize,
    ) -> Result<Option<(usize, usize)>, Error> {
        let phone = self.phone;
        let re = &phone.re;
        let brackets_ok = re
            .matching_brackets_full
            .is_match(candidate)
            .map_err(|e| Error::Match(e.to_string()))?;
        if !brackets_ok || py_find(&re.pub_pages, candidate, 0)?.is_some() {
            return Ok(None);
        }
        let bad =
            |c: char| phone.unicode.is_invalid_punctuation(c) || phone.unicode.is_latin_letter(c);
        if offset > 0 && py_find(&re.lead_prefix, candidate, 0)?.is_none() {
            let previous = self.text.get(..offset).and_then(|s| s.chars().next_back());
            if previous.is_some_and(bad) {
                return Ok(None);
            }
        }
        let after = offset + candidate.len();
        if let Some(next) = self.text.get(after..).and_then(|s| s.chars().next())
            && bad(next)
        {
            return Ok(None);
        }
        let num = match phone.parse(candidate, Some(self.region), true, true)? {
            Ok(num) => num,
            Err(_) => return Ok(None),
        };
        if !phone.is_valid_number(&num)?
            || !self.contains_only_valid_x_chars(&num, candidate)?
            || !self.national_prefix_present_if_required(&num)?
        {
            return Ok(None);
        }
        Ok(Some((offset, after)))
    }

    /// `_contains_only_valid_x_chars`.
    fn contains_only_valid_x_chars(
        &self,
        num: &PhoneNumber,
        candidate: &str,
    ) -> Result<bool, Error> {
        let chars: Vec<(usize, char)> = candidate.char_indices().collect();
        let mut ii = 0;
        while ii + 1 < chars.len() {
            let Some(&(_, c)) = chars.get(ii) else {
                break;
            };
            if matches!(c, 'x' | 'X') {
                let next = chars.get(ii + 1).map(|&(_, n)| n);
                if matches!(next, Some('x' | 'X')) {
                    ii += 1;
                    let at = chars.get(ii).map_or(candidate.len(), |&(b, _)| b);
                    let rest = candidate.get(at..).unwrap_or_default();
                    if self.is_number_match(num, rest)? != MatchType::NsnMatch {
                        return Ok(false);
                    }
                } else {
                    let at = chars.get(ii).map_or(candidate.len(), |&(b, _)| b);
                    let rest = candidate.get(at..).unwrap_or_default();
                    let digits = self.phone.normalize_digits_only(rest, false);
                    if Some(digits) != num.extension {
                        return Ok(false);
                    }
                }
            }
            ii += 1;
        }
        Ok(true)
    }

    /// `_is_national_prefix_present_if_required`.
    fn national_prefix_present_if_required(&self, num: &PhoneNumber) -> Result<bool, Error> {
        if num.country_code_source != Source::DefaultCountry {
            return Ok(true);
        }
        let Some(m) = self
            .phone
            .main_region_metadata(num.country_code.unwrap_or(0))
        else {
            return Ok(true);
        };
        let nsn = Phone::nsn(num);
        let syntax = self.phone.syntax();
        let mut rule = None;
        for f in &m.number_format {
            if let Some(ld) = f.leading_digits_pattern.last()
                && py_find(ld.get(&syntax)?, &nsn, 0)?.is_none()
            {
                continue;
            }
            if f.pattern.is_match(&syntax, &nsn)? {
                rule = Some(f);
                break;
            }
        }
        let Some(f) = rule else {
            return Ok(true);
        };
        let Some(npfr) = f
            .national_prefix_formatting_rule
            .as_deref()
            .filter(|r| !r.is_empty())
        else {
            return Ok(true);
        };
        if f.national_prefix_optional_when_formatting
            || matches!(npfr, r"\1" | r"(\1" | r"\1)" | r"(\1)")
        {
            return Ok(true);
        }
        let raw = self
            .phone
            .normalize_digits_only(num.raw_input.as_deref().unwrap_or_default(), false);
        Ok(self.phone.strip_national_prefix(&raw, m)?.2)
    }

    /// `is_number_match(numobj, string)` (`_is_number_match_OS`).
    fn is_number_match(&self, num: &PhoneNumber, number: &str) -> Result<MatchType, Error> {
        match self
            .phone
            .parse(number, Some(super::metadata::UNKNOWN_REGION), false, true)?
        {
            Ok(other) => return Ok(number_match(num, &other)),
            Err(ParseError::Other) => return Ok(MatchType::NotANumber),
            Err(ParseError::InvalidCountryCode) => {}
        }
        let region = self
            .phone
            .meta
            .region_for_country_code(num.country_code.unwrap_or(0));
        if region != super::metadata::UNKNOWN_REGION {
            return Ok(match self.phone.parse(number, Some(region), false, true)? {
                Ok(other) => match number_match(num, &other) {
                    MatchType::ExactMatch => MatchType::NsnMatch,
                    m => m,
                },
                Err(_) => MatchType::NotANumber,
            });
        }
        Ok(match self.phone.parse(number, None, false, false)? {
            Ok(other) => number_match(num, &other),
            Err(_) => MatchType::NotANumber,
        })
    }
}

/// `_copy_core_fields_only`.
fn core(n: &PhoneNumber) -> PhoneNumber {
    let italian = n.italian_leading_zero == Some(true);
    PhoneNumber {
        country_code: n.country_code,
        national_number: n.national_number,
        extension: n.extension.clone().filter(|e| !e.is_empty()),
        italian_leading_zero: italian.then_some(true),
        number_of_leading_zeros: if italian {
            Some(n.number_of_leading_zeros.unwrap_or(1))
        } else {
            None
        },
        ..PhoneNumber::default()
    }
}

/// `PhoneNumber.__eq__` (`italian_leading_zero` compared as `bool`).
fn same(a: &PhoneNumber, b: &PhoneNumber) -> bool {
    a.country_code == b.country_code
        && a.national_number == b.national_number
        && a.extension == b.extension
        && a.italian_leading_zero.unwrap_or(false) == b.italian_leading_zero.unwrap_or(false)
        && a.number_of_leading_zeros == b.number_of_leading_zeros
        && a.raw_input == b.raw_input
        && a.country_code_source == b.country_code_source
        && a.preferred_domestic_carrier_code == b.preferred_domestic_carrier_code
}

/// `_is_number_match_OO`.
fn number_match(a: &PhoneNumber, b: &PhoneNumber) -> MatchType {
    let mut a = core(a);
    let b = core(b);
    if let (Some(x), Some(y)) = (&a.extension, &b.extension)
        && x != y
    {
        return MatchType::NoMatch;
    }
    let suffix = |a: &PhoneNumber, b: &PhoneNumber| {
        let x = a.national_number.map(|n| n.to_string()).unwrap_or_default();
        let y = b.national_number.map(|n| n.to_string()).unwrap_or_default();
        x.ends_with(&y) || y.ends_with(&x)
    };
    if a.country_code != Some(0) && b.country_code != Some(0) {
        if same(&a, &b) {
            return MatchType::ExactMatch;
        }
        if a.country_code == b.country_code && suffix(&a, &b) {
            return MatchType::ShortNsnMatch;
        }
        return MatchType::NoMatch;
    }
    a.country_code = b.country_code;
    if same(&a, &b) {
        return MatchType::NsnMatch;
    }
    if suffix(&a, &b) {
        return MatchType::ShortNsnMatch;
    }
    MatchType::NoMatch
}
