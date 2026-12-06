//! Spoken-language identification on the decode lane (WN plan sections 2.3 and 5.11).
//!
//! faster-whisper 1.2.1 detects the language with CTranslate2's `detect_language`
//! (`transcribe.py:detect_language`, `src/models/whisper.cc` at v4.8.4): one decoder step over
//! `<|startoftranscript|>`, the logits of the language tokens gathered and soft-maxed, the best
//! one taken. The lane runs the same step as a one-token greedy window whose every other token is
//! suppressed: a suppressed logit is minus infinity before the log-softmax, so the chosen token is
//! the arg-max of the language logits and its score is the log of that language's soft-max over
//! the language tokens alone, which is what CTranslate2 reports. The window sets
//! [`WindowSearch::detect_language`], so the timestamp rules a `<|startoftranscript|>`-only
//! prompt would otherwise turn on are not applied.
//!
//! The suppression list differs from a transcription's, and the lane shares its rules across its
//! groups ([`LaneRules`]), so detection runs on its own lane of one group of one row.

use crate::lane::LaneRules;
use crate::manifest::{Manifest, ManifestError};
use crate::reference::search::{Arithmetic, LogitRules, Strategy, WindowSearch};

/// The lane rules of a detection lane: every id but the language tokens suppressed.
///
/// # Errors
///
/// [`ManifestError`] when the manifest's special tokens are out of Whisper's order.
pub fn language_rules(
    manifest: &Manifest,
    arithmetic: Arithmetic,
) -> Result<LaneRules, ManifestError> {
    let special = manifest.special_tokens()?;
    let mut languages: Vec<u32> = manifest.languages.values().copied().collect();
    languages.sort_unstable();
    let vocab = u32::try_from(manifest.dims.vocab_size)
        .map_err(|_| ManifestError::Invalid("vocabulary too large".into()))?;
    let suppress = (0..vocab)
        .filter(|id| languages.binary_search(id).is_err())
        .collect();
    Ok(LaneRules {
        special,
        suppress,
        suppress_begin: Vec::new(),
        no_repeat_ngram_size: 0,
        arithmetic,
    })
}

/// The search of a detection window: greedy, one new token, no timestamp rules.
#[must_use]
pub fn language_search(rules: &LaneRules) -> WindowSearch {
    WindowSearch {
        rules: LogitRules {
            special: rules.special,
            suppress: rules.suppress.clone(),
            suppress_begin: rules.suppress_begin.clone(),
            repetition_penalty: 1.0,
            no_repeat_ngram_size: 0,
            timestamps: None,
            arithmetic: rules.arithmetic,
        },
        strategy: Strategy::Beam {
            width: 1,
            patience: 1.0,
        },
        length_penalty: 1.0,
        max_new_tokens: Some(1),
        max_initial_timestamp_index: 0,
        num_hypotheses: 1,
        detect_language: true,
    }
}

/// The prompt of a detection window: `<|startoftranscript|>`.
#[must_use]
pub fn language_prompt(manifest: &Manifest) -> Vec<u32> {
    vec![manifest.tokens.sot]
}

/// The language code of a language token, `None` for any other id.
#[must_use]
pub fn language_code(manifest: &Manifest, token: u32) -> Option<&str> {
    manifest
        .languages
        .iter()
        .find(|(_, id)| **id == token)
        .map(|(code, _)| code.as_str())
}

/// The probability of a detection's one token from its hypothesis score (the token's log
/// probability over the language tokens: the length penalty divides by `1^p`).
#[must_use]
pub fn probability(score: f32) -> f32 {
    score.exp().clamp(0.0, 1.0)
}
