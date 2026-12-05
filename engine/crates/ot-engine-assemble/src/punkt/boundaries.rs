//! Candidate sentence ends, the slices between the accepted ones, and the realignment of closing
//! punctuation (`_match_potential_end_contexts`, `_slices_from_text`, `_realign_boundaries`).

use super::annotate::contains_sentbreak;
use super::params::PunktParams;
use super::words::is_non_word;
use crate::text::is_py_space;

/// A sentence-final character with what follows it (`period_context_re` match).
struct Candidate {
    /// Index of the `.`, `?` or `!`.
    at: usize,
    /// Start of the next token when whitespace follows.
    next_tok: Option<usize>,
    /// The end of what the lookahead covers (`after_tok`).
    after_end: usize,
}

/// Every `.`, `?` or `!` followed by punctuation, or by whitespace and another token.
fn candidates(text: &[char]) -> Vec<Candidate> {
    let mut found = Vec::new();
    for (at, &c) in text.iter().enumerate() {
        if !matches!(c, '.' | '?' | '!') {
            continue;
        }
        let after = at + 1;
        match text.get(after) {
            Some(&n) if is_non_word(n) => found.push(Candidate {
                at,
                next_tok: None,
                after_end: after + 1,
            }),
            Some(&n) if n.is_whitespace() => {
                let start = after
                    + text[after..]
                        .iter()
                        .take_while(|c| c.is_whitespace())
                        .count();
                if start < text.len() {
                    let end = start
                        + text[start..]
                            .iter()
                            .take_while(|c| !c.is_whitespace())
                            .count();
                    found.push(Candidate {
                        at,
                        next_tok: Some(start),
                        after_end: end,
                    });
                }
            }
            _ => {}
        }
    }
    found
}

/// The slice of the word before a candidate, found from the last ASCII whitespace; consecutive
/// candidates in one word share it, and only the last of them is kept.
fn contexts(text: &[char]) -> Vec<(Candidate, Vec<char>)> {
    let mut out = Vec::new();
    let mut previous: Option<Candidate> = None;
    let (mut prev_start, mut prev_stop) = (0, 0);
    let context_of = |c: &Candidate, start: usize, stop: usize| -> Vec<char> {
        let mut context = text[start..stop].to_vec();
        context.extend_from_slice(&text[c.at..c.after_end]);
        context
    };
    for candidate in candidates(text) {
        let before = &text[prev_stop..candidate.at];
        let last_space = before
            .iter()
            .rposition(|c| matches!(c, ' ' | '\t' | '\n' | '\r' | '\u{b}' | '\u{c}'))
            .unwrap_or(0);
        let word_start = if last_space == 0 {
            prev_start
        } else {
            last_space + prev_stop + 1
        };
        if let Some(prev) = previous.take()
            && prev_stop <= word_start
        {
            let context = context_of(&prev, prev_start, prev_stop);
            out.push((prev, context));
        }
        (prev_start, prev_stop) = (word_start, candidate.at);
        previous = Some(candidate);
    }
    if let Some(prev) = previous {
        let context = context_of(&prev, prev_start, prev_stop);
        out.push((prev, context));
    }
    out
}

/// The sentences as `(start, end)` slices before boundary realignment.
pub(super) fn slices_from_text(params: &PunktParams, text: &[char]) -> Vec<(usize, usize)> {
    let mut slices = Vec::new();
    let mut last_break = 0;
    for (candidate, context) in contexts(text) {
        if contains_sentbreak(params, &context) {
            slices.push((last_break, candidate.at + 1));
            last_break = candidate.next_tok.unwrap_or(candidate.at + 1);
        }
    }
    let kept = text
        .iter()
        .rposition(|&c| !is_py_space(c))
        .map_or(0, |i| i + 1);
    slices.push((last_break, kept));
    slices
}

/// Pulls closing punctuation that follows a sentence's period (`(Sent1.) Sent2.`) back into
/// that sentence.
pub(super) fn realign_boundaries(text: &[char], slices: &[(usize, usize)]) -> Vec<(usize, usize)> {
    let mut out = Vec::with_capacity(slices.len());
    let mut realign = 0;
    for (k, &(start, stop)) in slices.iter().enumerate() {
        let current = (start + realign, stop);
        let Some(&(next_start, next_stop)) = slices.get(k + 1) else {
            if current.0 < current.1 {
                out.push(current);
            }
            continue;
        };
        if let Some((closers, consumed)) = closing_run(&text[next_start..next_stop]) {
            out.push((current.0, next_start + closers));
            realign = consumed;
        } else {
            realign = 0;
            if current.0 < current.1 {
                out.push(current);
            }
        }
    }
    out
}

/// `re_boundary_realignment.match`: a run of closing quotes and brackets, followed by whitespace,
/// by `--`, or by the end of the line. Gives the run's length and how much the match consumed.
fn closing_run(s: &[char]) -> Option<(usize, usize)> {
    let closers = s
        .iter()
        .take_while(|c| {
            matches!(
                c,
                '"' | '\''
                    | ')'
                    | ']'
                    | '}'
                    | '\u{2018}'
                    | '\u{2019}'
                    | '\u{201c}'
                    | '\u{201d}'
                    | '\u{ab}'
                    | '\u{bb}'
            )
        })
        .count();
    if closers == 0 {
        return None;
    }
    let spaces = s[closers..]
        .iter()
        .take_while(|c| c.is_whitespace())
        .count();
    if spaces > 0 {
        return Some((closers, closers + spaces));
    }
    let dashes = s[closers..].starts_with(&['-', '-']);
    let line_end = s.get(closers).is_none_or(|&c| c == '\n');
    (dashes || line_end).then_some((closers, closers))
}
