//! The host reference of Whisper's search: logit rules, beam step, greedy and sampled choice,
//! given logits.
//!
//! This is the semantic source of truth for the device search kernels (`wsearch_*`, LN-B4). It
//! reproduces CTranslate2 4.8.4, the baseline's engine (plan F16), and was checked against
//! CTranslate2 itself on CPU: `tests/ct2_search.rs` replays a recorded CTranslate2 run through
//! [`decode_window`] (generator: `scripts/wn_oracle/search_semantics_ct2.py`).
//!
//! - [`rules`]: the logit processors in CTranslate2's order.
//! - [`beam`]: one window's beam search.
//! - [`greedy`]: greedy and sampled rows.
//! - [`sample`]: the counter-based sampler.
//! - [`decode`]: a whole window from any [`LogitSource`], and [`plan_window`], the validated
//!   plan of a window's search that the decode lane runs too.
//!
//! [`beam_step`] and [`RowRule::decide`] decide a step without touching storage, so the host
//! reference (token vectors) and the decode lane (a history table, `crate::lane`) apply the
//! same decisions.

pub mod beam;
pub mod decode;
pub mod greedy;
pub mod rules;
pub mod sample;

pub use beam::{
    Beam, BeamCounters, BeamGroup, BeamParams, BeamStep, Candidate, Finished, beam_step,
};
pub use decode::{
    LogitSource, Mode, PromptLayout, Strategy, WindowPlan, WindowResult, WindowSearch,
    decode_window, plan_window, prompt_layout,
};
pub use greedy::{Choice, Row, RowRule, RowStep};
pub use rules::LogitRules;
pub use sample::{SampleKey, gumbel_choice, philox4x32_10};

use half::f16;

/// Which CTranslate2 arithmetic the reference reproduces.
///
/// CTranslate2 keeps logits, log probabilities and beam scores in the decoder's output type
/// (`src/layers/common.cc:284`: `get_default_float_type(compute_type)`), so the v0.7.0 baseline
/// (`compute_type=float16` on CUDA) rounds each of them to FP16, and bans a token with
/// `static_cast<half>(lowest float)`, which is minus infinity. On CPU in `float32` a ban is the
/// finite `f32::MIN` (`include/ctranslate2/decoding_utils.h:35-40`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Arithmetic {
    /// `float32`, as CTranslate2 on CPU (the recorded golden runs).
    F32,
    /// `float16`, as the GPU baseline.
    F16,
}

impl Arithmetic {
    /// Rounds a value to this arithmetic's storage type.
    #[must_use]
    pub fn round(self, value: f32) -> f32 {
        match self {
            Self::F32 => value,
            Self::F16 => f16::from_f32(value).to_f32(),
        }
    }

    /// The value a banned token's logit is set to.
    #[must_use]
    pub fn disabled(self) -> f32 {
        match self {
            Self::F32 => f32::MIN,
            Self::F16 => f32::NEG_INFINITY,
        }
    }
}
