//! CPython's Unicode predicates and `str.lower`, as spaCy's Python code sees them.
//!
//! Rust's `char` methods follow a newer Unicode version and other definitions
//! (`char::is_alphabetic` is the Alphabetic property, Python's `str.isalpha` is the categories
//! Lm/Lt/Lu/Ll/Lo), so every predicate here reads a table recorded from the oracle interpreter
//! (`build.rs`, `scripts/bench/spacy_oracle/gen_tables.py`), Unicode [`UNIDATA_VERSION`].

pub(crate) mod tables {
    include!(concat!(env!("OUT_DIR"), "/tables.rs"));
}

/// The Unicode version of the recorded tables (`unicodedata.unidata_version` of the oracle).
pub const UNIDATA_VERSION: &str = tables::UNIDATA_VERSION;

/// Whether `c` lies in one of the sorted, disjoint inclusive `ranges`.
#[must_use]
pub fn in_ranges(ranges: &[(u32, u32)], c: char) -> bool {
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

/// `c.isspace()` (CPython `Py_UNICODE_ISSPACE`).
pub fn is_space(c: char) -> bool {
    in_ranges(tables::ISSPACE, c)
}

/// `c.isalpha()`: general categories Lm, Lt, Lu, Ll, Lo.
pub fn is_alpha(c: char) -> bool {
    in_ranges(tables::ISALPHA, c)
}

/// `c.isdigit()`: Numeric_Type Digit or Decimal.
pub fn is_digit(c: char) -> bool {
    in_ranges(tables::ISDIGIT, c)
}

/// `c.isupper()` for one character (the Uppercase property).
pub fn is_upper(c: char) -> bool {
    in_ranges(tables::ISUPPER, c)
}

/// `unicodedata.category(c).startswith("P")`.
pub fn is_punct_char(c: char) -> bool {
    in_ranges(tables::PUNCT, c)
}

/// `s.isspace()`: non-empty and every character whitespace.
pub fn str_is_space(s: &str) -> bool {
    !s.is_empty() && s.chars().all(is_space)
}

/// `s.isdigit()`: non-empty and every character a digit.
pub fn str_is_digit(s: &str) -> bool {
    !s.is_empty() && s.chars().all(is_digit)
}

const CAPITAL_SIGMA: char = '\u{3A3}';

/// CPython's `handle_capital_sigma` (`Objects/unicodeobject.c`): Σ lowers to ς when a cased
/// character precedes it and none follows it, skipping case-ignorable characters both ways.
fn final_sigma(chars: &[char], i: usize) -> bool {
    let cased = |c: char| in_ranges(tables::CASED_NOT_IGNORABLE, c);
    let ignorable = |c: char| in_ranges(tables::CASE_IGNORABLE, c);
    let before = chars.get(..i).unwrap_or_default();
    let preceded = before
        .iter()
        .rev()
        .find(|c| !ignorable(**c))
        .is_some_and(|c| cased(*c));
    if !preceded {
        return false;
    }
    let after = chars.get(i + 1..).unwrap_or_default();
    after
        .iter()
        .find(|c| !ignorable(**c))
        .is_none_or(|c| !cased(*c))
}

/// `s.lower()`: the full lowercase mapping (one character may become several), with the final
/// sigma rule.
pub fn lower(s: &str) -> String {
    if s.is_ascii() {
        return s.to_ascii_lowercase();
    }
    let chars: Vec<char> = s.chars().collect();
    let mut out = String::with_capacity(s.len());
    for (i, &c) in chars.iter().enumerate() {
        if c == CAPITAL_SIGMA {
            out.push(if final_sigma(&chars, i) {
                '\u{3C2}'
            } else {
                '\u{3C3}'
            });
            continue;
        }
        match tables::LOWER.binary_search_by_key(&u32::from(c), |&(cp, _)| cp) {
            Ok(at) => out.push_str(tables::LOWER.get(at).map_or("", |&(_, low)| low)),
            Err(_) => out.push(c),
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn python_predicates_differ_from_rusts_where_python_says_so() {
        // U+0345 is Alphabetic in Rust but category Mn, so not isalpha in Python.
        assert!('\u{345}'.is_alphabetic());
        assert!(!is_alpha('\u{345}'));
        // U+001C is a Python space (bidi class B) and not Unicode White_Space.
        assert!(is_space('\u{1C}'));
        assert!(!'\u{1C}'.is_whitespace());
        assert!(is_digit('²') && !is_digit('½'));
        assert!(is_punct_char('…') && !is_punct_char('$'));
    }

    #[test]
    fn lower_follows_python_including_final_sigma() {
        assert_eq!(lower("ΟΔΟΣ"), "οδος");
        assert_eq!(lower("ΟΔΟΣ."), "οδος.");
        assert_eq!(lower("ΣΑΣ"), "σας");
        assert_eq!(lower("Σ"), "σ");
        assert_eq!(lower("aΣb"), "aσb");
        assert_eq!(lower("a\u{301}Σ"), "a\u{301}ς");
        assert_eq!(lower("İstanbul"), "i\u{307}stanbul");
        assert_eq!(lower("ẞ"), "ß");
        assert_eq!(lower("ǅ"), "ǆ");
    }
}
