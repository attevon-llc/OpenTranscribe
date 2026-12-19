//! The oracle inputs of the lane tests, as lane windows.

use std::sync::Arc;

use ot_whisper::lane::LaneWindow;
use ot_whisper::reference::search::WindowSearch;

use crate::common::{TestResult, features, greedy_oracle};

/// One oracle input: its features and prompt.
pub(crate) type Input = (Arc<[f32]>, Vec<u32>);

/// The eight oracle inputs.
///
/// # Errors
///
/// A missing or malformed fixture.
pub(crate) fn inputs() -> TestResult<Vec<Input>> {
    greedy_oracle()?
        .sequences
        .into_iter()
        .map(|s| Ok((Arc::from(features(s.input)?), s.prompt)))
        .collect()
}

/// Input `i` as a window searched by `search`, tagged `i`.
pub(crate) fn window(
    inputs: &[Input],
    i: usize,
    search: &WindowSearch,
    capture: bool,
) -> LaneWindow<usize> {
    LaneWindow {
        input: Arc::clone(&inputs[i].0).into(),
        prompt: inputs[i].1.clone(),
        search: search.clone(),
        align: None,
        capture,
        tag: i,
    }
}
