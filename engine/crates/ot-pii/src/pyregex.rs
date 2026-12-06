//! Python regular expressions on `fancy-regex`, with the oracle's matching semantics.
//!
//! Two Python engines are ported: Presidio compiles its patterns with the third-party `regex`
//! module ([`Dialect::Mrab`], flags `IGNORECASE | MULTILINE | DOTALL`), phonenumbers with the
//! standard library's `re` ([`Dialect::Re`]). Neither agrees with the `regex` crate on what
//! `\w`, `\d`, `\s` or a case-insensitive letter match (the `regex` module's `\w` is on a newer
//! Unicode than Rust's; `re`'s `\w` is `str.isalnum`; both let `i` match `İ`, Rust does not).
//! So a pattern is **translated**, never passed through:
//!
//! - `\w`, `\d`, `\s`, their negations and `\b` become explicit classes and look-arounds over
//!   the recorded tables ([`crate::unicode`]); `\b` is `(?:(?<=\w)(?!\w)|(?<!\w)(?=\w))`.
//! - Every literal character is written as `\x{HEX}`, so nothing means something else to the
//!   Rust parser (`&&`, `--` and `~~` in classes, `#`, a `{` that is not a quantifier).
//! - Under `IGNORECASE` a letter becomes the class of every character the Python engine matches
//!   for it, recorded by `gen_data.py` for ASCII letters and taken from the simple case mappings
//!   for the rest (where all three engines agree).
//! - `re`'s `$` without `MULTILINE` also matches before a final newline: `(?=\n?\z)`.
//!
//! Only the constructs these patterns use are accepted; anything else (back-references,
//! conditionals, inline flags other than `(?u)`) is an [`Error::Regex`], never a guess.
//! `fancy-regex` delegates every part without look-around to the `regex` crate, whose
//! leftmost-first semantics give the same match as Python's backtracking.

use std::collections::BTreeMap;
use std::fmt::Write as _;

use fancy_regex::{Regex, RegexBuilder};
use serde::Deserialize;

use crate::Error;
use crate::unicode::{Ranges, Unicode, complement, normalize};

/// Which Python engine a pattern was written for.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Dialect {
    /// The standard library's `re` (phonenumbers).
    Re,
    /// The third-party `regex` module, version 0 behaviour (Presidio).
    Mrab,
}

/// The Python flags a pattern is compiled with.
#[derive(Debug, Clone, Copy, Default)]
pub(crate) struct Flags {
    pub ignore_case: bool,
    pub multiline: bool,
    pub dotall: bool,
    /// Write `\w`, `\d` and `\b` as Rust's own classes: only valid for a haystack with no
    /// character on which the two definitions disagree (`Unicode::divergent`).
    pub native: bool,
}

impl Flags {
    /// No flags.
    pub(crate) const NONE: Self = Self {
        ignore_case: false,
        multiline: false,
        dotall: false,
        native: false,
    };

    /// From Python's integer flags (`re.I` = 2, `re.M` = 8, `re.S` = 16).
    pub(crate) fn from_bits(bits: i64) -> Self {
        Self {
            ignore_case: bits & 2 != 0,
            multiline: bits & 8 != 0,
            dotall: bits & 16 != 0,
            native: false,
        }
    }

    /// The same flags with Rust's `\w`, `\d` and `\b`.
    pub(crate) fn native(self) -> Self {
        Self {
            native: true,
            ..self
        }
    }
}

/// What an ASCII letter matches under `IGNORECASE`, per engine, as a literal and inside a class.
#[derive(Debug, Deserialize)]
pub(crate) struct Folds {
    re_literal: BTreeMap<char, Vec<u32>>,
    re_class: BTreeMap<char, Vec<u32>>,
    mrab_literal: BTreeMap<char, Vec<u32>>,
    mrab_class: BTreeMap<char, Vec<u32>>,
}

/// Generous: Python has no limit, and a limit hit is reported, never treated as no match.
const BACKTRACK_LIMIT: usize = 100_000_000;

/// The tables a translation reads.
pub(crate) struct Syntax<'a> {
    pub unicode: &'a Unicode,
}

impl Syntax<'_> {
    /// Translate and compile `source`.
    pub(crate) fn compile(
        &self,
        source: &str,
        dialect: Dialect,
        flags: Flags,
    ) -> Result<Regex, Error> {
        let translated = self.translate(source, dialect, flags)?;
        RegexBuilder::new(&translated)
            .backtrack_limit(BACKTRACK_LIMIT)
            .build()
            .map_err(|e| Error::Regex {
                pattern: source.to_owned(),
                detail: e.to_string(),
            })
    }

    /// `source` anchored at the start, as `re.match` applies it.
    pub(crate) fn compile_prefix(
        &self,
        source: &str,
        dialect: Dialect,
        flags: Flags,
    ) -> Result<Regex, Error> {
        let translated = self.translate(source, dialect, flags)?;
        self.build_wrapped(source, &format!(r"\A(?:{translated})"))
    }

    /// `source` anchored at both ends, as `re.fullmatch` applies it.
    pub(crate) fn compile_full(
        &self,
        source: &str,
        dialect: Dialect,
        flags: Flags,
    ) -> Result<Regex, Error> {
        let translated = self.translate(source, dialect, flags)?;
        self.build_wrapped(source, &format!(r"\A(?:{translated})\z"))
    }

    fn build_wrapped(&self, source: &str, wrapped: &str) -> Result<Regex, Error> {
        RegexBuilder::new(wrapped)
            .backtrack_limit(BACKTRACK_LIMIT)
            .build()
            .map_err(|e| Error::Regex {
                pattern: source.to_owned(),
                detail: e.to_string(),
            })
    }

    /// The `fancy-regex` source for a Python pattern.
    pub(crate) fn translate(
        &self,
        source: &str,
        dialect: Dialect,
        flags: Flags,
    ) -> Result<String, Error> {
        Translator {
            syntax: self,
            dialect,
            flags,
            source,
            chars: source.chars().collect(),
            at: 0,
            out: String::with_capacity(source.len() * 4),
        }
        .run()
    }

    fn word(&self, dialect: Dialect) -> &Ranges {
        match dialect {
            Dialect::Re => &self.unicode.re_word,
            Dialect::Mrab => &self.unicode.mrab_word,
        }
    }

    fn digit(&self, dialect: Dialect) -> &Ranges {
        match dialect {
            Dialect::Re => &self.unicode.re_digit,
            Dialect::Mrab => &self.unicode.mrab_digit,
        }
    }

    fn fold(&self, dialect: Dialect, in_class: bool, letter: char) -> Option<&Vec<u32>> {
        let map = match (dialect, in_class) {
            (Dialect::Re, false) => &self.unicode.folds.re_literal,
            (Dialect::Re, true) => &self.unicode.folds.re_class,
            (Dialect::Mrab, false) => &self.unicode.folds.mrab_literal,
            (Dialect::Mrab, true) => &self.unicode.folds.mrab_class,
        };
        map.get(&letter)
    }
}

struct Translator<'s, 'a> {
    syntax: &'s Syntax<'a>,
    dialect: Dialect,
    flags: Flags,
    source: &'s str,
    chars: Vec<char>,
    at: usize,
    out: String,
}

fn push_ranges(out: &mut String, ranges: &[(u32, u32)]) {
    for &(lo, hi) in ranges {
        if lo == hi {
            let _ = write!(out, r"\x{{{lo:X}}}");
        } else {
            let _ = write!(out, r"\x{{{lo:X}}}-\x{{{hi:X}}}");
        }
    }
}

fn class_of(ranges: &[(u32, u32)]) -> String {
    let mut out = String::from("[");
    push_ranges(&mut out, ranges);
    out.push(']');
    out
}

impl Translator<'_, '_> {
    fn err(&self, detail: &str) -> Error {
        Error::Regex {
            pattern: self.source.to_owned(),
            detail: format!("{detail} at {}", self.at),
        }
    }

    fn peek(&self) -> Option<char> {
        self.chars.get(self.at).copied()
    }

    fn next(&mut self) -> Option<char> {
        let c = self.peek();
        self.at += 1;
        c
    }

    fn run(mut self) -> Result<String, Error> {
        if self.flags.dotall {
            self.out.push_str("(?s)");
        }
        if self.flags.multiline {
            self.out.push_str("(?m)");
        }
        while let Some(c) = self.next() {
            match c {
                '\\' => self.escape()?,
                '[' => self.class()?,
                '(' => self.group()?,
                ')' | '|' | '*' | '+' | '?' | '.' | '^' => self.out.push(c),
                '$' => self.dollar(),
                '{' => self.brace(),
                _ => self.literal(c),
            }
        }
        Ok(self.out)
    }

    fn dollar(&mut self) {
        if self.dialect == Dialect::Re && !self.flags.multiline {
            self.out.push_str(r"(?=\n?\z)");
        } else {
            self.out.push('$');
        }
    }

    /// A quantifier `{m}`, `{m,}`, `{m,n}` or `{,n}`; anything else is a literal `{`, as in Python.
    fn brace(&mut self) {
        let rest: String = self
            .chars
            .get(self.at..)
            .unwrap_or_default()
            .iter()
            .collect();
        let close = rest.find('}');
        let body = close.map(|i| &rest[..i]);
        let valid = body.is_some_and(|b| {
            let (lo, hi) = b.split_once(',').unwrap_or((b, b));
            !b.is_empty()
                && lo.chars().all(|c| c.is_ascii_digit())
                && hi.chars().all(|c| c.is_ascii_digit())
                && !(lo.is_empty() && hi.is_empty())
        });
        match (valid, body) {
            (true, Some(b)) => {
                let b = b.to_owned();
                self.at += b.chars().count() + 1;
                let b = if b.starts_with(',') {
                    format!("0{b}")
                } else {
                    b
                };
                let _ = write!(self.out, "{{{b}}}");
            }
            _ => self.literal('{'),
        }
    }

    fn group(&mut self) -> Result<(), Error> {
        if self.peek() != Some('?') {
            self.out.push('(');
            return Ok(());
        }
        let rest: String = self
            .chars
            .get(self.at..)
            .unwrap_or_default()
            .iter()
            .take(4)
            .collect();
        for opener in ["?:", "?=", "?!", "?<=", "?<!"] {
            if rest.starts_with(opener) {
                self.at += opener.len();
                self.out.push('(');
                self.out.push_str(opener);
                return Ok(());
            }
        }
        if rest.starts_with("?u)") {
            self.at += 3;
            return Ok(());
        }
        Err(self.err("unsupported group"))
    }

    fn escape(&mut self) -> Result<(), Error> {
        let Some(c) = self.next() else {
            return Err(self.err("trailing backslash"));
        };
        let d = self.dialect;
        if self.flags.native && matches!(c, 'd' | 'D' | 'w' | 'W' | 'b') {
            self.out.push('\\');
            self.out.push(c);
            return Ok(());
        }
        match c {
            'd' => self.out.push_str(&class_of(self.syntax.digit(d))),
            'D' => self
                .out
                .push_str(&class_of(&complement(self.syntax.digit(d)))),
            'w' => self.out.push_str(&class_of(self.syntax.word(d))),
            'W' => self
                .out
                .push_str(&class_of(&complement(self.syntax.word(d)))),
            's' => self.out.push_str(&class_of(&self.space())),
            'S' => self.out.push_str(&class_of(&complement(&self.space()))),
            'b' => {
                let w = class_of(self.syntax.word(d));
                let _ = write!(self.out, "(?:(?<={w})(?!{w})|(?<!{w})(?={w}))");
            }
            't' => self.literal('\t'),
            'n' => self.literal('\n'),
            _ if c.is_ascii_alphanumeric() => return Err(self.err("unsupported escape")),
            _ => self.literal(c),
        }
        Ok(())
    }

    fn space(&self) -> Ranges {
        // The `regex` module's `\s` is not used by any ported Presidio pattern.
        self.syntax.unicode.re_space.clone()
    }

    /// Every character `c` matches under the pattern's case rule, as ranges.
    fn variants(&self, c: char, in_class: bool) -> Ranges {
        let mut out = vec![(u32::from(c), u32::from(c))];
        if !self.flags.ignore_case {
            return out;
        }
        if c.is_ascii_alphabetic() {
            let other = if c.is_ascii_lowercase() {
                c.to_ascii_uppercase()
            } else {
                c.to_ascii_lowercase()
            };
            out.push((u32::from(other), u32::from(other)));
            if let Some(extra) = self.syntax.fold(self.dialect, in_class, c) {
                out.extend(extra.iter().map(|&cp| (cp, cp)));
            }
        } else {
            for v in c.to_lowercase().chain(c.to_uppercase()) {
                if v != c && c.to_lowercase().count() == 1 && c.to_uppercase().count() == 1 {
                    out.push((u32::from(v), u32::from(v)));
                }
            }
        }
        normalize(out)
    }

    fn literal(&mut self, c: char) {
        let v = self.variants(c, false);
        if v.len() == 1 && v.first().is_some_and(|&(lo, hi)| lo == hi) {
            let _ = write!(self.out, r"\x{{{:X}}}", u32::from(c));
        } else {
            self.out.push_str(&class_of(&v));
        }
    }

    /// One class member: an escape, a literal or a range; appended to `items`.
    fn class(&mut self) -> Result<(), Error> {
        let negated = self.peek() == Some('^');
        if negated {
            self.at += 1;
        }
        let mut items: Ranges = Vec::new();
        let mut natives: Vec<char> = Vec::new();
        let mut first = true;
        loop {
            let Some(c) = self.next() else {
                return Err(self.err("unterminated class"));
            };
            if c == ']' && !first {
                break;
            }
            first = false;
            let lo = match c {
                '\\' => match self.class_escape()? {
                    Member::Char(ch) => ch,
                    Member::Set(set) => {
                        items.extend(set);
                        continue;
                    }
                    Member::Native(n) => {
                        natives.push(n);
                        continue;
                    }
                },
                _ => c,
            };
            let is_range =
                self.peek() == Some('-') && self.chars.get(self.at + 1).is_some_and(|&n| n != ']');
            if is_range {
                self.at += 1;
                let hi = match self.next() {
                    Some('\\') => match self.class_escape()? {
                        Member::Char(ch) => ch,
                        Member::Set(_) | Member::Native(_) => {
                            return Err(self.err("class shorthand as a range end"));
                        }
                    },
                    Some(ch) => ch,
                    None => return Err(self.err("unterminated range")),
                };
                if hi < lo {
                    return Err(self.err("reversed range"));
                }
                for cp in u32::from(lo)..=u32::from(hi) {
                    match char::from_u32(cp) {
                        Some(ch) if self.flags.ignore_case && ch.is_alphabetic() => {
                            items.extend(self.variants(ch, true));
                        }
                        _ => items.push((cp, cp)),
                    }
                }
            } else {
                items.extend(self.variants(lo, true));
            }
        }
        let mut set = normalize(items);
        if !natives.is_empty() {
            self.out.push('[');
            if negated {
                self.out.push('^');
            }
            push_ranges(&mut self.out, &set);
            for n in natives {
                self.out.push('\\');
                self.out.push(n);
            }
            self.out.push(']');
            return Ok(());
        }
        if negated {
            set = complement(&set);
        }
        self.out.push_str(&class_of(&set));
        Ok(())
    }

    fn class_escape(&mut self) -> Result<Member, Error> {
        let Some(c) = self.next() else {
            return Err(self.err("trailing backslash"));
        };
        let d = self.dialect;
        if self.flags.native && matches!(c, 'd' | 'D' | 'w' | 'W') {
            return Ok(Member::Native(c));
        }
        Ok(match c {
            'd' => Member::Set(self.syntax.digit(d).clone()),
            'D' => Member::Set(complement(self.syntax.digit(d))),
            'w' => Member::Set(self.syntax.word(d).clone()),
            'W' => Member::Set(complement(self.syntax.word(d))),
            's' => Member::Set(self.space()),
            'S' => Member::Set(complement(&self.space())),
            't' => Member::Char('\t'),
            'n' => Member::Char('\n'),
            _ if c.is_ascii_alphanumeric() => return Err(self.err("unsupported class escape")),
            _ => Member::Char(c),
        })
    }
}

enum Member {
    Char(char),
    Set(Ranges),
    Native(char),
}
