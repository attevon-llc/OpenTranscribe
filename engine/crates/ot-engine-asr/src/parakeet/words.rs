//! Parakeet tokens to words and segments (`words.rs`).
//!
//! scriptrs reports SentencePiece tokens on an 80 ms grid. The word rule is `dialogrs` 0.1.1's
//! `words.rs` (Apache-2.0, <https://github.com/avencera/dialogrs>; see `NOTICE`): a token whose
//! text starts with a space opens a word, every other token (punctuation included) extends the
//! word before it. A word starts with its first token and its probability is the mean of its
//! tokens' confidences. It ends with its last spoken token: trailing punctuation does not move
//! the end, because the models emit a punctuation mark when they have decided it, up to several
//! chunks after the word (the streaming model put the comma of "Hello," 0.8 s after the word),
//! so its time is a decision time, not a time in the audio. A word of punctuation only ends
//! with its last token. This one rule (here, not in a second copy) serves batch and live.
//!
//! The rule is reimplemented here, not depended on: dialogrs links speakrs, which the ASR crate
//! must not pull in. The tests below are dialogrs' fixtures plus the cases scriptrs 0.5.1 adds.

use crate::calibration::MIN_WORD_S;
#[cfg(any(test, feature = "parakeet-backend"))]
use crate::types::Segment;
use crate::types::Word;

/// One decoded token of a slice, as scriptrs' `TimedToken` reports it, in slice time.
#[derive(Debug, Clone, PartialEq)]
pub struct Token {
    /// Token text after SentencePiece clean-up; a leading space marks a word start.
    pub text: String,
    /// Start, seconds from the start of the slice.
    pub start_s: f64,
    /// End, seconds from the start of the slice.
    pub end_s: f64,
    /// The model's confidence in the token, [0, 1].
    pub confidence: f32,
}

/// How words are grouped into segments.
#[cfg(any(test, feature = "parakeet-backend"))]
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct SegmentRules {
    /// A segment ends after a word that ends a sentence (`.`, `?`, `!`, `…` and their CJK forms).
    pub split_on_sentence_end: bool,
    /// The longest a segment may run, seconds; the word that would pass it opens the next one.
    pub max_segment_s: f64,
}

#[cfg(any(test, feature = "parakeet-backend"))]
impl Default for SegmentRules {
    fn default() -> Self {
        Self {
            split_on_sentence_end: true,
            max_segment_s: 30.0,
        }
    }
}

/// Merges tokens into words (module docs). Times are kept as the tokens carry them, except that
/// a word never ends before it starts and never starts before the word before it: scriptrs
/// 0.5.1 reports tokens at a window seam with the earlier window's clock.
#[must_use]
pub fn words_from_tokens(tokens: &[Token]) -> Vec<Word> {
    let mut words: Vec<Open> = Vec::new();
    // A bare space token carries its boundary to the next piece; the stream starts on one.
    let mut boundary = true;
    for token in tokens {
        boundary |= token.text.starts_with(' ');
        let text = token.text.trim_start();
        if text.is_empty() {
            continue;
        }
        match words.last_mut() {
            Some(word) if !boundary => word.extend(text, token),
            _ => words.push(Open::new(text, token)),
        }
        boundary = false;
    }
    let mut out: Vec<Word> = Vec::with_capacity(words.len());
    for open in words {
        let mut word = open.close();
        if let Some(prev) = out.last() {
            word.start_s = word.start_s.max(prev.start_s);
        }
        word.end_s = word.end_s.max(word.start_s + MIN_WORD_S);
        out.push(word);
    }
    out
}

/// A word being built: its text, its times and the confidences of its tokens so far.
struct Open {
    text: String,
    start_s: f64,
    /// The end of its last token.
    end_s: f64,
    /// The end of its last token that is not punctuation only.
    spoken_end_s: Option<f64>,
    confidence_sum: f64,
    pieces: u32,
}

/// Whether a token's text is punctuation (or symbols) only: no letter, digit or other character a
/// voice says.
fn punctuation_only(text: &str) -> bool {
    text.chars().all(|c| !c.is_alphanumeric())
}

impl Open {
    fn new(text: &str, token: &Token) -> Self {
        Self {
            text: format!(" {text}"),
            start_s: token.start_s,
            end_s: token.end_s,
            spoken_end_s: (!punctuation_only(text)).then_some(token.end_s),
            confidence_sum: f64::from(token.confidence),
            pieces: 1,
        }
    }

    fn extend(&mut self, text: &str, token: &Token) {
        self.text.push_str(text);
        self.end_s = token.end_s;
        if !punctuation_only(text) {
            self.spoken_end_s = Some(token.end_s);
        }
        self.confidence_sum += f64::from(token.confidence);
        self.pieces += 1;
    }

    #[expect(
        clippy::cast_possible_truncation,
        reason = "a mean of values in [0, 1] fits f32"
    )]
    fn close(self) -> Word {
        let mean = self.confidence_sum / f64::from(self.pieces);
        Word {
            text: self.text,
            start_s: self.start_s,
            end_s: self.spoken_end_s.unwrap_or(self.end_s),
            probability: (mean as f32).clamp(0.0, 1.0),
        }
    }
}

/// Whether `word` closes a sentence: its last character, past closing quotes and brackets, is
/// a full stop, question or exclamation mark or an ellipsis.
#[cfg(any(test, feature = "parakeet-backend"))]
fn ends_sentence(word: &str) -> bool {
    let core = word.trim_end_matches(|c: char| {
        matches!(
            c,
            '"' | '\'' | ')' | ']' | '}' | '\u{201d}' | '\u{2019}' | '\u{bb}'
        )
    });
    core.ends_with([
        '.', '?', '!', '\u{2026}', '\u{3002}', '\u{ff1f}', '\u{ff01}',
    ])
}

/// Groups `words` (any order of arrival is not accepted: they are in time order) into segments.
/// The text of a segment is its words joined, without the leading space.
#[cfg(any(test, feature = "parakeet-backend"))]
#[must_use]
pub(crate) fn segments_from_words(words: Vec<Word>, rules: &SegmentRules) -> Vec<Segment> {
    let mut segments = Vec::new();
    let mut current: Vec<Word> = Vec::new();
    for word in words {
        if let Some(first) = current.first()
            && word.end_s - first.start_s > rules.max_segment_s
        {
            segments.push(close_segment(std::mem::take(&mut current)));
        }
        let ends = rules.split_on_sentence_end && ends_sentence(&word.text);
        current.push(word);
        if ends {
            segments.push(close_segment(std::mem::take(&mut current)));
        }
    }
    if !current.is_empty() {
        segments.push(close_segment(current));
    }
    segments
}

#[cfg(any(test, feature = "parakeet-backend"))]
fn close_segment(words: Vec<Word>) -> Segment {
    let text: String = words.iter().map(|w| w.text.as_str()).collect();
    Segment {
        text: text.trim().to_owned(),
        start_s: words.first().map_or(0.0, |w| w.start_s),
        end_s: words.last().map_or(0.0, |w| w.end_s),
        words,
        avg_logprob: None,
        no_speech_prob: None,
    }
}

/// The mean confidence over `tokens`, 0 for none.
#[cfg(any(test, feature = "parakeet-backend"))]
#[must_use]
pub(crate) fn mean_confidence(tokens: &[Token]) -> f32 {
    if tokens.is_empty() {
        return 0.0;
    }
    let sum: f64 = tokens.iter().map(|t| f64::from(t.confidence)).sum();
    #[expect(
        clippy::cast_precision_loss,
        clippy::cast_possible_truncation,
        reason = "a token count is far below 2^52 and the mean is in [0, 1]"
    )]
    let mean = (sum / tokens.len() as f64) as f32;
    mean
}

#[cfg(test)]
mod tests {
    use super::*;

    fn token(text: &str, start: f64, confidence: f32) -> Token {
        Token {
            text: text.to_owned(),
            start_s: start,
            end_s: start + 0.08,
            confidence,
        }
    }

    fn texts(words: &[Word]) -> Vec<&str> {
        words.iter().map(|w| w.text.trim()).collect()
    }

    #[test]
    fn words_from_tokens_match_dialogrs_fixtures() {
        let words = words_from_tokens(&[
            token(" Good", 0.0, 0.9),
            token(" after", 0.2, 0.8),
            token("noon", 0.3, 0.6),
            token(",", 0.4, 0.95),
            token(" ", 0.6, 0.9),
            token("everyone", 0.7, 0.7),
            token(".", 0.9, 0.9),
        ]);
        assert_eq!(texts(&words), ["Good", "afternoon,", "everyone."]);
        assert!((words[1].start_s - 0.2).abs() < 1e-9);
        // dialogrs ends it at the comma (0.48); here at "noon", its last spoken token.
        assert!((words[1].end_s - 0.38).abs() < 1e-9);
        assert_eq!(words[2].start_s, 0.7);
    }

    /// A punctuation token that arrives later than its word (the streaming model emitted the
    /// comma of "Hello," 0.8 s after the word, the batch model emits it a token later) does not
    /// move the word's end: the word ends where its last spoken piece does. Batch and live share
    /// this rule ([`words_from_tokens`] is the one implementation).
    #[test]
    fn a_word_ends_at_its_last_spoken_token_not_at_trailing_punctuation() {
        let mut comma = token(",", 12.59, 0.9);
        comma.end_s = 12.67;
        let mut hello = token(" Hello", 11.6, 0.9);
        hello.end_s = 11.87;
        let words = words_from_tokens(&[hello, comma, token(" there", 12.7, 0.9)]);
        assert_eq!(texts(&words), ["Hello,", "there"]);
        assert!((words[0].end_s - 11.87).abs() < 1e-9, "{}", words[0].end_s);
        // A word that is punctuation only keeps the end of its last token.
        let words = words_from_tokens(&[token(" (", 1.0, 0.9), token(")", 1.5, 0.9)]);
        assert!((words[0].end_s - 1.58).abs() < 1e-9, "{}", words[0].end_s);
        // Punctuation inside a word ("it's", "1,000") is followed by a spoken piece.
        let words = words_from_tokens(&[
            token(" 1", 2.0, 0.9),
            token(",", 2.1, 0.9),
            token("000", 2.2, 0.9),
        ]);
        assert!((words[0].end_s - 2.28).abs() < 1e-9, "{}", words[0].end_s);
    }

    #[test]
    fn apostrophes_numbers_and_leading_punctuation_stay_in_their_word() {
        let words = words_from_tokens(&[
            token("(", 0.0, 0.9),
            token(" ", 0.1, 0.9),
            token("it", 0.2, 0.9),
            token("'", 0.3, 0.9),
            token("s", 0.4, 0.9),
            token(" 1", 0.5, 0.9),
            token(",", 0.6, 0.9),
            token("000", 0.7, 0.9),
        ]);
        assert_eq!(texts(&words), ["(", "it's", "1,000"]);
    }

    #[test]
    fn an_empty_stream_has_no_words() {
        assert!(words_from_tokens(&[]).is_empty());
        assert!(words_from_tokens(&[token(" ", 0.0, 0.9)]).is_empty());
    }

    #[test]
    fn word_probability_is_mean_token_confidence() {
        let words = words_from_tokens(&[
            token(" under", 0.0, 0.9),
            token("stand", 0.1, 0.6),
            token("ing", 0.2, 0.3),
        ]);
        assert_eq!(words.len(), 1);
        assert!((words[0].probability - 0.6).abs() < 1e-6);
    }

    #[test]
    fn tokens_reported_with_the_earlier_windows_clock_at_a_seam_stay_ordered() {
        // scriptrs 0.5.1 can report the first token after a window seam slightly before the
        // last token of the window before it, and with no length.
        let mut seam = token(" there", 9.96, 0.9);
        seam.end_s = 9.96;
        let words = words_from_tokens(&[token(" hello", 10.0, 0.9), seam]);
        assert_eq!(words.len(), 2);
        assert!(words[1].start_s >= words[0].start_s);
        assert!(words[1].end_s > words[1].start_s);
    }

    #[test]
    fn segments_end_at_sentence_punctuation_and_at_the_length_cap() {
        let words = words_from_tokens(&[
            token(" Hi", 0.0, 0.9),
            token(".", 0.1, 0.9),
            token(" How", 1.0, 0.9),
            token(" are", 2.0, 0.9),
            token(" you", 3.0, 0.9),
            token("?", 3.1, 0.9),
            token(" \"Fine", 4.0, 0.9),
            token(".\"", 4.1, 0.9),
        ]);
        let segs = segments_from_words(words.clone(), &SegmentRules::default());
        let seg_texts: Vec<&str> = segs.iter().map(|s| s.text.as_str()).collect();
        assert_eq!(seg_texts, ["Hi.", "How are you?", "\"Fine.\""]);
        let capped = segments_from_words(
            words,
            &SegmentRules {
                split_on_sentence_end: false,
                max_segment_s: 2.5,
            },
        );
        assert!(capped.iter().all(|s| s.end_s - s.start_s <= 2.5 + 0.08));
        assert!(capped.len() > 1);
    }
}
