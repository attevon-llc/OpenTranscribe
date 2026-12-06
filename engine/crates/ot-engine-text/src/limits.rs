//! The bounds of every `Text` request (coverage plan 3.3, kept by the full-pipeline plan 3.4).
//!
//! At most [`MAX_TEXTS`] texts per call, each at most [`MAX_CODE_POINTS`] Unicode code points.
//! Presidio's `_MAX_CHARS` chunking stays in Python, so the engine never has to chunk a text
//! differently from today; a call outside the bounds is refused with `INVALID_ARGUMENT`, never
//! cut. Code points, not bytes: the limit is Python's `len(str)`.

use ot_engine_core::{EngineError, UserMessage};

/// Texts (or passages, or labels) in one call.
pub const MAX_TEXTS: usize = 64;

/// Unicode code points in one text.
pub const MAX_CODE_POINTS: usize = 2_000;

fn invalid(message: String) -> EngineError {
    EngineError::InvalidArgument(UserMessage(message))
}

/// Checks one text against [`MAX_CODE_POINTS`] and returns its length in code points.
///
/// # Errors
///
/// `INVALID_ARGUMENT` naming `what` when the text is longer than the bound.
pub fn check_text(what: &str, text: &str) -> Result<usize, EngineError> {
    let n = text.chars().count();
    if n > MAX_CODE_POINTS {
        return Err(invalid(format!(
            "{what} has {n} code points; the limit is {MAX_CODE_POINTS}"
        )));
    }
    Ok(n)
}

/// Checks a list against [`MAX_TEXTS`] and every item against [`MAX_CODE_POINTS`]; returns the
/// total length in code points (the queue cost of the call).
///
/// # Errors
///
/// `INVALID_ARGUMENT` naming `what` and, for a long item, its index.
pub fn check_texts(what: &str, texts: &[String]) -> Result<usize, EngineError> {
    if texts.len() > MAX_TEXTS {
        return Err(invalid(format!(
            "the request has {} {what}; the limit is {MAX_TEXTS}",
            texts.len()
        )));
    }
    let mut total = 0;
    for (i, text) in texts.iter().enumerate() {
        total += check_text(&format!("{what}[{i}]"), text)?;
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
