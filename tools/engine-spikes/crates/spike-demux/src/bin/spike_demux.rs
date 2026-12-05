//! S8 and S13: audio-only decode speed, isolation cost and object-storage streaming.
//!
//! `s8`: for each `--files` entry the ffmpeg CLI decodes audio only (`-map 0:a:N -vn -sn -dn`)
//! to s16le mono 16 kHz. Cases: plain sequential, `--parallel` concurrent copies, the same through
//! the sandboxed child (`--isolated`: empty user and network namespaces, RLIMIT_CPU and RLIMIT_AS,
//! seccomp allow-list), and piped stdin versus the file path. A `moov`-at-end MP4 in `--files`
//! makes the piped case fail, which is the recorded answer. Each decode reports audio seconds per
//! wall second, child CPU seconds (so audio seconds per CPU second, the per-core ceiling), time to
//! first PCM and the exit status.
//!
//! `s13`: one variant per invocation, so peak RSS is not shared between variants:
//! - `stream`: front-to-back GET piped to ffmpeg's stdin;
//! - `spool`: design (b), the object spooled to a size-capped file then decoded;
//! - `ot-demux`: design (a), the libav child (`ot-demux-child`, built with the `libav` feature)
//!   reading through a socketpair to this parent's ranged GETs with an 8 MiB read-ahead.
//!
//! The source is `--url` (a presigned MinIO URL) or `--file` (a local copy, for dry runs).
//! Reported: time to first PCM, decode throughput (audio s per wall s), bytes fetched over object
//! size, peak RSS of the child and of this process.
//!
//! CPU only; no GPU is involved.

use std::fs::File;
use std::io::Read;
use std::os::fd::OwnedFd;
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Instant;

use anyhow::{Context, Result, bail};
use clap::{Parser, Subcommand, ValueEnum};
use serde_json::{Value, json};
use spike_asr_common::result::SpikeResult;
use spike_demux::cli::{DecodeReport, Input, drain_pcm, pcm_seconds, run_ffmpeg};
use spike_demux::http::{HttpRange, open_stream};
use spike_demux::isolate::{Limits, SeccompMode, isolate};
use spike_demux::measure::{cpu_between, usage};
use spike_demux::range::{DEFAULT_READ, DEFAULT_WINDOW, FetchStats, RangeSource, ReadAhead};
use spike_demux::relay::serve;
use spike_demux::source::FileRange;
use spike_demux::supervise::{CHILD_CPU_SECONDS, CHILD_WALL_TIMEOUT, Watchdog, guard};

#[derive(Parser)]
#[command(about = "S8/S13: audio-only demux speed, isolation cost and ranged streaming")]
struct Cli {
    /// ffmpeg binary.
    #[arg(long, default_value = "ffmpeg")]
    ffmpeg: String,
    /// Audio stream index to decode.
    #[arg(long, default_value_t = 0)]
    audio_stream: usize,
    /// The `ot-spike-result/v1` file.
    #[arg(long)]
    result: PathBuf,
    #[command(subcommand)]
    mode: Mode,
}

#[derive(Clone, Copy, ValueEnum)]
enum Variant {
    Stream,
    Spool,
    OtDemux,
}

#[derive(Subcommand)]
enum Mode {
    /// ffmpeg decode throughput and isolation overhead.
    S8 {
        /// Media files (ladder WAVs, an MP4 with `moov` at the end, ...).
        #[arg(long, num_args = 1.., required = true)]
        files: Vec<PathBuf>,
        /// Concurrent decodes of the same file.
        #[arg(long, default_value_t = 8)]
        parallel: usize,
        /// Also run every case through the sandboxed child.
        #[arg(long)]
        isolated: bool,
        /// seccomp mode for the isolated cases.
        #[arg(long, value_enum, default_value = "allowlist")]
        seccomp: SeccompMode,
    },
    /// Object-storage streaming variants.
    S13 {
        /// Presigned object URL.
        #[arg(long, conflicts_with = "file")]
        url: Option<String>,
        /// Local file standing in for the object.
        #[arg(long)]
        file: Option<PathBuf>,
        /// Which design.
        #[arg(long, value_enum)]
        variant: Variant,
        /// The libav child binary (`ot-demux` variant).
        #[arg(long, default_value = "ot-demux-child")]
        child: String,
        /// Spool directory and size cap (`spool` variant).
        #[arg(long, default_value = ".")]
        spool_dir: PathBuf,
        /// Spool cap in bytes.
        #[arg(long, default_value_t = 8 << 30)]
        spool_cap: u64,
        /// Run the child sandboxed (user and network namespaces, rlimits, seccomp).
        #[arg(long)]
        isolated: bool,
        /// seccomp mode when isolated.
        #[arg(long, value_enum, default_value = "allowlist")]
        seccomp: SeccompMode,
    },
}

fn limits() -> Limits {
    Limits {
        cpu_seconds: 4 * 3600,
        address_space_bytes: 8 << 30,
        no_network: true,
    }
}

fn case(name: &str, input_desc: &str, report: &Result<DecodeReport>, cpu_s: f64) -> Value {
    match report {
        Ok(r) => {
            json!({"case": name, "input": input_desc, "report": r, "audio_s_per_wall_s": r.audio_s / r.wall_s,
            "child_cpu_s": cpu_s, "audio_s_per_cpu_s": if cpu_s > 0.0 { r.audio_s / cpu_s } else { f64::NAN }})
        }
        Err(e) => json!({"case": name, "input": input_desc, "error": format!("{e:#}")}),
    }
}

fn s8(
    cli: &Cli,
    files: &[PathBuf],
    parallel: usize,
    isolated: bool,
    seccomp: SeccompMode,
) -> Result<Value> {
    let mut rows = Vec::new();
    let variants: Vec<(&str, Option<(Limits, SeccompMode)>)> = if isolated {
        vec![("plain", None), ("isolated", Some((limits(), seccomp)))]
    } else {
        vec![("plain", None)]
    };
    for file in files {
        let desc = file.display().to_string();
        for (label, sandbox) in &variants {
            let before = usage();
            let r = run_ffmpeg(
                &cli.ffmpeg,
                Input::Path(desc.clone()),
                cli.audio_stream,
                *sandbox,
            );
            rows.push(case(
                &format!("{label}_file"),
                &desc,
                &r,
                cpu_between(&before, &usage()),
            ));

            let before = usage();
            let reader: Box<dyn Read + Send> = Box::new(File::open(file)?);
            let r = run_ffmpeg(
                &cli.ffmpeg,
                Input::Stdin(reader),
                cli.audio_stream,
                *sandbox,
            );
            rows.push(case(
                &format!("{label}_piped_stdin"),
                &desc,
                &r,
                cpu_between(&before, &usage()),
            ));

            let (before, started) = (usage(), Instant::now());
            let results: Vec<Result<DecodeReport>> = std::thread::scope(|scope| {
                let handles: Vec<_> = (0..parallel)
                    .map(|_| {
                        scope.spawn(|| {
                            run_ffmpeg(
                                &cli.ffmpeg,
                                Input::Path(desc.clone()),
                                cli.audio_stream,
                                *sandbox,
                            )
                        })
                    })
                    .collect();
                handles
                    .into_iter()
                    .map(|h| h.join().unwrap_or_else(|_| bail!("decode thread panicked")))
                    .collect()
            });
            let wall = started.elapsed().as_secs_f64();
            let audio: f64 = results
                .iter()
                .filter_map(|r| r.as_ref().ok())
                .map(|r| r.audio_s)
                .sum();
            let ok = results
                .iter()
                .filter(|r| r.as_ref().is_ok_and(|r| r.exit_ok && r.produced_audio))
                .count();
            let cpu = cpu_between(&before, &usage());
            rows.push(json!({"case": format!("{label}_parallel_{parallel}"), "input": desc, "decodes_ok": ok,
                "decodes": parallel, "audio_s_total": audio, "wall_s": wall, "aggregate_audio_s_per_wall_s": audio / wall,
                "child_cpu_s": cpu, "audio_s_per_cpu_s": if cpu > 0.0 { audio / cpu } else { f64::NAN }}));
        }
    }
    Ok(json!({"cases": rows, "usage": usage()}))
}

struct Counting<R> {
    inner: R,
    bytes: Arc<AtomicU64>,
}

impl<R: Read> Read for Counting<R> {
    fn read(&mut self, buf: &mut [u8]) -> std::io::Result<usize> {
        let n = self.inner.read(buf)?;
        self.bytes.fetch_add(n as u64, Ordering::Relaxed);
        Ok(n)
    }
}

fn open_object(
    url: &Option<String>,
    file: &Option<PathBuf>,
) -> Result<(Box<dyn Read + Send>, u64)> {
    match (url, file) {
        (Some(url), _) => {
            let size = HttpRange::new(url).size()?;
            Ok((Box::new(open_stream(url)?), size))
        }
        (None, Some(path)) => Ok((Box::new(File::open(path)?), std::fs::metadata(path)?.len())),
        (None, None) => bail!("pass --url or --file"),
    }
}

fn ot_demux(
    cli: &Cli,
    child: &str,
    source: impl RangeSource + Send + 'static,
    sandbox: Option<(Limits, SeccompMode)>,
) -> Result<(DecodeReport, FetchStats)> {
    let (mut parent_sock, child_sock) = std::os::unix::net::UnixStream::pair()?;
    let mut command = Command::new(child);
    command
        .arg(cli.audio_stream.to_string())
        .stdin(Stdio::from(OwnedFd::from(child_sock)))
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    guard(&mut command, CHILD_CPU_SECONDS);
    if let Some((limits, mode)) = sandbox {
        isolate(&mut command, limits, mode)?;
    }
    let started = Instant::now();
    let mut proc = command
        .spawn()
        .with_context(|| format!("spawning {child}"))?;
    let mut watchdog = Watchdog::arm(proc.id(), CHILD_WALL_TIMEOUT);
    drop(command); // closes this process's copy of the child's end of the socket
    let server = std::thread::spawn(move || {
        let mut cache = ReadAhead::new(source, DEFAULT_WINDOW, DEFAULT_READ);
        serve(&mut parent_sock, &mut cache)
    });
    let stderr = proc.stderr.take();
    let err = std::thread::spawn(move || {
        let mut text = String::new();
        if let Some(mut pipe) = stderr {
            let _ = pipe.read_to_string(&mut text);
        }
        text
    });
    let drained = drain_pcm(proc.stdout.take().context("no stdout")?, started);
    let timed_out = watchdog.disarm();
    let status = proc.wait()?;
    let (bytes, first) = drained?;
    if timed_out {
        bail!("{child} exceeded its {CHILD_WALL_TIMEOUT:?} wall-clock budget");
    }
    let stats = server
        .join()
        .map_err(|_| anyhow::anyhow!("relay panicked"))??;
    let stderr_tail: String = err
        .join()
        .unwrap_or_default()
        .chars()
        .rev()
        .take(400)
        .collect::<Vec<_>>()
        .into_iter()
        .rev()
        .collect();
    Ok((
        DecodeReport {
            audio_s: pcm_seconds(bytes),
            wall_s: started.elapsed().as_secs_f64(),
            first_pcm_s: first,
            pcm_bytes: bytes,
            exit_ok: status.success(),
            produced_audio: bytes > 0,
            exit_code: status.code(),
            stderr_tail,
        },
        stats,
    ))
}

#[expect(
    clippy::too_many_arguments,
    reason = "one CLI arm unpacked; splitting it would only rename the fields"
)]
fn s13(
    cli: &Cli,
    url: &Option<String>,
    file: &Option<PathBuf>,
    variant: Variant,
    child: &str,
    spool_dir: &std::path::Path,
    spool_cap: u64,
    isolated: bool,
    seccomp: SeccompMode,
) -> Result<Value> {
    let sandbox = isolated.then_some((limits(), seccomp));
    let size = match (url, file) {
        (Some(u), _) => HttpRange::new(u).size()?,
        (None, Some(p)) => FileRange::open(p)?.size()?,
        (None, None) => bail!("pass --url or --file"),
    };
    let before = usage();
    let (report, fetched, extra) = match variant {
        Variant::Stream => {
            let (reader, _) = open_object(url, file)?;
            let bytes = Arc::new(AtomicU64::new(0));
            let counted = Counting {
                inner: reader,
                bytes: Arc::clone(&bytes),
            };
            let report = run_ffmpeg(
                &cli.ffmpeg,
                Input::Stdin(Box::new(counted)),
                cli.audio_stream,
                sandbox,
            )?;
            (report, bytes.load(Ordering::Relaxed), json!({}))
        }
        Variant::Spool => {
            let started = Instant::now();
            let (reader, _) = open_object(url, file)?;
            let path = spool_dir.join(format!("s13-spool-{}.bin", std::process::id()));
            let mut out = File::create(&path)?;
            let copied = std::io::copy(&mut reader.take(spool_cap + 1), &mut out)?;
            drop(out);
            let spool_s = started.elapsed().as_secs_f64();
            let result = if copied > spool_cap {
                Err(anyhow::anyhow!(
                    "object exceeds the spool cap of {spool_cap} bytes"
                ))
            } else {
                run_ffmpeg(
                    &cli.ffmpeg,
                    Input::Path(path.display().to_string()),
                    cli.audio_stream,
                    sandbox,
                )
            };
            let _ = std::fs::remove_file(&path);
            let mut report = result?;
            report.first_pcm_s = report.first_pcm_s.map(|t| t + spool_s);
            report.wall_s += spool_s;
            (report, copied, json!({"spool_s": spool_s}))
        }
        Variant::OtDemux => {
            let (report, stats) = match (url, file) {
                (Some(u), _) => ot_demux(cli, child, HttpRange::new(u), sandbox)?,
                (None, Some(p)) => ot_demux(cli, child, FileRange::open(p)?, sandbox)?,
                (None, None) => bail!("pass --url or --file"),
            };
            (report, stats.bytes_fetched, json!({"relay": stats}))
        }
    };
    let after = usage();
    Ok(json!({
        "variant": match variant { Variant::Stream => "stream", Variant::Spool => "spool", Variant::OtDemux => "ot-demux" },
        "object_bytes": size, "bytes_fetched": fetched, "bytes_fetched_over_object_size": fetched as f64 / size as f64,
        "time_to_first_pcm_s": report.first_pcm_s, "audio_s_per_wall_s": report.audio_s / report.wall_s,
        "child_cpu_s": cpu_between(&before, &after), "report": report, "extra": extra,
        "peak_rss_kib": {"child": after.children_peak_rss_kib, "parent": after.self_peak_rss_kib,
            "sum": after.children_peak_rss_kib + i64::try_from(after.self_peak_rss_kib.unwrap_or(0)).unwrap_or(0)},
    }))
}

fn main() -> Result<()> {
    let cli = Cli::parse();
    let (spike, metrics) = match &cli.mode {
        Mode::S8 {
            files,
            parallel,
            isolated,
            seccomp,
        } => ("S8", s8(&cli, files, *parallel, *isolated, *seccomp)?),
        Mode::S13 {
            url,
            file,
            variant,
            child,
            spool_dir,
            spool_cap,
            isolated,
            seccomp,
        } => (
            "S13",
            s13(
                &cli, url, file, *variant, child, spool_dir, *spool_cap, *isolated, *seccomp,
            )?,
        ),
    };
    let mut result = SpikeResult::new(
        spike,
        "spike-demux",
        json!({"audio_stream": cli.audio_stream}),
    );
    result.metrics = metrics;
    result
        .notes
        .push("audio only: ffmpeg -map 0:a:N -vn -sn -dn; no video frame is decoded".to_owned());
    Ok(result.write(&cli.result)?)
}
