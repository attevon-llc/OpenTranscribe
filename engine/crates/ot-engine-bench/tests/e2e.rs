//! The simulator against the scripted fake engine on localhost: a partial the script sends 250 ms
//! after its audio is measured at 250 ms (plus or minus the scheduler) from the run log alone.
//! Real time, three seconds of audio; no GPU, no stack.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};

use ot_engine_bench::client::{Audio, Config, RunClock, run_session};
use ot_engine_bench::fake_engine::{Script, serve};
use ot_engine_bench::mint;
use ot_engine_bench::report::Line;
use tokio::net::TcpListener;
use tokio::sync::mpsc;

fn wav(seconds: u32) -> tempfile::NamedTempFile {
    let file = tempfile::Builder::new().suffix(".wav").tempfile().unwrap();
    let spec = hound::WavSpec {
        channels: 1,
        sample_rate: 16_000,
        bits_per_sample: 16,
        sample_format: hound::SampleFormat::Int,
    };
    let mut writer = hound::WavWriter::create(file.path(), spec).unwrap();
    for n in 0..16_000 * seconds {
        writer.write_sample(((n % 100) as i16 - 50) * 100).unwrap();
    }
    writer.finalize().unwrap();
    file
}

/// One partial per second of audio, sent `delay_ms` after the audio that ends the word.
fn script(delay_ms: u64) -> Script {
    let lines: Vec<String> = (1..=3_u64)
        .map(|s| {
            format!(
                "{{\"at_audio_ms\":{},\"delay_ms\":{delay_ms},\"event\":{{\"type\":\"partial\",\
                 \"utt\":1,\"rev\":{s},\"text\":\"w{s}\",\"words\":[{{\"w\":\"w{s}\",\
                 \"start\":{},\"end\":{s}.0,\"conf\":0.9}}]}}}}",
                s * 1000,
                s - 1
            )
        })
        .collect();
    Script::parse(&lines.join("\n")).unwrap()
}

async fn run(delay_ms: u64) -> (Vec<Line>, bool) {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(serve(listener, Arc::new(script(delay_ms))));
    let file = wav(3);
    let audio = Audio::from_wav(file.path(), 0.0, None).unwrap();
    let key = ed25519_dalek::SigningKey::from_bytes(&[7_u8; 32]);
    let cfg = Config {
        session: 0,
        ws_url: format!("ws://{addr}/v1/live"),
        token: mint::mint_local(
            &key,
            &mint::LocalSession {
                sid: "sim-0",
                engine_name: "ot-engine",
                engine: "auto",
                language: "en",
            },
            mint::now_unix_s(),
        ),
        language: "en".into(),
        engine: "auto".into(),
        frame_ms: 40,
        origin: None,
    };
    let (tx, mut rx) = mpsc::channel(4096);
    let wait = std::time::Duration::from_secs(30);
    let summary = tokio::time::timeout(wait, run_session(&cfg, &audio, RunClock::now(), tx))
        .await
        .unwrap()
        .unwrap();
    let mut lines = Vec::new();
    while let Some(line) = tokio::time::timeout(wait, rx.recv()).await.unwrap() {
        lines.push(line);
    }
    (lines, summary.ended)
}

#[tokio::test]
async fn a_partial_sent_250_ms_after_its_audio_is_measured_at_250_ms() {
    let (lines, ended) = run(250).await;
    assert!(ended, "the server's ended event arrived");
    let sent_at = |sample: u64| {
        lines.iter().find_map(|l| match l {
            // The frame holding the last sample of the word.
            Line::Frame { fs, us, .. } if *fs + 640 > sample => Some(*us),
            _ => None,
        })
    };
    let mut latencies = Vec::new();
    for line in &lines {
        if let Line::Event { us, ev, .. } = line
            && ev["type"] == "partial"
        {
            let end_s = ev["words"][0]["end"].as_f64().unwrap();
            let sample = (end_s * 16_000.0) as u64 - 1;
            latencies.push((*us as i64 - sent_at(sample).unwrap() as i64) as f64 / 1000.0);
        }
    }
    assert_eq!(latencies.len(), 3);
    latencies.sort_by(f64::total_cmp);
    let median = latencies[1];
    assert!(
        (235.0..=265.0).contains(&median),
        "first-word p50 {median} ms: {latencies:?}"
    );
}

#[tokio::test]
async fn seq_is_strictly_increasing_and_the_frames_are_logged_in_order() {
    let (lines, _) = run(10).await;
    let seqs: Vec<u64> = lines
        .iter()
        .filter_map(|l| match l {
            Line::Event { ev, .. } => ev["seq"].as_u64(),
            _ => None,
        })
        .collect();
    assert!(seqs.len() >= 4, "{seqs:?}");
    assert!(seqs.windows(2).all(|w| w[0] < w[1]), "{seqs:?}");
    let frames: Vec<u64> = lines
        .iter()
        .filter_map(|l| match l {
            Line::Frame { n, .. } => Some(*n),
            _ => None,
        })
        .collect();
    assert_eq!(frames.len(), 75);
    assert!(frames.windows(2).all(|w| w[1] == w[0] + 1));
}

#[tokio::test]
async fn a_connection_without_the_token_subprotocol_is_refused() {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(serve(listener, Arc::new(script(1))));
    let file = wav(1);
    let audio = Audio::from_wav(file.path(), 0.0, None).unwrap();
    let cfg = Config {
        session: 0,
        ws_url: format!("ws://{addr}/v1/live"),
        token: String::new(),
        language: "en".into(),
        engine: "auto".into(),
        frame_ms: 40,
        origin: None,
    };
    let (tx, _rx) = mpsc::channel(4096);
    // An empty token still offers the prefix: the server only checks that one was offered. The
    // refusal is the other direction: a plain WebSocket client with no subprotocol at all.
    let plain = tokio_tungstenite::connect_async(format!("ws://{addr}/v1/live")).await;
    assert!(plain.is_err());
    assert!(run_session(&cfg, &audio, RunClock::now(), tx).await.is_ok());
}

struct Counting(Arc<AtomicUsize>);

impl ot_engine_bench::sim::LineSink for Counting {
    fn accept(&mut self, _line: &Line) -> std::io::Result<()> {
        self.0.fetch_add(1, Ordering::Relaxed);
        Ok(())
    }
}

struct Broken;

impl ot_engine_bench::sim::LineSink for Broken {
    fn accept(&mut self, _line: &Line) -> std::io::Result<()> {
        Err(std::io::Error::other("disk full"))
    }
}

#[tokio::test]
async fn a_played_plan_feeds_every_sink_and_a_broken_sink_is_reported_not_fatal() {
    use ot_engine_bench::schedule::{Meeting, Plan};
    use ot_engine_bench::sim::{Minter, Options, RunLog, Source, play_plan};

    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(serve(listener, Arc::new(script(10))));
    let file = wav(2);
    let meetings: Vec<Meeting> = ["M1", "M2"]
        .iter()
        .map(|id| Meeting {
            recording_id: (*id).into(),
            audio: file.path().to_path_buf(),
            duration_s: 2.0,
        })
        .collect();
    let plan = Plan::from_seed(1, &meetings, 2, 0.1, &["auto"]).unwrap();
    let minter = Minter {
        source: Source::Local {
            key: Box::new(ed25519_dalek::SigningKey::from_bytes(&[7_u8; 32])),
            ws_url: format!("ws://{addr}/v1/live"),
            engine_name: "ot-engine".into(),
        },
        language: "en".into(),
        origin: None,
    };
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("run.jsonl");
    let clock = RunClock::now();
    let log = RunLog::create(&path, &plan, clock).unwrap();
    let seen = Arc::new(AtomicUsize::new(0));
    let opts = Options {
        frame_ms: 40,
        max_seconds: None,
    };
    let result = play_plan(
        plan,
        &minter,
        opts,
        clock,
        vec![
            Box::new(log),
            Box::new(Counting(Arc::clone(&seen))),
            Box::new(Broken),
        ],
    )
    .await;
    let message = result.unwrap_err().to_string();
    assert!(message.contains("log: disk full"), "{message}");
    let text = std::fs::read_to_string(&path).unwrap();
    let lines: Vec<&str> = text.lines().collect();
    assert!(
        lines[0].contains("\"schema\":\"ot-live-run/v1\""),
        "{}",
        lines[0]
    );
    assert!(lines.last().unwrap().starts_with("{\"k\":\"end\""));
    // Two sessions of 50 frames each, plus their events: the counting sink saw every line the
    // file did, less its header and end.
    assert_eq!(seen.load(Ordering::Relaxed), lines.len() - 2);
    assert!(lines.len() > 100);
}
