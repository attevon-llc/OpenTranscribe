//! The engine checks the ffmpeg it was given before it serves media (owner rule, 2026-12-06):
//! the version must equal the pin in `backend/docker/ffmpeg.sh` (read at build time, see
//! `build.rs`), and every encoder and muxer the engine's recipes and the playback lanes name must
//! be present. A wrong ffmpeg is a visible failure on the media role's health, never a decode
//! that behaves differently.

use std::time::Duration;

use tokio::io::AsyncReadExt as _;

use super::args::Tool;
use super::runner::Runner;
use crate::child::{reap, spawn_child};

/// The FFmpeg version the images pin (`FFMPEG_VERSION` in `backend/docker/ffmpeg.sh`).
pub const PINNED_VERSION: &str = env!("OT_FFMPEG_PINNED_VERSION");

/// Encoders the engine uses: PCM for decode, AAC for renditions, WebP for thumbnails, H.264 for
/// the playback lanes and stitches, MP3 and FLAC for audio exports, and the `mov_text` and SRT
/// subtitle tracks of a subtitle mux.
pub(crate) const REQUIRED_ENCODERS: &[&str] = &[
    "pcm_s16le",
    "aac",
    "libwebp",
    "libx264",
    "libmp3lame",
    "mov_text",
    "srt",
    "flac",
];

/// Muxers the engine uses: raw PCM and WAV, MP4/M4A, MP3, FLAC and Matroska (audio exports and
/// subtitle muxes), WebP, and HLS/segment for the playback lanes.
pub(crate) const REQUIRED_MUXERS: &[&str] = &[
    "s16le", "wav", "mp4", "ipod", "mp3", "matroska", "webp", "hls", "segment", "flac",
];

/// Demuxers the engine names (the rest are picked by probing): the concat list a stitch reads.
pub(crate) const REQUIRED_DEMUXERS: &[&str] = &["concat"];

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
    /// It reports another version (`ffprobe` is checked too: it is the other half of the build).
    #[error("{tool} reports version {found}, the pin is {PINNED_VERSION}")]
    WrongVersion {
        /// `ffmpeg` or `ffprobe`.
        tool: &'static str,
        /// What `-version` printed.
        found: String,
    },
    /// An encoder, muxer or demuxer is missing.
    #[error("ffmpeg lacks the {kind} {name}")]
    Missing {
        /// `encoder`, `muxer` or `demuxer`.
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

/// Runs `<tool> <query...>` in the sandbox and returns its stdout.
async fn query(runner: &Runner, tool: Tool, query: &[&str]) -> Result<String, VerifyError> {
    let flag = query.join(" ");
    let command = runner.query_command(tool, query);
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
            "`{tool:?} {flag}` failed: read {read:?}, exit {exit:?}"
        ))),
    }
}

/// The version on the first line of `-version`: `ffmpeg version 8.1.4 Copyright ...`.
fn version_of(text: &str, program: &str) -> String {
    text.lines()
        .next()
        .and_then(|l| l.strip_prefix(program))
        .and_then(|l| l.strip_prefix(" version "))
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

/// Decoders whose NVDEC support (`-hwaccel cuda`) is asked of the binary: the codecs NVDEC
/// decodes on the cards the engine supports (NVIDIA's Video Encode and Decode GPU Support Matrix).
pub const NVDEC_DECODERS: &[&str] = &[
    "h264",
    "hevc",
    "vp9",
    "av1",
    "vp8",
    "mpeg2video",
    "mpeg4",
    "vc1",
];

/// What the binary can do on an NVIDIA card. Whether a card is there is the caller's to know:
/// these are build options, so they only say what ffmpeg would try.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct HwCaps {
    /// The `h264_nvenc` encoder is built in.
    pub h264_nvenc: bool,
    /// The `scale_cuda` filter is built in (`--enable-cuda-llvm` or `--enable-cuda-nvcc`).
    pub scale_cuda: bool,
    /// The decoders of [`NVDEC_DECODERS`] built with an NVDEC hwaccel.
    pub nvdec: Vec<&'static str>,
}

impl HwCaps {
    /// Whether the decoder `name` (an ffmpeg codec name) has an NVDEC hwaccel in this build.
    #[must_use]
    pub fn nvdec_decodes(&self, name: &str) -> bool {
        self.nvdec.contains(&name)
    }
}

/// Whether `ffmpeg -h decoder=X` lists the `cuda` device type (`Supported hardware devices:
/// cuda vaapi`), which it does for each hwaccel the decoder was built with.
fn decoder_has_cuda(help: &str) -> bool {
    help.lines().any(|l| {
        l.trim_start()
            .strip_prefix("Supported hardware devices:")
            .is_some_and(|d| d.split_whitespace().any(|t| t == "cuda"))
    })
}

/// Asks the runner's ffmpeg what it can do on an NVIDIA card: `-encoders`, `-filters` and
/// `-h decoder=X` for each of [`NVDEC_DECODERS`] (ffmpeg.html, "Generic options":
/// `-h decoder=decoder_name` prints detailed information about the decoder; its "Supported
/// hardware devices" line lists the device type of each hwaccel config, `fftools/opt_common.c`).
///
/// # Errors
/// [`VerifyError::NotRunnable`] when a query fails.
pub async fn hardware(runner: &Runner) -> Result<HwCaps, VerifyError> {
    let encoders = query(runner, Tool::Ffmpeg, &["-encoders"]).await?;
    let filters = query(runner, Tool::Ffmpeg, &["-filters"]).await?;
    let mut nvdec = Vec::new();
    for name in NVDEC_DECODERS {
        let arg = format!("decoder={name}");
        if decoder_has_cuda(&query(runner, Tool::Ffmpeg, &["-h", &arg]).await?) {
            nvdec.push(*name);
        }
    }
    Ok(HwCaps {
        h264_nvenc: lists(&encoders, "h264_nvenc"),
        scale_cuda: lists(&filters, "scale_cuda"),
        nvdec,
    })
}

/// Checks the runner's ffmpeg and ffprobe: versions equal to the pin, every required encoder,
/// muxer and demuxer.
///
/// # Errors
/// [`VerifyError`] naming the first problem.
pub async fn verify(runner: &Runner) -> Result<Verified, VerifyError> {
    let version = version_of(&query(runner, Tool::Ffmpeg, &["-version"]).await?, "ffmpeg");
    if version != PINNED_VERSION {
        return Err(VerifyError::WrongVersion {
            tool: "ffmpeg",
            found: version,
        });
    }
    let probe_version = version_of(
        &query(runner, Tool::Ffprobe, &["-version"]).await?,
        "ffprobe",
    );
    if probe_version != PINNED_VERSION {
        return Err(VerifyError::WrongVersion {
            tool: "ffprobe",
            found: probe_version,
        });
    }
    let encoders = query(runner, Tool::Ffmpeg, &["-encoders"]).await?;
    if let Some(name) = REQUIRED_ENCODERS.iter().find(|n| !lists(&encoders, n)) {
        return Err(VerifyError::Missing {
            kind: "encoder",
            name,
        });
    }
    let muxers = query(runner, Tool::Ffmpeg, &["-muxers"]).await?;
    if let Some(name) = REQUIRED_MUXERS.iter().find(|n| !lists(&muxers, n)) {
        return Err(VerifyError::Missing {
            kind: "muxer",
            name,
        });
    }
    let demuxers = query(runner, Tool::Ffmpeg, &["-demuxers"]).await?;
    if let Some(name) = REQUIRED_DEMUXERS.iter().find(|n| !lists(&demuxers, n)) {
        return Err(VerifyError::Missing {
            kind: "demuxer",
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
            version_of(
                "ffmpeg version 8.1.4 Copyright (c) 2000-2026\nbuilt with gcc",
                "ffmpeg"
            ),
            "8.1.4"
        );
        assert_eq!(
            version_of("ffprobe version 9.1 Copyright (c) 2007-2026", "ffprobe"),
            "9.1"
        );
        assert_eq!(version_of("ffprobe version 9.1", "ffmpeg"), "");
        let muxers =
            " E  hls             Apple HTTP Live Streaming\n E  stream_segment,ssegment streaming";
        assert!(lists(muxers, "hls") && lists(muxers, "ssegment") && !lists(muxers, "mp4"));
        let filters = " .. hwdownload        V->V       Download a hardware frame\n \
                       .. scale_cuda        V->V       GPU accelerated video resizer";
        assert!(lists(filters, "scale_cuda") && !lists(filters, "scale"));
    }

    #[test]
    fn a_decoder_has_nvdec_when_its_help_lists_the_cuda_device() {
        // `ffmpeg -h decoder=h264` of a build with and without `--enable-nvdec`.
        let with = "Decoder h264 [H.264]:\n    General capabilities: dr1 delay threads \n    \
                    Supported hardware devices: cuda cuda vaapi vulkan \n";
        let without = "Decoder h264 [H.264]:\n    General capabilities: dr1 delay threads \n";
        let cudaish = "    Supported hardware devices: cudax vaapi\n";
        assert!(decoder_has_cuda(with));
        assert!(!decoder_has_cuda(without) && !decoder_has_cuda(cudaish));
        let caps = HwCaps {
            nvdec: vec!["hevc"],
            ..HwCaps::default()
        };
        assert!(caps.nvdec_decodes("hevc") && !caps.nvdec_decodes("h264"));
    }
}
