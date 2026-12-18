//! The cell runner as the tuner runs it: a child process called with `--config --mix --seconds
//! --out`, starting the fake batch engine like `ot-engine serve`, playing a mix against it and
//! the scripted live engine, and writing `ot-tune-cell/v1`. No GPU: the card's memory comes from
//! a file.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

mod common;

use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};
use std::sync::Arc;
use std::sync::atomic::{AtomicU16, Ordering};
use std::time::{Duration, Instant};

use ed25519_dalek::pkcs8::EncodePrivateKey;
use ot_engine_bench::fake_engine::{Script, serve};
use ot_engine_bench::tune::measure::Measurement;
use ot_engine_config::{LoadInputs, MapEnv, canonical, load};
use rustix::process::{Pid, Signal, kill_process};
use tokio::net::TcpListener;

/// A loopback port for a child process to bind, free now and BELOW the kernel's ephemeral range
/// (`net.ipv4.ip_local_port_range`, 32768 and up on Linux).
///
/// A port taken from `bind(127.0.0.1:0)` and released is ephemeral: until the engine binds it,
/// the kernel may hand it to any other `bind(:0)` or outgoing connection on the host (the scripted
/// servers of the tests beside this one, another lane's suite). The engine then failed to bind and
/// the runner's `Admin.Capacity` reached that other socket, which is how this file failed under
/// load and passed alone. Nothing is given a port of this range by the kernel, so only another
/// process asking for the same number can take one: the base is spread by process id and every
/// candidate is probed.
fn free_port() -> u16 {
    static NEXT: AtomicU16 = AtomicU16::new(0);
    const FIRST: u16 = 20_000;
    const SLOTS: u32 = 400;
    const PER_PROCESS: u16 = 25;
    let base = FIRST + u16::try_from(std::process::id() % SLOTS).unwrap() * PER_PROCESS;
    (0..PER_PROCESS * 4)
        .map(|_| base + NEXT.fetch_add(1, Ordering::Relaxed) % PER_PROCESS)
        .find(|port| std::net::TcpListener::bind(("127.0.0.1", *port)).is_ok())
        .unwrap()
}

/// An engine configuration listening on the given ports, with its secret in a file.
/// Returns `(config file, secret file)`.
fn engine_config(dir: &Path, http: u16, grpc: u16, secret: &str) -> (PathBuf, PathBuf) {
    let secret_file = dir.join("secret");
    std::fs::write(&secret_file, secret).unwrap();
    let mut config = load(&LoadInputs {
        operator_file: None,
        env: &MapEnv::new([("OT_ENGINE__GPU__PROFILE", "rtx3080ti-12g")]),
        gpu: None,
    })
    .unwrap()
    .config;
    config.server.http_bind = format!("127.0.0.1:{http}");
    config.server.grpc_bind = format!("127.0.0.1:{grpc}");
    config.auth.internal_secret_file = secret_file.display().to_string();
    config.shutdown.drain_s = 5;
    let file = dir.join("engine.toml");
    std::fs::write(&file, canonical(&config)).unwrap();
    (file, secret_file)
}

const SECRET: &str = "cell-secret";
const RUNNER: &str = env!("CARGO_BIN_EXE_ot-engine-bench");
const FAKE: &str = env!("CARGO_BIN_EXE_ot-batch-fake-engine");
const MIB: u64 = 1024 * 1024;

/// The chunk-latency histogram the fake engine reports at its first scrape and at its later ones:
/// 100 observations in (0.1, 0.2] arrive between them.
fn scrape_script() -> String {
    let at = |a: u32, b: u32| {
        format!(
            "ot_engine_live_chunk_latency_seconds_bucket{{engine=\"nvidia_streaming\",le=\"0.1\"}} {a}\n\
             ot_engine_live_chunk_latency_seconds_bucket{{engine=\"nvidia_streaming\",le=\"0.2\"}} {b}\n\
             ot_engine_live_chunk_latency_seconds_bucket{{engine=\"nvidia_streaming\",le=\"+Inf\"}} {b}\n"
        )
    };
    serde_json::to_string(&[at(10, 10), at(10, 110)]).unwrap()
}

struct Setup {
    dir: tempfile::TempDir,
    config: PathBuf,
    mix: PathBuf,
    ws: String,
    http: u16,
}

async fn setup(seconds_of_audio: u32) -> Setup {
    let dir = tempfile::tempdir().unwrap();
    let (manifest, root) = common::corpus(dir.path(), 4, seconds_of_audio);
    let (http, grpc) = (free_port(), free_port());
    let (config, _) = engine_config(dir.path(), http, grpc, SECRET);
    let corpus = serde_json::json!({"manifest": manifest, "root": root});
    let mix = dir.path().join("mix.json");
    std::fs::write(
        &mix,
        serde_json::json!({
            "schema":"ot-load-mix/v1","name":"cell","seed":2,
            "batch":{"arrival":{"kind":"closed_loop","clients":2},"source":{"kind":"scratch_path"},
                     "class":"bulk","asr":{"family":"auto","language":"en"},"corpora":[corpus]},
            "live":[{"engine":"nvidia_streaming","sessions":2,"stagger_s":0.2,"corpus":corpus}]
        })
        .to_string(),
    )
    .unwrap();
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let ws = format!("ws://{}/v1/live", listener.local_addr().unwrap());
    let script = Script::parse(
        "{\"at_audio_ms\":1000,\"delay_ms\":20,\"event\":{\"type\":\"partial\",\"words\":[]}}",
    )
    .unwrap();
    tokio::spawn(serve(listener, Arc::new(script)));
    Setup {
        dir,
        config,
        mix,
        ws,
        http,
    }
}

/// The runner's command line; `extra` is appended.
fn runner(s: &Setup, seconds: u64, vram: &str, extra: &[&str]) -> Command {
    let key = s.dir.path().join("live.pem");
    if !key.exists() {
        // The live tokens' key, made here: the scripted engine only checks that a token was offered.
        let signing = ed25519_dalek::SigningKey::from_bytes(&[7_u8; 32]);
        let pem = signing.to_pkcs8_pem(ed25519_dalek::pkcs8::spki::der::pem::LineEnding::LF);
        std::fs::write(&key, pem.unwrap().as_bytes()).unwrap();
    }
    let script = s.dir.path().join("scrapes.json");
    std::fs::write(&script, scrape_script()).unwrap();
    let mut cmd = Command::new(RUNNER);
    cmd.args(["cell", "--config"])
        .arg(&s.config)
        .arg("--mix")
        .arg(&s.mix)
        .args(["--seconds", &seconds.to_string(), "--out"])
        .arg(s.dir.path().join("cell.json"))
        .args(["--engine-bin", FAKE])
        .arg(format!("--engine-arg=--scrape-script={}", script.display()))
        .arg(format!("--vram={vram}"))
        .args([
            "--vram-sample-ms",
            "20",
            "--ready-timeout-s",
            "30",
            "--grace-s",
            "10",
        ])
        .args(["--ws-url", &s.ws, "--key"])
        .arg(key)
        .args(extra)
        .stdin(Stdio::null());
    cmd
}

async fn output(mut cmd: Command) -> Output {
    tokio::task::spawn_blocking(move || cmd.output().unwrap())
        .await
        .unwrap()
}

fn file_spec(path: &Path) -> String {
    format!("file:{}", path.display())
}

fn vram_file(dir: &Path, mib: u64) -> PathBuf {
    let path = dir.join("vram");
    std::fs::write(&path, (mib * MIB).to_string()).unwrap();
    path
}

/// Replaces the sampler's reading in one rename, so the cell never reads a truncated, empty file
/// between `write`'s truncate and its write (the GC14 push-tier flake: "cannot parse integer from
/// empty string").
fn write_reading(path: &Path, mib: u64) {
    let tmp = path.with_extension("tmp");
    std::fs::write(&tmp, (mib * MIB).to_string()).unwrap();
    std::fs::rename(&tmp, path).unwrap();
}

fn engine_log(s: &Setup) -> String {
    std::fs::read_to_string(s.dir.path().join("cell.engine.log")).unwrap_or_default()
}

#[tokio::test]
async fn a_cell_run_writes_the_measurement_the_tuner_reads_and_stops_the_engine_with_sigterm() {
    let s = setup(3).await;
    let vram = vram_file(s.dir.path(), 7000);
    let out = output(runner(&s, 3, &file_spec(&vram), &[])).await;
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );

    let m =
        Measurement::from_json(&std::fs::read_to_string(s.dir.path().join("cell.json")).unwrap())
            .unwrap();
    assert!(m.audio_s_per_s > 10.0, "{m:?}");
    assert_eq!(
        (m.live_sessions, m.vram_peak_mb, m.oom_events),
        (2, 7000, 0)
    );
    // 100 observations in (0.1, 0.2] between the two scrapes: rank 95 -> 0.195 s.
    let chunk = m.live["live.streaming.chunk_ms"];
    assert_eq!(chunk.n, 100);
    assert!((chunk.p95_ms - 195.0).abs() < 0.5, "{}", chunk.p95_ms);
    assert_eq!(m.live["live.diar.label_ms"].n, 0);
    // Both scrapes are kept beside the measurement, so the cell can be read back.
    let kept = |name: &str| std::fs::read_to_string(s.dir.path().join(name)).unwrap();
    assert!(kept("cell.before.prom").contains("le=\"0.2\"} 10\n"));
    assert!(kept("cell.after.prom").contains("le=\"0.2\"} 110\n"));
    // The engine ended through its SIGTERM handler, not by being killed.
    assert!(engine_log(&s).contains("drained"), "{}", engine_log(&s));
}

#[tokio::test]
async fn a_local_mint_run_keeps_the_engine_away_from_the_apis_control_endpoint() {
    let s = setup(2).await;
    let vram = vram_file(s.dir.path(), 7000);
    let out = output(runner(&s, 2, &file_spec(&vram), &["--mint", "local"])).await;
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    // The API knows no session minted here and would revoke it: the engine's control calls must
    // go to an address nothing answers on. The config file the runner was given is not rewritten.
    let log = engine_log(&s);
    assert!(
        log.contains("live.control_url=http://127.0.0.1:9\n"),
        "{log}"
    );
    let given = std::fs::read_to_string(&s.config).unwrap();
    assert!(given.contains("http://internal-rpc:8720"), "{given}");
}

#[tokio::test]
async fn the_vram_peak_is_the_highest_reading_during_the_run() {
    let s = setup(3).await;
    let vram = vram_file(s.dir.path(), 5000);
    let mut cmd = runner(&s, 3, &file_spec(&vram), &[]);
    let raise = vram.clone();
    let spike = tokio::spawn(async move {
        tokio::time::sleep(Duration::from_millis(1500)).await;
        write_reading(&raise, 9100);
        tokio::time::sleep(Duration::from_millis(400)).await;
        write_reading(&raise, 6000);
    });
    let out = tokio::task::spawn_blocking(move || cmd.output().unwrap())
        .await
        .unwrap();
    spike.await.unwrap();
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    let m =
        Measurement::from_json(&std::fs::read_to_string(s.dir.path().join("cell.json")).unwrap())
            .unwrap();
    assert_eq!(m.vram_peak_mb, 9100, "{m:?}");
}

#[tokio::test]
async fn capacity_refusals_the_engine_gives_are_reported() {
    let s = setup(3).await;
    let vram = vram_file(s.dir.path(), 7000);
    let out = output(runner(
        &s,
        3,
        &file_spec(&vram),
        &["--engine-arg=--exhaust-every=3"],
    ))
    .await;
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    let m =
        Measurement::from_json(&std::fs::read_to_string(s.dir.path().join("cell.json")).unwrap())
            .unwrap();
    assert!(m.resource_exhausted >= 3, "{m:?}");
    // They were batch jobs' refusals: reported as such, so a capacity search does not read them
    // as live sessions the engine could not hold.
    assert!(m.batch_refusals >= 3, "{m:?}");
}

#[tokio::test]
async fn a_card_in_the_forbidden_list_is_refused_before_an_engine_starts() {
    let s = setup(1).await;
    let out = output(runner(&s, 1, "nvml:0", &[])).await;
    assert_eq!(
        out.status.code(),
        Some(2),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    assert!(String::from_utf8_lossy(&out.stderr).contains("OT_FORBIDDEN_GPUS"));
    assert!(!s.dir.path().join("cell.engine.log").exists());
}

#[tokio::test]
async fn a_runner_that_gets_sigterm_stops_its_engine_gracefully_and_fails() {
    let s = setup(60).await;
    let vram = vram_file(s.dir.path(), 7000);
    let mut child = tokio::task::spawn_blocking({
        let mut cmd = runner(&s, 60, &file_spec(&vram), &[]);
        move || cmd.stderr(Stdio::piped()).spawn().unwrap()
    })
    .await
    .unwrap();
    // Wait for the engine to be up and the load to have begun.
    let up = format!("127.0.0.1:{}", s.http);
    let deadline = Instant::now() + Duration::from_secs(30);
    while std::net::TcpStream::connect(&up).is_err() {
        assert!(Instant::now() < deadline, "engine never came up");
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    tokio::time::sleep(Duration::from_secs(1)).await;
    let pid = Pid::from_raw(i32::try_from(child.id()).unwrap()).unwrap();
    kill_process(pid, Signal::TERM).unwrap();
    let status = tokio::task::spawn_blocking(move || child.wait().unwrap())
        .await
        .unwrap();
    assert_eq!(status.code(), Some(1));
    assert!(engine_log(&s).contains("drained"), "{}", engine_log(&s));
    assert!(!s.dir.path().join("cell.json").exists());
}

/// The gRPC bind used to happen inside a spawned task whose error nobody read: with the port
/// taken, the engine still answered ready over HTTP and the runner's `Admin.Capacity` went to
/// whoever held the port (a 404 from another test's HTTP server).
#[tokio::test]
async fn a_fake_engine_whose_grpc_port_is_taken_fails_at_start_and_names_the_port() {
    let dir = tempfile::tempdir().unwrap();
    let held = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let grpc = held.local_addr().unwrap().port();
    let (config, _) = engine_config(dir.path(), free_port(), grpc, SECRET);
    let mut child = Command::new(FAKE)
        .args(["serve", "--operator-file"])
        .arg(&config)
        .stdin(Stdio::null())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let deadline = Instant::now() + Duration::from_secs(10);
    let status = loop {
        if let Some(status) = child.try_wait().unwrap() {
            break status;
        }
        if Instant::now() >= deadline {
            let pid = Pid::from_raw(i32::try_from(child.id()).unwrap()).unwrap();
            kill_process(pid, Signal::TERM).unwrap();
            child.wait().unwrap();
            break std::process::ExitStatus::default();
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    };
    let mut stderr = String::new();
    std::io::Read::read_to_string(&mut child.stderr.take().unwrap(), &mut stderr).unwrap();
    // An engine that had to be stopped at the deadline was running without its gRPC port.
    assert_eq!(status.code(), Some(1), "{stderr}");
    assert!(stderr.contains(&format!("127.0.0.1:{grpc}")), "{stderr}");
}
