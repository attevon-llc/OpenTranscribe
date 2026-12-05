//! Token-sequence agreement: whole-window identity and pooled edit rate.

use super::ParityError;

/// How closely decoded token sequences agree with the oracle's
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct TokenAgreement {
    /// Windows compared
    pub windows: usize,
    /// Windows whose whole sequence is equal
    pub identical_windows: usize,
    /// Edits (insert, delete, substitute) over all windows
    pub edits: usize,
    /// Tokens in the oracle's sequences, the denominator of the edit rate
    pub reference_tokens: usize,
}

impl TokenAgreement {
    /// Share of windows whose whole token sequence equals the oracle's
    pub fn window_identity(&self) -> f64 {
        ratio(self.identical_windows, self.windows)
    }

    /// Pooled edits per oracle token (a long window weighs what it should)
    pub fn token_edit_rate(&self) -> f64 {
        ratio(self.edits, self.reference_tokens)
    }
}

fn ratio(part: usize, whole: usize) -> f64 {
    if whole == 0 {
        0.0
    } else {
        part as f64 / whole as f64
    }
}

/// Levenshtein distance between two token sequences
pub fn token_edit_distance(a: &[i32], b: &[i32]) -> usize {
    strsim::generic_levenshtein(&a.to_vec(), &b.to_vec())
}

/// Compares decoded windows with the oracle's, in order
///
/// # Errors
///
/// When the two lists have a different number of windows
pub fn compare_tokens(
    reference: &[Vec<i32>],
    actual: &[Vec<i32>],
) -> Result<TokenAgreement, ParityError> {
    if reference.len() != actual.len() {
        return Err(ParityError::LengthMismatch {
            actual: actual.len(),
            expected: reference.len(),
        });
    }
    let mut out = TokenAgreement {
        windows: reference.len(),
        identical_windows: 0,
        edits: 0,
        reference_tokens: 0,
    };
    for (r, a) in reference.iter().zip(actual) {
        out.identical_windows += usize::from(r == a);
        out.edits += token_edit_distance(a, r);
        out.reference_tokens += r.len();
    }
    Ok(out)
}
