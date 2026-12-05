//! The ffmpeg CLI as the baseline decoder (S8) and the spool variant (S13 design (b)).
//!
//! Audio only: `-map 0:a:N -vn -sn -dn` discards every other stream at the demuxer, so no video
//! frame is ever decoded. Output is s16le mono 16 kHz on stdout.

use std::io::{self, Read, Write};
use std::process::{Command, Stdio};
use std::time::Instant;

use anyhow::{Context, Result};
use serde::Serialize;

use crate::isolate::{Limits, SeccompMode, isolate};
use crate::supervise::{CHILD_CPU_SECONDS, CHILD_WALL_TIMEOUT, Watchdog, guard};

/// Bytes per second of s16le mono 16 kHz PCM.
pub const PCM_BYTES_PER_S: f64 = 32_000.0;

/// What one decode did.
#[derive(Debug, Clone, Serialize)]
pub struct DecodeReport {
    /// Seconds of audio produced.
    pub audio_s: f64,
    /// Wall seconds from spawn to exit.
    pub wall_s: f64,
    /// Seconds from spawn to the first PCM byte.
    pub first_pcm_s: Option<f64>,
    /// PCM bytes produced.
    pub pcm_bytes: u64,
    /// Exit status was success. ffmpeg exits 0 after "partial file" demux errors on a
    /// non-seekable MP4, so read this together with `produced_audio`.
    pub exit_ok: bool,
    /// At least one PCM byte came out.
    pub produced_audio: bool,
    /// Exit code, when the process exited normally.
    pub exit_code: Option<i32>,
    /// Last bytes of stderr.
    pub stderr_tail: String,
}

/// Where the child reads its input from.
pub enum Input {
    /// A path or URL ffmpeg opens itself.
    Path(String),
    /// Bytes pushed to its stdin (`-i pipe:0`).
    Stdin(Box<dyn Read + Send>),
}

/// Arguments for an audio-only decode of audio stream `audio_stream` to s16le mono 16 kHz.
#[must_use]
pub fn ffmpeg_args(input: &str, audio_stream: usize) -> Vec<String> {
    [
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        input,
        "-map",
        &format!("0:a:{audio_stream}"),
        "-vn",
        "-sn",
        "-dn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-f",
        "s16le",
        "pipe:1",
    ]
    .iter()
    .map(|s| (*s).to_owned())
    .collect()
}

/// Seconds of audio in `bytes` of PCM.
#[must_use]
pub fn pcm_seconds(bytes: u64) -> f64 {
    bytes as f64 / PCM_BYTES_PER_S
}

/// Reads `reader` to the end; returns the byte count and the time of the first non-empty read.
///
/// # Errors
/// Read failure.
pub fn drain_pcm(mut reader: impl Read, started: Instant) -> io::Result<(u64, Option<f64>)> {
    let mut buf = vec![0u8; 1 << 16];
    let (mut total, mut first) = (0u64, None);
    loop {
        let n = reader.read(&mut buf)?;
        if n == 0 {
            return Ok((total, first));
        }
        first.get_or_insert_with(|| started.elapsed().as_secs_f64());
        total += n as u64;
    }
}

fn tail(bytes: &[u8]) -> String {
    let text = String::from_utf8_lossy(bytes);
    let skip = text.chars().count().saturating_sub(400);
    text.chars().skip(skip).collect()
}

/// Runs ffmpeg once, optionally sandboxed.
///
/// # Errors
/// Spawn failure (including a refused namespace) or pipe I/O failure.
pub fn run_ffmpeg(
    ffmpeg: &str,
    input: Input,
    audio_stream: usize,
    sandbox: Option<(Limits, SeccompMode)>,
) -> Result<DecodeReport> {
    let (arg, stdin_reader) = match input {
        Input::Path(path) => (path, None),
        Input::Stdin(reader) => ("pipe:0".to_owned(), Some(reader)),
    };
    let mut command = Command::new(ffmpeg);
    command
        .args(ffmpeg_args(&arg, audio_stream))
        .stdin(if stdin_reader.is_some() {
            Stdio::piped()
        } else {
            Stdio::null()
        })
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    guard(&mut command, CHILD_CPU_SECONDS);
    if let Some((limits, mode)) = sandbox {
        isolate(&mut command, limits, mode)?;
    }
    let started = Instant::now();
    let mut child = command
        .spawn()
        .with_context(|| format!("spawning {ffmpeg}"))?;
    let mut watchdog = Watchdog::arm(child.id(), CHILD_WALL_TIMEOUT);
    let feeder = stdin_reader
        .zip(child.stdin.take())
        .map(|(mut reader, mut stdin)| {
            std::thread::spawn(move || {
                // ffmpeg may exit before consuming everything (no moov atom): a broken pipe is the answer
                let _ = io::copy(&mut reader, &mut stdin).and_then(|_| stdin.flush());
            })
        });
    let stderr = child.stderr.take();
    let err_thread = std::thread::spawn(move || {
        let mut text = Vec::new();
        if let Some(mut pipe) = stderr {
            let _ = pipe.read_to_end(&mut text);
        }
        text
    });
    let stdout = child.stdout.take().context("no stdout pipe")?;
    let drained = drain_pcm(stdout, started);
    let timed_out = watchdog.disarm();
    let status = child.wait()?;
    let (bytes, first) = drained?;
    if timed_out {
        anyhow::bail!("{ffmpeg} exceeded its {CHILD_WALL_TIMEOUT:?} wall-clock budget");
    }
    if let Some(feeder) = feeder {
        let _ = feeder.join();
    }
    Ok(DecodeReport {
        audio_s: pcm_seconds(bytes),
        wall_s: started.elapsed().as_secs_f64(),
        first_pcm_s: first,
        pcm_bytes: bytes,
        exit_ok: status.success(),
        produced_audio: bytes > 0,
        exit_code: status.code(),
        stderr_tail: tail(&err_thread.join().unwrap_or_default()),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn args_select_one_audio_stream_and_discard_everything_else() {
        let args = ffmpeg_args("in.mp4", 1);
        let joined = args.join(" ");
        assert!(joined.contains("-map 0:a:1"));
        for flag in ["-vn", "-sn", "-dn"] {
            assert!(args.iter().any(|a| a == flag), "{flag} missing");
        }
        assert!(
            !joined.contains("-c:v") && !joined.contains("-filter"),
            "no video processing"
        );
        assert!(joined.ends_with("-f s16le pipe:1"));
    }

    #[test]
    fn pcm_bytes_convert_to_seconds() {
        assert_eq!(pcm_seconds(32_000), 1.0);
        assert_eq!(pcm_seconds(0), 0.0);
    }

    #[test]
    fn draining_counts_bytes_and_stamps_the_first_read() {
        let started = Instant::now();
        let (bytes, first) = drain_pcm(io::Cursor::new(vec![0u8; 100_000]), started).unwrap();
        assert_eq!(bytes, 100_000);
        assert!(first.is_some());
        let (bytes, first) = drain_pcm(io::empty(), started).unwrap();
        assert_eq!((bytes, first), (0, None));
    }

    #[test]
    fn stderr_is_trimmed_to_its_tail() {
        let long = "x".repeat(1000) + "END";
        let t = tail(long.as_bytes());
        assert_eq!(t.chars().count(), 400);
        assert!(t.ends_with("END"));
    }
}
