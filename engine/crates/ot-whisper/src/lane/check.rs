//! What a check makes of the read-back state: how soon a group can finish, and a finished
//! group's result.

use super::LaneError;
use super::admit::GroupCtl;
use super::device::GroupReadback;
use super::history::walk;
use super::state::ctl;
use crate::reference::search::WindowResult;
use crate::search::finalize;

/// Steps until a group can next finish: the rest of its prompt plus one decision, or one.
#[must_use]
pub(crate) fn soonest_finish(pos: i32, prompt_len: usize) -> usize {
    let pos = usize::try_from(pos).unwrap_or(0);
    prompt_len.saturating_sub(pos).max(1)
}

/// Steps a window may take in all: its prompt but the last token, then `step_limit` decisions.
#[must_use]
pub(crate) fn step_bound(prompt_len: usize, step_limit: usize) -> usize {
    prompt_len.saturating_sub(1) + step_limit
}

/// The result of a finished group whose first row is lane row `base`.
///
/// # Errors
///
/// [`LaneError::Device`] when the history names a row outside the group.
pub(crate) fn group_result(
    back: &GroupReadback,
    c: &GroupCtl,
    base: usize,
    prompt_len: usize,
    positions: usize,
) -> Result<WindowResult, LaneError> {
    let t = positions;
    let corrupt = || LaneError::Device("a history entry names a row outside its group".into());
    let tokens = |hist: &[i32], len: i32| -> Result<Vec<u32>, LaneError> {
        let len = usize::try_from(len).map_err(|_| corrupt())?;
        walk(&back.tok, t, base, hist, prompt_len..prompt_len + len).ok_or_else(corrupt)
    };
    let mut raw = Vec::new();
    let count = if c.mode == ctl::MODE_BEAM {
        for (k, len) in back.fin_len.iter().enumerate() {
            if *len < 0 {
                break;
            }
            let hist = back.fin_hist.get(k * t..(k + 1) * t).ok_or_else(corrupt)?;
            raw.push((tokens(hist, *len)?, back.fin_score[k]));
        }
        c.num_hypotheses as usize
    } else {
        for row in 0..c.width as usize {
            let hist = back.hist.get(row * t..(row + 1) * t).ok_or_else(corrupt)?;
            raw.push((tokens(hist, back.len[row])?, back.score[row]));
        }
        raw.len()
    };
    Ok(WindowResult {
        hypotheses: finalize(raw, c.length_penalty, count),
        no_speech_prob: back.nsp,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_group_in_its_prompt_cannot_finish_before_the_prompt_is_fed() {
        // Prompt of 4: positions 0..=3 are fed; the step at position 3 makes the first choice.
        assert_eq!(soonest_finish(0, 4), 4);
        assert_eq!(soonest_finish(3, 4), 1);
        assert_eq!(soonest_finish(9, 4), 1);
        assert_eq!(step_bound(4, 224), 227);
    }
}
