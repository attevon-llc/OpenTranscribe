//! Decoding one span of a recording through the sandboxed ffmpeg child.

mod common;

use std::sync::Arc;

use ot_engine_audio::errors::DecodeError;
use ot_engine_audio::ffmpeg::args::SpanSpec;
use ot_engine_audio::ffmpeg::media::decode_span;

use common::{LIMITS, MemorySource, Recorder, make};

/// A 5 s mono ramp (`t / 10`, so the sample at second `t` is `t / 10`) in FLAC: a sample's value
/// says where in the recording it came from.
fn ramp() -> Vec<u8> {
    make(
        "ramp.flac",
        &[
            "-f",
            "lavfi",
            "-i",
            "aevalsrc=t/10:s=16000:d=5",
            "-c:a",
            "flac",
        ],
    )
}

#[tokio::test]
async fn a_span_decode_returns_only_that_stretch_of_the_recording() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let span = SpanSpec {
        audio_stream: 0,
        start_s: 2.0,
        duration_s: 1.0,
    };
    let pcm = decode_span(&runner, Arc::new(MemorySource(ramp())), &span, LIMITS)
        .await
        .unwrap();
    assert!(
        (15_990..=16_010).contains(&pcm.len()),
        "one second of 16 kHz samples, got {}",
        pcm.len()
    );
    assert!(
        (pcm[0] - 0.2).abs() < 0.002,
        "starts at second 2: {}",
        pcm[0]
    );
    let last = pcm[pcm.len() - 1];
    assert!((last - 0.3).abs() < 0.002, "ends at second 3: {last}");
}

#[tokio::test]
async fn a_span_that_runs_past_the_end_is_cut_there_and_one_that_starts_past_it_is_empty() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let tail = SpanSpec {
        audio_stream: 0,
        start_s: 4.5,
        duration_s: 10.0,
    };
    let pcm = decode_span(&runner, Arc::new(MemorySource(ramp())), &tail, LIMITS)
        .await
        .unwrap();
    assert!(
        (7_990..=8_010).contains(&pcm.len()),
        "half a second, got {}",
        pcm.len()
    );
    let beyond = SpanSpec {
        start_s: 9.0,
        ..tail
    };
    let error = decode_span(&runner, Arc::new(MemorySource(ramp())), &beyond, LIMITS)
        .await
        .unwrap_err();
    assert!(matches!(error, DecodeError::ZeroDuration), "{error:?}");
}
