//! The Unicode predicates of the Python the oracle runs, recorded per code point.
//!
//! Python's `re`, the `regex` module, `unicodedata` and Rust's `char` methods each follow their
//! own Unicode version and definitions (`\w` differs between all three), so every predicate the
//! ported code calls is read from `data/python_unicode.json`, which
//! `scripts/pii_oracle/gen_data.py` records from the oracle interpreter.

use serde::Deserialize;

use crate::Error;
use crate::pyregex::Folds;

/// Sorted, disjoint, inclusive code-point ranges.
pub(crate) type Ranges = Vec<(u32, u32)>;

#[derive(Deserialize)]
struct Raw {
    re_digit: Ranges,
    re_space: Ranges,
    re_word: Ranges,
    mrab_word: Ranges,
    mrab_digit: Ranges,
    digit_value: Vec<(u32, u32, u32)>,
    decimal_value: Vec<(u32, u32, u32)>,
    latin_letter: Ranges,
    invalid_punctuation: Ranges,
    folds: Folds,
}

/// The recorded tables.
#[derive(Debug)]
pub(crate) struct Unicode {
    /// Python `re`'s `\d` (`str.isdecimal`).
    pub re_digit: Ranges,
    /// Python `re`'s `\s` (`str.isspace`).
    pub re_space: Ranges,
    /// Python `re`'s `\w` (`str.isalnum` or `_`).
    pub re_word: Ranges,
    /// The `regex` module's `\w` (Presidio's patterns).
    pub mrab_word: Ranges,
    /// The `regex` module's `\d`.
    pub mrab_digit: Ranges,
    digit_value: Vec<(u32, u32, u32)>,
    decimal_value: Vec<(u32, u32, u32)>,
    latin_letter: Ranges,
    invalid_punctuation: Ranges,
    /// What ASCII letters match under `IGNORECASE`, per engine.
    pub folds: Folds,
    /// Where the `regex` module's `\w` or `\d` and Rust's disagree. A text with none of these
    /// characters matches the same with Rust's own classes, which are much faster.
    divergent: Ranges,
}

const TABLES_JSON: &str = include_str!("../data/python_unicode.json");

impl Unicode {
    pub(crate) fn load() -> Result<Self, Error> {
        let raw: Raw = serde_json::from_str(TABLES_JSON).map_err(|e| Error::Data {
            file: "python_unicode.json",
            detail: e.to_string(),
        })?;
        let divergent = normalize(
            [
                symmetric_difference(&raw.mrab_word, &rust_class(r"\w")?),
                symmetric_difference(&raw.mrab_digit, &rust_class(r"\d")?),
            ]
            .concat(),
        );
        Ok(Self {
            divergent,
            re_digit: raw.re_digit,
            re_space: raw.re_space,
            re_word: raw.re_word,
            mrab_word: raw.mrab_word,
            mrab_digit: raw.mrab_digit,
            digit_value: raw.digit_value,
            decimal_value: raw.decimal_value,
            latin_letter: raw.latin_letter,
            invalid_punctuation: raw.invalid_punctuation,
            folds: raw.folds,
        })
    }

    /// Whether every character of `text` has the same `\w` and `\d` membership in Rust as in
    /// the `regex` module.
    pub(crate) fn native_safe(&self, text: &str) -> bool {
        text.is_ascii() || !text.chars().any(|c| in_ranges(&self.divergent, c))
    }

    /// `unicodedata.digit(c, -1)`, as `None` for -1 (phonenumbers' `normalize_digits_only`).
    pub(crate) fn digit(&self, c: char) -> Option<u32> {
        value_of(&self.digit_value, c)
    }

    /// `unicodedata.decimal(c, -1)`: what `int(c)` accepts as a digit.
    pub(crate) fn decimal(&self, c: char) -> Option<u32> {
        value_of(&self.decimal_value, c)
    }

    /// `c.isspace()`.
    pub(crate) fn is_space(&self, c: char) -> bool {
        in_ranges(&self.re_space, c)
    }

    /// `PhoneNumberMatcher._is_latin_letter(c)`.
    pub(crate) fn is_latin_letter(&self, c: char) -> bool {
        in_ranges(&self.latin_letter, c)
    }

    /// `PhoneNumberMatcher._is_invalid_punctuation_symbol(c)`: `%` or category Sc.
    pub(crate) fn is_invalid_punctuation(&self, c: char) -> bool {
        in_ranges(&self.invalid_punctuation, c)
    }
}

/// Whether `c` lies in one of the sorted, disjoint inclusive `ranges`.
pub(crate) fn in_ranges(ranges: &[(u32, u32)], c: char) -> bool {
    let cp = u32::from(c);
    ranges
        .binary_search_by(|&(lo, hi)| {
            if hi < cp {
                std::cmp::Ordering::Less
            } else if lo > cp {
                std::cmp::Ordering::Greater
            } else {
                std::cmp::Ordering::Equal
            }
        })
        .is_ok()
}

fn value_of(runs: &[(u32, u32, u32)], c: char) -> Option<u32> {
    let cp = u32::from(c);
    let at = runs
        .binary_search_by(|&(lo, hi, _)| {
            if hi < cp {
                std::cmp::Ordering::Less
            } else if lo > cp {
                std::cmp::Ordering::Greater
            } else {
                std::cmp::Ordering::Equal
            }
        })
        .ok()?;
    runs.get(at).map(|&(lo, _, first)| first + (cp - lo))
}

/// The ranges of a Rust regex class such as `\w`, as the `regex` crate compiles it.
fn rust_class(pattern: &str) -> Result<Ranges, Error> {
    let hir = regex_syntax::parse(pattern).map_err(|e| Error::Regex {
        pattern: pattern.to_owned(),
        detail: e.to_string(),
    })?;
    match hir.kind() {
        regex_syntax::hir::HirKind::Class(regex_syntax::hir::Class::Unicode(class)) => Ok(class
            .ranges()
            .iter()
            .map(|r| (u32::from(r.start()), u32::from(r.end())))
            .collect()),
        _ => Err(Error::Regex {
            pattern: pattern.to_owned(),
            detail: "not a Unicode class".to_owned(),
        }),
    }
}

/// Code points in exactly one of `a` and `b`.
fn symmetric_difference(a: &[(u32, u32)], b: &[(u32, u32)]) -> Ranges {
    let only = |x: &[(u32, u32)], y: &[(u32, u32)]| intersect(x, &complement(y));
    normalize([only(a, b), only(b, a)].concat())
}

/// Code points in both sorted, disjoint range lists.
fn intersect(a: &[(u32, u32)], b: &[(u32, u32)]) -> Ranges {
    let (mut i, mut j) = (0, 0);
    let mut out = Vec::new();
    while let (Some(&(alo, ahi)), Some(&(blo, bhi))) = (a.get(i), b.get(j)) {
        let lo = alo.max(blo);
        let hi = ahi.min(bhi);
        if lo <= hi {
            out.push((lo, hi));
        }
        if ahi < bhi {
            i += 1;
        } else {
            j += 1;
        }
    }
    out
}

/// The complement of `ranges` over all code points (surrogates included, which `char` never is).
pub(crate) fn complement(ranges: &[(u32, u32)]) -> Ranges {
    let mut out = Vec::with_capacity(ranges.len() + 1);
    let mut next = 0u32;
    for &(lo, hi) in ranges {
        if lo > next {
            out.push((next, lo - 1));
        }
        next = hi + 1;
    }
    if next <= 0x10FFFF {
        out.push((next, 0x10FFFF));
    }
    out
}

/// Sort and merge overlapping or adjacent ranges.
pub(crate) fn normalize(mut ranges: Ranges) -> Ranges {
    ranges.sort_unstable();
    let mut out: Ranges = Vec::with_capacity(ranges.len());
    for (lo, hi) in ranges {
        match out.last_mut() {
            Some(last) if lo <= last.1.saturating_add(1) => last.1 = last.1.max(hi),
            _ => out.push((lo, hi)),
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tables_answer_as_python_does() -> Result<(), Error> {
        let u = Unicode::load()?;
        assert_eq!(u.digit('²'), Some(2));
        assert_eq!(u.decimal('²'), None);
        assert_eq!(u.decimal('٣'), Some(3));
        assert!(u.is_space('\u{1C}') && !'\u{1C}'.is_whitespace());
        assert!(u.is_latin_letter('é') && !u.is_latin_letter('д') && !u.is_latin_letter('1'));
        assert!(u.is_invalid_punctuation('%') && u.is_invalid_punctuation('€'));
        assert!(!u.is_invalid_punctuation('#'));
        Ok(())
    }

    #[test]
    fn rust_and_the_regex_module_agree_on_ascii_and_disagree_somewhere() -> Result<(), Error> {
        let u = Unicode::load()?;
        assert!(u.native_safe("abc_123 é 中文 ٣"));
        assert!(
            !u.divergent.is_empty(),
            "the tables are on different Unicode versions"
        );
        assert!(u.divergent.iter().all(|&(lo, _)| lo > 0x7F));
        let some = char::from_u32(u.divergent.first().map_or(0, |r| r.0)).unwrap_or('a');
        assert!(!u.native_safe(&format!("x{some}")));
        Ok(())
    }

    /// `\b` is evaluated by regex-automata (and fancy-regex's VM through it) from its own word
    /// table; it must be the same `\w` regex-syntax reports, or the native mode would be wrong.
    #[test]
    fn rusts_word_boundary_uses_the_same_word_class() -> Result<(), Box<dyn std::error::Error>> {
        let word = rust_class(r"\w")?;
        let boundary = fancy_regex::Regex::new(r"\A\b")?;
        let mut buf = [0u8; 4];
        for c in (0..=0x10FFFF_u32).filter_map(char::from_u32) {
            let is_word = boundary.is_match(c.encode_utf8(&mut buf))?;
            assert_eq!(is_word, in_ranges(&word, c), "U+{:04X}", u32::from(c));
        }
        Ok(())
    }

    #[test]
    fn complement_and_normalize_round_trip() {
        let r = normalize(vec![(5, 9), (0, 2), (3, 4), (20, 20)]);
        assert_eq!(r, vec![(0, 9), (20, 20)]);
        assert_eq!(complement(&r), vec![(10, 19), (21, 0x10FFFF)]);
    }
}
