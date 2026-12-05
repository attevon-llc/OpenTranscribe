//! Subword tokens to words by the dialogrs rule, used for Parakeet and the Nemotron streaming
//! model (spike S2 and S6).
//!
//! Ported from `dialogrs` 0.1.1 `src/words.rs` (Apache-2.0, <https://github.com/avencera/dialogrs>)
//! rather than depended on: dialogrs pulls in speakrs, which the ASR-only spikes must not link.
//! The rule is eight lines; the test below is the dialogrs fixture, so a drift from upstream is a
//! test failure.

use crate::hyp::HypWord;

/// A decoded subword token with its time span, as scriptrs' `TimedToken` reports it.
#[derive(Debug, Clone, PartialEq)]
pub struct TokenIn {
    /// Token text after SentencePiece cleanup; a leading space marks a word start.
    pub text: String,
    /// Start in seconds.
    pub start: f64,
    /// End in seconds.
    pub end: f64,
    /// Token confidence.
    pub confidence: f32,
}

/// Merges subword tokens into words: a token whose text starts with a space begins a word, any
/// other token (punctuation included) extends the word before it. A word's confidence is the
/// lowest of its tokens, so one doubtful piece flags the word.
#[must_use]
pub fn words_from_tokens(tokens: &[TokenIn]) -> Vec<HypWord> {
    let mut words: Vec<HypWord> = Vec::new();
    // a bare word-start token carries its boundary to the next piece
    let mut boundary = true;
    for token in tokens {
        boundary |= token.text.starts_with(' ');
        let text = token.text.trim_start();
        if text.is_empty() {
            continue;
        }
        match words.last_mut() {
            Some(word) if !boundary => {
                word.w.push_str(text);
                word.end = Some(token.end);
                word.p = word.p.map(|p| p.min(token.confidence));
            }
            _ => words.push(HypWord {
                w: text.to_owned(),
                start: Some(token.start),
                end: Some(token.end),
                speaker: None,
                p: Some(token.confidence),
            }),
        }
        boundary = false;
    }
    words
}

#[cfg(test)]
mod tests {
    use super::*;

    fn token(text: &str, start: f64, confidence: f32) -> TokenIn {
        TokenIn {
            text: text.to_owned(),
            start,
            end: start + 0.08,
            confidence,
        }
    }

    #[test]
    fn merges_pieces_and_punctuation_into_words() {
        let tokens = [
            token(" Good", 0.0, 0.9),
            token(" after", 0.2, 0.8),
            token("noon", 0.3, 0.6),
            token(",", 0.4, 0.95),
            token(" ", 0.6, 0.9),
            token("everyone", 0.7, 0.7),
        ];
        let words = words_from_tokens(&tokens);
        let texts: Vec<&str> = words.iter().map(|w| w.w.as_str()).collect();
        assert_eq!(texts, ["Good", "afternoon,", "everyone"]);
        assert_eq!(
            (words[1].start, words[1].end),
            (Some(0.2), Some(0.4 + 0.08))
        );
        assert_eq!(words[1].p, Some(0.6));
        assert_eq!(words[2].start, Some(0.7));
    }

    #[test]
    fn bare_space_token_carries_its_boundary_and_leading_punctuation_stays() {
        let words = words_from_tokens(&[
            token("(", 0.0, 0.9),
            token(" ", 0.1, 0.9),
            token("hi", 0.2, 0.9),
        ]);
        let texts: Vec<&str> = words.iter().map(|w| w.w.as_str()).collect();
        assert_eq!(texts, ["(", "hi"]);
        assert!(words_from_tokens(&[]).is_empty());
    }
}
