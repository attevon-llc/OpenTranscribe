//! The per-tick loop, with a window of 4 s in 8 frames (0.5 s each), step 1 s, latency 2 s.

use ot_diart::{
    ClusterConfig, DiarizerConfig, Embeddings, LabelEvent, Labeller, OnlineDiarizer, Segmentation,
};

fn diarizer() -> OnlineDiarizer {
    OnlineDiarizer::new(DiarizerConfig {
        cluster: ClusterConfig {
            tau_active: 0.5,
            rho_update: 0.3,
            delta_new: 0.5,
            max_speakers: Some(2),
        },
        step_s: 1.0,
        latency_s: 2.0,
        window_s: 4.0,
    })
    .unwrap()
}

/// Local speaker 0 talks through the whole window, local 1 is silent.
fn one_talker() -> (Segmentation, Embeddings) {
    let data = (0..8).flat_map(|_| [0.9, 0.0]).collect();
    (
        Segmentation::new(8, 2, data).unwrap(),
        Embeddings::new(2, 2, vec![1.0, 0.0, 0.0, 1.0]).unwrap(),
    )
}

#[test]
fn a_talker_gives_a_provisional_turn_that_grows_with_every_tick() {
    let mut diarizer = diarizer();
    let mut labels = Labeller::new();
    let (seg, emb) = one_talker();

    let first = diarizer.step(0.0, &seg, &emb).unwrap();
    assert_eq!((first.region.start, first.region.end), (0.0, 3.0));
    let events = labels.ingest(&first);
    // Seven frames of 3/7 s over [0, 3]: the piece runs from the middle of frame 0 to the middle
    // of the frame after the last (index 7).
    let (start, end) = (0.5 * 3.0 / 7.0, 7.5 * 3.0 / 7.0);
    assert_eq!(events.len(), 2);
    assert!(matches!(
        events[0],
        LabelEvent::Speaker { speaker: 1, first_heard } if (first_heard - start).abs() < 1e-12
    ));
    assert!(matches!(
        events[1],
        LabelEvent::Turn { start: s, end: e, speaker: 1, provisional: true }
            if (s - start).abs() < 1e-12 && (e - end).abs() < 1e-12
    ));

    let second = diarizer.step(1.0, &seg, &emb).unwrap();
    assert_eq!((second.region.start, second.region.end), (3.0, 4.0));
    let events = labels.ingest(&second);
    assert_eq!(events.len(), 1, "same speaker, same turn: {events:?}");
    let LabelEvent::Turn {
        start: s,
        end: e,
        speaker: 1,
        provisional: true,
    } = events[0]
    else {
        panic!("{events:?}");
    };
    assert!((s - start).abs() < 1e-12, "the turn keeps its start");
    // Three frames of 1/3 s over [3, 4]: it ends at the middle of frame 3, 3 + 3.5 / 3.
    assert!((e - (3.0 + 3.5 / 3.0)).abs() < 1e-12, "{e}");

    assert_eq!(diarizer.clustering().active_centers(), vec![0]);
}

#[test]
fn the_buffer_keeps_only_the_windows_a_region_needs() {
    let mut diarizer = diarizer();
    let (seg, emb) = one_talker();
    let mut previous_end = 0.0;
    for k in 0..6 {
        let out = diarizer.step(f64::from(k), &seg, &emb).unwrap();
        assert!(
            (out.region.start - previous_end).abs() < 1e-12,
            "tick {k}: {:?}",
            out.region
        );
        previous_end = out.region.end;
    }
}

#[test]
fn settings_are_checked() {
    let mut cfg = DiarizerConfig {
        cluster: ClusterConfig {
            tau_active: 0.5,
            rho_update: 0.3,
            delta_new: 0.5,
            max_speakers: Some(2),
        },
        step_s: 1.0,
        latency_s: 5.0,
        window_s: 4.0,
    };
    assert!(OnlineDiarizer::new(cfg).is_err(), "latency past the window");
    cfg.latency_s = 0.5;
    assert!(OnlineDiarizer::new(cfg).is_err(), "latency below the step");
}

#[test]
fn speakers_appearing_later_widen_the_aggregate_without_a_cap() {
    let mut diarizer = OnlineDiarizer::new(DiarizerConfig {
        cluster: ClusterConfig {
            tau_active: 0.5,
            rho_update: 0.3,
            delta_new: 0.5,
            max_speakers: None,
        },
        step_s: 1.0,
        latency_s: 2.0,
        window_s: 4.0,
    })
    .unwrap();
    let (seg, emb) = one_talker();
    diarizer.step(0.0, &seg, &emb).unwrap();
    // A second voice joins in the next window: the first window knew one centre, this one two.
    let both = Segmentation::new(8, 2, (0..8).flat_map(|_| [0.9, 0.9]).collect()).unwrap();
    let out = diarizer.step(1.0, &both, &emb).unwrap();
    assert_eq!(diarizer.clustering().active_centers(), vec![0, 1]);
    let speakers: std::collections::BTreeSet<usize> =
        out.pieces.iter().map(|p| p.speaker).collect();
    // Hamming-weighted over the region [3, 4]: the new voice has the newer window's say, the
    // older window counts as 0 for it, and it still clears 0.5 on every frame (0.54, 0.71, 0.80).
    assert_eq!(speakers, [0, 1].into());
}

#[test]
fn centroids_carry_each_numbered_centre_sum_and_its_clean_speech_only() {
    let mut diarizer = OnlineDiarizer::new(DiarizerConfig {
        cluster: ClusterConfig {
            tau_active: 0.5,
            rho_update: 0.3,
            delta_new: 0.5,
            max_speakers: None,
        },
        step_s: 1.0,
        latency_s: 2.0,
        window_s: 4.0,
    })
    .unwrap();
    let mut labels = Labeller::new();
    let (seg, emb) = one_talker();
    labels.ingest(&diarizer.step(0.0, &seg, &emb).unwrap());
    // Alone over [0, 3]: the piece runs from the middle of frame 0 to the middle of frame 7 of
    // 3/7 s, three seconds of clean speech; its centre is the first embedding.
    let first = labels.centroids(diarizer.clustering());
    assert_eq!(first.len(), 1, "{first:?}");
    assert_eq!(
        (first[0].speaker, first[0].sum.clone()),
        (1, vec![1.0, 0.0])
    );
    assert!((first[0].evidence_s - 3.0).abs() < 1e-9, "{first:?}");

    // Both talk over all of [3, 4]: speaker 1's sum grows by its embedding, speaker 2 is new,
    // and neither gains clean speech from a second where the other also speaks.
    let both = Segmentation::new(8, 2, (0..8).flat_map(|_| [0.9, 0.9]).collect()).unwrap();
    labels.ingest(&diarizer.step(1.0, &both, &emb).unwrap());
    let second = labels.centroids(diarizer.clustering());
    assert_eq!(second.len(), 2, "{second:?}");
    assert_eq!(
        (second[0].speaker, second[0].sum.clone()),
        (1, vec![2.0, 0.0])
    );
    assert!((second[0].evidence_s - 3.0).abs() < 1e-9, "{second:?}");
    assert_eq!(
        (second[1].speaker, second[1].sum.clone()),
        (2, vec![0.0, 1.0])
    );
    assert!(second[1].evidence_s.abs() < 1e-9, "{second:?}");
}

#[test]
fn the_newest_assignment_and_a_centre_merge_are_exposed_for_consolidation() {
    let mut diarizer = OnlineDiarizer::new(DiarizerConfig {
        cluster: ClusterConfig {
            tau_active: 0.5,
            rho_update: 0.3,
            delta_new: 0.5,
            max_speakers: None,
        },
        step_s: 1.0,
        latency_s: 2.0,
        window_s: 4.0,
    })
    .unwrap();
    assert!(diarizer.assignment().is_none());
    let both = Segmentation::new(8, 2, (0..8).flat_map(|_| [0.9, 0.9]).collect()).unwrap();
    let emb = Embeddings::new(2, 2, vec![1.0, 0.0, 0.0, 1.0]).unwrap();
    diarizer.step(0.0, &both, &emb).unwrap();
    let map = diarizer.assignment().unwrap();
    assert_eq!((map.target(0), map.target(1)), (Some(0), Some(1)));
    diarizer.merge_centers(0, 1).unwrap();
    assert_eq!(diarizer.clustering().active_centers(), vec![0]);
}
