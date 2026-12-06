//! The parent side of a decode, against a child that speaks the protocol (no libav, no sandbox).

mod common;
#[path = "common/session.rs"]
mod session;

use std::sync::Arc;
use std::time::Duration;

use ot_engine_audio::child::{ChildCommand, ExitKind};
use ot_engine_audio::decoder::Decoder as _;
use ot_engine_audio::errors::DecodeError;
use ot_engine_audio::metrics::FailureReason;
use ot_engine_audio::session::{ChildDecoder, ChildSettings};
use ot_engine_audio::source::FetchError;

use common::{Recorder, decoder, settings};
use session::{BrokenSource, MemorySource, drain, request};

type Check = fn(&DecodeError) -> bool;

fn pattern(len: usize) -> Vec<u8> {
    (0..len).map(|i| (i % 251) as u8).collect()
}

#[tokio::test]
async fn a_decode_runs_end_to_end_through_the_protocol() {
    let object = pattern(300_000);
    let recorder = Arc::new(Recorder::default());
    let mut session = decoder(&["ok"], &recorder)
        .start(request(1, u64::MAX), Arc::new(MemorySource(object.clone())))
        .unwrap();
    let probe = (&mut session.probe).await.unwrap().unwrap();
    assert_eq!(probe.selected, 1);
    let (blocks, error) = drain(&mut session).await;
    assert!(error.is_none(), "{error:?}");
    let samples: Vec<i16> = blocks
        .iter()
        .flat_map(|b| b.samples.iter().copied())
        .collect();
    let expected: Vec<i16> = object.iter().map(|&b| i16::from(b) * 100).collect();
    assert_eq!(samples, expected);
    assert!(blocks.iter().enumerate().all(|(i, b)| b.index == i as u64));
}

#[tokio::test]
async fn failures_of_the_media_map_to_decode_errors() {
    let recorder = Arc::new(Recorder::default());
    let source = || Arc::new(MemorySource(pattern(1000)));
    let cases: [(&[&str], u32, Check); 5] = [
        (&["ok"], 5, |e| {
            matches!(e, DecodeError::TrackOutOfRange { requested: 5 })
        }),
        (&["fail", "no-audio"], 0, |e| {
            matches!(e, DecodeError::NoAudioStream)
        }),
        (&["fail", "corrupt"], 0, |e| {
            matches!(e, DecodeError::Corrupt)
        }),
        (&["fail", "drm"], 0, |e| matches!(e, DecodeError::Drm)),
        (&["fail", "oom"], 0, |e| {
            matches!(e, DecodeError::Child(FailureReason::MemoryLimit))
        }),
    ];
    for (args, track, check) in cases {
        let session = decoder(args, &recorder)
            .start(request(track, u64::MAX), source())
            .unwrap();
        let error = session.probe.await.unwrap().unwrap_err();
        assert!(check(&error), "{args:?}: {error:?}");
    }
}

#[tokio::test]
async fn child_crash_fails_only_its_job() {
    let recorder = Arc::new(Recorder::default());
    let mut crashing = decoder(&["crash-after", "2"], &recorder)
        .start(request(0, u64::MAX), Arc::new(MemorySource(pattern(1000))))
        .unwrap();
    let mut healthy = decoder(&["ok"], &recorder)
        .start(
            request(0, u64::MAX),
            Arc::new(MemorySource(pattern(200_000))),
        )
        .unwrap();
    let (blocks, error) = drain(&mut crashing).await;
    assert_eq!(blocks.len(), 2);
    assert!(
        matches!(error, Some(DecodeError::Child(FailureReason::Exit))),
        "{error:?}"
    );
    let (blocks, error) = drain(&mut healthy).await;
    assert!(error.is_none(), "{error:?}");
    assert_eq!(
        blocks.iter().map(|b| b.samples.len()).sum::<usize>(),
        200_000
    );
}

#[tokio::test]
async fn a_child_that_breaks_the_protocol_ends_its_job_with_a_protocol_failure() {
    let recorder = Arc::new(Recorder::default());
    for mode in ["garbage", "bad-index"] {
        let mut session = decoder(&[mode], &recorder)
            .start(request(0, u64::MAX), Arc::new(MemorySource(pattern(1000))))
            .unwrap();
        assert!(
            (&mut session.probe).await.unwrap().is_ok(),
            "{mode}: the probe was fine"
        );
        let (blocks, error) = drain(&mut session).await;
        assert!(blocks.is_empty(), "{mode}");
        assert!(
            matches!(error, Some(DecodeError::Child(FailureReason::Protocol))),
            "{mode}: {error:?}"
        );
    }
}

#[tokio::test]
async fn a_protocol_failure_before_the_probe_arrives_on_the_probe() {
    let recorder = Arc::new(Recorder::default());
    let session = decoder(&["oversize-read"], &recorder)
        .start(request(0, u64::MAX), Arc::new(MemorySource(pattern(1000))))
        .unwrap();
    let error = session.probe.await.unwrap().unwrap_err();
    assert!(
        matches!(error, DecodeError::Child(FailureReason::Protocol)),
        "{error:?}"
    );
}

#[tokio::test]
async fn limits_and_empty_streams_are_enforced_by_the_parent() {
    let recorder = Arc::new(Recorder::default());
    let mut capped = decoder(&["synthetic", "3"], &recorder)
        .start(request(0, 20_000), Arc::new(MemorySource(pattern(1000))))
        .unwrap();
    let (_, error) = drain(&mut capped).await;
    assert!(matches!(error, Some(DecodeError::TooLong)), "{error:?}");
    let mut empty = decoder(&["empty-done"], &recorder)
        .start(request(0, u64::MAX), Arc::new(MemorySource(pattern(1000))))
        .unwrap();
    let (_, error) = drain(&mut empty).await;
    assert!(
        matches!(error, Some(DecodeError::ZeroDuration)),
        "{error:?}"
    );
    let refused =
        decoder(&["ok"], &recorder).start(request(0, u64::MAX), Arc::new(MemorySource(Vec::new())));
    assert!(matches!(refused.err(), Some(DecodeError::EmptyInput)));
}

#[tokio::test]
async fn a_source_that_cannot_be_read_is_the_cause_not_the_child() {
    let recorder = Arc::new(Recorder::default());
    let mut session = decoder(&["ok"], &recorder)
        .start(request(0, u64::MAX), Arc::new(BrokenSource(5000)))
        .unwrap();
    let (blocks, error) = drain(&mut session).await;
    assert!(blocks.is_empty());
    assert!(
        matches!(error, Some(DecodeError::Source(FetchError::Timeout))),
        "{error:?}"
    );
}

#[tokio::test]
async fn closing_the_channel_ends_the_child() {
    let recorder = Arc::new(Recorder::default());
    let mut session = decoder(&["stream-forever"], &recorder)
        .start(request(0, u64::MAX), Arc::new(MemorySource(pattern(1000))))
        .unwrap();
    assert!(session.blocks.recv().await.unwrap().is_ok());
    drop(session);
    for _ in 0..200 {
        if !recorder.reaped.lock().unwrap().is_empty() {
            break;
        }
        tokio::time::sleep(Duration::from_millis(25)).await;
    }
    let reaped = recorder.reaped.lock().unwrap().clone();
    assert_eq!(reaped.len(), 1);
    assert!(
        !reaped[0].sent_term,
        "the child left on EOF, no signal needed"
    );
    assert!(
        matches!(reaped[0].exit, Some(ExitKind::Code(_))),
        "{:?}",
        reaped[0]
    );
    assert!(recorder.terminated.lock().unwrap().is_empty());
}

#[tokio::test]
async fn silence_times_out_and_an_unresponsive_child_gets_sigterm_and_nothing_else() {
    let recorder = Arc::new(Recorder::default());
    // A child that ignores EOF and SIGTERM and never speaks: sh with TERM ignored.
    let command = ChildCommand {
        program: "/bin/sh".into(),
        args: vec!["-c".into(), "trap '' TERM; sleep 2".into()],
    };
    let settings = ChildSettings {
        first_audio_timeout: Duration::from_millis(200),
        reap_grace: Duration::from_millis(150),
        ..settings()
    };
    let session = ChildDecoder::with(
        command,
        settings,
        recorder.clone(),
        Arc::new(ot_engine_audio::metrics::NoMetrics),
    )
    .start(request(0, u64::MAX), Arc::new(MemorySource(pattern(1000))))
    .unwrap();
    let error = session.probe.await.unwrap().unwrap_err();
    assert!(
        matches!(error, DecodeError::Child(FailureReason::Timeout)),
        "{error:?}"
    );
    for _ in 0..100 {
        if !recorder.reaped.lock().unwrap().is_empty() {
            break;
        }
        tokio::time::sleep(Duration::from_millis(25)).await;
    }
    let reaped = recorder.reaped.lock().unwrap().clone();
    assert_eq!(reaped.len(), 1);
    assert!(reaped[0].sent_term);
    assert_eq!(
        reaped[0].exit, None,
        "the child ignored SIGTERM and was left to the kernel"
    );
    // `Supervisor` has one signal method, so SIGTERM (once) is every signal that can be sent.
    assert_eq!(recorder.terminated.lock().unwrap().len(), 1);
}

#[tokio::test]
async fn a_child_that_stops_reading_ends_at_the_wall_deadline() {
    let recorder = Arc::new(Recorder::default());
    let mut req = request(0, u64::MAX);
    req.limits.wall_clock = Duration::from_millis(800);
    // The parent's replies fill the socket and its send blocks; only the deadline can end that.
    let session = decoder(&["stall"], &recorder)
        .start(req, Arc::new(MemorySource(pattern(8 << 20))))
        .unwrap();
    let ended = tokio::time::timeout(Duration::from_secs(6), session.probe).await;
    let error = ended
        .expect("the session hung past its wall clock")
        .unwrap()
        .unwrap_err();
    assert!(
        matches!(error, DecodeError::Child(FailureReason::Timeout)),
        "{error:?}"
    );
}

#[derive(Default)]
struct Unreaped(std::sync::Mutex<Vec<i64>>);

impl ot_engine_audio::metrics::DecodeMetrics for Unreaped {
    fn failure(&self, _: FailureReason) {}
    fn first_audio(&self, _: ot_engine_audio::decoder::ContainerKind, _: Duration) {}
    fn decoded(&self, _: Duration, _: Duration) {}
    fn bytes(&self, _: u64, _: u64) {}
    fn host_pcm_bytes(&self, _: ot_engine_audio::spool::PcmFormat, _: i64) {}
    fn unreaped_children(&self, delta: i64) {
        if let Ok(mut deltas) = self.0.lock() {
            deltas.push(delta);
        }
    }
}

#[tokio::test]
async fn an_unreaped_child_keeps_its_slot_and_is_counted() {
    let recorder = Arc::new(Recorder::default());
    let metrics = Arc::new(Unreaped::default());
    // A child that ignores EOF and SIGTERM for two seconds, in a decoder with one slot.
    let command = ChildCommand {
        program: "/bin/sh".into(),
        args: vec!["-c".into(), "trap '' TERM; sleep 2".into()],
    };
    let settings = ChildSettings {
        first_audio_timeout: Duration::from_millis(200),
        reap_grace: Duration::from_millis(150),
        max_concurrent: 1,
        ..settings()
    };
    let decoder = ChildDecoder::with(command, settings, recorder.clone(), metrics.clone());
    let first = decoder
        .start(request(0, u64::MAX), Arc::new(MemorySource(pattern(1000))))
        .unwrap();
    assert!(first.probe.await.unwrap().is_err());
    for _ in 0..100 {
        if decoder.unreaped_children() == 1 {
            break;
        }
        tokio::time::sleep(Duration::from_millis(25)).await;
    }
    assert_eq!(
        decoder.unreaped_children(),
        1,
        "the child that ignored SIGTERM is counted"
    );

    // The slot is still taken: the next session cannot even start its child until the first one
    // is really gone (about two seconds after it started), then times out like the first.
    let waited = std::time::Instant::now();
    let second = decoder
        .start(request(0, u64::MAX), Arc::new(MemorySource(pattern(1000))))
        .unwrap();
    assert!(second.probe.await.unwrap().is_err());
    assert!(
        waited.elapsed() > Duration::from_millis(900),
        "started too early: {:?}",
        waited.elapsed()
    );
    assert_eq!(
        metrics.0.lock().unwrap()[..2],
        [1, -1],
        "counted up, then down once it was gone"
    );
}

#[tokio::test]
async fn a_child_that_sandboxed_itself_passes_the_parents_check() {
    let recorder = Arc::new(Recorder::default());
    let settings = ChildSettings {
        require_sandbox: true,
        ..settings()
    };
    let command = ChildCommand {
        program: common::FAKE_CHILD.into(),
        args: vec!["sandboxed".into(), "ok".into()],
    };
    let decoder = ChildDecoder::with(
        command,
        settings,
        recorder,
        Arc::new(ot_engine_audio::metrics::NoMetrics),
    );
    let mut session = decoder
        .start(
            request(0, u64::MAX),
            Arc::new(MemorySource(pattern(50_000))),
        )
        .unwrap();
    // Awaited first so a failure names its cause instead of only an empty stream (wave 6).
    let probe = (&mut session.probe).await.unwrap();
    assert!(probe.is_ok(), "{probe:?}");
    let (blocks, error) = drain(&mut session).await;
    assert!(error.is_none(), "{error:?}");
    assert_eq!(
        blocks.iter().map(|b| b.samples.len()).sum::<usize>(),
        50_000
    );
}

/// Wave 6: the gate ran cargo under `flock`, whose lock descriptor every process below it inherits
/// without close-on-exec. The sandboxed child refused it (a descriptor above 2) and every decode
/// failed. The parent must hand the child only its channel, whatever the engine inherited.
#[tokio::test]
async fn a_descriptor_the_engine_inherited_does_not_reach_the_child() {
    let stray = std::fs::File::open("/dev/null").unwrap();
    rustix::io::fcntl_setfd(&stray, rustix::io::FdFlags::empty()).unwrap();
    let settings = ChildSettings {
        require_sandbox: true,
        ..settings()
    };
    let command = ChildCommand {
        program: common::FAKE_CHILD.into(),
        args: vec!["sandboxed".into(), "ok".into()],
    };
    let mut session = ChildDecoder::with(
        command,
        settings,
        Arc::new(Recorder::default()),
        Arc::new(ot_engine_audio::metrics::NoMetrics),
    )
    .start(
        request(0, u64::MAX),
        Arc::new(MemorySource(pattern(20_000))),
    )
    .unwrap();
    let probe = (&mut session.probe).await.unwrap();
    assert!(probe.is_ok(), "{probe:?}");
    let (blocks, error) = drain(&mut session).await;
    assert!(error.is_none(), "{error:?}");
    assert_eq!(
        blocks.iter().map(|b| b.samples.len()).sum::<usize>(),
        20_000
    );
    drop(stray);
}

/// Wave 6, under load: a decode that failed before its probe ended the block stream cleanly, so a
/// consumer that read only the blocks saw 0 samples and no error. Each case fails before or at
/// the first frame; the block stream must end with the error, and the probe must carry it too.
#[tokio::test]
async fn a_failure_before_the_probe_also_ends_the_block_stream_with_an_error() {
    let recorder = Arc::new(Recorder::default());
    let child = |args: &[&str]| ChildCommand {
        program: common::FAKE_CHILD.into(),
        args: args.iter().map(|a| (*a).into()).collect(),
    };
    let cases: [(ChildCommand, Check); 4] = [
        // The spawn fails: the error comes from the session task before any child exists.
        (
            ChildCommand {
                program: "/nonexistent/ot-fake-child".into(),
                args: Vec::new(),
            },
            |e| matches!(e, DecodeError::Child(FailureReason::Exit)),
        ),
        // The sandbox refuses to run (the first `--parent-pid` is not its parent), so the child
        // exits 2 before its first frame. EOF reads as `Exit`, or as `Protocol` when the kernel
        // reports ECONNRESET for the unread `Start`.
        (child(&["sandboxed", "--parent-pid", "1", "ok"]), |e| {
            matches!(
                e,
                DecodeError::Child(FailureReason::Exit | FailureReason::Protocol)
            )
        }),
        (child(&["oversize-read"]), |e| {
            matches!(e, DecodeError::Child(FailureReason::Protocol))
        }),
        (child(&["fail", "corrupt"]), |e| {
            matches!(e, DecodeError::Corrupt)
        }),
    ];
    for (command, check) in cases {
        let label = format!("{:?} {:?}", command.program, command.args);
        let mut session = ChildDecoder::with(
            command,
            settings(),
            recorder.clone(),
            Arc::new(ot_engine_audio::metrics::NoMetrics),
        )
        .start(request(0, u64::MAX), Arc::new(MemorySource(pattern(1000))))
        .unwrap();
        let (blocks, error) = drain(&mut session).await;
        assert!(blocks.is_empty(), "{label}");
        assert!(
            matches!(&error, Some(e) if check(e)),
            "{label}: the block stream must end with the error, got {error:?}"
        );
        let probe = (&mut session.probe).await.unwrap();
        assert!(matches!(&probe, Err(e) if check(e)), "{label}: {probe:?}");
    }
}

#[tokio::test]
async fn a_child_that_skipped_the_sandbox_is_refused_before_it_is_served() {
    let recorder = Arc::new(Recorder::default());
    let settings = ChildSettings {
        require_sandbox: true,
        ..settings()
    };
    // The same child, without the `sandboxed` prefix: it asks for bytes right away.
    let command = ChildCommand {
        program: common::FAKE_CHILD.into(),
        args: vec!["ok".into()],
    };
    let decoder = ChildDecoder::with(
        command,
        settings,
        recorder,
        Arc::new(ot_engine_audio::metrics::NoMetrics),
    );
    let source = Arc::new(session::CountingSource::new(pattern(50_000)));
    let session = decoder.start(request(0, u64::MAX), source.clone()).unwrap();
    let error = session.probe.await.unwrap().unwrap_err();
    assert!(
        matches!(error, DecodeError::Child(FailureReason::Protocol)),
        "{error:?}"
    );
    assert_eq!(
        source.reads(),
        0,
        "not one byte was served to an unsandboxed child"
    );
}
