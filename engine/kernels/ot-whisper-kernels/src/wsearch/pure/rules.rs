// SPDX-License-Identifier: Apache-2.0
//! The decisions of `wsearch_rules`, CTranslate2's logit processors in its order
//! (`src/decoding.cc:1090-1120`, Whisper's timestamp rules `src/models/whisper.cc:742-862` at
//! v4.8.4), as `ot_whisper::reference::search::rules` states them: the repetition penalty is the
//! only rule that changes a value, then every ban (n-gram, suppressed, suppressed at the first
//! step, timestamp rules) writes the same disabled value.
//!
//! The kernel applies each piece to one row in parallel; this module is what decides.

/// Whisper's special token ids, as `ot_whisper::vocab::SpecialTokens`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Special {
    /// `<|endoftext|>`.
    pub eot: u32,
    /// `<|nospeech|>`.
    pub no_speech: u32,
    /// `<|notimestamps|>`.
    pub no_timestamps: u32,
    /// The first timestamp token, `no_timestamps + 1`.
    pub timestamp_begin: u32,
    /// The last timestamp token, the vocabulary's last id.
    pub timestamp_end: u32,
}

/// `RepetitionPenalty` (`src/decoding_utils.cc:37-63`): a negative logit is multiplied by the
/// penalty, any other divided by it. The caller rounds the penalty and the result.
#[inline(always)]
pub fn penalised(value: f32, penalty: f32) -> f32 {
    if value < 0.0 {
        value * penalty
    } else {
        value / penalty
    }
}

/// `NoRepeatNgram` (`src/decoding_utils.cc:66-100`) at one start: when the `n - 1` generated
/// tokens from `start` equal the last `n - 1`, the token that followed them is banned. With
/// `n = 1` every generated token is banned. `token(j)` is generated token `j` of `len`.
#[inline(always)]
pub fn ngram_ban(len: usize, n: usize, start: usize, token: impl Fn(usize) -> u32) -> Option<u32> {
    if n == 0 || len < n || start + n > len {
        return None;
    }
    let tail = len + 1 - n;
    let mut j = 0;
    while j + 1 < n {
        if token(start + j) != token(tail + j) {
            return None;
        }
        j += 1;
    }
    Some(token(start + n - 1))
}

/// Most ranges a timestamp rule bans in one step.
pub const MAX_TIMESTAMP_BANS: usize = 3;

/// What `ApplyTimestampRules::apply` (`src/models/whisper.cc:764-845`) does to one row: the id
/// ranges it bans (half open, clamped by the caller to the vocabulary) and whether the timestamp
/// mass check (`should_sample_timestamp`, `:847-861`) follows.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct TimestampPlan {
    /// Banned ranges `[start, end)`; the first `count` are used.
    pub bans: [(u32, u32); MAX_TIMESTAMP_BANS],
    /// Ranges used.
    pub count: usize,
    /// Whether text tokens are banned when the timestamp mass wins.
    pub check_mass: bool,
}

impl TimestampPlan {
    #[inline(always)]
    fn push(&mut self, start: u32, end: u32) {
        self.bans[self.count] = (start, end);
        self.count += 1;
    }
}

/// The timestamp rules of a row that has generated `len` tokens: `last` and `penultimate` are its
/// last two (a single token is its own penultimate, as upstream reads it), `previous_timestamp`
/// the latest timestamp token among them.
#[inline(always)]
#[expect(
    clippy::too_many_arguments,
    reason = "the rule's inputs as the reference names them; a struct would only rename them"
)]
pub fn timestamp_plan(
    s: Special,
    len: usize,
    last: u32,
    penultimate: u32,
    previous_timestamp: Option<u32>,
    max_initial: u32,
) -> TimestampPlan {
    let mut plan = TimestampPlan {
        bans: [(0, 0); MAX_TIMESTAMP_BANS],
        count: 0,
        check_mass: false,
    };
    plan.push(s.no_timestamps, s.no_timestamps + 1);
    if len == 0 {
        plan.push(0, s.timestamp_begin);
        let last_allowed = s.timestamp_begin.saturating_add(max_initial);
        plan.push(last_allowed.saturating_add(1), s.timestamp_end + 1);
    } else if last >= s.timestamp_begin {
        if penultimate >= s.timestamp_begin {
            plan.push(s.timestamp_begin, s.timestamp_end + 1);
        } else {
            plan.push(0, s.eot);
            plan.push(s.timestamp_begin, last);
            plan.check_mass = true;
        }
    } else {
        if let Some(previous) = previous_timestamp {
            plan.push(s.timestamp_begin, previous + 1);
        }
        plan.check_mass = true;
    }
    plan
}

/// `should_sample_timestamp`: whether the log-sum-exp of the timestamp log probabilities beats
/// the best text log probability. `timestamp_max` and `timestamp_sum` are the maximum of the
/// timestamp log probabilities and `Σ exp(lp - timestamp_max)` (`reduce_logsumexp`,
/// `src/cpu/kernels.cc:376-399`).
#[inline(always)]
pub fn timestamp_mass_wins(text_max: f32, timestamp_max: f32, timestamp_sum: f32) -> bool {
    timestamp_sum.ln() + timestamp_max > text_max
}
