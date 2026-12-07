//! The splitter on recorded fragmented-MP4 streams (plan section 9, "engine unit").
//!
//! The fixtures were written by the pinned ffmpeg 8.1.4 with this crate's argv shape, from an 11 s
//! 160x90 testsrc2 + 440 Hz sine source:
//!
//! - `video_seg2_11s.mp4`: `-map 0:v:0 -map 0:a:0? ... -c:v libx264 -preset veryfast -crf 35
//!   -profile:v high -level:v 4.1 -pix_fmt yuv420p -vf scale=-2:'min(90,ih)' -fps_mode cfr
//!   -force_key_frames expr:gte(t,n_forced*2) -sc_threshold 0 -c:a aac -b:a 32k -ac 2 -ar 48000
//!   -avoid_negative_ts disabled -output_ts_offset 1
//!   -f mp4 -movflags +frag_keyframe+empty_moov+default_base_moof+skip_sidx+skip_trailer+frag_discont`
//!   (2 s segments);
//! - `audio_11s.mp4`: `-vn -map 0:a:0? ... -c:a aac -b:a 32k -ac 2 -ar 48000
//!   -avoid_negative_ts disabled -output_ts_offset 1 -frag_duration 80000
//!   -f mp4 -movflags +empty_moov+default_base_moof+skip_sidx+skip_trailer+frag_discont`.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers outside #[test] fns: any failure must fail the test"
)]

use ot_engine_playback::playlist::SegmentPlan;
use ot_engine_playback::splitter::{Piece, SplitError, SplitLimits, Splitter};

const VIDEO: &[u8] = include_bytes!("fixtures/video_seg2_11s.mp4");
const AUDIO: &[u8] = include_bytes!("fixtures/audio_11s.mp4");

const ROOMY: SplitLimits = SplitLimits {
    max_box_bytes: 64 << 20,
    max_segment_bytes: 64 << 20,
};

fn plan(duration: f64, seg: u32) -> SegmentPlan {
    SegmentPlan::new(duration, seg).unwrap()
}

/// Feeds `stream` in chunks of `chunk` bytes; returns every piece.
fn split(
    stream: &[u8],
    plan: SegmentPlan,
    limits: SplitLimits,
    chunk: usize,
) -> Result<Vec<Piece>, SplitError> {
    let mut s = Splitter::new(plan, limits, 0);
    let mut out = Vec::new();
    for c in stream.chunks(chunk) {
        out.extend(s.push(c)?);
    }
    out.extend(s.finish()?);
    Ok(out)
}

fn segment_ids(pieces: &[Piece]) -> Vec<u32> {
    pieces
        .iter()
        .filter_map(|p| match p {
            Piece::Segment { n, .. } => Some(*n),
            Piece::Init(_) => None,
        })
        .collect()
}

#[test]
fn a_video_stream_is_cut_into_its_init_and_one_segment_per_bin() {
    let pieces = split(VIDEO, plan(11.0, 2), ROOMY, 1 << 20).unwrap();
    let Some(Piece::Init(init)) = pieces.first() else {
        panic!("the first piece is not the init")
    };
    assert_eq!(&init.bytes[4..8], b"ftyp");
    assert_eq!(init.sample_descriptions.len(), 2, "video and audio tracks");
    assert_eq!(segment_ids(&pieces), [0, 1, 2, 3, 4, 5]);
    let total: usize = pieces
        .iter()
        .map(|p| match p {
            Piece::Init(i) => i.bytes.len(),
            Piece::Segment { bytes, .. } => bytes.len(),
        })
        .sum();
    assert_eq!(total, VIDEO.len(), "no byte is lost or duplicated");
    for p in &pieces[1..] {
        if let Piece::Segment { bytes, .. } = p {
            assert_eq!(&bytes[4..8], b"moof", "a segment starts with a fragment");
            assert!(
                !bytes.windows(4).any(|w| w == b"mfra"),
                "no trailer index in a segment (movflags skip_trailer)"
            );
        }
    }
}

#[test]
fn the_cut_does_not_depend_on_how_the_pipe_chunks_the_stream() {
    let whole = split(VIDEO, plan(11.0, 2), ROOMY, VIDEO.len()).unwrap();
    for chunk in [1, 7, 4096] {
        assert_eq!(
            split(VIDEO, plan(11.0, 2), ROOMY, chunk).unwrap(),
            whole,
            "chunk {chunk}"
        );
    }
}

#[test]
fn audio_fragments_are_binned_by_their_decode_time() {
    let pieces = split(AUDIO, plan(11.0, 6), ROOMY, 4096).unwrap();
    assert_eq!(segment_ids(&pieces), [0, 1]);
    let Some(Piece::Init(init)) = pieces.first() else {
        panic!("no init")
    };
    assert_eq!(init.sample_descriptions.len(), 1);
}

#[test]
fn a_job_started_later_files_nothing_before_its_start() {
    let mut s = Splitter::new(plan(11.0, 2), ROOMY, 3);
    let mut pieces = s.push(VIDEO).unwrap();
    pieces.extend(s.finish().unwrap());
    assert_eq!(segment_ids(&pieces), [3, 4, 5]);
}

#[test]
fn a_box_over_the_limit_ends_the_job() {
    let limits = SplitLimits {
        max_box_bytes: 1024,
        max_segment_bytes: 64 << 20,
    };
    let err = split(VIDEO, plan(11.0, 2), limits, 4096).unwrap_err();
    assert!(matches!(err, SplitError::BoxTooLarge { .. }), "{err}");
}

#[test]
fn a_segment_over_the_limit_ends_the_job() {
    let limits = SplitLimits {
        max_box_bytes: 64 << 20,
        max_segment_bytes: 2048,
    };
    let err = split(VIDEO, plan(11.0, 2), limits, 4096).unwrap_err();
    assert!(matches!(err, SplitError::SegmentTooLarge(0)), "{err}");
}

#[test]
fn a_box_without_a_size_is_refused() {
    // size 0: "to the end of the file", unbounded.
    let err = split(b"\0\0\0\0mdat", plan(11.0, 2), ROOMY, 64).unwrap_err();
    assert!(
        matches!(err, SplitError::BoxTooLarge { size: None, .. }),
        "{err}"
    );
}

#[test]
fn a_truncated_stream_is_a_protocol_error() {
    let err = split(&VIDEO[..VIDEO.len() - 10], plan(11.0, 2), ROOMY, 4096).unwrap_err();
    assert!(matches!(err, SplitError::Protocol(_)), "{err}");
}

#[test]
fn a_fragment_before_any_moov_is_a_protocol_error() {
    // Drop the init: the stream starts at the first moof.
    let first_moof = VIDEO.windows(4).position(|w| w == b"moof").unwrap() - 4;
    let err = split(&VIDEO[first_moof..], plan(11.0, 2), ROOMY, 4096).unwrap_err();
    assert!(matches!(err, SplitError::Protocol(_)), "{err}");
}

#[test]
fn garbage_is_a_protocol_error() {
    let err = split(&[0xff; 64], plan(11.0, 2), ROOMY, 64).unwrap_err();
    assert!(
        matches!(
            err,
            SplitError::BoxTooLarge { .. } | SplitError::Protocol(_)
        ),
        "{err}"
    );
}
