//! `EmailRecognizer.validate_result`: `tldextract.extract(text).fqdn != ""` (tldextract 5.4.0).
//!
//! Ported rather than taken from a public-suffix crate because tldextract's answer is not the
//! PSL algorithm's: it applies no implicit `*` rule (an unknown TLD has no suffix), ignores the
//! private section by default, cuts the "URL" at the first `/`, `?` or `#` before looking for
//! the host, and decodes `xn--` labels before the lookup. The list is the snapshot tldextract
//! 5.4.0 bundles (`data/public_suffix_list.dat`, MPL-2.0, copied verbatim). The app fetches the
//! live list on first use when it has network access (`TLDExtract()` defaults); the oracle and
//! this port both pin the snapshot.

use std::collections::HashMap;

use ot_spacy::unicode::lower;

use crate::unicode::{Unicode, in_ranges};

const SNAPSHOT: &str = include_str!("../data/public_suffix_list.dat");
const PRIVATE_SEPARATOR: &str = "// ===BEGIN PRIVATE DOMAINS===";

#[derive(Debug, Default)]
struct Node {
    matches: HashMap<String, usize>,
    end: bool,
}

/// tldextract's suffix trie over the public section of the snapshot.
#[derive(Debug)]
pub(crate) struct Suffixes {
    nodes: Vec<Node>,
}

impl Suffixes {
    pub(crate) fn load(unicode: &Unicode) -> Self {
        let mut s = Self {
            nodes: vec![Node::default()],
        };
        for suffix in public_suffixes(unicode) {
            s.add(&suffix);
        }
        s
    }

    fn add(&mut self, suffix: &str) {
        let mut node = 0;
        for label in suffix.split('.').rev() {
            let existing = self
                .nodes
                .get(node)
                .and_then(|n| n.matches.get(label).copied());
            node = match existing {
                Some(next) => next,
                None => {
                    let next = self.nodes.len();
                    self.nodes.push(Node::default());
                    if let Some(n) = self.nodes.get_mut(node) {
                        n.matches.insert(label.to_owned(), next);
                    }
                    next
                }
            };
        }
        if let Some(n) = self.nodes.get_mut(node) {
            n.end = true;
        }
    }

    fn child(&self, node: usize, label: &str) -> Option<usize> {
        self.nodes
            .get(node)
            .and_then(|n| n.matches.get(label).copied())
    }

    /// `_PublicSuffixListTLDExtractor.suffix_index`: the index of the first public suffix label.
    fn suffix_index(&self, labels: &[&str]) -> Option<usize> {
        let mut node = 0;
        let mut suffix_idx = labels.len();
        let mut label_idx = labels.len();
        for label in labels.iter().rev() {
            let decoded = decode_punycode(label);
            if let Some(next) = self.child(node, &decoded) {
                label_idx -= 1;
                node = next;
                if self.nodes.get(node).is_some_and(|n| n.end) {
                    suffix_idx = label_idx;
                }
                continue;
            }
            if self.child(node, "*").is_some() {
                let exception = self.child(node, &format!("!{decoded}")).is_some();
                return Some(if exception {
                    label_idx
                } else {
                    label_idx.checked_sub(1)?
                });
            }
            break;
        }
        (suffix_idx != labels.len()).then_some(suffix_idx)
    }

    /// `tldextract.extract(text).fqdn != ""` for an email match.
    pub(crate) fn has_fqdn(&self, unicode: &Unicode, text: &str) -> bool {
        let host = lenient_netloc(unicode, text);
        let host = host.replace(['\u{3002}', '\u{ff0e}', '\u{ff61}'], ".");
        let labels: Vec<&str> = host.split('.').collect();
        // No suffix gives `suffix == ""` whether or not the host looks like an IPv4 address, so
        // tldextract's IP branches never change the answer here.
        let Some(at) = self.suffix_index(&labels) else {
            return false;
        };
        let domain = at
            .checked_sub(1)
            .and_then(|i| labels.get(i))
            .copied()
            .unwrap_or("");
        at < labels.len() && !domain.is_empty()
    }
}

/// `extract_tlds_from_suffix_list`: `^(?P<suffix>[.*!]*\w[\S]*)` per line of the public part.
fn public_suffixes(unicode: &Unicode) -> Vec<String> {
    let public = SNAPSHOT.split(PRIVATE_SEPARATOR).next().unwrap_or_default();
    public
        .split('\n')
        .filter_map(|line| {
            let lead = line
                .chars()
                .take_while(|c| matches!(c, '.' | '*' | '!'))
                .count();
            let first = line.chars().nth(lead)?;
            if !in_ranges(&unicode.re_word, first) {
                return None;
            }
            let len = line
                .chars()
                .skip(lead)
                .take_while(|&c| !unicode.is_space(c))
                .count();
            Some(line.chars().take(lead + len).collect())
        })
        .collect()
}

/// `_decode_punycode`: the lowered label, decoded when it is a valid A-label.
fn decode_punycode(label: &str) -> String {
    let lowered = lower(label);
    if let Some(rest) = lowered.strip_prefix("xn--")
        && !rest.is_empty()
        && !rest.ends_with('-')
        && rest.is_ascii()
        && let Some(decoded) = idna::punycode::decode_to_string(rest)
    {
        return decoded;
    }
    lowered
}

/// `tldextract.remote.lenient_netloc`.
fn lenient_netloc(unicode: &Unicode, url: &str) -> String {
    let schemeless = schemeless_url(url);
    let authority = schemeless
        .split('/')
        .next()
        .and_then(|s| s.split('?').next())
        .and_then(|s| s.split('#').next())
        .unwrap_or_default();
    let after_userinfo = authority.rsplit('@').next().unwrap_or_default();
    if after_userinfo.starts_with('[')
        && let Some((inside, _)) = after_userinfo.split_once(']')
    {
        return format!("{inside}]");
    }
    let hostname = after_userinfo.split(':').next().unwrap_or_default();
    let hostname = hostname.trim_matches(|c| unicode.is_space(c));
    hostname
        .trim_end_matches(['.', '\u{3002}', '\u{ff0e}', '\u{ff61}'])
        .to_owned()
}

/// `tldextract.remote._schemeless_url`.
fn schemeless_url(url: &str) -> &str {
    let Some(at) = url.find("//") else {
        return url;
    };
    if at == 0 {
        return url.get(2..).unwrap_or_default();
    }
    let scheme = url.get(..at).unwrap_or_default();
    let Some(scheme) = scheme.strip_suffix(':') else {
        return url;
    };
    let scheme_chars = |c: char| c.is_ascii_alphanumeric() || matches!(c, '+' | '-' | '.');
    if scheme.chars().count() < 1 || !scheme.chars().all(scheme_chars) {
        return url;
    }
    url.get(at + 2..).unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use sha2::{Digest, Sha256};

    use super::*;
    use crate::Error;

    #[test]
    fn parses_the_snapshot_as_tldextract_does() -> Result<(), Error> {
        let u = Unicode::load()?;
        let public = public_suffixes(&u);
        assert_eq!(public.len(), 6871);
        let digest = Sha256::digest(public.join("\n").as_bytes());
        let hex: String = digest.iter().map(|b| format!("{b:02x}")).collect();
        assert_eq!(
            hex,
            "f4344115d659814cf45964deabcd05e0467ce0cc4ac962f6551c32a4645a8bd9"
        );
        Ok(())
    }

    #[test]
    fn fqdn_follows_tldextract() -> Result<(), Error> {
        let u = Unicode::load()?;
        let s = Suffixes::load(&u);
        for ok in [
            "john@example.com",
            "a.b@mail.co.uk",
            "x@a.b.ck",
            "x@www.ck",
            "x@sub.xn--p1ai",
            "x@пример.рф",
            "x@EXAMPLE.COM",
        ] {
            assert!(s.has_fqdn(&u, ok), "{ok}");
        }
        for bad in [
            "x@example.invalidtld",
            "x@co.uk",
            "x@1.2.3.4",
            "ab/cd@example.com",
            "x@ck",
            "x@local",
            "x@b.ck",
        ] {
            assert!(!s.has_fqdn(&u, bad), "{bad}");
        }
        Ok(())
    }
}
