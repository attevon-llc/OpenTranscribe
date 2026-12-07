//! The engine checks the ffmpeg it was given before it serves media (owner rule, 2026-12-06):
//! the version must equal the pin in `backend/docker/ffmpeg.sh` (read at build time, see
//! `build.rs`), and every encoder and muxer the engine's recipes and the playback lanes name must
//! be present. A wrong ffmpeg is a visible failure on the media role's health, never a decode
//! that behaves differently.

use std::time::Duration;

use tokio::io::AsyncReadExt as _;

use super::runner::Runner;
use crate::child::{reap, spawn_child};

/// The FFmpeg version the images pin (`FFMPEG_VERSION` in `backend/docker/ffmpeg.sh`).
pub const PINNED_VERSION: &str = env!("OT_FFMPEG_PINNED_VERSION");

/// Encoders the engine uses: PCM for decode, AAC for renditions, WebP for thumbnails, H.264 for
/// the playback lanes.
pub const REQUIRED_ENCODERS: &[&str] = &["pcm_s16le", "aac", "libwebp", "libx264"];

/// Muxers the engine uses: raw PCM, MP4/M4A, WebP, and HLS/segment for the playback lanes.
pub const REQUIRED_MUXERS: &[&str] = &["s16le", "mp4", "ipod", "webp", "hls", "segment"];

/// How long one query of the binary may take.
const QUERY_TIMEOUT: Duration = Duration::from_secs(20);
/// Most bytes of one query's output read.
const MAX_QUERY_BYTES: usize = 1 << 20;

/// Why the configured ffmpeg is refused.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum VerifyError {
    /// It could not be run.
    #[error("ffmpeg at the configured path could not be run: {0}")]
    NotRunnable(String),
    /// It reports another version.
    #[error("ffmpeg reports version {found}, the pin is {PINNED_VERSION}")]
    WrongVersion {
        /// What `-version` printed.
        found: String,
    },
    /// An encoder or muxer is missing.
    #[error("ffmpeg lacks the {kind} {name}")]
    Missing {
        /// `encoder` or `muxer`.
        kind: &'static str,
        /// Its name.
        name: &'static str,
    },
}

/// What a verified ffmpeg reports.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Verified {
    /// Its version (equal to [`PINNED_VERSION`]).
    pub version: String,
}

/// Runs `ffmpeg <flag>` in the sandbox and returns its stdout.
async fn query(runner: &Runner, flag: &str) -> Result<String, VerifyError> {
    let command = runner.query_command(flag);
    let mut spawned = spawn_child(&command)
        .await
        .map_err(|e| VerifyError::NotRunnable(e.to_string()))?;
    drop(spawned.child.stdin.take());
    let mut out = Vec::new();
    let read = match spawned.child.stdout.take() {
        Some(stdout) => {
            let mut limited = stdout.take(MAX_QUERY_BYTES as u64);
            tokio::time::timeout(QUERY_TIMEOUT, limited.read_to_end(&mut out)).await
        }
        None => Ok(Ok(0)),
    };
    let reaped = reap(
        &mut spawned,
        runner.settings().reap_grace,
        &crate::child::OsSupervisor,
    )
    .await;
    match (read, reaped.exit) {
        (Ok(Ok(_)), Some(crate::child::ExitKind::Code(0))) => {
            Ok(String::from_utf8_lossy(&out).into_owned())
        }
        (read, exit) => Err(VerifyError::NotRunnable(format!(
            "`ffmpeg {flag}` failed: read {read:?}, exit {exit:?}"
        ))),
    }
}

/// The version on the first line of `-version`: `ffmpeg version 8.1.4 Copyright ...`.
fn version_of(text: &str) -> String {
    text.lines()
        .next()
        .and_then(|l| l.strip_prefix("ffmpeg version "))
        .and_then(|l| l.split_whitespace().next())
        .unwrap_or_default()
        .to_owned()
}

/// Whether a `-encoders` / `-muxers` listing names `name` (the second column).
fn lists(listing: &str, name: &str) -> bool {
    listing.lines().any(|line| {
        line.split_whitespace()
            .nth(1)
            .is_some_and(|n| n.split(',').any(|n| n == name))
    })
}

/// Checks the runner's ffmpeg: version equal to the pin, every required encoder and muxer.
///
/// # Errors
/// [`VerifyError`] naming the first problem.
pub async fn verify(runner: &Runner) -> Result<Verified, VerifyError> {
    let version = version_of(&query(runner, "-version").await?);
    if version != PINNED_VERSION {
        return Err(VerifyError::WrongVersion { found: version });
    }
    let encoders = query(runner, "-encoders").await?;
    if let Some(name) = REQUIRED_ENCODERS.iter().find(|n| !lists(&encoders, n)) {
        return Err(VerifyError::Missing {
            kind: "encoder",
            name,
        });
    }
    let muxers = query(runner, "-muxers").await?;
    if let Some(name) = REQUIRED_MUXERS.iter().find(|n| !lists(&muxers, n)) {
        return Err(VerifyError::Missing {
            kind: "muxer",
            name,
        });
    }
    Ok(Verified { version })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_pin_comes_from_ffmpeg_sh_and_listings_parse() {
        assert!(PINNED_VERSION.split('.').count() >= 2, "{PINNED_VERSION}");
        assert_eq!(
            version_of("ffmpeg version 8.1.4 Copyright (c) 2000-2026\nbuilt with gcc"),
            "8.1.4"
        );
        let muxers =
            " E  hls             Apple HTTP Live Streaming\n E  stream_segment,ssegment streaming";
        assert!(lists(muxers, "hls") && lists(muxers, "ssegment") && !lists(muxers, "mp4"));
    }
}
