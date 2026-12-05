//! The two annotation passes of Kiss and Strunk (2006): decisions from the word type alone, then
//! decisions from a token and the one after it.

use super::params::PunktParams;
use super::words::{NUMBER, Token, tokenize_words};

const ORTHO_BEG_UC: u32 = 1 << 1;
const ORTHO_MID_UC: u32 = 1 << 2;
const ORTHO_UNK_UC: u32 = 1 << 3;
const ORTHO_BEG_LC: u32 = 1 << 4;
const ORTHO_MID_LC: u32 = 1 << 5;
const ORTHO_UNK_LC: u32 = 1 << 6;
const ORTHO_UC: u32 = ORTHO_BEG_UC + ORTHO_MID_UC + ORTHO_UNK_UC;
const ORTHO_LC: u32 = ORTHO_BEG_LC + ORTHO_MID_LC + ORTHO_UNK_LC;

/// What the orthographic heuristic says about a token starting a sentence.
#[derive(PartialEq, Eq)]
enum StartsSentence {
    Yes,
    No,
    Unknown,
}

/// Whether `context` holds a sentence break that is not on its last token
/// (`text_contains_sentbreak`).
pub(super) fn contains_sentbreak(params: &PunktParams, context: &[char]) -> bool {
    let mut tokens = tokenize_words(context);
    tokens.iter_mut().for_each(|t| first_pass(params, t));
    for k in 0..tokens.len().saturating_sub(1) {
        let (head, tail) = tokens.split_at_mut(k + 1);
        second_pass(params, &mut head[k], &tail[0]);
    }
    let last = tokens.len().saturating_sub(1);
    tokens[..last].iter().any(|t| t.sentbreak)
}

/// Decisions from the type alone: a bare `.`, `?` or `!` breaks; two or more periods are an
/// ellipsis; a word ending in a period is an abbreviation if known, else a break.
fn first_pass(params: &PunktParams, token: &mut Token) {
    if matches!(token.text.as_str(), "." | "?" | "!") {
        token.sentbreak = true;
    } else if token.is_ellipsis() {
        token.ellipsis = true;
    } else if token.period_final && !token.text.ends_with("..") {
        let stem = token.text[..token.text.len() - 1].to_lowercase();
        let tail = stem.rsplit('-').next().unwrap_or_default();
        if params.abbrev_types.contains(&stem) || params.abbrev_types.contains(tail) {
            token.abbr = true;
        } else {
            token.sentbreak = true;
        }
    }
}

/// Decisions from a token and its successor: collocations, then the orthographic and
/// frequent-sentence-starter heuristics for abbreviations, initials and ordinals. Changes `first`
/// only.
fn second_pass(params: &PunktParams, first: &mut Token, next: &Token) {
    if !first.period_final {
        return;
    }
    let kind = first.kind_no_period().to_owned();
    let next_kind = next.kind_no_sentperiod();
    let initial = first.is_initial();

    if params
        .collocations
        .contains(&(kind.clone(), next_kind.to_owned()))
    {
        first.sentbreak = false;
        first.abbr = true;
        return;
    }
    if (first.abbr || first.ellipsis) && !initial {
        if starts_sentence(params, next) == StartsSentence::Yes {
            first.sentbreak = true;
            return;
        }
        if next.first_upper() && params.sent_starters.contains(next_kind) {
            first.sentbreak = true;
            return;
        }
    }
    if initial || kind == NUMBER {
        let verdict = starts_sentence(params, next);
        if verdict == StartsSentence::No {
            first.sentbreak = false;
            first.abbr = true;
            return;
        }
        let context = params.ortho_context.get(next_kind).copied().unwrap_or(0);
        if verdict == StartsSentence::Unknown
            && initial
            && next.first_upper()
            && context & ORTHO_LC == 0
        {
            first.sentbreak = false;
            first.abbr = true;
        }
    }
}

/// The orthographic heuristic: does this token start a sentence?
fn starts_sentence(params: &PunktParams, token: &Token) -> StartsSentence {
    if matches!(token.text.as_str(), ";" | ":" | "," | "." | "!" | "?") {
        return StartsSentence::No;
    }
    let context = params
        .ortho_context
        .get(token.kind_no_sentperiod())
        .copied()
        .unwrap_or(0);
    if token.first_upper() && context & ORTHO_LC != 0 && context & ORTHO_MID_UC == 0 {
        return StartsSentence::Yes;
    }
    if token.first_lower() && (context & ORTHO_UC != 0 || context & ORTHO_BEG_LC == 0) {
        return StartsSentence::No;
    }
    StartsSentence::Unknown
}

#[cfg(test)]
mod tests {
    use super::*;

    fn params() -> PunktParams {
        let mut p = PunktParams::default();
        p.abbrev_types.insert("dr".into());
        p.abbrev_types.insert("p.m".into());
        p.sent_starters.insert("he".into());
        p.collocations.insert(("u.s".into(), "policy".into()));
        p.ortho_context.insert("smith".into(), ORTHO_MID_UC);
        p.ortho_context
            .insert("he".into(), ORTHO_BEG_UC | ORTHO_MID_LC);
        p
    }

    fn breaks(text: &str) -> bool {
        contains_sentbreak(&params(), &text.chars().collect::<Vec<_>>())
    }

    #[test]
    fn a_period_after_an_ordinary_word_breaks_before_the_next_token() {
        assert!(breaks("home. He"));
        assert!(
            !breaks("home."),
            "the last token's break needs a token after it"
        );
    }

    #[test]
    fn a_known_abbreviation_does_not_break_before_a_name() {
        assert!(!breaks("Dr. Smith"));
    }

    #[test]
    fn a_frequent_sentence_starter_after_an_abbreviation_breaks() {
        assert!(breaks("p.m. He"));
    }

    #[test]
    fn a_collocation_does_not_break() {
        assert!(!breaks("U.S. policy"));
    }

    #[test]
    fn an_initial_before_a_capitalised_unknown_word_does_not_break() {
        assert!(!breaks("J. Bach"));
    }
}
