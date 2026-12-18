//! The thumbnail through the sandboxed ffmpeg child: a WebP, scaled down, never a black frame.

mod common;

use std::sync::Arc;

use ot_engine_audio::ffmpeg::args::ThumbnailSpec;
use ot_engine_audio::ffmpeg::media::thumbnail;

use common::{LIMITS, MemorySource, Recorder, make, pinned};

const SPEC: ThumbnailSpec = ThumbnailSpec {
    seek_s: 1.0,
    sample_fps: 2,
    candidates: 20,
    black_percent: 98,
    max_dimension: 1280,
    quality: 75,
};

fn webp_size(bytes: &[u8]) -> (u32, u32) {
    assert_eq!(&bytes[0..4], b"RIFF");
    assert_eq!(&bytes[8..12], b"WEBP");
    // VP8 lossy: frame header after "VP8 " chunk; width/height 14 bits at offsets 26/28.
    assert_eq!(&bytes[12..16], b"VP8 ");
    let w = u32::from(u16::from_le_bytes([bytes[26], bytes[27]]) & 0x3fff);
    let h = u32::from(u16::from_le_bytes([bytes[28], bytes[29]]) & 0x3fff);
    (w, h)
}

#[tokio::test]
async fn a_thumbnail_is_a_webp_scaled_down_never_up_and_black_falls_back() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let big = make(
        "big.mp4",
        &[
            "-f",
            "lavfi",
            "-i",
            "testsrc=s=1920x1080:d=4:r=10",
            "-c:v",
            "libx264",
            "-f",
            "mp4",
        ],
    );
    let image = thumbnail(&runner, Arc::new(MemorySource(big)), &SPEC, LIMITS)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(webp_size(&image), (1280, 720));
    let small = make(
        "small.mkv",
        &[
            "-f",
            "lavfi",
            "-i",
            "testsrc=s=320x240:d=4:r=10",
            "-c:v",
            "libx264",
            "-f",
            "matroska",
        ],
    );
    let image = thumbnail(&runner, Arc::new(MemorySource(small)), &SPEC, LIMITS)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(webp_size(&image), (320, 240), "never upscaled");
    let black = make(
        "black.mp4",
        &[
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=320x240:d=4:r=10",
            "-c:v",
            "libx264",
            "-f",
            "mp4",
        ],
    );
    let image = thumbnail(&runner, Arc::new(MemorySource(black)), &SPEC, LIMITS)
        .await
        .unwrap();
    assert!(
        image.is_some(),
        "all black: the representative frame anyway"
    );
    let audio = make("a.flac", &["-f", "lavfi", "-i", "sine=d=2", "-c:a", "flac"]);
    let none = thumbnail(&runner, Arc::new(MemorySource(audio)), &SPEC, LIMITS)
        .await
        .unwrap();
    assert!(none.is_none(), "audio has no frame");
}

#[tokio::test]
async fn a_black_slate_is_skipped_for_the_first_coloured_frame() {
    // v0.7.0's own case (`test_black_slate_clip_yields_coloured_thumbnail`): 6 s of black, then red.
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let clip = make(
        "slate.mp4",
        &[
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=320x240:d=6:r=10",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=320x240:d=24:r=10",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-f",
            "mp4",
        ],
    );
    let spec = ThumbnailSpec {
        seek_s: 1.5,
        ..SPEC
    };
    let image = thumbnail(&runner, Arc::new(MemorySource(clip)), &spec, LIMITS)
        .await
        .unwrap()
        .unwrap();
    let path = dir.path().join("thumb.webp");
    std::fs::write(&path, &image).unwrap();
    let rgb = pinned(
        "ffmpeg",
        &[
            "-v",
            "quiet",
            "-i",
            path.to_str().unwrap(),
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ],
    );
    let pixels = rgb.len() / 3;
    let red: u64 = rgb.chunks_exact(3).map(|p| u64::from(p[0])).sum();
    let green: u64 = rgb.chunks_exact(3).map(|p| u64::from(p[1])).sum();
    assert!(pixels > 0 && red / pixels as u64 > 150, "not the red frame");
    assert!(green / (pixels as u64) < 60, "not the red frame");
}
