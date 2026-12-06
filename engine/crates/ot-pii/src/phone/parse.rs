//! `phonenumberutil.parse` and the validity checks the matcher's VALID leniency calls
//! (python-phonenumbers 9.0.43, a port of Google's libphonenumber).

use fancy_regex::Regex;

use super::metadata::{Desc, NON_GEO, Region, UNKNOWN_REGION};
use super::{Phone, py_find};
use crate::Error;
use crate::offsets::cp_len;

/// `CountryCodeSource`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Source {
    Unspecified,
    WithPlusSign,
    WithIdd,
    WithoutPlusSign,
    DefaultCountry,
}

/// `PhoneNumber`, with the fields `__eq__` compares.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct PhoneNumber {
    pub country_code: Option<u32>,
    pub national_number: Option<u64>,
    pub extension: Option<String>,
    pub italian_leading_zero: Option<bool>,
    pub number_of_leading_zeros: Option<u32>,
    pub raw_input: Option<String>,
    pub country_code_source: Source,
    pub preferred_domestic_carrier_code: Option<String>,
}

impl Default for PhoneNumber {
    fn default() -> Self {
        Self {
            country_code: None,
            national_number: None,
            extension: None,
            italian_leading_zero: None,
            number_of_leading_zeros: None,
            raw_input: None,
            country_code_source: Source::Unspecified,
            preferred_domestic_carrier_code: None,
        }
    }
}

/// `NumberParseException`, by the one distinction callers make.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum ParseError {
    InvalidCountryCode,
    Other,
}

/// What `parse` produced: a number, a `NumberParseException`, or another Python exception.
pub(crate) type Parsed = Result<Result<PhoneNumber, ParseError>, Error>;

/// `ValidationResult`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum ValidationResult {
    IsPossible,
    IsPossibleLocalOnly,
    TooShort,
    InvalidLength,
    TooLong,
}

/// `PhoneNumberType` (only whether it is `UNKNOWN` matters to the matcher).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum NumberType {
    Unknown,
    Known,
}

fn search_end(re: &Regex, text: &str) -> Result<Option<(usize, usize)>, Error> {
    Ok(py_find(re, text, 0)?.map(|m| (m.start(), m.end())))
}

impl Phone {
    /// `normalize_digits_only(number, keep_non_digits)`.
    pub(crate) fn normalize_digits_only(&self, number: &str, keep_non_digits: bool) -> String {
        let mut out = String::with_capacity(number.len());
        for c in number.chars() {
            match self.unicode.digit(c).and_then(|d| char::from_digit(d, 10)) {
                Some(d) => out.push(d),
                None if keep_non_digits => out.push(c),
                None => {}
            }
        }
        out
    }

    /// `_normalize`: keypad letters when there are three or more ASCII letters, else digits only.
    fn normalize(&self, number: &str) -> Result<String, Error> {
        let alpha = self
            .re
            .valid_alpha_phone_full
            .is_match(number)
            .map_err(|e| Error::Match(e.to_string()))?;
        if !alpha {
            return Ok(self.normalize_digits_only(number, false));
        }
        let mut out = String::with_capacity(number.len());
        for c in number.chars() {
            let mut upper = c.to_uppercase();
            let (Some(u), None) = (upper.next(), upper.next()) else {
                continue;
            };
            match u {
                '0'..='9' => out.push(u),
                'A'..='Z' => out.push(keypad(u)),
                _ => {}
            }
        }
        Ok(out)
    }

    /// `_extract_possible_number`.
    fn extract_possible_number<'t>(&self, number: &'t str) -> Result<&'t str, Error> {
        let Some((start, _)) = search_end(&self.re.valid_start_char, number)? else {
            return Ok("");
        };
        let mut n = number.get(start..).unwrap_or_default();
        if let Some((at, _)) = search_end(&self.re.unwanted_end_char, n)? {
            n = n.get(..at).unwrap_or_default();
        }
        if let Some((at, _)) = search_end(&self.re.second_number_start, n)? {
            n = n.get(..at).unwrap_or_default();
        }
        Ok(n)
    }

    /// `_is_viable_phone_number`.
    fn is_viable(&self, number: &str) -> Result<bool, Error> {
        if cp_len(number) < self.meta.min_length_for_nsn {
            return Ok(false);
        }
        self.re
            .valid_phone_number_full
            .is_match(number)
            .map_err(|e| Error::Match(e.to_string()))
    }

    /// `_maybe_strip_extension`: `(extension, number without it)`.
    fn strip_extension<'t>(&self, number: &'t str) -> Result<(String, &'t str), Error> {
        let caps = self
            .re
            .extn
            .captures(number)
            .map_err(|e| Error::Match(e.to_string()))?;
        if let Some(caps) = caps
            && let Some(whole) = caps.get(0)
        {
            let head = number.get(..whole.start()).unwrap_or_default();
            if self.is_viable(head)? {
                for i in 1..caps.len() {
                    if let Some(g) = caps.get(i) {
                        return Ok((g.as_str().to_owned(), head));
                    }
                }
            }
        }
        Ok((String::new(), number))
    }

    /// `_match_national_number(number, desc, False)`.
    fn matches_desc_pattern(&self, number: &str, desc: Option<&Desc>) -> Result<bool, Error> {
        match desc.and_then(|d| d.pattern.as_ref()) {
            Some(p) => p.is_match(&self.syntax(), number),
            None => Ok(false),
        }
    }

    /// `_is_number_matching_desc`.
    fn is_number_matching_desc(&self, number: &str, desc: Option<&Desc>) -> Result<bool, Error> {
        let Some(d) = desc else {
            return Ok(false);
        };
        let len = cp_len(number);
        if !d.possible_length.is_empty() && !d.possible_length.contains(&len) {
            return Ok(false);
        }
        self.matches_desc_pattern(number, Some(d))
    }

    /// `_number_type_helper`, collapsed to known / unknown.
    fn number_type(&self, number: &str, m: &Region) -> Result<NumberType, Error> {
        if !self.is_number_matching_desc(number, m.general_desc.as_ref())? {
            return Ok(NumberType::Unknown);
        }
        for d in [
            &m.premium_rate,
            &m.toll_free,
            &m.shared_cost,
            &m.voip,
            &m.personal_number,
            &m.pager,
            &m.uan,
            &m.voicemail,
            &m.fixed_line,
        ] {
            if self.is_number_matching_desc(number, d.as_ref())? {
                return Ok(NumberType::Known);
            }
        }
        if !m.same_mobile_and_fixed_line_pattern
            && self.is_number_matching_desc(number, m.mobile.as_ref())?
        {
            return Ok(NumberType::Known);
        }
        Ok(NumberType::Unknown)
    }

    /// `_test_number_length(number, metadata)` for the type `UNKNOWN` (the general description).
    fn test_length(&self, number: &str, m: &Region) -> Result<ValidationResult, Error> {
        let Some(general) = m.general_desc.as_ref() else {
            return Err(Error::Python {
                exception: "AttributeError",
                detail: "metadata without general_desc",
            });
        };
        let len = cp_len(number);
        if general.possible_length_local_only.contains(&len) {
            return Ok(ValidationResult::IsPossibleLocalOnly);
        }
        let Some(&min) = general.possible_length.first() else {
            return Err(Error::Python {
                exception: "IndexError",
                detail: "general_desc without possible lengths",
            });
        };
        let max = general.possible_length.last().copied().unwrap_or(min);
        Ok(if min == len {
            ValidationResult::IsPossible
        } else if min > len {
            ValidationResult::TooShort
        } else if max < len {
            ValidationResult::TooLong
        } else if general.possible_length.iter().skip(1).any(|&l| l == len) {
            ValidationResult::IsPossible
        } else {
            ValidationResult::InvalidLength
        })
    }

    /// `_maybe_strip_national_prefix_carrier_code`: `(carrier code, number, stripped)`.
    pub(crate) fn strip_national_prefix(
        &self,
        number: &str,
        m: &Region,
    ) -> Result<(Option<String>, String, bool), Error> {
        let unchanged = || (Some(String::new()), number.to_owned(), false);
        let Some(npp) = m.national_prefix_for_parsing.as_ref() else {
            return Ok(unchanged());
        };
        if number.is_empty() {
            return Ok(unchanged());
        }
        let syntax = self.syntax();
        let caps = npp
            .get(&syntax)?
            .captures(number)
            .map_err(|e| Error::Match(e.to_string()))?;
        let Some(caps) = caps else {
            return Ok(unchanged());
        };
        let end = caps.get(0).map_or(0, |g| g.end());
        let groups = caps.len() - 1;
        let general = m.general_desc.as_ref();
        let viable_original = self.matches_desc_pattern(number, general)?;
        let group = |i: usize| caps.get(i).map(|g| g.as_str().to_owned());
        let rule = m
            .national_prefix_transform_rule
            .as_deref()
            .filter(|r| !r.is_empty());
        let last_group_missing = groups == 0 || caps.get(groups).is_none();
        match rule {
            Some(rule) if !last_group_missing => {
                let transformed = format!(
                    "{}{}",
                    expand_template(rule, &caps)?,
                    number.get(end..).unwrap_or_default()
                );
                if viable_original && !self.matches_desc_pattern(&transformed, general)? {
                    return Ok((Some(String::new()), number.to_owned(), false));
                }
                let carrier = if groups > 1 {
                    group(1)
                } else {
                    Some(String::new())
                };
                Ok((carrier, transformed, true))
            }
            Some(_) if groups == 0 => Err(Error::Python {
                exception: "IndexError",
                detail: "national_prefix_for_parsing without groups and a transform rule",
            }),
            _ => {
                let rest = number.get(end..).unwrap_or_default();
                if viable_original && !self.matches_desc_pattern(rest, general)? {
                    return Ok(unchanged());
                }
                let carrier = if groups > 0 {
                    group(1)
                } else {
                    Some(String::new())
                };
                Ok((carrier, rest.to_owned(), true))
            }
        }
    }

    /// `_maybe_strip_i18n_prefix_and_normalize`.
    fn strip_i18n_prefix(
        &self,
        number: &str,
        idd: Option<&Region>,
    ) -> Result<(Source, String), Error> {
        if number.is_empty() {
            return Ok((Source::DefaultCountry, String::new()));
        }
        if let Some(m) = py_find(&self.re.plus_chars_prefix, number, 0)? {
            let rest = number.get(m.end()..).unwrap_or_default();
            return Ok((Source::WithPlusSign, self.normalize(rest)?));
        }
        let normalized = self.normalize(number)?;
        let idd = idd.and_then(|r| r.international_prefix.as_ref());
        // `possible_idd_prefix` defaults to the literal "NonMatch", which no normalized
        // number (digits only) can start with.
        let Some(idd) = idd else {
            return Ok((Source::DefaultCountry, normalized));
        };
        let syntax = self.syntax();
        let Some(m) = py_find(idd.get(&syntax)?, &normalized, 0)? else {
            return Ok((Source::DefaultCountry, normalized));
        };
        let rest = normalized.get(m.end()..).unwrap_or_default();
        if let Some(d) = py_find(&self.re.capturing_digit, rest, 0)?
            && self.normalize_digits_only(d.as_str(), false) == "0"
        {
            return Ok((Source::DefaultCountry, normalized));
        }
        Ok((Source::WithIdd, rest.to_owned()))
    }

    /// `_extract_country_code`.
    fn extract_country_code(&self, number: &str) -> (u32, String) {
        if number.is_empty() || number.starts_with('0') {
            return (0, number.to_owned());
        }
        let chars: Vec<char> = number.chars().collect();
        for ii in 1..=chars.len().min(3) {
            let head: String = chars.iter().take(ii).collect();
            if let Ok(cc) = head.parse::<u32>()
                && self.meta.regions_for(cc).is_some()
            {
                return (cc, chars.iter().skip(ii).collect());
            }
        }
        (0, number.to_owned())
    }

    /// `_maybe_extract_country_code`: the calling code and the rest, or a parse error.
    fn maybe_extract_country_code(
        &self,
        number: &str,
        m: Option<&Region>,
        keep_raw_input: bool,
        num: &mut PhoneNumber,
    ) -> Result<Result<(u32, String), ParseError>, Error> {
        if number.is_empty() {
            return Ok(Ok((0, String::new())));
        }
        let (source, full) = self.strip_i18n_prefix(number, m)?;
        if keep_raw_input {
            num.country_code_source = source;
        }
        if source != Source::DefaultCountry {
            if cp_len(&full) <= self.meta.min_length_for_nsn {
                return Ok(Err(ParseError::Other));
            }
            let (cc, rest) = self.extract_country_code(&full);
            if cc != 0 {
                num.country_code = Some(cc);
                return Ok(Ok((cc, rest)));
            }
            return Ok(Err(ParseError::InvalidCountryCode));
        }
        if let Some(m) = m {
            let dcc = m.country_code.to_string();
            if let Some(potential) = full.strip_prefix(&dcc) {
                let (_, potential, _) = self.strip_national_prefix(potential, m)?;
                let general = m.general_desc.as_ref();
                if (!self.matches_desc_pattern(&full, general)?
                    && self.matches_desc_pattern(&potential, general)?)
                    || self.test_length(&full, m)? == ValidationResult::TooLong
                {
                    if keep_raw_input {
                        num.country_code_source = Source::WithoutPlusSign;
                    }
                    num.country_code = Some(m.country_code);
                    return Ok(Ok((m.country_code, potential)));
                }
            }
        }
        num.country_code = Some(0);
        Ok(Ok((0, String::new())))
    }

    /// `parse(number, region, keep_raw_input, _check_region=check_region)`.
    pub(crate) fn parse(
        &self,
        number: &str,
        region: Option<&str>,
        keep_raw_input: bool,
        check_region: bool,
    ) -> Parsed {
        let mut num = PhoneNumber::default();
        if cp_len(number) > self.meta.max_input_string_length {
            return Ok(Err(ParseError::Other));
        }
        let national = self.build_national_number_for_parsing(number)?;
        if !self.is_viable(national)? {
            return Ok(Err(ParseError::Other));
        }
        if check_region
            && !self.meta.is_valid_region(region)
            && (national.is_empty() || py_find(&self.re.plus_chars_prefix, national, 0)?.is_none())
        {
            return Ok(Err(ParseError::InvalidCountryCode));
        }
        if keep_raw_input {
            num.raw_input = Some(number.to_owned());
        }
        let (extension, national) = self.strip_extension(national)?;
        if !extension.is_empty() {
            num.extension = Some(extension);
        }
        let mut meta = region.and_then(|r| self.meta.for_region(&r.to_uppercase()));
        let extracted =
            match self.maybe_extract_country_code(national, meta, keep_raw_input, &mut num)? {
                Ok(v) => v,
                Err(ParseError::InvalidCountryCode) => {
                    let Some(plus) = py_find(&self.re.plus_chars_prefix, national, 0)? else {
                        return Ok(Err(ParseError::InvalidCountryCode));
                    };
                    let rest = national.get(plus.end()..).unwrap_or_default();
                    match self.maybe_extract_country_code(rest, meta, keep_raw_input, &mut num)? {
                        Ok((0, _)) => return Ok(Err(ParseError::InvalidCountryCode)),
                        Ok(v) => v,
                        Err(e) => return Ok(Err(e)),
                    }
                }
                Err(e) => return Ok(Err(e)),
            };
        let (mut country_code, mut nnn) = extracted;
        if country_code != 0 {
            let number_region = self.meta.region_for_country_code(country_code);
            if Some(number_region) != region {
                meta = self
                    .meta
                    .for_region_or_calling_code(country_code, number_region);
            }
        } else {
            nnn.push_str(&self.normalize(national)?);
            if region.is_some() {
                let Some(m) = meta else {
                    return Err(Error::Python {
                        exception: "AttributeError",
                        detail: "parse() with a region that has no metadata",
                    });
                };
                country_code = m.country_code;
                num.country_code = Some(country_code);
            } else if keep_raw_input {
                num.country_code_source = Source::Unspecified;
            }
        }
        if cp_len(&nnn) < self.meta.min_length_for_nsn {
            return Ok(Err(ParseError::Other));
        }
        if let Some(m) = meta {
            let (carrier, potential, _) = self.strip_national_prefix(&nnn, m)?;
            let length = self.test_length(&potential, m)?;
            if !matches!(
                length,
                ValidationResult::TooShort
                    | ValidationResult::IsPossibleLocalOnly
                    | ValidationResult::InvalidLength
            ) {
                nnn = potential;
                if keep_raw_input && let Some(c) = carrier.filter(|c| !c.is_empty()) {
                    num.preferred_domestic_carrier_code = Some(c);
                }
            }
        }
        let len = cp_len(&nnn);
        if len < self.meta.min_length_for_nsn || len > self.meta.max_length_for_nsn {
            return Ok(Err(ParseError::Other));
        }
        if len > 1 && nnn.starts_with('0') {
            num.italian_leading_zero = Some(true);
            let zeros = nnn.chars().take(len - 1).take_while(|&c| c == '0').count();
            if zeros != 1 {
                num.number_of_leading_zeros = u32::try_from(zeros).ok();
            }
        }
        num.national_number = Some(nnn.parse::<u64>().map_err(|_| Error::Python {
            exception: "ValueError",
            detail: "to_long() of a non-numeric national number",
        })?);
        Ok(Ok(num))
    }

    /// `_build_national_number_for_parsing`. A matcher candidate can never hold
    /// `;phone-context=` (its alphabet has no `p`), so the RFC 3966 branch is refused, not ported.
    fn build_national_number_for_parsing<'t>(&self, number: &'t str) -> Result<&'t str, Error> {
        if number.contains(";phone-context=") {
            return Err(Error::Python {
                exception: "NotImplementedError",
                detail: "RFC 3966 phone-context is not ported",
            });
        }
        let n = self.extract_possible_number(number)?;
        match n.find(";isub=") {
            Some(at) if at > 0 => Ok(n.get(..at).unwrap_or_default()),
            _ => Ok(n),
        }
    }

    /// `national_significant_number`.
    pub(crate) fn nsn(num: &PhoneNumber) -> String {
        let mut out = String::new();
        if num.italian_leading_zero == Some(true) {
            let zeros = num.number_of_leading_zeros.unwrap_or(1);
            for _ in 0..zeros {
                out.push('0');
            }
        }
        if let Some(n) = num.national_number {
            out.push_str(&n.to_string());
        }
        out
    }

    /// `region_code_for_number`.
    fn region_code_for_number(&self, num: &PhoneNumber) -> Result<Option<String>, Error> {
        let Some(regions) = num.country_code.and_then(|cc| self.meta.regions_for(cc)) else {
            return Ok(None);
        };
        if let [only] = regions {
            return Ok(Some(only.clone()));
        }
        let nsn = Self::nsn(num);
        let syntax = self.syntax();
        for code in regions {
            let Some(m) = self.meta.for_region(&code.to_uppercase()) else {
                continue;
            };
            if let Some(ld) = m.leading_digits.as_ref() {
                if py_find(ld.get(&syntax)?, &nsn, 0)?.is_some() {
                    return Ok(Some(code.clone()));
                }
            } else if self.number_type(&nsn, m)? != NumberType::Unknown {
                return Ok(Some(code.clone()));
            }
        }
        Ok(None)
    }

    /// `is_valid_number`.
    pub(crate) fn is_valid_number(&self, num: &PhoneNumber) -> Result<bool, Error> {
        let Some(region) = self.region_code_for_number(num)? else {
            return Ok(false);
        };
        let cc = num.country_code.unwrap_or(0);
        let Some(m) = self
            .meta
            .for_region_or_calling_code(cc, &region.to_uppercase())
        else {
            return Ok(false);
        };
        if region != NON_GEO
            && Some(cc)
                != self
                    .meta
                    .for_region(&region.to_uppercase())
                    .map(|r| r.country_code)
        {
            return Ok(false);
        }
        Ok(self.number_type(&Self::nsn(num), m)? != NumberType::Unknown)
    }

    /// `region_code_for_country_code` then `metadata_for_region`, for the matcher.
    pub(crate) fn main_region_metadata(&self, cc: u32) -> Option<&Region> {
        let code = self.meta.region_for_country_code(cc);
        if code == UNKNOWN_REGION {
            return None;
        }
        self.meta.for_region(code)
    }
}

/// The ITU E.161 keypad (`_ALPHA_MAPPINGS`).
fn keypad(c: char) -> char {
    match c {
        'A'..='C' => '2',
        'D'..='F' => '3',
        'G'..='I' => '4',
        'J'..='L' => '5',
        'M'..='O' => '6',
        'P'..='S' => '7',
        'T'..='V' => '8',
        _ => '9',
    }
}

/// Python's `re.sub` template with `\N` group references (the form the metadata uses).
fn expand_template(rule: &str, caps: &fancy_regex::Captures<'_, str>) -> Result<String, Error> {
    let mut out = String::new();
    let mut chars = rule.chars().peekable();
    while let Some(c) = chars.next() {
        if c != '\\' {
            out.push(c);
            continue;
        }
        match chars.next() {
            Some(d) if d.is_ascii_digit() => {
                let i = d.to_digit(10).unwrap_or(0) as usize;
                let Some(g) = caps.get(i) else {
                    // Python 3.12 substitutes an empty string for an unmatched group.
                    continue;
                };
                out.push_str(g.as_str());
            }
            _ => {
                return Err(Error::Python {
                    exception: "re.error",
                    detail: "unsupported escape in national_prefix_transform_rule",
                });
            }
        }
    }
    Ok(out)
}
