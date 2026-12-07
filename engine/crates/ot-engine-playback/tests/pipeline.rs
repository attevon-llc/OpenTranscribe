//! The per-session pipeline choice (owner priority 2026-12-07: GPU first) over a fake ffmpeg
//! capability probe and a fake card: each missing piece moves its step to the CPU, with the
//! reason recorded.

mod common;

use common::FakeLeases;
use ot_engine_audio::ffmpeg::args::PlaybackPipeline as P;
use ot_engine_audio::ffmpeg::verify::HwCaps;
use ot_engine_playback::backend::{Gpu, PixelFormat, Probe, Refusal, VideoCodec};
use ot_engine_playback::pipeline::{Fallback, choose, reacquire};
use ot_engine_playback::rendition::EncoderPolicy;

/// Everything this test ffmpeg could do on a card: NVENC, `scale_cuda`, NVDEC for each codec.
fn full_caps() -> HwCaps {
    HwCaps {
        h264_nvenc: true,
        scale_cuda: true,
        nvdec: ot_engine_audio::ffmpeg::verify::NVDEC_DECODERS.to_vec(),
    }
}

fn source(codec: VideoCodec, pix_fmt: PixelFormat) -> Probe {
    Probe {
        duration_s: 60.0,
        has_video: true,
        video_codec: Some(codec),
        pix_fmt: Some(pix_fmt),
        resolution: Some((1280, 720)),
        audio_streams: 1,
    }
}

fn h264() -> Probe {
    source(VideoCodec::H264, PixelFormat::Yuv420p8)
}

/// The pipeline, the fallback, and the leases held (encode, decode) right after the choice.
fn chosen(
    caps: &HwCaps,
    leases: &FakeLeases,
    probe: &Probe,
) -> (P, Option<Fallback>, (usize, usize)) {
    let gpu = Gpu { caps, leases };
    let choice = choose(EncoderPolicy::Auto, probe, Some(gpu));
    let held = leases.held();
    assert_eq!(
        choice.lease.is_some(),
        choice.pipeline.uses_gpu(),
        "{choice:?}"
    );
    (choice.pipeline, choice.fallback, held)
}

#[test]
fn a_full_card_runs_the_whole_pipeline_on_the_gpu() {
    let leases = FakeLeases::default();
    assert_eq!(
        chosen(&full_caps(), &leases, &h264()),
        (P::Gpu, None, (1, 0))
    );
    let hevc10 = source(VideoCodec::Hevc, PixelFormat::Yuv420p10);
    assert_eq!(chosen(&full_caps(), &leases, &hevc10).0, P::Gpu);
}

#[test]
fn no_card_or_unknown_capabilities_is_the_cpu() {
    let choice = choose(EncoderPolicy::Auto, &h264(), None);
    assert_eq!(
        (choice.pipeline, choice.fallback),
        (P::Cpu, Some(Fallback::NoGpu))
    );
    assert!(choice.lease.is_none());
}

#[test]
fn a_viewer_who_asks_for_the_cpu_never_takes_a_lease() {
    let leases = FakeLeases::default();
    let caps = full_caps();
    let choice = choose(
        EncoderPolicy::Cpu,
        &h264(),
        Some(Gpu {
            caps: &caps,
            leases: &leases,
        }),
    );
    assert_eq!((choice.pipeline, choice.fallback), (P::Cpu, None));
    assert_eq!(leases.held(), (0, 0));
}

#[test]
fn a_codec_without_nvdec_decodes_on_the_cpu_and_still_encodes_on_the_card() {
    let leases = FakeLeases::default();
    // Not in the build.
    let caps = HwCaps {
        nvdec: vec!["hevc"],
        ..full_caps()
    };
    assert_eq!(
        chosen(&caps, &leases, &h264()),
        (P::CpuNvenc, Some(Fallback::NoNvdec), (1, 0))
    );
    // Not on the card: 10-bit H.264 (NVDEC decodes 8-bit 4:2:0 H.264 only), 4:2:2, unknown codecs.
    for probe in [
        source(VideoCodec::H264, PixelFormat::Yuv420p10),
        source(VideoCodec::Hevc, PixelFormat::Other),
        source(VideoCodec::Other, PixelFormat::Yuv420p8),
    ] {
        let leases = FakeLeases::default();
        assert_eq!(
            chosen(&full_caps(), &leases, &probe).0,
            P::CpuNvenc,
            "{probe:?}"
        );
    }
    // A probe that named no pixel format is not trusted to NVDEC.
    let unknown = Probe {
        pix_fmt: None,
        ..h264()
    };
    assert_eq!(
        chosen(&full_caps(), &FakeLeases::default(), &unknown).0,
        P::CpuNvenc
    );
}

/// `probe` of `codec` at `width` x `height`.
fn sized(codec: VideoCodec, width: u32, height: u32) -> Probe {
    Probe {
        resolution: Some((width, height)),
        ..source(codec, PixelFormat::Yuv420p8)
    }
}

#[test]
fn nvdec_is_refused_up_front_for_a_picture_outside_its_limits() {
    // NVIDIA's NVDEC Video Decoder API Programming Guide, "NVDEC Capabilities": H.264 4096x4096
    // (min 48x16) before Blackwell, HEVC and VP9 8192x8192 (min 144x144 and 128x128).
    for (probe, pipeline, why) in [
        (sized(VideoCodec::H264, 4096, 4096), P::Gpu, None),
        (sized(VideoCodec::H264, 48, 16), P::Gpu, None),
        (sized(VideoCodec::Hevc, 8192, 4320), P::Gpu, None),
        (sized(VideoCodec::Vp9, 128, 128), P::Gpu, None),
        (
            sized(VideoCodec::H264, 4112, 2160),
            P::CpuNvenc,
            Some(Fallback::NvdecLimits),
        ),
        (
            sized(VideoCodec::H264, 7680, 4320),
            P::CpuNvenc,
            Some(Fallback::NvdecLimits),
        ),
        (
            sized(VideoCodec::H264, 32, 16),
            P::CpuNvenc,
            Some(Fallback::NvdecLimits),
        ),
        (
            sized(VideoCodec::Hevc, 8704, 4352),
            P::CpuNvenc,
            Some(Fallback::NvdecLimits),
        ),
        (
            sized(VideoCodec::Hevc, 128, 96),
            P::CpuNvenc,
            Some(Fallback::NvdecLimits),
        ),
        (
            sized(VideoCodec::Vp9, 120, 120),
            P::CpuNvenc,
            Some(Fallback::NvdecLimits),
        ),
    ] {
        let leases = FakeLeases::default();
        let got = chosen(&full_caps(), &leases, &probe);
        assert_eq!((got.0, got.1), (pipeline, why), "{probe:?}");
    }
}

#[test]
fn a_probe_without_a_size_is_not_trusted_to_nvdec() {
    let unknown = Probe {
        resolution: None,
        ..h264()
    };
    assert_eq!(
        chosen(&full_caps(), &FakeLeases::default(), &unknown),
        (P::CpuNvenc, Some(Fallback::NoNvdec), (1, 0))
    );
}

#[test]
fn an_oversize_source_without_nvenc_runs_on_the_cpu() {
    let caps = HwCaps {
        h264_nvenc: false,
        ..full_caps()
    };
    let leases = FakeLeases::default();
    assert_eq!(
        chosen(&caps, &leases, &sized(VideoCodec::H264, 7680, 4320)),
        (P::Cpu, Some(Fallback::NoNvenc), (0, 0))
    );
}

#[test]
fn av1_downloads_its_frames_because_not_every_supported_card_decodes_it() {
    let leases = FakeLeases::default();
    let av1 = source(VideoCodec::Av1, PixelFormat::Yuv420p8);
    assert_eq!(
        chosen(&full_caps(), &leases, &av1),
        (P::NvdecNvenc, Some(Fallback::NoNvdec), (1, 0))
    );
}

#[test]
fn an_ffmpeg_without_scale_cuda_downloads_frames_for_the_cpu_scaler() {
    let caps = HwCaps {
        scale_cuda: false,
        ..full_caps()
    };
    assert_eq!(
        chosen(&caps, &FakeLeases::default(), &h264()),
        (P::NvdecNvenc, Some(Fallback::NoScaleCuda), (1, 0))
    );
}

#[test]
fn an_ffmpeg_without_nvenc_decodes_on_the_card_and_encodes_with_x264() {
    let caps = HwCaps {
        h264_nvenc: false,
        ..full_caps()
    };
    let leases = FakeLeases::default();
    assert_eq!(
        chosen(&caps, &leases, &h264()),
        (P::NvdecX264, Some(Fallback::NoNvenc), (0, 1))
    );
    // Neither NVENC nor NVDEC: nothing on the card, nothing leased.
    let leases = FakeLeases::default();
    let other = source(VideoCodec::Other, PixelFormat::Yuv420p8);
    assert_eq!(
        chosen(&caps, &leases, &other),
        (P::Cpu, Some(Fallback::NoNvenc), (0, 0))
    );
}

#[test]
fn a_full_house_of_nvenc_sessions_keeps_nvdec_and_encodes_with_x264() {
    let leases = FakeLeases::default();
    leases.refuse_encode(Some(Refusal::NvencSessions));
    assert_eq!(
        chosen(&full_caps(), &leases, &h264()),
        (P::NvdecX264, Some(Fallback::NvencSessions), (0, 1))
    );
    // And without NVDEC for the source, all of it is on the CPU.
    let leases = FakeLeases::default();
    leases.refuse_encode(Some(Refusal::NvencSessions));
    let other = source(VideoCodec::Other, PixelFormat::Yuv420p8);
    assert_eq!(
        chosen(&full_caps(), &leases, &other),
        (P::Cpu, Some(Fallback::NvencSessions), (0, 0))
    );
}

#[test]
fn a_governor_refusal_leaves_the_card_to_live_transcription() {
    let leases = FakeLeases::default();
    leases.refuse_encode(Some(Refusal::Vram));
    assert_eq!(
        chosen(&full_caps(), &leases, &h264()),
        (P::Cpu, Some(Fallback::VramRefused), (0, 0)),
        "no VRAM for an encoder means none for a decoder either"
    );
    // A full house of NVENC sessions and no VRAM for decode surfaces either.
    let leases = FakeLeases::default();
    leases.refuse_encode(Some(Refusal::NvencSessions));
    leases.refuse_decode(Some(Refusal::Vram));
    assert_eq!(
        chosen(&full_caps(), &leases, &h264()),
        (P::Cpu, Some(Fallback::VramRefused), (0, 0))
    );
}

#[test]
fn a_session_reacquires_the_kind_of_lease_its_pipeline_uses() {
    let leases = FakeLeases::default();
    let caps = full_caps();
    let gpu = || {
        Some(Gpu {
            caps: &caps,
            leases: &leases,
        })
    };
    assert!(reacquire(P::Cpu, gpu()).unwrap().is_none());
    let encode = reacquire(P::Gpu, gpu()).unwrap();
    let decode = reacquire(P::NvdecX264, gpu()).unwrap();
    assert!(encode.is_some() && decode.is_some());
    assert_eq!(leases.held(), (1, 1));
    leases.refuse_encode(Some(Refusal::NvencSessions));
    assert_eq!(
        reacquire(P::CpuNvenc, gpu()).err(),
        Some(Refusal::NvencSessions)
    );
    assert_eq!(
        reacquire(P::Gpu, None).err(),
        Some(Refusal::Vram),
        "the card is gone"
    );
}
