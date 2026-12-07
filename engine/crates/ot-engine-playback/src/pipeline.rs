//! Where a session's video is decoded, scaled and encoded (owner priority 2026-12-07: GPU first).
//!
//! An `auto` session takes the most of the card it can get, once, when it starts: NVDEC decode,
//! `scale_cuda` and NVENC ([`PlaybackPipeline::Gpu`]); each missing piece moves that step to the
//! CPU, and the reason is recorded ([`Fallback`]) for the log and the metrics:
//!
//! | Situation | Pipeline |
//! |---|---|
//! | no card (or its ffmpeg not probed yet) | `Cpu` |
//! | the VRAM governor refuses (live transcription comes first) | `Cpu` |
//! | the source's codec or pixel format has no NVDEC here | `CpuNvenc` |
//! | the ffmpeg has no `scale_cuda` | `NvdecNvenc` |
//! | the ffmpeg has no NVENC, or every NVENC session is open | `NvdecX264` |
//! | neither NVDEC nor NVENC | `Cpu` |
//!
//! NVDEC's capabilities are NVIDIA's "NVDEC Video Decoder API Programming Guide", table
//! "Hardware Video Decoder Capabilities", for the cards the engine supports (Turing and newer):
//! 8-bit 4:2:0 for every codec below, 10-bit 4:2:0 for HEVC and VP9, AV1 from Ampere on. A
//! source NVDEC cannot decode after all falls back to ffmpeg's CPU decoder in the download
//! pipelines (`-hwaccel` "has no effect if the selected hwaccel is not available or not
//! supported"), but not in `Gpu`, whose `scale_cuda` then gets system-memory frames and fails: so
//! `Gpu` is only chosen for what every supported card decodes (not AV1).
//!
//! NVDEC also has a picture size range per codec (same guide, table "NVDEC Capabilities"), which
//! the private `nvdec_size_ok` checks against the probe's resolution: H.264 decodes 48x16 up to
//! 4096x4096 (Blackwell adds 8192x8192, which the chooser does not assume), HEVC 144x144 up to
//! 8192x8192, VP9 and AV1 128x128 up to 8192x8192, VP8 4096x4096, MPEG-2 4080x4080, VC-1 and
//! MPEG-4 up to 2048x1024 or 1024x2048. A source outside it, or one whose size the probe did not name, is
//! decoded on the CPU, as one whose pixel format is not trusted to NVDEC is; a refusal that still
//! happens in the job is caught by the job's own fallback to the CPU pipeline.
//!
//! The choice is pure apart from the lease it takes ([`crate::backend::GpuLeases`]); its tests
//! fake both the binary's capabilities and the card.

use ot_engine_audio::ffmpeg::args::PlaybackPipeline;

use crate::backend::{Gpu, GpuLease, GpuUse, PixelFormat, Probe, Refusal, VideoCodec};
use crate::rendition::EncoderPolicy;

/// Why a session did not get the whole pipeline on the card.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Fallback {
    /// No card, or its ffmpeg's capabilities are not known yet.
    NoGpu,
    /// The VRAM governor has no room for the session.
    VramRefused,
    /// The source's codec or pixel format has no NVDEC in this build or on these cards.
    NoNvdec,
    /// The source's picture is smaller or larger than NVDEC decodes for its codec.
    NvdecLimits,
    /// The ffmpeg has no `h264_nvenc`.
    NoNvenc,
    /// Every NVENC session `playback.nvenc_max_sessions` allows is open.
    NvencSessions,
    /// The ffmpeg has no `scale_cuda`: frames are downloaded for the CPU scaler.
    NoScaleCuda,
    /// A job on the card failed (an NVDEC refusal, an NVENC session that died): the session
    /// re-ran on the CPU pipeline.
    GpuJobFailed,
}

impl Fallback {
    /// The metric label and log name.
    #[must_use]
    pub fn as_str(self) -> &'static str {
        match self {
            Self::NoGpu => "no_gpu",
            Self::VramRefused => "vram_refused",
            Self::NoNvdec => "no_nvdec",
            Self::NvdecLimits => "nvdec_limits",
            Self::NoNvenc => "no_nvenc",
            Self::NvencSessions => "nvenc_sessions",
            Self::NoScaleCuda => "no_scale_cuda",
            Self::GpuJobFailed => "gpu_job_failed",
        }
    }
}

/// A session's pipeline, the lease it holds for it, and why it is not [`PlaybackPipeline::Gpu`].
pub struct Choice {
    /// Where the video is decoded, scaled and encoded.
    pub pipeline: PlaybackPipeline,
    /// What the session holds on the card (`None` for [`PlaybackPipeline::Cpu`]).
    pub lease: Option<GpuLease>,
    /// The first reason a step runs on the CPU; `None` for `Gpu` and for a viewer who asked for
    /// the CPU.
    pub fallback: Option<Fallback>,
}

impl std::fmt::Debug for Choice {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Choice")
            .field("pipeline", &self.pipeline)
            .field("lease", &self.lease.is_some())
            .field("fallback", &self.fallback)
            .finish()
    }
}

/// NVDEC's picture size range for `codec`: `((min_w, min_h), (max_w, max_h))`, the same on every
/// Turing and newer card the engine supports (see the module docs).
fn nvdec_size_range(codec: VideoCodec) -> Option<((u32, u32), (u32, u32))> {
    use VideoCodec as C;
    Some(match codec {
        C::H264 => ((48, 16), (4096, 4096)),
        C::Hevc => ((144, 144), (8192, 8192)),
        C::Vp9 | C::Av1 => ((128, 128), (8192, 8192)),
        C::Vp8 => ((48, 16), (4096, 4096)),
        C::Mpeg2 => ((48, 16), (4080, 4080)),
        C::Vc1 | C::Mpeg4 => ((48, 16), (2048, 2048)),
        C::Other => return None,
    })
}

/// Whether the probed picture is within NVDEC's size range for `codec`; an unknown size is not.
fn nvdec_size_ok(codec: VideoCodec, resolution: Option<(u32, u32)>) -> bool {
    let (Some(((min_w, min_h), (max_w, max_h))), Some((w, h))) =
        (nvdec_size_range(codec), resolution)
    else {
        return false;
    };
    let within = (min_w..=max_w).contains(&w) && (min_h..=max_h).contains(&h);
    // VC-1 and MPEG-4 part 2: 2048x1024 or 1024x2048, not 2048x2048.
    let area_ok = !matches!(codec, VideoCodec::Vc1 | VideoCodec::Mpeg4)
        || u64::from(w) * u64::from(h) <= 2048 * 1024;
    within && area_ok
}

/// Whether NVDEC decodes `codec` in `pix_fmt` on every supported card; `keeps_frames`: also
/// when nothing would catch a refusal (the `Gpu` pipeline), which excludes AV1 (Ampere and
/// newer only).
fn nvdec_supports(codec: VideoCodec, pix_fmt: Option<PixelFormat>, keeps_frames: bool) -> bool {
    use VideoCodec as C;
    match (codec, pix_fmt) {
        (C::Av1, Some(PixelFormat::Yuv420p8 | PixelFormat::Yuv420p10)) => !keeps_frames,
        (C::Hevc | C::Vp9, Some(PixelFormat::Yuv420p8 | PixelFormat::Yuv420p10))
        | (C::H264 | C::Vp8 | C::Mpeg2 | C::Mpeg4 | C::Vc1, Some(PixelFormat::Yuv420p8)) => true,
        _ => false,
    }
}

fn cpu(fallback: Option<Fallback>) -> Choice {
    Choice {
        pipeline: PlaybackPipeline::Cpu,
        lease: None,
        fallback,
    }
}

/// The pipeline of a session over `probe`'s source, taking its lease from `gpu`.
#[must_use]
pub fn choose(policy: EncoderPolicy, probe: &Probe, gpu: Option<Gpu<'_>>) -> Choice {
    if policy == EncoderPolicy::Cpu {
        return cpu(None);
    }
    let Some(gpu) = gpu else {
        return cpu(Some(Fallback::NoGpu));
    };
    let codec = probe.video_codec.unwrap_or(VideoCodec::Other);
    let in_build = codec
        .ffmpeg_name()
        .is_some_and(|name| gpu.caps.nvdec_decodes(name));
    let size_ok = nvdec_size_ok(codec, probe.resolution);
    let nvdec = in_build && size_ok && nvdec_supports(codec, probe.pix_fmt, false);
    let keeps_frames = in_build && size_ok && nvdec_supports(codec, probe.pix_fmt, true);
    // Which reason a CPU decode gets: the size, when everything else would have run on NVDEC.
    let no_nvdec = if probe.resolution.is_some()
        && !size_ok
        && in_build
        && nvdec_supports(codec, probe.pix_fmt, false)
    {
        Fallback::NvdecLimits
    } else {
        Fallback::NoNvdec
    };
    let fallback = if gpu.caps.h264_nvenc {
        match gpu.leases.acquire(GpuUse::Encode) {
            Ok(lease) => {
                let (pipeline, why) = match (keeps_frames, nvdec, gpu.caps.scale_cuda) {
                    (true, _, true) => (PlaybackPipeline::Gpu, None),
                    (_, true, false) => (PlaybackPipeline::NvdecNvenc, Some(Fallback::NoScaleCuda)),
                    // AV1 on a card that may not decode it: the download pipeline catches that.
                    (false, true, true) => (PlaybackPipeline::NvdecNvenc, Some(Fallback::NoNvdec)),
                    (_, false, _) => (PlaybackPipeline::CpuNvenc, Some(no_nvdec)),
                };
                return Choice {
                    pipeline,
                    lease: Some(lease),
                    fallback: why,
                };
            }
            Err(Refusal::Vram) => return cpu(Some(Fallback::VramRefused)),
            Err(Refusal::NvencSessions) => Fallback::NvencSessions,
        }
    } else {
        Fallback::NoNvenc
    };
    if !nvdec {
        return cpu(Some(fallback));
    }
    match gpu.leases.acquire(GpuUse::Decode) {
        Ok(lease) => Choice {
            pipeline: PlaybackPipeline::NvdecX264,
            lease: Some(lease),
            fallback: Some(fallback),
        },
        Err(_) => cpu(Some(Fallback::VramRefused)),
    }
}

/// A new lease of the kind `pipeline` uses, for a session that gave its lease back while idle:
/// it keeps its pipeline (its init segment is in the cache), so it waits for one instead of
/// switching. `Ok(None)` for [`PlaybackPipeline::Cpu`].
///
/// # Errors
/// [`Refusal`] when the card is full; `Refusal::Vram` when there is no card any more.
pub fn reacquire(
    pipeline: PlaybackPipeline,
    gpu: Option<Gpu<'_>>,
) -> Result<Option<GpuLease>, Refusal> {
    if !pipeline.uses_gpu() {
        return Ok(None);
    }
    let gpu = gpu.ok_or(Refusal::Vram)?;
    let use_ = if pipeline.encodes_on_gpu() {
        GpuUse::Encode
    } else {
        GpuUse::Decode
    };
    gpu.leases.acquire(use_).map(Some)
}
