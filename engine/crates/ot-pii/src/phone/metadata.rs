//! libphonenumber metadata as python-phonenumbers 9.0.43 loads it (`data/phone_metadata.json`,
//! recorded by `scripts/bench/pii_oracle/gen_data.py`), with its patterns compiled on first use.

use std::collections::{HashMap, HashSet};
use std::sync::OnceLock;

use fancy_regex::Regex;
use serde::Deserialize;

use crate::Error;
use crate::pyregex::{Dialect, Flags, Syntax};

const METADATA_JSON: &str = include_str!("../../data/phone_metadata.json");

/// How a metadata pattern is applied.
#[derive(Debug, Clone, Copy)]
enum Anchor {
    /// `re.match`.
    Prefix,
    /// `re.fullmatch`.
    Full,
}

/// A metadata pattern (Python `re`, no flags), compiled on first use: there are thousands and a
/// chunk touches a handful.
#[derive(Debug)]
pub(crate) struct Lazy {
    source: String,
    anchor: Anchor,
    cell: OnceLock<Result<Regex, String>>,
}

impl Lazy {
    fn new(source: String, anchor: Anchor) -> Self {
        Self {
            source,
            anchor,
            cell: OnceLock::new(),
        }
    }

    /// The compiled pattern.
    pub(crate) fn get(&self, syntax: &Syntax<'_>) -> Result<&Regex, Error> {
        let compiled = self.cell.get_or_init(|| {
            let r = match self.anchor {
                Anchor::Prefix => syntax.compile_prefix(&self.source, Dialect::Re, Flags::NONE),
                Anchor::Full => syntax.compile_full(&self.source, Dialect::Re, Flags::NONE),
            };
            r.map_err(|e| e.to_string())
        });
        compiled.as_ref().map_err(|detail| Error::Regex {
            pattern: self.source.clone(),
            detail: detail.clone(),
        })
    }

    /// `pattern.match(text)` / `fullmatch` succeeds.
    pub(crate) fn is_match(&self, syntax: &Syntax<'_>, text: &str) -> Result<bool, Error> {
        self.get(syntax)?
            .is_match(text)
            .map_err(|e| Error::Match(e.to_string()))
    }
}

/// A `PhoneNumberDesc`.
#[derive(Debug)]
pub(crate) struct Desc {
    pub pattern: Option<Lazy>,
    pub possible_length: Vec<usize>,
    pub possible_length_local_only: Vec<usize>,
}

/// A `NumberFormat` (the fields the VALID leniency reads).
#[derive(Debug)]
pub(crate) struct Format {
    pub pattern: Lazy,
    pub leading_digits_pattern: Vec<Lazy>,
    pub national_prefix_formatting_rule: Option<String>,
    pub national_prefix_optional_when_formatting: bool,
}

/// A `PhoneMetadata`.
#[derive(Debug)]
pub(crate) struct Region {
    pub country_code: u32,
    pub international_prefix: Option<Lazy>,
    pub national_prefix_for_parsing: Option<Lazy>,
    pub national_prefix_transform_rule: Option<String>,
    pub leading_digits: Option<Lazy>,
    pub same_mobile_and_fixed_line_pattern: bool,
    pub number_format: Vec<Format>,
    pub general_desc: Option<Desc>,
    pub fixed_line: Option<Desc>,
    pub mobile: Option<Desc>,
    pub toll_free: Option<Desc>,
    pub premium_rate: Option<Desc>,
    pub shared_cost: Option<Desc>,
    pub personal_number: Option<Desc>,
    pub voip: Option<Desc>,
    pub pager: Option<Desc>,
    pub uan: Option<Desc>,
    pub voicemail: Option<Desc>,
}

/// The module-level patterns of `phonenumberutil` and `phonenumbermatcher`, as compiled there.
#[derive(Debug, Deserialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub(crate) struct Patterns {
    pub pattern: (String, i64),
    pub matching_brackets: (String, i64),
    pub pub_pages: (String, i64),
    pub slash_separated_dates: (String, i64),
    pub time_stamps: (String, i64),
    pub time_stamps_suffix: (String, i64),
    pub lead_pattern: (String, i64),
    pub second_number_start_pattern: (String, i64),
    pub unwanted_end_char_pattern: (String, i64),
    pub valid_start_char_pattern: (String, i64),
    pub plus_chars_pattern: (String, i64),
    pub capturing_digit_pattern: (String, i64),
    pub extn_pattern: (String, i64),
    pub valid_phone_number_pattern: (String, i64),
    pub valid_alpha_phone_pattern: (String, i64),
    pub inner_matches: Vec<(String, i64)>,
}

#[derive(Deserialize)]
struct RawDesc {
    pattern: Option<String>,
    possible_length: Vec<usize>,
    possible_length_local_only: Vec<usize>,
}

#[derive(Deserialize)]
struct RawFormat {
    pattern: String,
    leading_digits_pattern: Vec<String>,
    national_prefix_formatting_rule: Option<String>,
    national_prefix_optional_when_formatting: bool,
}

#[derive(Deserialize)]
struct RawRegion {
    country_code: u32,
    international_prefix: Option<String>,
    national_prefix_for_parsing: Option<String>,
    national_prefix_transform_rule: Option<String>,
    leading_digits: Option<String>,
    same_mobile_and_fixed_line_pattern: bool,
    number_format: Vec<RawFormat>,
    general_desc: Option<RawDesc>,
    fixed_line: Option<RawDesc>,
    mobile: Option<RawDesc>,
    toll_free: Option<RawDesc>,
    premium_rate: Option<RawDesc>,
    shared_cost: Option<RawDesc>,
    personal_number: Option<RawDesc>,
    voip: Option<RawDesc>,
    pager: Option<RawDesc>,
    uan: Option<RawDesc>,
    voicemail: Option<RawDesc>,
}

#[derive(Deserialize)]
struct Raw {
    patterns: Patterns,
    max_length_for_nsn: usize,
    min_length_for_nsn: usize,
    max_input_string_length: usize,
    supported_regions: Vec<String>,
    country_code_to_region_code: Vec<(u32, Vec<String>)>,
    regions: HashMap<String, RawRegion>,
    nongeo: HashMap<String, RawRegion>,
}

/// All regions, the calling-code map and the module patterns.
#[derive(Debug)]
pub(crate) struct Metadata {
    pub patterns: Patterns,
    pub max_length_for_nsn: usize,
    pub min_length_for_nsn: usize,
    pub max_input_string_length: usize,
    supported_regions: HashSet<String>,
    country_code_to_region_code: HashMap<u32, Vec<String>>,
    regions: HashMap<String, Region>,
    nongeo: HashMap<u32, Region>,
}

fn prefix(s: Option<String>) -> Option<Lazy> {
    s.map(|s| Lazy::new(s, Anchor::Prefix))
}

fn desc(d: Option<RawDesc>) -> Option<Desc> {
    d.map(|d| Desc {
        pattern: d
            .pattern
            .filter(|p| !p.is_empty())
            .map(|p| Lazy::new(p, Anchor::Full)),
        possible_length: d.possible_length,
        possible_length_local_only: d.possible_length_local_only,
    })
}

fn region(r: RawRegion) -> Region {
    Region {
        country_code: r.country_code,
        international_prefix: prefix(r.international_prefix),
        national_prefix_for_parsing: prefix(
            r.national_prefix_for_parsing.filter(|p| !p.is_empty()),
        ),
        national_prefix_transform_rule: r.national_prefix_transform_rule,
        leading_digits: prefix(r.leading_digits),
        same_mobile_and_fixed_line_pattern: r.same_mobile_and_fixed_line_pattern,
        number_format: r
            .number_format
            .into_iter()
            .map(|f| Format {
                pattern: Lazy::new(f.pattern, Anchor::Full),
                leading_digits_pattern: f
                    .leading_digits_pattern
                    .into_iter()
                    .map(|p| Lazy::new(p, Anchor::Prefix))
                    .collect(),
                national_prefix_formatting_rule: f.national_prefix_formatting_rule,
                national_prefix_optional_when_formatting: f
                    .national_prefix_optional_when_formatting,
            })
            .collect(),
        general_desc: desc(r.general_desc),
        fixed_line: desc(r.fixed_line),
        mobile: desc(r.mobile),
        toll_free: desc(r.toll_free),
        premium_rate: desc(r.premium_rate),
        shared_cost: desc(r.shared_cost),
        personal_number: desc(r.personal_number),
        voip: desc(r.voip),
        pager: desc(r.pager),
        uan: desc(r.uan),
        voicemail: desc(r.voicemail),
    }
}

/// `REGION_CODE_FOR_NON_GEO_ENTITY`.
pub(crate) const NON_GEO: &str = "001";
/// `UNKNOWN_REGION`.
pub(crate) const UNKNOWN_REGION: &str = "ZZ";

impl Metadata {
    pub(crate) fn load() -> Result<Self, Error> {
        let raw: Raw = serde_json::from_str(METADATA_JSON).map_err(|e| Error::Data {
            file: "phone_metadata.json",
            detail: e.to_string(),
        })?;
        let mut nongeo = HashMap::new();
        for (cc, r) in raw.nongeo {
            let cc: u32 = cc.parse().map_err(|_| Error::Data {
                file: "phone_metadata.json",
                detail: format!("non-geographic calling code {cc}"),
            })?;
            nongeo.insert(cc, region(r));
        }
        Ok(Self {
            patterns: raw.patterns,
            max_length_for_nsn: raw.max_length_for_nsn,
            min_length_for_nsn: raw.min_length_for_nsn,
            max_input_string_length: raw.max_input_string_length,
            supported_regions: raw.supported_regions.into_iter().collect(),
            country_code_to_region_code: raw.country_code_to_region_code.into_iter().collect(),
            regions: raw
                .regions
                .into_iter()
                .map(|(k, r)| (k, region(r)))
                .collect(),
            nongeo,
        })
    }

    /// `PhoneMetadata.metadata_for_region(code)`.
    pub(crate) fn for_region(&self, code: &str) -> Option<&Region> {
        self.regions.get(code)
    }

    /// `PhoneMetadata.metadata_for_region_or_calling_code`.
    pub(crate) fn for_region_or_calling_code(&self, cc: u32, code: &str) -> Option<&Region> {
        if code == NON_GEO {
            self.nongeo.get(&cc)
        } else {
            self.regions.get(code)
        }
    }

    /// `COUNTRY_CODE_TO_REGION_CODE.get(cc)`.
    pub(crate) fn regions_for(&self, cc: u32) -> Option<&[String]> {
        self.country_code_to_region_code.get(&cc).map(Vec::as_slice)
    }

    /// `_is_valid_region_code`.
    pub(crate) fn is_valid_region(&self, code: Option<&str>) -> bool {
        code.is_some_and(|c| self.supported_regions.contains(c))
    }

    /// `region_code_for_country_code`.
    pub(crate) fn region_for_country_code(&self, cc: u32) -> &str {
        self.regions_for(cc)
            .and_then(|r| r.first())
            .map_or(UNKNOWN_REGION, String::as_str)
    }

    /// Every pattern, for the test that compiles them all.
    #[cfg(test)]
    pub(crate) fn all_patterns(&self) -> Vec<&Lazy> {
        let mut out = Vec::new();
        for r in self.regions.values().chain(self.nongeo.values()) {
            out.extend(r.international_prefix.iter());
            out.extend(r.national_prefix_for_parsing.iter());
            out.extend(r.leading_digits.iter());
            for f in &r.number_format {
                out.push(&f.pattern);
                out.extend(f.leading_digits_pattern.iter());
            }
            for d in r.descs() {
                out.extend(d.pattern.iter());
            }
        }
        out
    }
}

impl Region {
    /// The number-type descriptions in `_number_type_helper` order after the general one.
    #[cfg(test)]
    fn descs(&self) -> impl Iterator<Item = &Desc> {
        [
            &self.general_desc,
            &self.premium_rate,
            &self.toll_free,
            &self.shared_cost,
            &self.voip,
            &self.personal_number,
            &self.pager,
            &self.uan,
            &self.voicemail,
            &self.fixed_line,
            &self.mobile,
        ]
        .into_iter()
        .flatten()
    }
}
