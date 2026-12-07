//! The PCM ring: wrap-around, coalesced reads, the reported gap.

use std::time::{Duration, Instant};

use ot_engine_live::ring::{PcmRing, RingError};

fn frame(start: i16, n: usize) -> Vec<i16> {
    (0..n).map(|i| start + i as i16).collect()
}

#[test]
fn wrap_around_keeps_sample_indexes_and_arrival_stamps() {
    let ring = PcmRing::new(10);
    let t0 = Instant::now();
    for k in 0..4_u64 {
        let at = t0 + Duration::from_millis(k * 10);
        ring.write(k * 4, &frame((k * 4) as i16, 4), at).unwrap();
    }
    assert_eq!((ring.oldest(), ring.end()), (6, 16));
    let read = ring.read_from(6, usize::MAX);
    assert_eq!(read.start, 6);
    assert_eq!(read.samples, frame(6, 10));
    assert_eq!(read.skipped, None);
    // Sample 6 came in the frame written at k = 1, sample 13 in k = 3.
    assert_eq!(ring.arrival_of(6), Some(t0 + Duration::from_millis(10)));
    assert_eq!(ring.arrival_of(13), Some(t0 + Duration::from_millis(30)));
    assert_eq!(ring.arrival_of(5), None);
    assert_eq!(ring.arrival_of(16), None);
}

#[test]
fn a_reader_behind_reads_the_coalesced_span_and_gets_the_gap() {
    let ring = PcmRing::new(8);
    let now = Instant::now();
    ring.write(0, &frame(0, 4), now).unwrap();
    // A reader at 2 that is still within the ring gets everything pending at once.
    assert_eq!(ring.read_from(2, usize::MAX).samples, frame(2, 2));
    ring.write(4, &frame(4, 4), now).unwrap();
    ring.write(8, &frame(8, 4), now).unwrap();
    let read = ring.read_from(2, usize::MAX);
    assert_eq!(read.skipped, Some(2..4));
    assert_eq!(read.start, 4);
    assert_eq!(read.samples, frame(4, 8));
    assert_eq!(ring.read_from(4, 3).samples, frame(4, 3));
}

#[test]
fn a_frame_out_of_sequence_is_refused() {
    let ring = PcmRing::new(8);
    ring.write(0, &frame(0, 4), Instant::now()).unwrap();
    assert_eq!(
        ring.write(6, &frame(6, 2), Instant::now()),
        Err(RingError::Discontinuous {
            expected: 4,
            got: 6
        })
    );
}
