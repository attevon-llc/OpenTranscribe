//! A port of faster-whisper 1.2.1's word assembly, so S3 can ask whether ct2rs's word timing
//! equals faster-whisper's (`transcribe.py`: `find_alignment`, `add_word_timestamps`,
//! `merge_punctuations`; `tokenizer.py`: `split_to_word_tokens`).
//!
//! Scope: everything between CTranslate2's `align` output and the final word list for one
//! segment. `hallucination_silence_threshold` and the seek loop belong to the transcribe loop
//! (the engine ASR crate) and are not ported. Behaviour follows the Python line for line, including its
//! substring membership tests (`"" in string.punctuation` is true), because the point is parity.

/// Python's `string.punctuation`.
const PUNCTUATION: &str = "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~";
/// faster-whisper's default `prepend_punctuations`.
pub const PREPEND_PUNCTUATIONS: &str = "\"'“¿([{-";
/// faster-whisper's default `append_punctuations`.
pub const APPEND_PUNCTUATIONS: &str = "\"'.。,，!！?？:：”)]}、";
const SENTENCE_END_MARKS: &str = ".。!！?？";
const NO_SPACE_LANGUAGES: [&str; 6] = ["zh", "ja", "th", "lo", "my", "yue"];

use crate::hyp::HypWord;

/// One word of the alignment with its tokens, as faster-whisper's dicts.
#[derive(Debug, Clone, PartialEq)]
pub struct AlignedWord {
    /// Word text (may carry a leading space).
    pub word: String,
    /// Token ids of the word.
    pub tokens: Vec<u32>,
    /// Start in seconds from the window start.
    pub start: f64,
    /// End in seconds from the window start.
    pub end: f64,
    /// Mean token probability.
    pub probability: f32,
}

/// Splits `tokens` where the decoded text is valid Unicode (`split_tokens_on_unicode`).
pub fn split_tokens_on_unicode(
    tokens: &[u32],
    decode: &dyn Fn(&[u32]) -> String,
) -> (Vec<String>, Vec<Vec<u32>>) {
    let decoded_full: Vec<char> = decode(tokens).chars().collect();
    let replacement = '\u{fffd}';
    let (mut words, mut word_tokens) = (Vec::new(), Vec::new());
    let (mut current, mut offset) = (Vec::new(), 0usize);
    for token in tokens {
        current.push(*token);
        let decoded = decode(&current);
        let chars: Vec<char> = decoded.chars().collect();
        let broken = chars
            .iter()
            .position(|c| *c == replacement)
            .map(|i| i + offset);
        let valid = match broken {
            None => true,
            Some(i) => i < decoded_full.len() && decoded_full[i] == replacement,
        };
        if valid {
            offset += chars.len();
            words.push(decoded);
            word_tokens.push(std::mem::take(&mut current));
        }
    }
    (words, word_tokens)
}

/// Splits on spaces for space-delimited languages (`split_tokens_on_spaces`); `eot` is the
/// end-of-text token id, the first special id.
pub fn split_tokens_on_spaces(
    tokens: &[u32],
    eot: u32,
    decode: &dyn Fn(&[u32]) -> String,
) -> (Vec<String>, Vec<Vec<u32>>) {
    let (subwords, subword_tokens) = split_tokens_on_unicode(tokens, decode);
    let (mut words, mut word_tokens): (Vec<String>, Vec<Vec<u32>>) = (Vec::new(), Vec::new());
    for (subword, toks) in subwords.into_iter().zip(subword_tokens) {
        let special = toks.first().is_some_and(|t| *t >= eot);
        let with_space = subword.starts_with(' ');
        let punctuation = PUNCTUATION.contains(subword.trim());
        match (words.last_mut(), word_tokens.last_mut()) {
            (Some(w), Some(t)) if !(special || with_space || punctuation) => {
                w.push_str(&subword);
                t.extend(toks);
            }
            _ => {
                words.push(subword);
                word_tokens.push(toks);
            }
        }
    }
    (words, word_tokens)
}

/// `Tokenizer.split_to_word_tokens`: by Unicode for languages without spaces, else by spaces.
pub fn split_to_word_tokens(
    tokens: &[u32],
    eot: u32,
    language: &str,
    decode: &dyn Fn(&[u32]) -> String,
) -> (Vec<String>, Vec<Vec<u32>>) {
    if NO_SPACE_LANGUAGES.contains(&language) {
        split_tokens_on_unicode(tokens, decode)
    } else {
        split_tokens_on_spaces(tokens, eot, decode)
    }
}

/// The part of `find_alignment` after CTranslate2's `align`: `alignments` are the
/// `(text_index, time_index)` pairs, `text_token_probs` one probability per text token, and
/// `tokens_per_second` is 50 (16000 // 320). Returns an empty list when only `eot` decodes.
pub fn words_from_alignment(
    text_tokens: &[u32],
    eot: u32,
    language: &str,
    decode: &dyn Fn(&[u32]) -> String,
    alignments: &[(i64, i64)],
    text_token_probs: &[f32],
    tokens_per_second: f64,
) -> Vec<AlignedWord> {
    if text_tokens.is_empty() {
        return Vec::new();
    }
    let mut with_eot = text_tokens.to_vec();
    with_eot.push(eot);
    let (words, word_tokens) = split_to_word_tokens(&with_eot, eot, language, decode);
    if word_tokens.len() <= 1 {
        return Vec::new();
    }
    // boundaries[k] = number of text tokens before word k, so word k spans boundaries[k]..boundaries[k+1]
    let mut boundaries = vec![0usize];
    for toks in &word_tokens[..word_tokens.len() - 1] {
        boundaries.push(boundaries[boundaries.len() - 1] + toks.len());
    }
    // a jump is the first alignment pair of each new text index
    let mut jump_times = Vec::new();
    let mut previous_text_index = None;
    for (text_index, time_index) in alignments {
        if previous_text_index != Some(*text_index) {
            jump_times.push(*time_index as f64 / tokens_per_second);
        }
        previous_text_index = Some(*text_index);
    }
    let mut out = Vec::new();
    for (k, (word, tokens)) in words.into_iter().zip(word_tokens).enumerate() {
        let (Some(&i), Some(&j)) = (boundaries.get(k), boundaries.get(k + 1)) else {
            break;
        };
        let (Some(&start), Some(&end)) = (jump_times.get(i), jump_times.get(j)) else {
            break;
        };
        let probs = text_token_probs
            .get(i..j.min(text_token_probs.len()))
            .unwrap_or(&[]);
        let probability = if probs.is_empty() {
            f32::NAN
        } else {
            probs.iter().sum::<f32>() / probs.len() as f32
        };
        out.push(AlignedWord {
            word,
            tokens,
            start,
            end,
            probability,
        });
    }
    out
}

fn median_f64(sorted: &[f64]) -> f64 {
    let n = sorted.len();
    if n == 0 {
        0.0
    } else if n % 2 == 1 {
        sorted[n / 2]
    } else {
        (sorted[n / 2 - 1] + sorted[n / 2]) / 2.0
    }
}

/// The first half of `add_word_timestamps` for one window: median-duration clamp at sentence
/// boundaries, then `merge_punctuations`. Returns `(median_duration, max_duration)`.
pub fn clamp_and_merge(alignment: &mut [AlignedWord], prepend: &str, append: &str) -> (f64, f64) {
    let mut durations: Vec<f64> = alignment
        .iter()
        .map(|w| w.end - w.start)
        .filter(|d| *d != 0.0)
        .collect();
    durations.sort_by(f64::total_cmp);
    let median = median_f64(&durations).min(0.7);
    let max_duration = median * 2.0;
    if !durations.is_empty() {
        for i in 1..alignment.len() {
            if alignment[i].end - alignment[i].start > max_duration {
                if SENTENCE_END_MARKS.contains(alignment[i].word.as_str()) {
                    alignment[i].end = alignment[i].start + max_duration;
                } else if SENTENCE_END_MARKS.contains(alignment[i - 1].word.as_str()) {
                    alignment[i].start = alignment[i].end - max_duration;
                }
            }
        }
    }
    merge_punctuations(alignment, prepend, append);
    (median, max_duration)
}

/// `merge_punctuations`: glue prepended punctuation to the following word and appended
/// punctuation to the previous one, leaving emptied words (and their times) in place.
pub fn merge_punctuations(alignment: &mut [AlignedWord], prepended: &str, appended: &str) {
    if alignment.len() < 2 {
        return;
    }
    let (mut i, mut j) = (alignment.len() as isize - 2, alignment.len() - 1);
    while i >= 0 {
        let iu = i as usize;
        let previous = &alignment[iu];
        if previous.word.starts_with(' ') && prepended.contains(previous.word.trim()) {
            let (word, tokens) = (previous.word.clone(), previous.tokens.clone());
            alignment[j].word = word + &alignment[j].word;
            let mut merged = tokens;
            merged.extend(&alignment[j].tokens);
            alignment[j].tokens = merged;
            alignment[iu].word.clear();
            alignment[iu].tokens.clear();
        } else {
            j = iu;
        }
        i -= 1;
    }
    let (mut i, mut j) = (0usize, 1usize);
    while j < alignment.len() {
        if !alignment[i].word.ends_with(' ') && appended.contains(alignment[j].word.as_str()) {
            let following = alignment[j].word.clone();
            let following_tokens = alignment[j].tokens.clone();
            alignment[i].word.push_str(&following);
            alignment[i].tokens.extend(following_tokens);
            alignment[j].word.clear();
            alignment[j].tokens.clear();
        } else {
            i = j;
        }
        j += 1;
    }
}

/// A segment's own start and end, which the word pass may pull to the first and last word.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SegmentSpan {
    /// Segment start in seconds from the window start.
    pub start: f64,
    /// Segment end in seconds from the window start.
    pub end: f64,
}

fn round2(x: f64) -> f64 {
    (x * 100.0).round() / 100.0
}

/// The second half of `add_word_timestamps` for one segment: keeps words with text, offsets
/// them by `time_offset`, then applies the pause and segment-boundary truncation rules. Updates
/// `segment` and `last_speech_timestamp` as faster-whisper does.
pub fn finalize_segment_words(
    alignment: &[AlignedWord],
    time_offset: f64,
    median: f64,
    max_duration: f64,
    segment: &mut SegmentSpan,
    last_speech_timestamp: &mut f64,
) -> Vec<HypWord> {
    let mut words: Vec<(String, f64, f64, f32)> = alignment
        .iter()
        .filter(|w| !w.word.is_empty())
        .map(|w| {
            (
                w.word.clone(),
                round2(time_offset + w.start),
                round2(time_offset + w.end),
                w.probability,
            )
        })
        .collect();
    if let Some(first) = words.first() {
        let pause_long = first.2 - *last_speech_timestamp > median * 4.0;
        let first_too_long = first.2 - first.1 > max_duration
            || words
                .get(1)
                .is_some_and(|second| second.2 - first.1 > max_duration * 2.0);
        if pause_long && first_too_long {
            if words
                .get(1)
                .is_some_and(|second| second.2 - second.1 > max_duration)
            {
                let second_end = words[1].2;
                let boundary = (second_end / 2.0).max(second_end - max_duration);
                words[0].2 = boundary;
                words[1].1 = boundary;
            }
            words[0].1 = (words[0].2 - max_duration).max(0.0);
        }
        if segment.start < words[0].2 && segment.start - 0.5 > words[0].1 {
            words[0].1 = (words[0].2 - median).min(segment.start).max(0.0);
        } else {
            segment.start = words[0].1;
        }
        let last = words.len() - 1;
        if segment.end > words[last].1 && segment.end + 0.5 < words[last].2 {
            words[last].2 = (words[last].1 + median).max(segment.end);
        } else {
            segment.end = words[last].2;
        }
        *last_speech_timestamp = segment.end;
    }
    words
        .into_iter()
        .map(|(w, start, end, p)| HypWord {
            w,
            start: Some(start),
            end: Some(end),
            speaker: None,
            p: Some(p),
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    const EOT: u32 = 100;

    /// Byte-level toy vocabulary: ids below 100 are single bytes looked up in `BYTES`.
    fn decode(tokens: &[u32]) -> String {
        let mut bytes = Vec::new();
        for t in tokens {
            match *t {
                1 => bytes.extend_from_slice(b" Hello"),
                2 => bytes.extend_from_slice(b","),
                3 => bytes.extend_from_slice(b" wor"),
                4 => bytes.extend_from_slice(b"ld"),
                5 => bytes.push(0xE3),
                6 => bytes.push(0x81),
                7 => bytes.push(0x82),
                _ => {}
            }
        }
        String::from_utf8_lossy(&bytes).into_owned()
    }

    fn word(word: &str, tokens: &[u32], start: f64, end: f64) -> AlignedWord {
        AlignedWord {
            word: word.to_owned(),
            tokens: tokens.to_vec(),
            start,
            end,
            probability: 0.9,
        }
    }

    #[test]
    fn unicode_split_keeps_a_multibyte_char_together() {
        let (words, toks) = split_tokens_on_unicode(&[5, 6, 7, 1], &decode);
        assert_eq!(words, vec!["あ".to_owned(), " Hello".to_owned()]);
        assert_eq!(toks, vec![vec![5, 6, 7], vec![1]]);
    }

    #[test]
    fn space_split_starts_words_at_spaces_punctuation_and_special_tokens() {
        let (words, toks) = split_tokens_on_spaces(&[1, 2, 3, 4, EOT], EOT, &decode);
        assert_eq!(words, vec![" Hello", ",", " world", ""]);
        assert_eq!(toks, vec![vec![1], vec![2], vec![3, 4], vec![EOT]]);
    }

    #[test]
    fn languages_without_spaces_split_on_unicode_only() {
        let (words, _) = split_to_word_tokens(&[1, 3, 4], EOT, "ja", &decode);
        assert_eq!(words, vec![" Hello", " wor", "ld"]);
    }

    #[test]
    fn alignment_jumps_become_word_start_and_end_times() {
        // two words " Hello" (1) and " world" (3 4) plus the eot position, which CTranslate2 aligns too
        let alignments = [(0, 0), (1, 10), (2, 14), (3, 20)];
        let words = words_from_alignment(
            &[1, 3, 4],
            EOT,
            "en",
            &decode,
            &alignments,
            &[0.9, 0.8, 0.6],
            50.0,
        );
        assert_eq!(words.len(), 2);
        assert_eq!(words[0].word, " Hello");
        assert_eq!((words[0].start, words[0].end), (0.0, 0.2));
        assert_eq!(words[1].word, " world");
        assert_eq!((words[1].start, words[1].end), (0.2, 0.4));
        assert!((words[1].probability - 0.7).abs() < 1e-6);
        assert!(words_from_alignment(&[], EOT, "en", &decode, &[(0, 0)], &[], 50.0).is_empty());
    }

    #[test]
    fn long_sentence_end_marks_are_clamped_to_twice_the_median_and_punctuation_merges() {
        let mut alignment = vec![
            word(" Hello", &[1], 0.0, 0.5),
            word(".", &[2], 0.5, 4.5),
            word(" world", &[3, 4], 4.5, 5.0),
        ];
        let (median, max) =
            clamp_and_merge(&mut alignment, PREPEND_PUNCTUATIONS, APPEND_PUNCTUATIONS);
        assert_eq!((median, max), (0.5, 1.0));
        assert_eq!(alignment[0].word, " Hello.");
        assert_eq!(alignment[0].tokens, vec![1, 2]);
        assert_eq!(alignment[1].word, "");
        assert_eq!(
            alignment[1].end, 1.5,
            "the sentence-end mark was clamped to start + max"
        );
        assert_eq!(alignment[2].word, " world");
    }

    #[test]
    fn long_word_after_a_sentence_end_has_its_start_pulled_in() {
        let mut alignment = vec![
            word(" a", &[1], 0.0, 0.2),
            word(".", &[2], 0.2, 0.4),
            word(" b", &[3], 0.4, 0.6),
            word(" c", &[3], 0.6, 5.0),
            word(".", &[2], 5.0, 5.2),
            word(" d", &[4], 5.2, 9.0),
        ];
        // durations: .2 .2 .2 4.4 .2 3.8 -> median 0.2 -> max 0.4; " d" follows "." so its start moves
        let (_, max) = clamp_and_merge(&mut alignment, "", "");
        assert!((max - 0.4).abs() < 1e-9);
        assert!((alignment[5].start - (9.0 - 0.4)).abs() < 1e-9);
        assert_eq!(
            alignment[3].start, 0.6,
            "a long word not at a sentence boundary is left alone"
        );
    }

    #[test]
    fn prepended_punctuation_moves_onto_the_following_word() {
        let mut alignment = vec![word(" (", &[1], 0.0, 0.1), word("hi", &[2], 0.1, 0.4)];
        merge_punctuations(&mut alignment, PREPEND_PUNCTUATIONS, APPEND_PUNCTUATIONS);
        assert_eq!(alignment[1].word, " (hi");
        assert_eq!(alignment[1].tokens, vec![1, 2]);
        assert_eq!(alignment[0].word, "");
    }

    #[test]
    fn a_long_first_word_after_a_pause_is_pulled_to_the_median_and_offsets_apply() {
        let alignment = vec![word(" so", &[1], 0.0, 6.0), word(" yes", &[2], 6.0, 6.5)];
        let mut segment = SegmentSpan {
            start: 0.0,
            end: 6.5,
        };
        let mut last_speech = 0.0;
        let words =
            finalize_segment_words(&alignment, 10.0, 0.5, 1.0, &mut segment, &mut last_speech);
        assert_eq!(
            words[0].start,
            Some(15.0),
            "start pulled to end - max_duration"
        );
        assert_eq!(words[0].end, Some(16.0));
        assert_eq!(words[1].end, Some(16.5));
        assert_eq!(last_speech, 16.5);
        assert_eq!(segment.end, 16.5);
    }
}
