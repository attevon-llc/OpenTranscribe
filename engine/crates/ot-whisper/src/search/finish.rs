//! Step limits, final scores and the best hypothesis.
//!
//! CTranslate2 scores a hypothesis by its summed log probability (the end token's included)
//! divided by `length ^ length_penalty`, where the length excludes the end token
//! (`src/decoding.cc:189-204, 237-254` at v4.8.4). faster-whisper undoes the division to report
//! an average log probability over `length + 1` tokens (`transcribe.py:1462-1466`).

use super::DecodeError;
use super::options::MAX_TARGET_POSITIONS;

/// One finished hypothesis of a window.
#[derive(Debug, Clone, PartialEq)]
pub struct Hypothesis {
    /// Generated token ids, without the end token.
    pub tokens: Vec<u32>,
    /// Final score: summed log probability divided by `len ^ length_penalty`.
    pub score: f32,
}

/// The number of decoding steps a window may take, end token included.
///
/// faster-whisper passes `max_length = len(prompt) + max_new_tokens`, or 448, and refuses more
/// than 448 (`transcribe.py:1414-1430`). CTranslate2 then decodes at most
/// `min(max_length / 2, max_length - start_step)` steps, with `start_step = len(prompt) - 1`
/// (`src/models/whisper.cc:291, 303` at v4.8.4). For a plain prompt the limit is 224.
///
/// # Errors
///
/// [`DecodeError::Invalid`] when the prompt is empty, fills the decoder context, or the total
/// exceeds it.
pub fn step_limit(prompt_len: usize, max_new_tokens: Option<u32>) -> Result<usize, DecodeError> {
    let context = MAX_TARGET_POSITIONS as usize;
    if prompt_len == 0 {
        return Err(DecodeError::Invalid("the prompt is empty"));
    }
    let max_length = match max_new_tokens {
        Some(n) => prompt_len.saturating_add(n as usize),
        None => context,
    };
    if max_length > context {
        return Err(DecodeError::Invalid(
            "prompt length plus max_new_tokens exceeds the decoder context",
        ));
    }
    if prompt_len >= max_length {
        return Err(DecodeError::Invalid("the prompt fills the decoder context"));
    }
    // max_length >= prompt_len + 1 >= 2 here, so the limit is at least one step.
    let start_step = prompt_len - 1;
    Ok((max_length / 2).min(max_length - start_step))
}

/// The final score of a hypothesis, as CTranslate2's `finalize_hypothesis_score` computes it in
/// `f32` (an empty hypothesis divides by zero, as upstream does).
#[must_use]
pub fn final_score(cumulative: f32, len: usize, length_penalty: f32) -> f32 {
    #[expect(
        clippy::cast_precision_loss,
        reason = "upstream converts the length to float the same way"
    )]
    let length = len as f32;
    cumulative / length.powf(length_penalty)
}

/// Sorts hypotheses best first and keeps `count` of them.
///
/// Upstream uses `std::sort`, which leaves the order of equal scores unspecified; this sort is
/// stable, so equal scores keep the order in which they finished. That is the one intentional
/// difference, and it only shows on exact ties.
pub fn best_first(mut hypotheses: Vec<Hypothesis>, count: usize) -> Vec<Hypothesis> {
    hypotheses.sort_by(|a, b| b.score.total_cmp(&a.score));
    hypotheses.truncate(count);
    hypotheses
}

/// Final scores of raw `(tokens, cumulative score)` hypotheses, best first, `count` kept: what
/// CTranslate2 returns for a window once its search has finished.
pub(crate) fn finalize(
    raw: impl IntoIterator<Item = (Vec<u32>, f32)>,
    length_penalty: f32,
    count: usize,
) -> Vec<Hypothesis> {
    let scored = raw
        .into_iter()
        .map(|(tokens, score)| Hypothesis {
            score: final_score(score, tokens.len(), length_penalty),
            tokens,
        })
        .collect();
    best_first(scored, count)
}

/// faster-whisper's average log probability of a hypothesis, in `f64` as Python computes it.
///
/// `score * len ^ length_penalty / (len + 1)`: the `+ 1` counts the end token. An empty
/// hypothesis has a score of minus infinity and yields NaN, as it does upstream; NaN compares
/// false against every threshold.
#[must_use]
pub fn avg_logprob(score: f32, len: usize, length_penalty: f64) -> f64 {
    #[expect(
        clippy::cast_precision_loss,
        reason = "token counts are at most 448 and exact in f64"
    )]
    let (length, count) = (len as f64, (len + 1) as f64);
    f64::from(score) * length.powf(length_penalty) / count
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_plain_prompt_decodes_at_most_224_steps() {
        // [sot, en, transcribe, notimestamps]: start step 3; min(224, 445).
        assert_eq!(step_limit(4, None), Ok(224));
    }

    #[test]
    fn a_long_prompt_leaves_what_the_context_allows() {
        // 300 prompt tokens: start step 299; min(224, 149).
        assert_eq!(step_limit(300, None), Ok(149));
    }

    #[test]
    fn max_new_tokens_bounds_by_half_the_total() {
        // prompt 4 + 10 = 14 → min(7, 11) = 7: CTranslate2 halves the total, so fewer than
        // max_new_tokens steps can be taken. This is upstream's behaviour, kept on purpose.
        assert_eq!(step_limit(4, Some(10)), Ok(7));
        // prompt 4 + 300 = 304 → min(152, 301).
        assert_eq!(step_limit(4, Some(300)), Ok(152));
    }

    #[test]
    fn too_long_or_empty_prompts_are_rejected() {
        assert!(step_limit(0, None).is_err());
        assert!(step_limit(400, Some(49)).is_err());
        assert!(step_limit(448, None).is_err());
        assert_eq!(step_limit(447, None), Ok(2));
        // The smallest request still gets one step: prompt 1 + 1 → min(1, 2).
        assert_eq!(step_limit(1, Some(1)), Ok(1));
    }

    #[test]
    fn the_final_score_divides_by_the_penalised_length() {
        assert_eq!(final_score(-6.0, 3, 1.0), -2.0);
        assert_eq!(final_score(-6.0, 4, 0.0), -6.0);
        assert!((final_score(-6.0, 4, 0.5) - -3.0).abs() < 1e-6);
        assert_eq!(final_score(-1.0, 0, 1.0), f32::NEG_INFINITY);
    }

    #[test]
    fn best_first_is_stable_on_ties() {
        let h = |t: u32, score: f32| Hypothesis {
            tokens: vec![t],
            score,
        };
        let sorted = best_first(vec![h(1, -2.0), h(2, -1.0), h(3, -1.0), h(4, -3.0)], 3);
        let order: Vec<u32> = sorted.iter().map(|h| h.tokens[0]).collect();
        assert_eq!(order, [2, 3, 1]);
    }

    #[test]
    fn avg_logprob_undoes_the_length_penalty_over_len_plus_one() {
        assert_eq!(avg_logprob(-2.0, 3, 1.0), -1.5);
        assert!(avg_logprob(f32::NEG_INFINITY, 0, 1.0).is_nan());
        // length_penalty 0: 0 ** 0 == 1 in Python and Rust alike.
        assert_eq!(avg_logprob(-3.0, 0, 0.0), -3.0);
    }
}
