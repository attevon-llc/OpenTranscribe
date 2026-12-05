// SPDX-License-Identifier: Apache-2.0
//! Search kernels: logit rules, greedy choice, log-softmax top-k, beam apply, sampling and token
//! probabilities (WN plan section 2.4, rows 19-24).
//!
//! # The step they run in
//!
//! After the decoder step has written each stepped row's raw logits (`[R][V]` FP32), one captured
//! graph launches, in order: [`rules::wsearch_rules`], then [`rows::wsearch_argmax`],
//! [`rows::wsearch_sample`], [`beam::wsearch_logsoftmax_topk`] and [`beam::wsearch_beam_apply`].
//! Every value that differs between groups is read from the lane's device state (WN-3), so each
//! kernel serves the groups of its own `ctl` mode and skips the rest, and one graph replays any
//! mix of greedy, sampled and beam groups. The alignment replay's rows (flag `FORCED`) are
//! skipped by all of them and served by [`token_prob::wsearch_token_prob`] alone.
//!
//! The semantics are LN-C3's host reference, `ot_whisper::reference::search` (CTranslate2 4.8.4),
//! written to the lane state as LN-C2's lane does (`ot_whisper::lane`, WN plan section 5.0):
//!
//! - A group's prompt is fed to its first row, one position per step. At the position of
//!   `<|startoftranscript|>` the rules record the no-speech probability from the raw logits.
//!   While the fed position is not the prompt's last, the choosing kernel of the group's mode
//!   only moves the row on (`pos += 1`). Only the last kernel of a step writes `pos`, so every
//!   kernel of the step sees the same position.
//! - At the prompt's last position the group makes its first choice, from the first row's
//!   logits, for every row it uses, and sets `gstate.PHASE` to 1.
//! - A row's generated tokens are positions `plen ..= pos` of its hypothesis, read through the
//!   history table: position `j` is `tok[hist[r][j]][j]` (WN-6).
//! - A choice at position `p` writes the token to `(row, p + 1)`, unless it is the end token,
//!   and leaves `pos` at `p + 1`, or marks the row `DONE`.
//!
//! The decisions themselves are the plain functions of [`pure`], which the host tests check
//! against the reference on CPU; the kernels add only the parallel reads and writes.

pub mod beam;
mod block;
pub mod lane;
pub mod pure;
pub mod rows;
pub mod rules;
pub mod token_prob;
