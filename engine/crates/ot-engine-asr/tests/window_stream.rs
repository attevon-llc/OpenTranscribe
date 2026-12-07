//! `WindowStream::blocking_recv_until`: the bounded wait the live decoders use so a stuck model
//! call cannot hold their thread.

use std::time::{Duration, Instant};

use ot_engine_asr::{AsrError, WindowOutcome};
use ot_engine_asr::{DeadlineElapsed, WindowFailure, WindowSink, WindowStream, window_channel};

fn failure(index: u32) -> WindowOutcome {
    Err(WindowFailure {
        index,
        error: AsrError::Cancelled,
    })
}

fn pair() -> (WindowSink, WindowStream) {
    window_channel(1)
}

#[test]
fn an_answer_that_never_comes_ends_the_wait_at_the_deadline() {
    let (_sink, mut stream) = pair();
    let started = Instant::now();
    let got = stream.blocking_recv_until(started + Duration::from_millis(100));
    let waited = started.elapsed();
    assert_eq!(got.unwrap_err(), DeadlineElapsed);
    assert!(waited >= Duration::from_millis(100), "{waited:?}");
    assert!(waited < Duration::from_secs(2), "{waited:?}");
}

#[test]
fn an_answer_that_arrives_in_time_wakes_the_wait_early() {
    let (sink, mut stream) = pair();
    let sender = std::thread::spawn(move || {
        std::thread::sleep(Duration::from_millis(50));
        sink.blocking_send(failure(7)).unwrap();
    });
    let started = Instant::now();
    let got = stream
        .blocking_recv_until(started + Duration::from_secs(10))
        .unwrap()
        .expect("an outcome");
    assert_eq!(got.unwrap_err().index, 7);
    assert!(started.elapsed() < Duration::from_secs(5));
    sender.join().unwrap();
}

#[test]
fn a_closed_channel_is_an_answer_of_none_not_a_timeout() {
    let (sink, mut stream) = pair();
    drop(sink);
    let got = stream.blocking_recv_until(Instant::now() + Duration::from_secs(10));
    assert!(matches!(got, Ok(None)));
}
