//! The bounds of every `Text` request (coverage plan 3.3, kept by the full-pipeline plan 3.4).
//!
//! At most [`MAX_TEXTS`] texts per call, each at most `MAX_CODE_POINTS` Unicode code points.
//! Presidio's `_MAX_CHARS` chunking stays in Python, so the engine never has to chunk a text
//! differently from today; a call outside the bounds is refused with `INVALID_ARGUMENT`, never
//! cut. Code points, not bytes: the limit is Python's `len(str)`.
//!
//! One role has a wider bound: a sentence splitter's input is a whole speaker turn, which the
//! chunker cannot cut before it knows where the sentences end, so `Sentences` takes texts of up
//! to `MAX_DOCUMENT_CODE_POINTS`.

use ot_engine_core::{EngineError, UserMessage};

/// Texts (or passages, or labels) in one call.
pub const MAX_TEXTS: usize = 64;

/// Unicode code points in one text.
pub(crate) const MAX_CODE_POINTS: usize = 2_000;

/// Unicode code points in one text of `Text.Sentences`: a speaker turn, not a model input. Four
/// bytes each, a text is at most 4 MB on the wire, well inside `server.max_message_bytes`.
pub(crate) const MAX_DOCUMENT_CODE_POINTS: usize = 1_000_000;

/// Words in one `Text.Stem` call.
pub(crate) const MAX_WORDS: usize = 10_000;

fn invalid(message: String) -> EngineError {
    EngineError::InvalidArgument(UserMessage(message))
}

/// Checks one text against `max` and returns its length in code points.
fn check_within(what: &str, text: &str, max: usize) -> Result<usize, EngineError> {
    let n = text.chars().count();
    if n > max {
        return Err(invalid(format!(
            "{what} has {n} code points; the limit is {max}"
        )));
    }
    Ok(n)
}

/// Checks one text against [`MAX_CODE_POINTS`] and returns its length in code points.
///
/// # Errors
///
/// `INVALID_ARGUMENT` naming `what` when the text is longer than the bound.
pub(crate) fn check_text(what: &str, text: &str) -> Result<usize, EngineError> {
    check_within(what, text, MAX_CODE_POINTS)
}

/// Checks a list against [`MAX_TEXTS`] and every item against [`MAX_CODE_POINTS`]; returns the
/// total length in code points (the queue cost of the call).
///
/// # Errors
///
/// `INVALID_ARGUMENT` naming `what` and, for a long item, its index.
pub(crate) fn check_texts(what: &str, texts: &[String]) -> Result<usize, EngineError> {
    check_list(what, texts, MAX_CODE_POINTS)
}

/// [`check_texts`] with the bound of `Text.Sentences`, [`MAX_DOCUMENT_CODE_POINTS`] per text.
///
/// # Errors
///
/// `INVALID_ARGUMENT` naming `what` and, for a long item, its index.
pub(crate) fn check_documents(what: &str, texts: &[String]) -> Result<usize, EngineError> {
    check_list(what, texts, MAX_DOCUMENT_CODE_POINTS)
}

/// Checks a `Text.Stem` word list: at most [`MAX_WORDS`] words of at most [`MAX_CODE_POINTS`]
/// code points; returns the total length (the queue cost).
///
/// # Errors
///
/// `INVALID_ARGUMENT` naming `what` and, for a long word, its index.
pub(crate) fn check_words(what: &str, words: &[String]) -> Result<usize, EngineError> {
    if words.len() > MAX_WORDS {
        return Err(invalid(format!(
            "the request has {} {what}; the limit is {MAX_WORDS}",
            words.len()
        )));
    }
    let mut total = 0;
    for (i, word) in words.iter().enumerate() {
        total += check_within(&format!("{what}[{i}]"), word, MAX_CODE_POINTS)?;
    }
    Ok(total)
}

fn check_list(what: &str, texts: &[String], max: usize) -> Result<usize, EngineError> {
    if texts.len() > MAX_TEXTS {
        return Err(invalid(format!(
            "the request has {} {what}; the limit is {MAX_TEXTS}",
            texts.len()
        )));
    }
    let mut total = 0;
    for (i, text) in texts.iter().enumerate() {
        total += check_within(&format!("{what}[{i}]"), text, max)?;
    }
    Ok(total)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn texts(n: usize, len: usize) -> Vec<String> {
        vec!["a".repeat(len); n]
    }

    #[test]
    fn sixty_four_texts_of_two_thousand_code_points_are_accepted() {
        assert_eq!(check_texts("texts", &texts(64, 2_000)), Ok(128_000));
    }

    #[test]
    fn sixty_five_texts_are_refused() {
        let e = check_texts("texts", &texts(65, 1)).unwrap_err();
        assert!(matches!(e, EngineError::InvalidArgument(_)), "{e:?}");
        assert!(e.to_string().contains("65 texts"), "{e}");
    }

    #[test]
    fn a_document_may_be_a_million_code_points_and_no_more() {
        let ok = vec!["a".repeat(MAX_DOCUMENT_CODE_POINTS)];
        assert_eq!(check_documents("texts", &ok), Ok(MAX_DOCUMENT_CODE_POINTS));
        let e = check_documents("texts", &[format!("{}a", ok[0])]).unwrap_err();
        assert!(
            e.to_string().contains("texts[0] has 1000001 code points"),
            "{e}"
        );
        // The ordinary bound is unchanged for every other role.
        assert!(check_texts("texts", &ok).is_err());
    }

    #[test]
    fn the_length_is_counted_in_code_points_not_bytes() {
        // 2,000 code points of a four-byte character are 8,000 bytes and still within bounds.
        let wide = vec!["\u{1F600}".repeat(2_000)];
        assert_eq!(check_texts("texts", &wide), Ok(2_000));
        let e = check_texts("texts", &[format!("{}a", "\u{e9}".repeat(2_000))]).unwrap_err();
        assert!(
            e.to_string().contains("texts[0] has 2001 code points"),
            "{e}"
        );
    }
}
