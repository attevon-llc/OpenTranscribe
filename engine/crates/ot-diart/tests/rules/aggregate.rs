//! `DelayedAggregation` (Hamming) and `Binarize`, on grids small enough to compute by hand:
//! 8-frame windows of 4 s (0.5 s a frame), step 1 s, latency 2 s, so two windows vote.

use ot_diart::{Buffer, DelayedAggregation, Scores, SlidingWindow, binarize};

const TOLERANCE: f64 = 1e-12;

fn buffer(start: f64, values: Vec<f64>) -> Buffer {
    let scores = Scores::new(values.len(), 1, values).unwrap();
    Buffer::new(scores, SlidingWindow::contiguous(start, 0.5)).unwrap()
}

fn assert_close(got: &[f64], want: &[f64]) {
    assert_eq!(got.len(), want.len(), "{got:?}");
    for (g, w) in got.iter().zip(want) {
        assert!((g - w).abs() < TOLERANCE, "{got:?} vs {want:?}");
    }
}

#[test]
fn two_windows_vote_with_their_hamming_weights() {
    // Newest window ends at 1 + 4 = 5 s, so the region is [3, 4]. A loose crop of a 1 s region on
    // 0.5 s frames reads 3 frames: 3..6 of the newer window and 5..8 of the older. The older one
    // says 1, the newer 0, so each row is w_old / (w_old + w_new) with numpy.hamming(8) =
    // [.08, .25319469, .64235963, .95444568, .95444568, .64235963, .25319469, .08].
    let aggregation = DelayedAggregation::new(1.0, 2.0).unwrap();
    assert_eq!(aggregation.num_overlapping_windows(), 2);
    let buffers = [buffer(0.0, vec![1.0; 8]), buffer(1.0, vec![0.0; 8])];
    let out = aggregation.aggregate(&buffers).unwrap();
    assert_close(
        out.scores.values(),
        &[0.4022779897196772, 0.20966067163297258, 0.11074816022331546],
    );
    assert_eq!((out.region.start, out.region.end), (3.0, 4.0));
    assert_eq!((out.window.start, out.window.step), (3.0, 1.0 / 3.0));
}

#[test]
fn the_first_window_answers_for_everything_back_to_time_zero() {
    // Alone, the window covers region [2, 3] (rows 3..6 = 3, 4, 5). The answer is stretched back
    // to 0: a crop of [0, 3] reads 7 frames, -1..6, and the frame before the data repeats frame 0
    // (0, 0, 1, 2), whose last 3 rows are the aggregate.
    let aggregation = DelayedAggregation::new(1.0, 2.0).unwrap();
    let out = aggregation
        .aggregate(&[buffer(0.0, (0..8).map(f64::from).collect())])
        .unwrap();
    assert_close(out.scores.values(), &[0.0, 0.0, 1.0, 2.0, 3.0, 4.0, 5.0]);
    assert_eq!((out.region.start, out.region.end), (0.0, 3.0));
    assert_eq!((out.window.start, out.window.step), (0.0, 3.0 / 7.0));
}

#[test]
fn only_the_very_first_window_is_prepended() {
    let aggregation = DelayedAggregation::new(1.0, 2.0).unwrap();
    let out = aggregation.aggregate(&[buffer(1.0, vec![0.5; 8])]).unwrap();
    assert_eq!(
        out.scores.frames(),
        3,
        "a lone window that starts after 0 is not prepended"
    );
}

#[test]
fn latency_at_the_step_aggregates_one_window() {
    let aggregation = DelayedAggregation::new(1.0, 1.0).unwrap();
    assert_eq!(aggregation.num_overlapping_windows(), 1);
    let out = aggregation
        .aggregate(&[buffer(2.0, vec![0.25; 8])])
        .unwrap();
    // Newest window ends at 6 s: region [5, 6].
    assert_eq!((out.region.start, out.region.end), (5.0, 6.0));
    assert_close(out.scores.values(), &[0.25, 0.25, 0.25]);
}

#[test]
fn the_latency_is_not_below_the_step() {
    assert!(DelayedAggregation::new(1.0, 0.5).is_err());
    assert!(DelayedAggregation::new(0.0, 1.0).is_err());
}

fn two_speakers(first: &[f64], second: &[f64]) -> Scores {
    let values = first
        .iter()
        .zip(second)
        .flat_map(|(&a, &b)| [a, b])
        .collect();
    Scores::new(first.len(), 2, values).unwrap()
}

#[test]
fn binarise_cuts_a_piece_from_the_middle_of_its_first_frame_to_the_middle_of_the_frame_after_its_last()
 {
    // Frames of 1 s from t = 10: frame k has its middle at 10.5 + k.
    let scores = two_speakers(
        &[0.0, 0.6, 0.7, 0.0, 0.0, 0.0],
        &[0.0, 0.0, 0.0, 0.0, 0.9, 0.9],
    );
    let pieces = binarize(&scores, &SlidingWindow::contiguous(10.0, 1.0), 0.5);
    let got: Vec<(usize, f64, f64)> = pieces.iter().map(|p| (p.speaker, p.start, p.end)).collect();
    // Speaker 1 is still active on the last frame, so it ends one frame past the data.
    assert_eq!(got, vec![(0, 11.5, 13.5), (1, 14.5, 16.5)]);
}

#[test]
fn a_speaker_active_on_frame_zero_starts_at_its_middle() {
    let scores = two_speakers(&[0.9, 0.9, 0.0], &[0.0, 0.0, 0.0]);
    let pieces = binarize(&scores, &SlidingWindow::contiguous(0.0, 1.0), 0.5);
    assert_eq!(pieces.len(), 1);
    assert_eq!((pieces[0].start, pieces[0].end), (0.5, 2.5));
}

#[test]
fn a_score_equal_to_the_threshold_is_not_active() {
    let scores = two_speakers(&[0.5, 0.5, 0.5], &[0.5, 0.51, 0.5]);
    let pieces = binarize(&scores, &SlidingWindow::contiguous(0.0, 1.0), 0.5);
    let got: Vec<(usize, f64, f64)> = pieces.iter().map(|p| (p.speaker, p.start, p.end)).collect();
    assert_eq!(got, vec![(1, 1.5, 2.5)]);
}

#[test]
fn a_speaker_can_have_several_pieces() {
    let scores = Scores::new(7, 1, vec![0.9, 0.0, 0.9, 0.9, 0.0, 0.0, 0.9]).unwrap();
    let pieces = binarize(&scores, &SlidingWindow::contiguous(0.0, 1.0), 0.5);
    let got: Vec<(f64, f64)> = pieces.iter().map(|p| (p.start, p.end)).collect();
    assert_eq!(got, vec![(0.5, 1.5), (2.5, 4.5), (6.5, 7.5)]);
}
