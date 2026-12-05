//! Splitting multi-sentence segments into one segment per sentence (`split_sentences_nltk`).

use crate::punkt::PunktTokenizer;
use crate::text::py_strip;
use crate::types::{Segment, Word};

/// Splits each segment whose text holds more than one sentence into one segment per sentence.
///
/// A segment with words is cut at the words that make up each sentence, so the pieces keep the
/// recogniser's times, and every word lands in exactly one piece; a sentence that no word falls to
/// takes its share of the segment's time by character position. A segment without words is cut by
/// character position alone, rounded to milliseconds. Every piece keeps the segment's speaker.
/// Segments whose text is blank are dropped.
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
    let sentences: Vec<(&(usize, usize), String)> = spans
        .iter()
        .filter_map(|span| Some((span, sentence_text(chars, *span)?)))
        .collect();
    let texts: Vec<&str> = sentences.iter().map(|(_, text)| text.as_str()).collect();
    let groups = assign_words(&texts, &segment.words);
    sentences
        .into_iter()
        .zip(groups)
        .map(|((&span, text), words)| {
            let (start, end) = match (words.first(), words.last()) {
                (Some(first), Some(last)) => (first.start, last.end),
                _ => interpolate(segment, chars.len(), span),
            };
            Segment {
                text,
                start,
                end,
                speaker: segment.speaker.clone(),
                words,
            }
        })
        .collect()
}

/// Gives every word to exactly one sentence, in order (compared lower-cased and trimmed).
///
/// Walks the words once, holding the current sentence and a cursor in its text. A word found at or
/// after the cursor belongs to the current sentence. One not found there but found in the next
/// sentence starts that sentence. Any other word (a spelling the recogniser and the text disagree
/// on, or a word with no text) stays with the sentence of the word before it, the first sentence
/// when it comes first, so no word is lost.
fn assign_words(sentences: &[&str], words: &[Word]) -> Vec<Vec<Word>> {
    let mut groups: Vec<Vec<Word>> = vec![Vec::new(); sentences.len()];
    if sentences.is_empty() {
        return groups;
    }
    let lowered: Vec<String> = sentences.iter().map(|s| s.to_lowercase()).collect();
    let (mut current, mut pos) = (0, 0);
    for word in words {
        let needle = py_strip(&word.text).to_lowercase();
        if !needle.is_empty() {
            if let Some(found) = lowered[current][pos..].find(&needle) {
                pos += found + needle.len();
            } else if let Some(found) = lowered.get(current + 1).and_then(|s| s.find(&needle)) {
                current += 1;
                pos = found + needle.len();
            }
        }
        groups[current].push(word.clone());
    }
    groups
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

    fn texts_of(groups: &[Vec<Word>]) -> Vec<Vec<&str>> {
        groups
            .iter()
            .map(|g| g.iter().map(|w| w.text.trim()).collect())
            .collect()
    }

    fn words(texts: &[&str]) -> Vec<Word> {
        texts.iter().map(|t| Word::new(*t, 0.0, 1.0, 1.0)).collect()
    }

    #[test]
    fn a_word_no_sentence_has_stays_with_the_sentence_before_it() {
        let input = words(&[" Alpha", " beta.", " MISSING", " delta."]);
        let groups = assign_words(&["Alpha beta.", "Gamma delta."], &input);
        assert_eq!(
            texts_of(&groups),
            [vec!["Alpha", "beta.", "MISSING"], vec!["delta."]]
        );
    }

    #[test]
    fn a_leading_stray_word_goes_to_the_first_sentence() {
        let input = words(&[" zzz", " One.", " Two."]);
        let groups = assign_words(&["One.", "Two."], &input);
        assert_eq!(texts_of(&groups), [vec!["zzz", "One."], vec!["Two."]]);
    }

    #[test]
    fn a_word_with_no_text_is_kept() {
        let input = words(&[" One.", " ", " Two."]);
        let groups = assign_words(&["One.", "Two."], &input);
        assert_eq!(texts_of(&groups), [vec!["One.", ""], vec!["Two."]]);
    }

    #[test]
    fn no_sentences_means_no_groups() {
        assert!(assign_words(&[], &words(&[" a"])).is_empty());
    }
}
