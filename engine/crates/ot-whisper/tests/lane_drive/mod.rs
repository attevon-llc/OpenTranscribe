//! Drives a [`WhisperLane`] to completion for the lane tests, shared by the ones that run one.

use ot_whisper::lane::{Done, LaneDevice, LaneWindow, OpenGate, WhisperLane};

use crate::common::TestResult;

/// Admits the windows `make` builds for `order` as groups free up and runs `lane` until every one
/// has finished; `pick` turns each finished window into its result, returned by tag.
///
/// # Errors
///
/// A window `make` or `pick` refused, a lane error, or a window that never finished.
pub(crate) fn drive<D: LaneDevice, R>(
    lane: &mut WhisperLane<D, usize>,
    inputs: usize,
    order: impl IntoIterator<Item = usize>,
    mut make: impl FnMut(usize) -> TestResult<LaneWindow<usize>>,
    mut pick: impl FnMut(Done<usize>) -> TestResult<R>,
) -> TestResult<Vec<R>> {
    let mut results: Vec<Option<R>> = std::iter::repeat_with(|| None).take(inputs).collect();
    let mut queue = order.into_iter().peekable();
    while queue.peek().is_some() || !lane.is_idle() {
        while lane.free_groups() > 0 {
            let Some(i) = queue.next() else { break };
            lane.admit(make(i)?).map_err(|r| r.error)?;
        }
        for done in lane.advance(&mut OpenGate)?.finished {
            let tag = done.tag;
            results[tag] = Some(pick(done)?);
        }
    }
    results
        .into_iter()
        .map(|r| r.ok_or_else(|| "a window never finished".into()))
        .collect()
}
