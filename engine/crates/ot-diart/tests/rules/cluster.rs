//! `OnlineSpeakerClustering`, rule by rule, on 2-d embeddings whose cosine distances are easy to
//! compute: unit vectors at known angles.

use ot_diart::{ClusterConfig, DiartError, Embeddings, OnlineClustering, Segmentation};

const FRAMES: usize = 10;

fn capped(delta_new: f64, max_speakers: Option<usize>) -> ClusterConfig {
    ClusterConfig {
        tau_active: 0.5,
        rho_update: 0.3,
        delta_new,
        max_speakers,
    }
}

fn config(delta_new: f64, max_speakers: usize) -> ClusterConfig {
    capped(delta_new, Some(max_speakers))
}

/// How a local speaker behaves over the window.
#[derive(Clone, Copy)]
enum Voice {
    /// Not speaking (peak 0.1, below `tau_active`).
    Silent,
    /// Active and long: 0.9 on every frame (mean 0.9 >= `rho_update`).
    Long,
    /// Active but short: 0.9 on one frame (peak 0.9, mean 0.09 < `rho_update`).
    Short,
}

fn seg(voices: &[Voice]) -> Segmentation {
    let mut data = Vec::new();
    for frame in 0..FRAMES {
        for voice in voices {
            data.push(match voice {
                Voice::Silent => 0.1,
                Voice::Long => 0.9,
                Voice::Short if frame == 0 => 0.9,
                Voice::Short => 0.0,
            });
        }
    }
    Segmentation::new(FRAMES, voices.len(), data).unwrap()
}

fn emb(rows: &[[f32; 2]]) -> Embeddings {
    Embeddings::new(rows.len(), 2, rows.concat()).unwrap()
}

fn assert_centers(clustering: &OnlineClustering, expected: &[f64]) {
    let got = clustering.centers();
    assert_eq!(got.len(), expected.len(), "centres {got:?}");
    for (g, e) in got.iter().zip(expected) {
        assert!(
            (g - e).abs() < 1e-6,
            "centres {got:?}, expected {expected:?}"
        );
    }
}

/// Two centres, c0 = [1, 0] and c1 = [-1, 0], from a first window of two long speakers, with
/// room for `max` centres.
fn with_two_centers(delta_new: f64, max: usize) -> OnlineClustering {
    let mut c = OnlineClustering::new(config(delta_new, max)).unwrap();
    c.identify(
        &seg(&[Voice::Long, Voice::Long]),
        &emb(&[[1.0, 0.0], [-1.0, 0.0]]),
    )
    .unwrap();
    c
}

#[test]
fn first_window_makes_a_centre_of_every_active_speaker_even_a_short_one() {
    let mut c = OnlineClustering::new(config(0.5, 4)).unwrap();
    let map = c
        .identify(
            &seg(&[Voice::Long, Voice::Silent, Voice::Short]),
            &emb(&[[1.0, 0.0], [0.0, 1.0], [-1.0, 0.0]]),
        )
        .unwrap();
    assert_eq!(map.target(0), Some(0));
    assert_eq!(map.target(1), None, "a silent speaker gets no centre");
    assert_eq!(
        map.target(2),
        Some(1),
        "a short one still does in the first window"
    );
    assert_eq!(c.active_centers(), vec![0, 1]);
    assert_centers(&c, &[1.0, 0.0, -1.0, 0.0]);
}

#[test]
fn a_nearby_speaker_is_matched_by_distance_not_by_position_and_adds_to_the_centre() {
    let mut c = with_two_centers(0.5, 4);
    // local 0 is near c1 (distance 1 - 0.8 = 0.2), local 1 near c0 (0.2): the map is swapped.
    let map = c
        .identify(
            &seg(&[Voice::Long, Voice::Long]),
            &emb(&[[-0.8, 0.6], [0.8, 0.6]]),
        )
        .unwrap();
    assert_eq!((map.target(0), map.target(1)), (Some(1), Some(0)));
    // The centres are running sums, not means: [1,0] + [0.8,0.6] and [-1,0] + [-0.8,0.6].
    assert_centers(&c, &[1.8, 0.6, -1.8, 0.6]);
}

#[test]
fn a_matched_but_short_speaker_does_not_move_the_centre() {
    let mut c = with_two_centers(0.5, 4);
    let map = c
        .identify(
            &seg(&[Voice::Short, Voice::Silent]),
            &emb(&[[0.8, 0.6], [0.0, 1.0]]),
        )
        .unwrap();
    assert_eq!(map.target(0), Some(0));
    assert_centers(&c, &[1.0, 0.0, -1.0, 0.0]);
}

#[test]
fn a_long_speaker_far_from_every_centre_creates_the_next_centre() {
    let mut c = with_two_centers(0.5, 4);
    // [0, 1] is at distance exactly 1 from c0 and c1.
    let map = c
        .identify(
            &seg(&[Voice::Long, Voice::Silent]),
            &emb(&[[0.0, 1.0], [0.0, 1.0]]),
        )
        .unwrap();
    assert_eq!(map.target(0), Some(2));
    assert_eq!(c.active_centers(), vec![0, 1, 2]);
    assert_centers(&c, &[1.0, 0.0, -1.0, 0.0, 0.0, 1.0]);
}

#[test]
fn a_distance_equal_to_delta_new_is_not_a_match() {
    let mut c = with_two_centers(1.0, 4);
    // Distance to c0 is exactly 1.0 = delta_new: masked, so a new centre. [0.1, 1] is 0.9005 away.
    let far = c
        .identify(
            &seg(&[Voice::Long, Voice::Silent]),
            &emb(&[[0.0, 1.0], [0.0, 1.0]]),
        )
        .unwrap();
    assert_eq!(far.target(0), Some(2));
    let mut c = with_two_centers(1.0, 4);
    let near = c
        .identify(
            &seg(&[Voice::Long, Voice::Silent]),
            &emb(&[[0.1, 1.0], [0.0, 1.0]]),
        )
        .unwrap();
    assert_eq!(near.target(0), Some(0));
    assert_eq!(c.active_centers(), vec![0, 1]);
}

#[test]
fn a_short_far_speaker_goes_to_the_nearest_free_centre_without_a_threshold_and_leaves_it_alone() {
    let mut c = with_two_centers(0.5, 4);
    // [0.2, 1] is 0.80 from c0 (past delta_new) and 1.20 from c1; it is short, so no new centre.
    let map = c
        .identify(
            &seg(&[Voice::Short, Voice::Silent]),
            &emb(&[[0.2, 1.0], [0.0, 1.0]]),
        )
        .unwrap();
    assert_eq!(
        map.target(0),
        Some(0),
        "the nearest centre, though 0.80 > delta_new"
    );
    assert_eq!(c.active_centers(), vec![0, 1], "no centre was created");
    assert_centers(&c, &[1.0, 0.0, -1.0, 0.0]);
}

#[test]
fn two_locals_of_one_voice_never_share_a_centre() {
    let mut c = with_two_centers(0.5, 4);
    // Both are close to c0. The optimal assignment gives c0 to local 0 (total 1.919 against
    // 2.081) and local 1 would get c1 at distance 1.91: past delta_new, so it is unmatched;
    // short, so it takes the nearest centre nobody holds: c1, unchanged.
    let map = c
        .identify(
            &seg(&[Voice::Long, Voice::Short]),
            &emb(&[[1.0, 0.1], [0.9, 0.4]]),
        )
        .unwrap();
    assert_eq!((map.target(0), map.target(1)), (Some(0), Some(1)));
    assert_centers(&c, &[2.0, 0.1, -1.0, 0.0]);
}

#[test]
fn an_unmatched_short_speaker_with_every_centre_taken_stays_unplaced() {
    let mut c = with_two_centers(0.5, 4);
    // Locals 0 and 1 match c0 and c1; local 2 is short, far from both and finds none free.
    let map = c
        .identify(
            &seg(&[Voice::Long, Voice::Long, Voice::Short]),
            &emb(&[[1.0, 0.0], [-1.0, 0.0], [0.0, 1.0]]),
        )
        .unwrap();
    assert_eq!(
        (map.target(0), map.target(1), map.target(2)),
        (Some(0), Some(1), None)
    );
    assert_eq!(c.active_centers(), vec![0, 1]);
}

#[test]
fn no_centre_is_created_past_max_speakers() {
    let mut c = OnlineClustering::new(config(0.5, 3)).unwrap();
    c.identify(
        &seg(&[Voice::Long, Voice::Long, Voice::Long]),
        &emb(&[[1.0, 0.0], [-1.0, 0.0], [0.0, 1.0]]),
    )
    .unwrap();
    assert_eq!(c.active_centers(), vec![0, 1, 2]);
    // Local 1 is long but the centres are full. Its assigned pair (c2, 0.86 away) is past
    // delta_new, so it is unmatched, and it lands on the nearest centre nobody holds, c2,
    // unchanged: the centre set does not grow.
    let map = c
        .identify(
            &seg(&[Voice::Long, Voice::Long, Voice::Silent]),
            &emb(&[[1.0, 0.0], [0.99, 0.14], [0.0, 1.0]]),
        )
        .unwrap();
    assert_eq!(map.target(0), Some(0));
    assert_eq!(map.target(1), Some(2));
    assert_eq!(c.active_centers(), vec![0, 1, 2]);
    assert_centers(&c, &[2.0, 0.0, -1.0, 0.0, 0.0, 1.0]);
}

#[test]
fn a_speaker_with_a_nan_embedding_is_not_active() {
    let mut c = OnlineClustering::new(config(0.5, 4)).unwrap();
    let map = c
        .identify(
            &seg(&[Voice::Long, Voice::Long]),
            &emb(&[[f32::NAN, 0.0], [1.0, 0.0]]),
        )
        .unwrap();
    assert_eq!((map.target(0), map.target(1)), (None, Some(0)));
}

#[test]
fn a_silent_first_window_still_starts_the_clustering() {
    let mut c = OnlineClustering::new(config(0.5, 4)).unwrap();
    c.identify(
        &seg(&[Voice::Silent, Voice::Silent]),
        &emb(&[[1.0, 0.0], [0.0, 1.0]]),
    )
    .unwrap();
    assert!(c.active_centers().is_empty());
    let map = c
        .identify(
            &seg(&[Voice::Long, Voice::Long]),
            &emb(&[[1.0, 0.0], [0.0, 1.0]]),
        )
        .unwrap();
    assert_eq!((map.target(0), map.target(1)), (Some(0), Some(1)));
}

#[test]
fn centres_are_never_reused_and_numbers_follow_creation_order() {
    let mut c = with_two_centers(0.5, 5);
    for angle in [[0.0, 1.0], [0.0, -1.0]] {
        c.identify(
            &seg(&[Voice::Long, Voice::Silent]),
            &emb(&[angle, [1.0, 0.0]]),
        )
        .unwrap();
    }
    assert_eq!(c.active_centers(), vec![0, 1, 2, 3]);
    assert_centers(&c, &[1.0, 0.0, -1.0, 0.0, 0.0, 1.0, 0.0, -1.0]);
}

#[test]
fn the_shapes_and_the_settings_are_checked() {
    let mut c = OnlineClustering::new(config(0.5, 2)).unwrap();
    let err = c
        .identify(
            &seg(&[Voice::Long, Voice::Long, Voice::Long]),
            &emb(&[[1.0, 0.0], [0.0, 1.0], [-1.0, 0.0]]),
        )
        .unwrap_err();
    assert_eq!(
        err,
        DiartError::TooManyLocalSpeakers {
            local: 3,
            centers: 2
        }
    );
    assert!(OnlineClustering::new(config(0.0, 2)).is_err());
    assert!(OnlineClustering::new(config(0.5, 0)).is_err());
    assert!(OnlineClustering::new(capped(0.5, None)).is_ok());
}

// ---- any number of speakers: the centre table has no cap unless one is set

const MANY_DIM: usize = 64;
const WINDOWS: usize = 14;

/// A one-hot unit vector: any two distinct ones are at cosine distance exactly 1.
fn voice(k: usize) -> [f32; MANY_DIM] {
    let mut v = [0.0; MANY_DIM];
    v[k] = 1.0;
    v
}

fn window_of(voices: &[usize]) -> (Segmentation, Embeddings) {
    let rows: Vec<f32> = voices.iter().flat_map(|&k| voice(k)).collect();
    (
        seg(&vec![Voice::Long; voices.len()]),
        Embeddings::new(voices.len(), MANY_DIM, rows).unwrap(),
    )
}

/// 14 windows of 3 new voices each: 42 distinct speakers, one after another.
fn hear_forty_two(c: &mut OnlineClustering) -> Vec<Vec<Option<usize>>> {
    (0..WINDOWS)
        .map(|w| {
            let (s, e) = window_of(&[3 * w, 3 * w + 1, 3 * w + 2]);
            let map = c.identify(&s, &e).unwrap();
            (0..3).map(|l| map.target(l)).collect()
        })
        .collect()
}

#[test]
fn forty_two_speakers_are_all_found_when_nothing_caps_them() {
    let mut c = OnlineClustering::new(capped(0.5, None)).unwrap();
    let maps = hear_forty_two(&mut c);
    let found: Vec<usize> = maps.iter().flatten().map(|t| t.unwrap()).collect();
    assert_eq!(
        found,
        (0..42).collect::<Vec<_>>(),
        "each new voice got its own, next centre"
    );
    assert_eq!(c.active_centers().len(), 42);
    // A voice heard long ago still goes to its own centre: nothing was merged.
    let (s, e) = window_of(&[0, 21, 41]);
    let map = c.identify(&s, &e).unwrap();
    assert_eq!(
        (map.target(0), map.target(1), map.target(2)),
        (Some(0), Some(21), Some(41))
    );
    assert_eq!(
        c.centers()[21 * MANY_DIM + 21],
        2.0,
        "the centre is the sum of its two sightings"
    );
}

#[test]
fn a_cap_of_twenty_is_what_merges_speakers() {
    // The same 42 voices against diart's own default cap: the table stops at 20, the rest are
    // folded into the centres that exist (or left unplaced). This is why it is not the default.
    let mut c = OnlineClustering::new(capped(0.5, Some(20))).unwrap();
    hear_forty_two(&mut c);
    assert_eq!(c.active_centers().len(), 20);
}

/// xorshift64*: a fixed pseudo-random stream without a dependency.
fn next(state: &mut u64) -> u64 {
    *state ^= *state >> 12;
    *state ^= *state << 25;
    *state ^= *state >> 27;
    state.wrapping_mul(0x2545_F491_4F6C_DD1D)
}

#[test]
fn without_a_cap_it_decides_exactly_as_diart_with_a_table_that_never_fills() {
    const DIM: usize = 8;
    let mut state = 0x9E37_79B9_7F4A_7C15_u64;
    let voices: Vec<[f32; DIM]> = (0..9)
        .map(|_| std::array::from_fn(|_| (next(&mut state) % 2001) as f32 / 1000.0 - 1.0))
        .collect();
    let mut unbounded = OnlineClustering::new(capped(0.7, None)).unwrap();
    let mut wide = OnlineClustering::new(capped(0.7, Some(200))).unwrap();
    for step in 0..60 {
        let kinds: Vec<Voice> = (0..3)
            .map(|_| match next(&mut state) % 4 {
                0 => Voice::Silent,
                1 => Voice::Short,
                _ => Voice::Long,
            })
            .collect();
        let rows: Vec<f32> = (0..3)
            .flat_map(|_| {
                let base = voices[(next(&mut state) % 9) as usize];
                base.map(|x| x + (next(&mut state) % 401) as f32 / 4000.0 - 0.05)
            })
            .collect();
        let emb = Embeddings::new(3, DIM, rows).unwrap();
        let (a, b) = (
            unbounded.identify(&seg(&kinds), &emb).unwrap(),
            wide.identify(&seg(&kinds), &emb).unwrap(),
        );
        for local in 0..3 {
            assert_eq!(
                a.target(local),
                b.target(local),
                "step {step} local {local}"
            );
        }
        assert_eq!(
            unbounded.active_centers(),
            wide.active_centers(),
            "step {step}"
        );
        assert_eq!(unbounded.centers(), wide.centers(), "step {step}");
    }
    assert!(
        unbounded.active_centers().len() > 1,
        "the sequence must create several centres"
    );
}

/// Two centres at right angles, c0 = [1, 0] and c1 = [0, 1], with no cap.
fn with_two_orthogonal_centers() -> OnlineClustering {
    let mut c = OnlineClustering::new(capped(0.5, None)).unwrap();
    c.identify(
        &seg(&[Voice::Long, Voice::Long]),
        &emb(&[[1.0, 0.0], [0.0, 1.0]]),
    )
    .unwrap();
    c
}

#[test]
fn a_merge_adds_the_old_centre_into_the_survivor_and_retires_it() {
    let mut c = with_two_orthogonal_centers();
    c.merge(0, 1).unwrap();
    assert_eq!(c.active_centers(), vec![0], "centre 1 is retired");
    assert_eq!(c.center(0), Some(&[1.0, 1.0][..]));
    assert_eq!(c.center(1), None);
    // [0, 1] is 0.293 from the merged centre: it goes there, never to the retired one.
    let map = c
        .identify(
            &seg(&[Voice::Long, Voice::Silent]),
            &emb(&[[0.0, 1.0], [0.0, 1.0]]),
        )
        .unwrap();
    assert_eq!(map.target(0), Some(0));
    assert_eq!(c.center(0), Some(&[1.0, 2.0][..]));
}

#[test]
fn a_retired_centre_number_is_never_handed_out_again() {
    let mut c = with_two_orthogonal_centers();
    c.merge(0, 1).unwrap();
    // [-1, 0] is 2.0 from the merged centre: a new centre, index 2, not the retired 1.
    let map = c
        .identify(
            &seg(&[Voice::Long, Voice::Silent]),
            &emb(&[[-1.0, 0.0], [0.0, 1.0]]),
        )
        .unwrap();
    assert_eq!(map.target(0), Some(2));
    assert_eq!(c.active_centers(), vec![0, 2]);
}

#[test]
fn a_short_far_speaker_never_falls_back_to_a_retired_centre() {
    let mut c = with_two_orthogonal_centers();
    c.merge(0, 1).unwrap();
    // Two short, far locals: the first takes the only live centre, the second finds none free
    // (the retired one does not count) and stays unplaced.
    let map = c
        .identify(
            &seg(&[Voice::Short, Voice::Short]),
            &emb(&[[-1.0, 0.0], [-1.0, -0.1]]),
        )
        .unwrap();
    let targets = [map.target(0), map.target(1)];
    assert!(targets.contains(&Some(0)), "{targets:?}");
    assert!(targets.contains(&None), "{targets:?}");
    assert!(!targets.contains(&Some(1)), "{targets:?}");
}

#[test]
fn merging_a_centre_into_itself_a_missing_one_or_a_retired_one_is_refused() {
    let mut c = with_two_orthogonal_centers();
    assert_eq!(c.merge(0, 0), Err(DiartError::UnknownCenter(0)));
    assert_eq!(c.merge(0, 5), Err(DiartError::UnknownCenter(5)));
    c.merge(0, 1).unwrap();
    assert_eq!(c.merge(0, 1), Err(DiartError::UnknownCenter(1)));
    assert_eq!(c.merge(1, 0), Err(DiartError::UnknownCenter(1)));
    assert_eq!(
        c.center(0),
        Some(&[1.0, 1.0][..]),
        "a refused merge changes nothing"
    );
}
