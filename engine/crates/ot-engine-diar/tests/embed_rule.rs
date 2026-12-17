//! The window rule, ported from `fit_to_window` and the #571 regression tests of
//! `v0.6.1:backend/tests/unit/test_diarizer_native_embed_window.py`: never hand the model a short,
//! zero-padded clip; repeat it, or tile a long one with evenly spaced full windows.

use ot_engine_diar::embed::{MAX_TILES, WINDOW_SAMPLES, WindowRule, fit_to_window, plan_windows};
use proptest::prelude::*;

fn ramp(n: usize) -> Vec<f32> {
    (1..=n).map(|i| i as f32).collect()
}

#[test]
fn a_short_clip_is_repeated_to_fill_the_window_never_padded() {
    for seconds in [0.05, 0.2, 0.8, 3.0] {
        let clip = ramp((seconds * 16_000.0) as usize + 1);
        let w = fit_to_window(&clip, WindowRule::TileTo10s);
        assert_eq!(w.len(), 1, "{seconds}s");
        assert_eq!(
            w[0].len(),
            WINDOW_SAMPLES,
            "{seconds}s must fill the model window"
        );
        assert_eq!(w[0][..clip.len()], clip[..]);
        assert_eq!(w[0][clip.len()], clip[0], "repeated, not zero-padded");
    }
}

#[test]
fn exactly_one_window_is_passed_through() {
    let clip = ramp(WINDOW_SAMPLES);
    assert_eq!(fit_to_window(&clip, WindowRule::TileTo10s), vec![clip]);
}

#[test]
fn a_long_clip_gets_evenly_spaced_windows_ending_at_its_last_samples() {
    let clip = ramp(WINDOW_SAMPLES * 3 + 50_000);
    let w = fit_to_window(&clip, WindowRule::TileTo10s);
    assert_eq!(w.len(), 3);
    assert_eq!(w[0][0], 1.0);
    let last = w.last().unwrap();
    assert_eq!(
        *last.last().unwrap(),
        clip.len() as f32,
        "the clip's last samples"
    );
    // np.linspace(0, 370000, 3).astype(int) == [0, 185000, 370000]
    assert_eq!(w[1][0], 185_001.0);
}

#[test]
fn the_tile_count_is_capped_and_spread_over_the_whole_clip() {
    let clip = ramp(WINDOW_SAMPLES * 100);
    let plans = plan_windows(clip.len(), WindowRule::TileTo10s);
    assert_eq!(plans.len(), MAX_TILES);
    let w = fit_to_window(&clip, WindowRule::TileTo10s);
    assert_eq!(w[0][0], 1.0);
    assert_eq!(*w[MAX_TILES - 1].last().unwrap(), clip.len() as f32);
}

#[test]
fn native_length_passes_the_span_as_it_is() {
    let clip = ramp(12_345);
    assert_eq!(fit_to_window(&clip, WindowRule::NativeLength), vec![clip]);
    assert!(fit_to_window(&[], WindowRule::NativeLength).is_empty());
    assert!(fit_to_window(&[], WindowRule::TileTo10s).is_empty());
}

proptest! {
    #![proptest_config(ProptestConfig::with_cases(24))]
    #[test]
    fn tiling_never_reads_outside_the_span_and_always_fills_the_window(len in 1usize..2_000_000) {
        let plans = plan_windows(len, WindowRule::TileTo10s);
        prop_assert!(!plans.is_empty() && plans.len() <= MAX_TILES);
        let span = ramp(len);
        for plan in plans {
            if let ot_engine_diar::embed::WindowPlan::Slice { offset, len: n } = plan {
                prop_assert!(offset + n <= len);
            }
            prop_assert_eq!(plan.cut(&span).len(), WINDOW_SAMPLES);
        }
    }
}
