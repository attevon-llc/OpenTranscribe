//! Python `re` patterns on `fancy-regex`, with Python's matching semantics.
//!
//! spaCy stores its tokenizer patterns as Python `re` source (`Tokenizer.from_bytes`,
//! `tokenizer.pyx:820-833` compiles them with no flags). They use look-ahead and look-behind,
//! which the `regex` crate lacks, so they run on `fancy-regex` 0.21 (which delegates the parts
//! without look-around to `regex`). The syntax differs where it matters, so a pattern is
//! **translated**, never passed through:
//!
//! - `\w`, `\d`, `\s` and their negations become explicit classes from CPython's own tables
//!   (`sre` uses `Py_UNICODE_ISALNUM || '_'`, `Py_UNICODE_ISDECIMAL`, `Py_UNICODE_ISSPACE`);
//!   Rust's are defined differently (`\w` includes combining marks) and on another Unicode.
//! - Every literal character is written as `\x{HEX}`, so no character means something else to
//!   the Rust parser (`#`, `&&`, `~` and `-` in classes, `{`).
//! - `.` is `[^\n]`; `\Z` is `\z`; a `{` that is not a valid quantifier is a literal, as in Python.
//! - `$` (no MULTILINE) matches at the end **or before a final newline**. It is compiled twice:
//!   as `\z` for text without a newline, where the two are the same, and as `(?=\n?\z)`
//!   otherwise, so the common case keeps the fast delegated path.
//!
//! Constructs the en_core_web_sm patterns do not use (back-references, `\b`, conditionals,
//! inline flags other than `(?u)`) are rejected with [`Error::Regex`] rather than guessed.
//!
//! Offsets are byte offsets into the haystack; callers convert where spaCy counts code points.

use std::fmt::Write as _;

use fancy_regex::{Regex, RegexBuilder};

use crate::Error;
use crate::unicode::tables::{RE_DIGIT, RE_SPACE, RE_WORD};

/// How a compiled pattern is applied, mirroring the bound method spaCy stores.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Mode {
    /// `re.compile(p).search` / `.finditer`: anywhere in the text.
    Search,
    /// `re.compile(p).match`: anchored at the start of the text.
    Match,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Dollar {
    EndOfText,
    Python,
}

/// Generous: Python's `re` has no limit, and a limit hit is reported, never treated as no match.
const BACKTRACK_LIMIT: usize = 100_000_000;

/// A Python `re` pattern compiled for `fancy-regex`.
#[derive(Debug)]
pub struct PyRegex {
    source: String,
    plain: Regex,
    before_newline: Option<Regex>,
}

/// One match: byte offsets `start..end`.
pub type Span = (usize, usize);

impl PyRegex {
    /// Translate and compile a Python pattern.
    ///
    /// # Errors
    ///
    /// [`Error::Regex`] when the pattern uses a construct this translator rejects or the
    /// translation does not compile.
    pub fn compile(source: &str, mode: Mode) -> Result<Self, Error> {
        let build = |dollar| -> Result<Regex, Error> {
            let body = translate(source, dollar)?;
            let full = match mode {
                Mode::Search => body,
                Mode::Match => format!(r"\A(?:{body})"),
            };
            RegexBuilder::new(&full)
                .backtrack_limit(BACKTRACK_LIMIT)
                .build()
                .map_err(|e| regex_error(source, &e.to_string()))
        };
        let plain = build(Dollar::EndOfText)?;
        let before_newline = if has_dollar(source) {
            Some(build(Dollar::Python)?)
        } else {
            None
        };
        Ok(Self {
            source: source.to_owned(),
            plain,
            before_newline,
        })
    }

    /// The Python source of the pattern.
    pub fn source(&self) -> &str {
        &self.source
    }

    fn for_text(&self, text: &str) -> &Regex {
        match &self.before_newline {
            Some(re) if text.contains('\n') => re,
            _ => &self.plain,
        }
    }

    /// `search` (or `match`, by [`Mode`]): the leftmost-first match, if any.
    ///
    /// # Errors
    ///
    /// [`Error::Regex`] when the backtracking limit is hit.
    pub fn find(&self, text: &str) -> Result<Option<Span>, Error> {
        self.find_from(text, 0)
    }

    fn find_from(&self, text: &str, pos: usize) -> Result<Option<Span>, Error> {
        self.for_text(text)
            .find_from_pos(text, pos)
            .map(|m| m.map(|m| (m.start(), m.end())))
            .map_err(|e| regex_error(&self.source, &e.to_string()))
    }

    /// `finditer`: successive non-overlapping matches, left to right. After an empty match the
    /// search resumes one character later (Python would first try a non-empty match at the same
    /// position; no en_core_web_sm infix can match empty).
    ///
    /// # Errors
    ///
    /// [`Error::Regex`] when the backtracking limit is hit.
    pub fn find_all(&self, text: &str) -> Result<Vec<Span>, Error> {
        let mut out = Vec::new();
        let mut pos = 0;
        while pos <= text.len() {
            let Some((start, end)) = self.find_from(text, pos)? else {
                break;
            };
            out.push((start, end));
            pos = if end > start {
                end
            } else {
                end + text
                    .get(end..)
                    .and_then(|t| t.chars().next())
                    .map_or(1, char::len_utf8)
            };
        }
        Ok(out)
    }
}

fn regex_error(source: &str, detail: &str) -> Error {
    let head: String = source.chars().take(60).collect();
    Error::Regex {
        pattern: head,
        detail: detail.to_owned(),
    }
}

/// Whether `$` occurs outside a character class and not escaped.
fn has_dollar(source: &str) -> bool {
    let mut chars = source.chars();
    let mut in_class = false;
    while let Some(c) = chars.next() {
        match c {
            '\\' => {
                chars.next();
            }
            '[' if !in_class => in_class = true,
            ']' if in_class => in_class = false,
            '$' if !in_class => return true,
            _ => {}
        }
    }
    false
}

fn push_char(out: &mut String, c: char) {
    let _ = write!(out, "\\x{{{:X}}}", u32::from(c));
}

fn push_ranges(out: &mut String, ranges: &[(u32, u32)]) {
    for &(lo, hi) in ranges {
        if lo == hi {
            let _ = write!(out, "\\x{{{lo:X}}}");
        } else {
            let _ = write!(out, "\\x{{{lo:X}}}-\\x{{{hi:X}}}");
        }
    }
}

/// A class escape's table, and whether it is negated.
fn class_escape(c: char) -> Option<(&'static [(u32, u32)], bool)> {
    match c {
        'w' => Some((RE_WORD, false)),
        'W' => Some((RE_WORD, true)),
        'd' => Some((RE_DIGIT, false)),
        'D' => Some((RE_DIGIT, true)),
        's' => Some((RE_SPACE, false)),
        'S' => Some((RE_SPACE, true)),
        _ => None,
    }
}

/// A single-character escape (`sre_parse` `ESCAPES` and the hex forms); `in_class` makes `\b`
/// a backspace.
fn char_escape(
    c: char,
    rest: &mut std::iter::Peekable<std::str::Chars<'_>>,
    in_class: bool,
) -> Result<Option<char>, String> {
    let hex = |rest: &mut std::iter::Peekable<std::str::Chars<'_>>, n: usize| {
        let digits: String = (0..n).filter_map(|_| rest.next()).collect();
        u32::from_str_radix(&digits, 16)
            .ok()
            .filter(|_| digits.len() == n)
            .and_then(char::from_u32)
            .ok_or_else(|| format!("bad \\{c} escape"))
    };
    Ok(Some(match c {
        'n' => '\n',
        't' => '\t',
        'r' => '\r',
        'f' => '\u{c}',
        'v' => '\u{b}',
        'a' => '\u{7}',
        'b' if in_class => '\u{8}',
        '0' => '\0',
        'x' => hex(rest, 2)?,
        'u' => hex(rest, 4)?,
        'U' => hex(rest, 8)?,
        c if c.is_ascii_alphanumeric() => return Ok(None),
        c => c,
    }))
}

fn translate(source: &str, dollar: Dollar) -> Result<String, Error> {
    translate_inner(source, dollar).map_err(|detail| regex_error(source, &detail))
}

fn translate_inner(source: &str, dollar: Dollar) -> Result<String, String> {
    let mut out = String::with_capacity(source.len() * 2);
    let mut rest = source.chars().peekable();
    if source.starts_with("(?u)") {
        rest.nth(3);
    }
    while let Some(c) = rest.next() {
        match c {
            '\\' => {
                let e = rest.next().ok_or("trailing backslash")?;
                if let Some((table, negated)) = class_escape(e) {
                    out.push_str(if negated { "[^" } else { "[" });
                    push_ranges(&mut out, table);
                    out.push(']');
                } else if e == 'A' {
                    out.push_str(r"\A");
                } else if e == 'Z' {
                    out.push_str(r"\z");
                } else {
                    match char_escape(e, &mut rest, false)? {
                        Some(lit) => push_char(&mut out, lit),
                        None => return Err(format!("unsupported escape \\{e}")),
                    }
                }
            }
            '[' => translate_class(&mut rest, &mut out)?,
            '(' => translate_group(&mut rest, &mut out)?,
            ')' | '|' | '*' | '+' | '?' | '^' => out.push(c),
            '$' => out.push_str(match dollar {
                Dollar::EndOfText => r"\z",
                Dollar::Python => r"(?=\n?\z)",
            }),
            '.' => out.push_str(r"[^\n]"),
            '{' => translate_brace(&mut rest, &mut out),
            c => push_char(&mut out, c),
        }
        if matches!(c, '*' | '+' | '?' | '}') && rest.peek() == Some(&'+') {
            return Err("possessive quantifiers are not supported".into());
        }
    }
    Ok(out)
}

fn translate_group(
    rest: &mut std::iter::Peekable<std::str::Chars<'_>>,
    out: &mut String,
) -> Result<(), String> {
    if rest.peek() != Some(&'?') {
        out.push_str("(?:");
        return Ok(());
    }
    rest.next();
    match rest.next() {
        Some(':') => out.push_str("(?:"),
        Some('=') => out.push_str("(?="),
        Some('!') => out.push_str("(?!"),
        Some('<') => match rest.next() {
            Some('=') => out.push_str("(?<="),
            Some('!') => out.push_str("(?<!"),
            _ => return Err("named groups (?<name>) are not supported".into()),
        },
        Some('P') if rest.peek() == Some(&'<') => {
            for c in rest.by_ref() {
                if c == '>' {
                    break;
                }
            }
            out.push_str("(?:");
        }
        other => return Err(format!("unsupported group (?{})", other.unwrap_or(' '))),
    }
    Ok(())
}

/// `{m}`, `{m,}`, `{,n}`, `{m,n}` as a quantifier; anything else is a literal `{` (sre_parse).
fn translate_brace(rest: &mut std::iter::Peekable<std::str::Chars<'_>>, out: &mut String) {
    let lookahead: String = rest.clone().take_while(|c| *c != '}').collect();
    let closed = rest.clone().nth(lookahead.chars().count()) == Some('}');
    let valid = closed
        && !lookahead.is_empty()
        && lookahead.chars().all(|c| c.is_ascii_digit() || c == ',')
        && lookahead.matches(',').count() <= 1
        && lookahead != ",";
    if !valid {
        push_char(out, '{');
        return;
    }
    for _ in 0..=lookahead.chars().count() {
        rest.next();
    }
    match lookahead.split_once(',') {
        Some(("", hi)) => {
            let _ = write!(out, "{{0,{hi}}}");
        }
        Some((lo, hi)) => {
            let _ = write!(out, "{{{lo},{hi}}}");
        }
        None => {
            let _ = write!(out, "{{{lookahead}}}");
        }
    }
}

enum ClassItem {
    Char(char),
    Table(&'static [(u32, u32)], bool),
}

fn class_item(
    c: char,
    rest: &mut std::iter::Peekable<std::str::Chars<'_>>,
) -> Result<ClassItem, String> {
    if c != '\\' {
        return Ok(ClassItem::Char(c));
    }
    let e = rest.next().ok_or("trailing backslash in class")?;
    if let Some((table, negated)) = class_escape(e) {
        return Ok(ClassItem::Table(table, negated));
    }
    char_escape(e, rest, true)?
        .map(ClassItem::Char)
        .ok_or_else(|| format!("unsupported escape \\{e} in class"))
}

fn translate_class(
    rest: &mut std::iter::Peekable<std::str::Chars<'_>>,
    out: &mut String,
) -> Result<(), String> {
    out.push('[');
    if rest.peek() == Some(&'^') {
        rest.next();
        out.push('^');
    }
    let mut first = true;
    loop {
        let c = rest.next().ok_or("unterminated character class")?;
        if c == ']' && !first {
            break;
        }
        first = false;
        match class_item(c, rest)? {
            ClassItem::Table(table, negated) => {
                out.push_str(if negated { "[^" } else { "[" });
                push_ranges(out, table);
                out.push(']');
            }
            ClassItem::Char(lo) => {
                let is_range =
                    rest.peek() == Some(&'-') && rest.clone().nth(1).is_some_and(|n| n != ']');
                if !is_range {
                    push_char(out, lo);
                    continue;
                }
                rest.next();
                let hi_raw = rest.next().ok_or("unterminated range")?;
                let ClassItem::Char(hi) = class_item(hi_raw, rest)? else {
                    return Err("bad character range".into());
                };
                if hi < lo {
                    return Err("bad character range".into());
                }
                push_char(out, lo);
                out.push('-');
                push_char(out, hi);
            }
        }
    }
    out.push(']');
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn search(p: &str, t: &str) -> Option<Span> {
        PyRegex::compile(p, Mode::Search).ok()?.find(t).ok()?
    }

    #[test]
    fn look_around_and_classes() {
        let infix = r"(?<=[0-9])[+\-\*^](?=[0-9-])";
        assert_eq!(search(infix, "3+4"), Some((1, 2)));
        assert_eq!(search(infix, "a+4"), None);
        assert_eq!(search(r"\w+", "é\u{301}x"), Some((0, 2)));
        assert_eq!(search(r"[\w\-]+", "_a-b c"), Some((0, 4)));
        assert_eq!(search(r"\d{2,}", "a1 23"), Some((3, 5)));
        assert_eq!(search(r"a{,2}b", "aab"), Some((0, 3)));
        assert_eq!(search(r"a{x}", "a{x}"), Some((0, 4)));
        assert_eq!(search(r"\U0001F600", "x😀"), Some((1, 5)));
    }

    #[test]
    fn dollar_matches_before_a_final_newline_as_in_python() {
        assert_eq!(search(r",$", "a,"), Some((1, 2)));
        assert_eq!(search(r",$", "a,\n"), Some((1, 2)));
        assert_eq!(search(r",$", "a,\n\n"), None);
        assert_eq!(search(r",$", "a,b"), None);
    }

    #[test]
    fn match_mode_is_anchored() -> Result<(), Error> {
        let re = PyRegex::compile("b", Mode::Match)?;
        assert_eq!(re.find("ab")?, None);
        assert_eq!(re.find("ba")?, Some((0, 1)));
        Ok(())
    }

    #[test]
    fn unsupported_constructs_are_errors() {
        for p in [r"(a)\1", r"\bword", r"(?i)a", r"a*+"] {
            assert!(PyRegex::compile(p, Mode::Search).is_err(), "{p}");
        }
    }
}
