//! spaCy's rule-based tokenizer (`spacy/tokenizer.pyx`, spaCy 3.8.18), ported step by step.
//!
//! - [`Tokenizer::tokenize`] is `__call__` (`tokenizer.pyx:152-161`): `_tokenize_affixes` with
//!   special cases, then `_apply_special_cases`.
//! - Whitespace splitting is `_tokenize_affixes` (`:164-210`): runs of `str.isspace()` and of
//!   non-space characters become spans; a run that is exactly one `' '` is dropped and marks the
//!   previous token's trailing space.
//! - Each span is `_try_specials_and_cache` then `_tokenize` (`:332-367`):
//!   `_split_affixes` (`:369-452`) and `_attach_tokens` (`:454-511`).
//! - The final pass (`_apply_special_cases`, `_filter_special_spans`, `_prepare_special_spans`,
//!   `_retokenize_special_spans`, `:228-330`) finds every special case whose affix-split form
//!   occurs as a token sequence (the `PhraseMatcher` of `add_special_case`, `:612-614`,
//!   `matcher/phrasematcher.pyx:277-318`), keeps the longest, leftmost spans whose first and
//!   last tokens are unclaimed, and replaces a span with the rule's tokens when its text equals
//!   the rule.
//!
//! spaCy caches the tokens of each whitespace-delimited span (`_save_cached:513-531`); a span's
//! tokens are a pure function of its text, so this port memoises them too (a bounded memo), and the
//! lexemes, without changing any result. `token_match` and `url_match` are applied as in the
//! original.
//!
//! Character offsets (`idx`, lengths) are code points, as in Python; the [`Token`] also carries
//! byte offsets into the text.

use std::collections::{BTreeSet, HashMap};
use std::sync::{Arc, Mutex, PoisonError};

use crate::Error;
use crate::attrs::Attr;
use crate::lexeme::{Lexeme, Vocab};
use crate::package::{Package, SpecialToken};
use crate::regex_compat::{Mode, PyRegex};
use crate::strings::string_id;
use crate::unicode::is_space;

/// One token of a [`Doc`].
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Token {
    /// Offset of the first character, in code points (`Token.idx`).
    pub idx: usize,
    /// Byte offsets of the token in the document text.
    pub bytes: (usize, usize),
    /// Whether one space follows (`Token.whitespace_ == " "`).
    pub spacy: bool,
    /// The lexeme of the token's text.
    pub lex: Arc<Lexeme>,
    /// The norm a tokenizer exception sets, overriding the lexeme's: `(id, text)`.
    pub norm_override: Option<(u64, String)>,
}

impl Token {
    /// The token's NORM id (`Token.get_struct_attr(NORM)`, `token.pxd:41-45`).
    pub(crate) fn norm(&self) -> u64 {
        self.norm_override
            .as_ref()
            .map_or(self.lex.norm.id, |(id, _)| *id)
    }

    /// The token's NORM text (`Token.norm_`).
    pub fn norm_text(&self) -> &str {
        self.norm_override
            .as_ref()
            .map_or(self.lex.norm.text.as_str(), |(_, text)| text.as_str())
    }

    /// The value `Doc.to_array` gives for `attr`.
    pub(crate) fn attr(&self, attr: Attr) -> u64 {
        match attr {
            Attr::Orth => self.lex.orth.id,
            Attr::Lower => self.lex.lower.id,
            Attr::Norm => self.norm(),
            Attr::Prefix => self.lex.prefix.id,
            Attr::Suffix => self.lex.suffix.id,
            Attr::Shape => self.lex.shape.id,
            Attr::IsSpace => u64::from(self.lex.is_space),
            Attr::Spacy => u64::from(self.spacy),
            Attr::IsPunct => u64::from(self.lex.is_punct),
            Attr::IsStop => u64::from(self.lex.is_stop),
            Attr::LikeNum => u64::from(self.lex.like_num),
        }
    }

    /// The token's text.
    pub fn text(&self) -> &str {
        &self.lex.orth.text
    }
}

/// A tokenized text.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Doc {
    /// The input text.
    pub text: String,
    /// The tokens, in order.
    pub tokens: Vec<Token>,
}

impl Doc {
    /// `Doc.to_array([attr])`: one value per token.
    pub fn to_array(&self, attr: Attr) -> Vec<u64> {
        self.tokens.iter().map(|t| t.attr(attr)).collect()
    }
}

/// A token before its document offset is known: text, byte length, norm override.
#[derive(Debug, Clone)]
struct Piece {
    text: String,
    norm: Option<String>,
}

impl Piece {
    fn plain(text: &str) -> Self {
        Self {
            text: text.to_owned(),
            norm: None,
        }
    }

    fn special(tok: &SpecialToken) -> Self {
        Self {
            text: tok.orth.clone(),
            norm: tok.norm.clone(),
        }
    }
}

/// The tokenizer of en_core_web_sm 3.8.0.
#[derive(Debug)]
pub struct Tokenizer {
    vocab: Vocab,
    prefix: Option<PyRegex>,
    suffix: Option<PyRegex>,
    infix: Option<PyRegex>,
    token_match: Option<PyRegex>,
    url_match: Option<PyRegex>,
    specials: HashMap<String, Vec<SpecialToken>>,
    /// Matcher patterns by first token text: the token texts of each pattern.
    patterns: HashMap<String, Vec<Vec<String>>>,
    spans: Memo<Arc<[Piece]>>,
    lexemes: Memo<Arc<Lexeme>>,
}

/// Entries a memo holds before it starts over (spaCy's cache stops growing at 10,000).
const MEMO_CAPACITY: usize = 100_000;

/// A bounded memo of a pure function of a string.
#[derive(Debug)]
struct Memo<V> {
    map: Mutex<HashMap<String, V>>,
}

impl<V: Clone> Memo<V> {
    fn new() -> Self {
        Self {
            map: Mutex::new(HashMap::new()),
        }
    }

    fn get(&self, key: &str) -> Option<V> {
        let map = self.map.lock().unwrap_or_else(PoisonError::into_inner);
        map.get(key).cloned()
    }

    fn insert(&self, key: &str, value: V) {
        let mut map = self.map.lock().unwrap_or_else(PoisonError::into_inner);
        if map.len() >= MEMO_CAPACITY {
            map.clear();
        }
        map.insert(key.to_owned(), value);
    }
}

fn compile(source: Option<&String>, mode: Mode) -> Result<Option<PyRegex>, Error> {
    source.map(|s| PyRegex::compile(s, mode)).transpose()
}

fn char_len(s: &str) -> usize {
    s.chars().count()
}

/// The byte offset where the last `n` code points of `s` begin.
fn byte_offset_from_end(s: &str, n: usize) -> usize {
    if n == 0 {
        return s.len();
    }
    s.char_indices().rev().nth(n - 1).map_or(0, |(at, _)| at)
}

impl Tokenizer {
    /// Build the tokenizer from the package's `tokenizer` file and vocabulary.
    ///
    /// # Errors
    ///
    /// [`Error::Regex`] when a pattern does not translate or compile, or while tokenizing a
    /// special case for the matcher.
    pub fn from_package(package: &Package) -> Result<Self, Error> {
        let data = package.tokenizer_data();
        let mut tokenizer = Self {
            vocab: package.vocab(),
            prefix: compile(data.prefix_search.as_ref(), Mode::Search)?,
            suffix: compile(data.suffix_search.as_ref(), Mode::Search)?,
            infix: compile(data.infix_finditer.as_ref(), Mode::Search)?,
            token_match: compile(data.token_match.as_ref(), Mode::Match)?,
            url_match: compile(data.url_match.as_ref(), Mode::Match)?,
            specials: HashMap::new(),
            patterns: HashMap::new(),
            spans: Memo::new(),
            lexemes: Memo::new(),
        };
        // add_special_case (tokenizer.pyx:591-614), in sorted order.
        for (chunk, tokens) in &data.exceptions {
            tokenizer.specials.insert(chunk.clone(), tokens.clone());
            let in_matcher = !data.faster_heuristics
                || tokenizer.find_prefix(chunk)? != 0
                || !tokenizer.find_infix(chunk)?.is_empty()
                || tokenizer.find_suffix(chunk)? != 0
                || chunk.contains(' ');
            if in_matcher {
                let pattern: Vec<String> = tokenizer
                    .pieces(chunk, false)?
                    .into_iter()
                    .map(|(piece, _)| piece.text)
                    .collect();
                if let Some(first) = pattern.first() {
                    tokenizer
                        .patterns
                        .entry(first.clone())
                        .or_default()
                        .push(pattern);
                }
            }
        }
        Ok(tokenizer)
    }

    /// The vocabulary the tokenizer builds lexemes with.
    pub fn vocab(&self) -> &Vocab {
        &self.vocab
    }

    /// `find_prefix`: the prefix length in bytes (0 when none).
    fn find_prefix(&self, s: &str) -> Result<usize, Error> {
        Ok(match &self.prefix {
            Some(re) => re.find(s)?.map_or(0, |(a, b)| b - a),
            None => 0,
        })
    }

    /// `find_suffix`: the suffix length in code points (0 when none).
    fn find_suffix(&self, s: &str) -> Result<usize, Error> {
        Ok(match &self.suffix {
            Some(re) => re
                .find(s)?
                .map_or(0, |(a, b)| char_len(s.get(a..b).unwrap_or_default())),
            None => 0,
        })
    }

    fn find_infix(&self, s: &str) -> Result<Vec<(usize, usize)>, Error> {
        match &self.infix {
            Some(re) => re.find_all(s),
            None => Ok(Vec::new()),
        }
    }

    fn matches(re: Option<&PyRegex>, s: &str) -> Result<bool, Error> {
        Ok(match re {
            Some(re) => re.find(s)?.is_some(),
            None => false,
        })
    }

    fn special(&self, s: &str, with_special_cases: bool) -> Option<&Vec<SpecialToken>> {
        if with_special_cases {
            self.specials.get(s)
        } else {
            None
        }
    }

    /// Tokenize a text.
    ///
    /// # Errors
    ///
    /// [`Error::Regex`] when a pattern hits its backtracking limit.
    pub fn tokenize(&self, text: &str) -> Result<Doc, Error> {
        let pieces = self.pieces(text, true)?;
        let mut tokens = self.place(pieces);
        self.apply_special_cases(text, &mut tokens);
        Ok(Doc {
            text: text.to_owned(),
            tokens,
        })
    }

    /// `_tokenize_affixes`: pieces with their trailing-space flags.
    fn pieces(&self, text: &str, with_special_cases: bool) -> Result<Vec<(Piece, bool)>, Error> {
        let mut out: Vec<(Piece, bool)> = Vec::new();
        let mut chars = text.char_indices().peekable();
        let Some(&(_, first)) = chars.peek() else {
            return Ok(out);
        };
        let mut in_ws = is_space(first);
        let mut start = 0usize;
        for (at, uc) in chars {
            if is_space(uc) == in_ws {
                continue;
            }
            if start < at {
                let span = text.get(start..at).unwrap_or_default();
                self.tokenize_span(span, with_special_cases, &mut out)?;
            }
            if uc == ' ' {
                if let Some(last) = out.last_mut() {
                    last.1 = true;
                }
                start = at + 1;
            } else {
                start = at;
            }
            in_ws = !in_ws;
        }
        if start < text.len() {
            let span = text.get(start..).unwrap_or_default();
            self.tokenize_span(span, with_special_cases, &mut out)?;
            if let Some(last) = out.last_mut() {
                last.1 = text.ends_with(' ') && !in_ws;
            }
        }
        Ok(out)
    }

    /// `_try_specials_and_cache` on the whole span, else `_tokenize`, memoised.
    fn tokenize_span(
        &self,
        span: &str,
        with_special_cases: bool,
        out: &mut Vec<(Piece, bool)>,
    ) -> Result<(), Error> {
        if with_special_cases && let Some(pieces) = self.spans.get(span) {
            out.extend(pieces.iter().map(|p| (p.clone(), false)));
            return Ok(());
        }
        let mut pieces = Vec::new();
        self.compute_span(span, with_special_cases, &mut pieces)?;
        out.extend(pieces.iter().map(|p| (p.clone(), false)));
        if with_special_cases {
            self.spans.insert(span, pieces.into());
        }
        Ok(())
    }

    fn compute_span(
        &self,
        span: &str,
        with_special_cases: bool,
        out: &mut Vec<Piece>,
    ) -> Result<(), Error> {
        if let Some(special) = self.special(span, with_special_cases) {
            out.extend(special.iter().map(Piece::special));
            return Ok(());
        }
        let mut prefixes = Vec::new();
        let mut suffixes = Vec::new();
        let rest = self.split_affixes(span, &mut prefixes, &mut suffixes, with_special_cases)?;
        out.extend(prefixes.into_iter().map(Piece::plain));
        self.attach(rest, with_special_cases, out)?;
        out.extend(suffixes.into_iter().rev().map(Piece::plain));
        Ok(())
    }

    /// `_split_affixes`.
    fn split_affixes<'a>(
        &self,
        mut string: &'a str,
        prefixes: &mut Vec<&'a str>,
        suffixes: &mut Vec<&'a str>,
        with_special_cases: bool,
    ) -> Result<&'a str, Error> {
        let mut last_size = usize::MAX;
        while !string.is_empty() && string.len() != last_size {
            if Self::matches(self.token_match.as_ref(), string)? {
                break;
            }
            if self.special(string, with_special_cases).is_some() {
                break;
            }
            last_size = string.len();
            let pre_len = self.find_prefix(string)?;
            let (prefix, minus_pre) = string.split_at_checked(pre_len).unwrap_or((string, ""));
            if pre_len != 0
                && !minus_pre.is_empty()
                && self.special(minus_pre, with_special_cases).is_some()
            {
                prefixes.push(prefix);
                string = minus_pre;
                break;
            }
            // `string[-suf_len:]` counts code points from the end of the whole string, as
            // Python does even when `$` matched before a final newline.
            let suf_len = self.find_suffix(minus_pre)?;
            let cut = byte_offset_from_end(string, suf_len);
            let (minus_suf, suffix) = string.split_at_checked(cut).unwrap_or(("", string));
            if suf_len != 0
                && !minus_suf.is_empty()
                && self.special(minus_suf, with_special_cases).is_some()
            {
                suffixes.push(suffix);
                string = minus_suf;
                break;
            }
            if pre_len != 0 && suf_len != 0 && pre_len <= cut {
                prefixes.push(prefix);
                suffixes.push(suffix);
                string = string.get(pre_len..cut).unwrap_or_default();
            } else if pre_len != 0 {
                prefixes.push(prefix);
                string = minus_pre;
            } else if suf_len != 0 {
                suffixes.push(suffix);
                string = minus_suf;
            }
        }
        Ok(string)
    }

    /// The middle of `_attach_tokens`: special case, token/URL match, or infix split.
    fn attach(
        &self,
        string: &str,
        with_special_cases: bool,
        out: &mut Vec<Piece>,
    ) -> Result<(), Error> {
        if string.is_empty() {
            return Ok(());
        }
        if let Some(special) = self.special(string, with_special_cases) {
            out.extend(special.iter().map(Piece::special));
            return Ok(());
        }
        if Self::matches(self.token_match.as_ref(), string)?
            || Self::matches(self.url_match.as_ref(), string)?
        {
            out.push(Piece::plain(string));
            return Ok(());
        }
        let infixes = self.find_infix(string)?;
        if infixes.is_empty() {
            out.push(Piece::plain(string));
            return Ok(());
        }
        let mut start = 0usize;
        for (infix_start, infix_end) in infixes {
            if infix_start == 0 {
                continue;
            }
            if infix_start != start {
                out.push(Piece::plain(
                    string.get(start..infix_start).unwrap_or_default(),
                ));
            }
            if infix_start != infix_end {
                out.push(Piece::plain(
                    string.get(infix_start..infix_end).unwrap_or_default(),
                ));
            }
            start = infix_end;
        }
        let tail = string.get(start..).unwrap_or_default();
        if !tail.is_empty() {
            out.push(Piece::plain(tail));
        }
        Ok(())
    }

    fn token(&self, piece: Piece, idx: usize, byte: usize, spacy: bool) -> Token {
        let lex = self.lexemes.get(&piece.text).unwrap_or_else(|| {
            let lex = Arc::new(self.vocab.lexeme(&piece.text));
            self.lexemes.insert(&piece.text, Arc::clone(&lex));
            lex
        });
        let end = byte + piece.text.len();
        Token {
            idx,
            bytes: (byte, end),
            spacy,
            norm_override: piece.norm.map(|n| (string_id(&n), n)),
            lex,
        }
    }

    /// `Doc.push_back` (`tokens/doc.pyx:948-969`): each idx is the previous idx plus its
    /// length plus its trailing space.
    fn place(&self, pieces: Vec<(Piece, bool)>) -> Vec<Token> {
        let mut tokens = Vec::with_capacity(pieces.len());
        let (mut idx, mut byte) = (0usize, 0usize);
        for (piece, spacy) in pieces {
            let (len, blen) = (char_len(&piece.text), piece.text.len());
            tokens.push(self.token(piece, idx, byte, spacy));
            idx += len + usize::from(spacy);
            byte += blen + usize::from(spacy);
        }
        tokens
    }

    /// Every `(start, end)` token span equal to a matcher pattern.
    fn find_matches(&self, tokens: &[Token]) -> BTreeSet<(usize, usize)> {
        let mut found = BTreeSet::new();
        for (start, token) in tokens.iter().enumerate() {
            let Some(patterns) = self.patterns.get(token.text()) else {
                continue;
            };
            for pattern in patterns {
                let end = start + pattern.len();
                let Some(window) = tokens.get(start..end) else {
                    continue;
                };
                if window.iter().zip(pattern).all(|(t, p)| t.text() == p) {
                    found.insert((start, end));
                }
            }
        }
        found
    }

    /// `_apply_special_cases` with `_filter_special_spans` and `_retokenize_special_spans`.
    fn apply_special_cases(&self, text: &str, tokens: &mut Vec<Token>) {
        let mut spans: Vec<(usize, usize)> = self.find_matches(tokens).into_iter().collect();
        if spans.is_empty() {
            return;
        }
        // len_start_cmp: longer first, then the earlier start; a span is kept when neither its
        // first nor its last token was claimed by a kept span (tokenizer.pyx:281-295, 868-872).
        spans.sort_by(|a, b| (b.1 - b.0).cmp(&(a.1 - a.0)).then(a.0.cmp(&b.0)));
        let mut seen = BTreeSet::new();
        let mut kept = Vec::new();
        for (start, end) in spans {
            if !seen.contains(&start) && !seen.contains(&(end - 1)) {
                kept.push((start, end));
            }
            seen.extend(start..end);
        }
        kept.sort_unstable();
        let mut out = Vec::with_capacity(tokens.len());
        let mut cursor = 0usize;
        for (start, end) in kept {
            out.extend(
                tokens
                    .get(cursor..start)
                    .unwrap_or_default()
                    .iter()
                    .cloned(),
            );
            cursor = end;
            let span = tokens.get(start..end).unwrap_or_default();
            let (Some(first), Some(last)) = (span.first(), span.last()) else {
                continue;
            };
            let span_text = text.get(first.bytes.0..last.bytes.1).unwrap_or_default();
            let Some(rule) = self.specials.get(span_text) else {
                out.extend(span.iter().cloned());
                continue;
            };
            let (mut idx, mut byte) = (first.idx, first.bytes.0);
            let n = rule.len();
            for (j, tok) in rule.iter().enumerate() {
                let spacy = if j + 1 == n { last.spacy } else { false };
                let piece = Piece::special(tok);
                let (len, blen) = (char_len(&piece.text), piece.text.len());
                out.push(self.token(piece, idx, byte, spacy));
                idx += len;
                byte += blen;
            }
        }
        out.extend(tokens.get(cursor..).unwrap_or_default().iter().cloned());
        *tokens = out;
    }
}
