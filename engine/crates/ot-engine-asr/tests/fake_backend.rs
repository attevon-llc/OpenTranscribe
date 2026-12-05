//! The fake backend keeps the backend contract: all or none, `Busy` instead of blocking,
//! results through the sink, cancellation per window.

use std::sync::Arc;
use std::time::Duration;

use ot_engine_asr::testing::{FakeBackend, FakePcm, FixedPlanner, job_ctx, word_per_second};
use ot_engine_asr::{
    AsrBackend, AsrError, AsrOptions, PcmSource, Submission, WindowPlanner, WindowSpec,
    window_channel,
};
use ot_engine_vad::VadFrames;
use tokio_util::sync::CancellationToken;

const SR: u64 = 16_000;

/// A window of one span.
fn one(span: std::ops::Range<u64>) -> Vec<std::ops::Range<u64>> {
    Vec::from([span])
}

fn windows(range: std::ops::Range<u32>) -> Vec<WindowSpec> {
    range
        .map(|i| WindowSpec {
            index: i,
            spans: one(u64::from(i) * 2 * SR..(u64::from(i) * 2 + 2) * SR),
        })
        .collect()
}

#[test]
fn fake_backend_reports_busy_when_full() -> Result<(), Box<dyn std::error::Error>> {
    let backend = FakeBackend::new(Arc::new(word_per_second), 3, Duration::from_millis(200));
    let pcm = FakePcm::complete(vec![0.0; 20 * 16_000]);
    let (ctx, _permit) = job_ctx(CancellationToken::new())?;
    let opts = AsrOptions::default();
    let (sink, mut stream) = window_channel(8);

    let submit = |w: Vec<WindowSpec>| {
        backend.submit(
            &ctx,
            PcmSource::Host(&pcm),
            &opts,
            Submission {
                windows: w,
                sink: sink.clone(),
            },
        )
    };
    submit(windows(0..2))?;
    // Two of three slots are taken: a batch of two does not fit and none of it is taken.
    assert!(matches!(
        submit(windows(2..4)),
        Err(AsrError::Busy {
            retry_after_ms: 200
        })
    ));
    submit(windows(4..5))?;
    assert!(matches!(submit(windows(5..6)), Err(AsrError::Busy { .. })));
    assert_eq!(backend.submitted(), [0, 1, 4]);

    let mut seen = Vec::new();
    for _ in 0..3 {
        let result = stream.blocking_recv().ok_or("sink closed early")??;
        assert_eq!(result.segments.as_slice()[0].words.len(), 2);
        seen.push(result.index);
    }
    seen.sort_unstable();
    assert_eq!(seen, [0, 1, 4]);
    // Room again once the results are out.
    submit(windows(6..9))?;
    Ok(())
}

#[test]
fn a_cancelled_job_is_refused_and_its_queued_windows_fail() -> Result<(), Box<dyn std::error::Error>>
{
    let backend = FakeBackend::new(Arc::new(word_per_second), 4, Duration::from_millis(100));
    let pcm = FakePcm::complete(vec![0.0; 10 * 16_000]);
    let cancel = CancellationToken::new();
    let (ctx, _permit) = job_ctx(cancel.clone())?;
    let opts = AsrOptions::default();
    let (sink, mut stream) = window_channel(4);
    backend.submit(
        &ctx,
        PcmSource::Host(&pcm),
        &opts,
        Submission {
            windows: windows(0..2),
            sink: sink.clone(),
        },
    )?;
    cancel.cancel();
    for _ in 0..2 {
        let failure = stream.blocking_recv().ok_or("sink closed early")?.err();
        assert!(matches!(
            failure.map(|f| f.error),
            Some(AsrError::Cancelled)
        ));
    }
    let again = backend.submit(
        &ctx,
        PcmSource::Host(&pcm),
        &opts,
        Submission {
            windows: windows(2..3),
            sink,
        },
    );
    assert!(matches!(again, Err(AsrError::Cancelled)));
    Ok(())
}

#[test]
fn the_fixed_planner_releases_windows_as_the_scan_passes_them() {
    let opts = AsrOptions::default();
    let mut planner = FixedPlanner::new(2.0, &opts);
    // Speech in 0..1.5 s and 4.2..5 s: the first window and the tail, not the middle one.
    let speech = |i: u64| {
        let t = i * 512;
        !(3 * SR / 2..21 * SR / 5).contains(&t)
    };
    let probs: Vec<f32> = (0..157)
        .map(|i| if speech(i) { 0.9 } else { 0.1 })
        .collect();
    let total = 5 * SR;
    let early = VadFrames::from_parts(probs[..10].to_vec(), 10 * 512, false);
    assert!(planner.push(&early, total).is_empty());
    let mid = VadFrames::from_parts(probs[..63].to_vec(), 2 * SR + 256, false);
    let first = planner.push(&mid, total);
    assert_eq!(
        first,
        [WindowSpec {
            index: 0,
            spans: one(0..2 * SR)
        }]
    );
    let all = VadFrames::from_parts(probs, total, true);
    let rest = planner.push(&all, total);
    assert_eq!(
        rest,
        [WindowSpec {
            index: 1,
            spans: one(4 * SR..total)
        }]
    );
    assert!(planner.finish(total).is_empty());
}
