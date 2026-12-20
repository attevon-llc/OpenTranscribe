//! The regions assertion the two Silero tests share.

use ot_engine_vad::{VadFrames, regions};

use crate::fixture::Fixture;

/// Asserts the regions cut from `probs` equal faster-whisper's for every recorded parameter set.
pub(crate) fn assert_regions(fx: &Fixture, probs: &[f32]) {
    let frames = VadFrames::from_parts(probs.to_vec(), fx.audio_samples, true);
    for case in &fx.cases {
        let want: Vec<_> = case.regions.iter().map(|r| r[0]..r[1]).collect();
        let params = case.params.region_params();
        assert_eq!(regions(&frames, &params), want, "regions for {params:?}");
    }
}
