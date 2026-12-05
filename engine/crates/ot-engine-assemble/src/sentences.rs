//! Splitting multi-sentence segments into one segment per sentence (`split_sentences_nltk`).

use crate::punkt::PunktTokenizer;
use crate::text::py_strip;
use crate::types::{Segment, Word};

/// Splits each segment whose text holds more than one sentence into one segment per sentence.
///
/// A segment with words is cut at the words that make up each sentence, so the pieces keep the
/// recogniser's times; a sentence none of whose words can be found takes its share of the
/// segment's time by character position. A segment without words is cut by character position
/// alone, rounded to milliseconds, and keeps its speaker. Segments whose text is blank are
/// dropped.
#[must_use]
pub fn split_sentences(segments: Vec<Segment>, tokenizer: &PunktTokenizer) -> Vec<Segment> {
    let mut result = Vec::with_capacity(segments.len());
    for segment in segments {
        let text = py_strip(&segment.text).to_owned();
        if text.is_empty() {
            continue;
        }
        let spans = tokenizer.span_tokenize(&text);
        if spans.len() <= 1 {
            result.push(segment);
            continue;
        }
        let chars: Vec<char> = text.chars().collect();
        if segment.words.is_empty() {
            result.extend(by_position(&segment, &chars, &spans));
        } else {
            result.extend(by_words(&segment, &chars, &spans));
        }
    }
    result
}

/// The sentence of `chars[span]`, trimmed; `None` when it is blank.
fn sentence_text(chars: &[char], span: (usize, usize)) -> Option<String> {
    let raw: String = chars[span.0..span.1].iter().collect();
    let trimmed = py_strip(&raw);
    (!trimmed.is_empty()).then(|| trimmed.to_owned())
}

/// The time of `span` by character position within the segment, to the millisecond.
fn interpolate(segment: &Segment, total_chars: usize, span: (usize, usize)) -> (f64, f64) {
    let duration = segment.end - segment.start;
    let at =
        |offset: usize| round_ms(segment.start + (offset as f64 / total_chars as f64) * duration);
    (at(span.0), at(span.1))
}

/// Python's `round(x, 3)`: correctly rounded, ties to even on the exact binary value, which is
/// what formatting to three decimals does.
fn round_ms(x: f64) -> f64 {
    format!("{x:.3}").parse().unwrap_or(x)
}

fn by_position(segment: &Segment, chars: &[char], spans: &[(usize, usize)]) -> Vec<Segment> {
    spans
        .iter()
        .filter_map(|&span| {
            let text = sentence_text(chars, span)?;
            let (start, end) = interpolate(segment, chars.len(), span);
            Some(Segment {
                text,
                start,
                end,
                speaker: segment.speaker.clone(),
                words: Vec::new(),
            })
        })
        .collect()
}

fn by_words(segment: &Segment, chars: &[char], spans: &[(usize, usize)]) -> Vec<Segment> {
    let mut offset = 0;
    let mut pieces = Vec::with_capacity(spans.len());
    for &span in spans {
        let Some(text) = sentence_text(chars, span) else {
            continue;
        };
        let (words, next) = words_of_sentence(&text, &segment.words, offset);
        offset = next;
        let (start, end) = match (words.first(), words.last()) {
            (Some(first), Some(last)) => (first.start, last.end),
            _ => interpolate(segment, chars.len(), span),
        };
        pieces.push(Segment {
            text,
            start,
            end,
            speaker: None,
            words,
        });
    }
    pieces
}

/// The words, from `offset` on, that appear in order in `sentence` (compared lower-cased and
/// trimmed), and the offset after them. Stops at the first word that does not: a word the
/// sentence lacks is left for the next sentence.
fn words_of_sentence(sentence: &str, words: &[Word], offset: usize) -> (Vec<Word>, usize) {
    let sentence = sentence.to_lowercase();
    let mut matched = Vec::new();
    let mut pos = 0;
    let mut index = offset;
    while let Some(word) = words.get(index) {
        let needle = py_strip(&word.text).to_lowercase();
        if needle.is_empty() {
            index += 1;
            continue;
        }
        let Some(found) = sentence[pos..].find(&needle) else {
            break;
        };
        matched.push(word.clone());
        pos += found + needle.len();
        index += 1;
    }
    (matched, index)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rounding_matches_pythons_round_to_even() {
        assert!((round_ms(0.0625) - 0.062).abs() < f64::EPSILON);
        assert!((round_ms(0.0005) - 0.001).abs() < f64::EPSILON);
        assert!((round_ms(1.0005) - 1.0).abs() < f64::EPSILON);
    }

    #[test]
    fn a_word_the_sentence_lacks_stops_the_matching() {
        let words: Vec<Word> = [" Alpha", " beta.", " MISSING", " delta."]
            .iter()
            .map(|t| Word::new(*t, 0.0, 1.0, 1.0))
            .collect();
        let (matched, next) = words_of_sentence("Alpha beta.", &words, 0);
        assert_eq!((matched.len(), next), (2, 2));
        let (matched, next) = words_of_sentence("Gamma delta.", &words, next);
        assert_eq!(
            (matched.len(), next),
            (0, 2),
            "the stray word blocks the rest"
        );
    }
}
