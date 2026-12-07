//! Hesitation sounds in a transcript: dropped unless the deployment asks for verbatim.
//!
//! Parakeet (TDT) transcribes what is said, so "um" and "uh" come back as words. The industry
//! default is a clean transcript with an opt-in verbatim mode (Deepgram `filler_words`,
//! AssemblyAI `disfluencies`). Only sounds that are never a content word are listed: "oh", "ah",
//! "er" (emergency room) and "err" (to err) are real words and stay.
//!
//! This is the port of `engine_client/filler_words.py`: the same list, the same word rule (case
//! and edge punctuation ignored) and the same text clean-up, so a segment reads as it did when
//! the backend dropped the fillers.

use crate::types::Segment;

/// Lower-case hesitation and back-channel sounds, as the dictionaries spell them, longest first
/// so that "uh-huh" is tried before "uh".
const FILLER_WORDS: [&str; 17] = [
    "nuh-uh", "uh-huh", "mm-hmm", "uh-uh", "mm-mm", "mhmm", "hmmm", "uhm", "uhh", "umm", "erm",
    "hmm", "mmm", "mhm", "uh", "um", "mm",
];

/// Punctuation a word token may carry around its sound.
const EDGE_PUNCTUATION: &[char] = &['.', ',', ';', ':', '!', '?', '…', '"', '\'', '(', ')'];

/// Whether one word token is a hesitation sound (case and edge punctuation ignored).
fn is_filler(word: &str) -> bool {
    let bare = word.trim().trim_matches(EDGE_PUNCTUATION).to_lowercase();
    FILLER_WORDS.contains(&bare.as_str())
}

/// A character that continues a word: `\w` of Python's `re`, and the two joiners of "uh-huh" and
/// "don't".
fn continues_word(c: char) -> bool {
    c.is_alphanumeric() || matches!(c, '_' | '\'' | '-')
}

/// The length in bytes of the filler that starts `rest`, with the comma after it, when one does
/// and stands alone as a word.
fn filler_at(rest: &str) -> Option<usize> {
    FILLER_WORDS.iter().find_map(|filler| {
        let mut taken = 0;
        let mut theirs = rest.chars();
        for want in filler.chars() {
            let c = theirs.next()?;
            if !c.eq_ignore_ascii_case(&want) {
                return None;
            }
            taken += c.len_utf8();
        }
        let after = rest[taken..].chars().next();
        if after.is_some_and(continues_word) {
            return None;
        }
        Some(taken + usize::from(after == Some(',')))
    })
}

/// `text` without its filler words.
fn remove_fillers(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut before: Option<char> = None;
    let mut at = 0;
    while at < text.len() {
        let Some(c) = text[at..].chars().next() else {
            break;
        };
        if before.is_none_or(|b| !continues_word(b))
            && let Some(len) = filler_at(&text[at..])
        {
            before = text[..at + len].chars().next_back();
            at += len;
            continue;
        }
        out.push(c);
        before = Some(c);
        at += c.len_utf8();
    }
    out
}

/// Whitespace before `, . ; : ! ?` removed.
fn close_up_punctuation(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    while i < chars.len() {
        if chars[i].is_whitespace() {
            let end = run_end(&chars, i);
            match chars.get(end) {
                Some(&p) if ",.;:!?".contains(p) => {
                    out.push(p);
                    i = end + 1;
                }
                _ => {
                    out.extend(&chars[i..end]);
                    i = end;
                }
            }
        } else {
            out.push(chars[i]);
            i += 1;
        }
    }
    out
}

/// A comma and its whitespace before `. ! ?` replaced by that mark.
fn drop_comma_before_stop(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    while i < chars.len() {
        if chars[i] == ',' {
            let end = run_end(&chars, i + 1);
            match chars.get(end) {
                Some(&p) if ".!?".contains(p) => {
                    out.push(p);
                    i = end + 1;
                }
                _ => {
                    out.push(',');
                    i += 1;
                }
            }
        } else {
            out.push(chars[i]);
            i += 1;
        }
    }
    out
}

/// Every run of two or more whitespace characters replaced by one space.
fn collapse_whitespace(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    while i < chars.len() {
        if chars[i].is_whitespace() {
            let end = run_end(&chars, i);
            if end - i >= 2 {
                out.push(' ');
            } else {
                out.push(chars[i]);
            }
            i = end;
        } else {
            out.push(chars[i]);
            i += 1;
        }
    }
    out
}

/// The index after the whitespace run that starts at `from`.
fn run_end(chars: &[char], from: usize) -> usize {
    chars[from..]
        .iter()
        .position(|c| !c.is_whitespace())
        .map_or(chars.len(), |n| from + n)
}

fn clean_text(text: &str) -> String {
    let removed = remove_fillers(text);
    let closed = close_up_punctuation(&removed);
    let uncommaed = drop_comma_before_stop(&closed);
    collapse_whitespace(&uncommaed).trim().to_owned()
}

/// The segments without their filler words; a segment that held only fillers is dropped.
#[must_use]
pub fn drop_fillers(segments: Vec<Segment>) -> Vec<Segment> {
    segments
        .into_iter()
        .filter_map(|mut segment| {
            let had_words = !segment.words.is_empty();
            segment.words.retain(|w| !is_filler(&w.text));
            let text = clean_text(&segment.text);
            if text.is_empty() || (had_words && segment.words.is_empty()) {
                return None;
            }
            segment.text = text;
            Some(segment)
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::types::Word;

    /// Python's `_clean_text` on each input (`engine_client/filler_words.py`, run once to write
    /// these).
    const CLEAN: [(&str, &str); 13] = [
        ("So um, I think uh it works.", "So I think it works."),
        ("Uh.", "."),
        ("um, uh, er", "er"),
        (
            "Well, Hmm... that's umbrella-uh yes",
            "Well... that's umbrella-uh yes",
        ),
        ("Mm-hmm, uh-huh. UM yes", ". yes"),
        ("I said uh-oh, mmm", "I said uh-oh,"),
        ("hello , world ,.", "hello, world."),
        ("a  b   c\n\nd", "a b c d"),
        ("umm , okay ,! sure", ", okay! sure"),
        ("Don't um't go", "Don't um't go"),
        ("x uh, ? y", "x? y"),
        ("ÜM uh", "ÜM"),
        ("mm-hmm-x uh_ uh-", "mm-hmm-x uh_ uh-"),
    ];

    #[test]
    fn the_text_clean_up_equals_python() {
        for (input, want) in CLEAN {
            assert_eq!(clean_text(input), want, "{input:?}");
        }
    }

    #[test]
    fn a_word_is_a_filler_by_its_bare_lower_case_form() {
        for word in ["Um,", " UH. ", "(mhm)", "uh-huh", "hmm…", "Mm-Hmm"] {
            assert!(is_filler(word), "{word:?}");
        }
        for word in ["oh", "er", "err", "ah", "hello", "like"] {
            assert!(!is_filler(word), "{word:?}");
        }
    }

    fn segment(text: &str, words: &[&str]) -> Segment {
        let words = words
            .iter()
            .enumerate()
            .map(|(i, w)| Word::new(*w, i as f64 * 0.5, i as f64 * 0.5 + 0.4, 0.9))
            .collect();
        Segment::new(text, 0.0, 4.0, words)
    }

    #[test]
    fn fillers_leave_the_words_and_text_and_a_filler_only_segment_goes() {
        let kept = drop_fillers(vec![
            segment(
                "So um, I think uh it works.",
                &["So", "um,", "I", "think", "uh", "it", "works."],
            ),
            segment("Uh.", &["Uh."]),
        ]);
        assert_eq!(kept.len(), 1);
        assert_eq!(kept[0].text, "So I think it works.");
        let words: Vec<_> = kept[0].words.iter().map(|w| w.text.as_str()).collect();
        assert_eq!(words, ["So", "I", "think", "it", "works."]);
    }

    #[test]
    fn a_segment_without_words_keeps_whatever_text_is_left() {
        let kept = drop_fillers(vec![segment("um okay", &[]), segment("uh", &[])]);
        assert_eq!(kept.len(), 1);
        assert_eq!(kept[0].text, "okay");
    }
}
