//! The checksum and validity rules Presidio's recognizers apply to a regex match.
//!
//! Each is a port of the named Python function, including where it raises: a `ValueError` that
//! escapes `analyze()` in Python is [`Error::Python`] here, so a chunk that failed there fails
//! here too.

use std::net::Ipv4Addr;

use fancy_regex::Regex;

use crate::Error;
use crate::pyregex::{Dialect, Flags, Syntax};
use crate::unicode::Unicode;

/// `EntityRecognizer.sanitize_value(text, [("-", ""), (" ", "")])`.
pub(crate) fn sanitize(text: &str) -> String {
    text.replace(['-', ' '], "")
}

/// `CreditCardRecognizer.validate_result`: the Luhn checksum of the sanitized match.
///
/// # Errors
///
/// [`Error::Python`] where `int(dig)` raises: a character the `regex` module calls `\d` that
/// has no decimal value in the interpreter's Unicode.
pub(crate) fn luhn(unicode: &Unicode, text: &str) -> Result<bool, Error> {
    let digits = sanitize(text)
        .chars()
        .map(|c| {
            unicode.decimal(c).ok_or(Error::Python {
                exception: "ValueError",
                detail: "int() of a non-decimal digit (CreditCardRecognizer luhn)",
            })
        })
        .collect::<Result<Vec<u32>, Error>>()?;
    let mut checksum = 0;
    for (i, d) in digits.iter().rev().enumerate() {
        checksum += if i % 2 == 0 {
            *d
        } else {
            let twice = d * 2;
            twice / 10 + twice % 10
        };
    }
    Ok(checksum % 10 == 0)
}

/// `UsSsnRecognizer.invalidate_result`.
pub(crate) fn ssn_invalid(text: &str) -> bool {
    let delimiters = ['.', '-', ' '].map(|d| text.contains(d));
    if delimiters.iter().filter(|&&seen| seen).count() > 1 {
        return true;
    }
    let digits: String = text
        .chars()
        .filter(|&c| ot_spacy::unicode::is_digit(c))
        .collect();
    let first = digits.chars().next();
    if digits.chars().all(|c| Some(c) == first) {
        return true;
    }
    let chars: Vec<char> = digits.chars().collect();
    let slice = |a: usize, b: usize| -> String {
        chars
            .get(a.min(chars.len())..b.min(chars.len()))
            .unwrap_or_default()
            .iter()
            .collect()
    };
    if slice(3, 5) == "00" || slice(5, chars.len()) == "0000" {
        return true;
    }
    if matches!(slice(0, 3).as_str(), "000" | "666") {
        return true;
    }
    matches!(digits.as_str(), "123456789" | "987654320" | "078051120")
}

/// `ipaddress.ip_interface(text)` succeeds (`IpRecognizer.invalidate_result` is its negation).
pub(crate) fn is_ip_interface(text: &str) -> bool {
    interface(text, 32, |a| a.parse::<Ipv4Addr>().is_ok()) || interface(text, 128, is_ipv6_address)
}

/// `IPv4Interface` / `IPv6Interface`: an address and an optional `/prefix` of ASCII digits.
fn interface(text: &str, max_prefix: u32, address: impl Fn(&str) -> bool) -> bool {
    let mut parts = text.split('/');
    let (Some(addr), prefix, None) = (parts.next(), parts.next(), parts.next()) else {
        return false;
    };
    if !address(addr) {
        return false;
    }
    match prefix {
        None => true,
        // `_prefix_from_prefix_string`; the netmask fallback (`_prefix_from_ip_string`) never
        // accepts a string without dots, and the patterns only allow digits after the slash.
        Some(p) => {
            !p.is_empty()
                && p.bytes().all(|b| b.is_ascii_digit())
                && p.parse::<u32>().is_ok_and(|n| n <= max_prefix)
        }
    }
}

/// `IPv6Address(text)`: `_split_scope_id` then `_ip_int_from_string` (Python 3.12).
fn is_ipv6_address(text: &str) -> bool {
    let addr = match text.split_once('%') {
        Some((addr, scope)) if !scope.is_empty() && !scope.contains('%') => addr,
        Some(_) => return false,
        None => text,
    };
    if addr.is_empty() {
        return false;
    }
    let mut parts: Vec<String> = addr.split(':').map(str::to_owned).collect();
    if parts.len() < 3 {
        return false;
    }
    if parts.last().is_some_and(|p| p.contains('.')) {
        let Some(v4) = parts.pop().and_then(|p| p.parse::<Ipv4Addr>().ok()) else {
            return false;
        };
        let bits = u32::from(v4);
        parts.push(format!("{:x}", (bits >> 16) & 0xFFFF));
        parts.push(format!("{:x}", bits & 0xFFFF));
    }
    if parts.len() > 9 {
        return false;
    }
    let n = parts.len();
    let mut skip = None;
    for (i, p) in parts.iter().enumerate().take(n - 1).skip(1) {
        if p.is_empty() {
            if skip.is_some() {
                return false;
            }
            skip = Some(i);
        }
    }
    let first_empty = parts.first().is_some_and(String::is_empty);
    let last_empty = parts.last().is_some_and(String::is_empty);
    let (hi, lo) = if let Some(s) = skip {
        let mut hi = s;
        let mut lo = n - s - 1;
        if first_empty {
            hi -= 1;
            if hi != 0 {
                return false;
            }
        }
        if last_empty {
            lo -= 1;
            if lo != 0 {
                return false;
            }
        }
        if hi + lo >= 8 {
            return false;
        }
        (hi, lo)
    } else {
        if n != 8 || first_empty || last_empty {
            return false;
        }
        (n, 0)
    };
    let hextet =
        |h: &String| !h.is_empty() && h.len() <= 4 && h.bytes().all(|b| b.is_ascii_hexdigit());
    parts.iter().take(hi).all(hextet) && parts.iter().skip(n - lo).all(hextet)
}

/// `IbanRecognizer`'s checksum and country-format rules.
#[derive(Debug)]
pub(crate) struct Iban {
    countries: Vec<(String, Regex)>,
}

/// `IbanRecognizer.LETTERS`: `0-9A-Z` to `"0"`..`"35"`.
fn iban_value(c: char) -> Option<u32> {
    c.to_digit(36)
        .filter(|_| c.is_ascii_digit() || c.is_ascii_uppercase())
}

impl Iban {
    /// Compile the country formats (`iban_patterns.regex_per_country`, matched with
    /// `re.DOTALL | re.MULTILINE` and no anchors: `exact_match` is off).
    pub(crate) fn new(
        syntax: &Syntax<'_>,
        per_country: &[(String, String)],
    ) -> Result<Self, Error> {
        let flags = Flags {
            ignore_case: false,
            multiline: true,
            dotall: true,
            native: false,
        };
        let countries = per_country
            .iter()
            .map(|(cc, re)| Ok((cc.clone(), syntax.compile_prefix(re, Dialect::Mrab, flags)?)))
            .collect::<Result<_, Error>>()?;
        Ok(Self { countries })
    }

    /// `IbanRecognizer.validate_result`: `Some(true)` valid, `Some(false)` invalid, `None` when
    /// only the upper-cased text has the country format (the base score stands).
    pub(crate) fn validate(&self, text: &str) -> Result<Option<bool>, Error> {
        let t = sanitize(text);
        let chars: Vec<char> = t.chars().collect();
        let check: String = chars
            .get(2..4.min(chars.len()))
            .unwrap_or_default()
            .iter()
            .collect();
        let Some(digits) = check_digits(&chars) else {
            return Ok(Some(false));
        };
        if digits != check {
            return Ok(Some(false));
        }
        if self.format(&t)? {
            return Ok(Some(true));
        }
        if self.format(&t.to_uppercase())? {
            return Ok(None);
        }
        Ok(Some(false))
    }

    fn format(&self, iban: &str) -> Result<bool, Error> {
        let cc: String = iban.chars().take(2).collect();
        match self.countries.iter().find(|(c, _)| *c == cc) {
            Some((_, re)) => re.is_match(iban).map_err(|e| Error::Match(e.to_string())),
            None => Ok(false),
        }
    }
}

/// `__generate_iban_check_digits`, or `None` where `int()` raises `ValueError` (caught by
/// `validate_result`, which then answers `False`).
fn check_digits(chars: &[char]) -> Option<String> {
    let head: String = chars.iter().take(2).collect();
    let tail: String = chars.iter().skip(4).collect();
    let transformed: Vec<char> = format!("{head}00{tail}").to_uppercase().chars().collect();
    let rotated = transformed.iter().skip(4).chain(transformed.iter().take(4));
    let mut rem: u32 = 0;
    let mut any = false;
    for &c in rotated {
        let v = iban_value(c)?;
        rem = if v >= 10 {
            (rem * 100 + v) % 97
        } else {
            (rem * 10 + v) % 97
        };
        any = true;
    }
    if !any {
        return None;
    }
    Some(format!("{:02}", 98 - rem))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn luhn_matches_presidio_test_vectors() -> Result<(), Error> {
        // presidio-analyzer tests/test_credit_card_recognizer.py
        let u = Unicode::load()?;
        for valid in [
            "4012888888881881",
            "4012-8888-8888-1881",
            "4012 8888 8888 1881",
            "122000000000003",
            "6011000400000000",
            "3528000700000000",
            "36168002586009",
            "5555555555554444",
        ] {
            assert!(luhn(&u, valid)?, "{valid}");
        }
        for invalid in [
            "4012-8888-8888-1882",
            "4012888888881882",
            "1234567890123456",
        ] {
            assert!(!luhn(&u, invalid)?, "{invalid}");
        }
        Ok(())
    }

    #[test]
    fn ssn_invalidation_rules() {
        // presidio-analyzer tests/test_us_ssn_recognizer.py
        for invalid in [
            "078-05-1120",
            "000-12-3456",
            "666-12-3456",
            "123-00-4567",
            "123-45-0000",
            "111-11-1111",
            "123-45.6789",
            "123456789",
        ] {
            assert!(ssn_invalid(invalid), "{invalid}");
        }
        for valid in ["078-05-1123", "078 05 1123", "078.05.1123", "078051123"] {
            assert!(!ssn_invalid(valid), "{valid}");
        }
    }

    #[test]
    fn ip_interface_follows_python_ipaddress() {
        for ok in [
            "192.168.0.1",
            "10.0.0.0/8",
            "10.0.0.0/08",
            "::",
            "::1",
            "fe80::1%eth0",
            "1:2:3:4:5:6:7::",
            "::ffff:1.2.3.4/96",
            "2001:db8::/32",
        ] {
            assert!(is_ip_interface(ok), "{ok}");
        }
        for bad in [
            "01.2.3.4",
            "1.2.3.4/33",
            "1.2.3.4/",
            "1:2:3:4:5:6:7:8:9",
            "1::2::3",
            ":1:2:3:4:5:6:7",
            "fe80::1%",
            "12345::",
            "1.2.3.4/1/2",
            "::/129",
        ] {
            assert!(!is_ip_interface(bad), "{bad}");
        }
    }

    #[test]
    fn iban_check_digits() {
        let chars: Vec<char> = "DE89370400440532013000".chars().collect();
        assert_eq!(check_digits(&chars).as_deref(), Some("89"));
        let chars: Vec<char> = "GB82WEST12345698765432".chars().collect();
        assert_eq!(check_digits(&chars).as_deref(), Some("82"));
    }
}
