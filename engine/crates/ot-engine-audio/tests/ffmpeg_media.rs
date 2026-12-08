//! Probe, thumbnail and playback rendition through the sandboxed ffmpeg child.

#![expect(clippy::unwrap_used, reason = "tests assert by panicking")]

mod common;

use std::sync::Arc;
use std::time::Duration;

use ot_engine_audio::errors::DecodeError;
use ot_engine_audio::ffmpeg::args::{
    RenditionSpec, SpanSpec, StitchSpec, SubtitleMuxSpec, SubtitleTarget, ThumbnailSpec,
};
use ot_engine_audio::ffmpeg::log::StreamKind;
use ot_engine_audio::ffmpeg::media::{
    ExportFormat, ExportRequest, audio_export, can_copy, decode_span, probe, render, stitch,
    subtitle_mux, thumbnail, wav,
};
use ot_engine_audio::ffmpeg::runner::Limits;

use common::{MemorySource, Recorder, make};

const LIMITS: Limits = Limits {
    cpu_seconds: 120,
    address_space_mib: 2048,
    wall_clock: Duration::from_secs(120),
    nice: 0,
};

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
async fn a_rendition_is_audio_only_aac_in_m4a_even_from_a_video_and_downmixes_surround() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    // An AVI (a picture browsers do not decode) with 5.1 audio at 96 kHz.
    let avi = make(
        "in.avi",
        &[
            "-f",
            "lavfi",
            "-i",
            "testsrc=s=160x120:d=3:r=10",
            "-f",
            "lavfi",
            "-i",
            "sine=d=3:r=96000",
            "-af",
            "pan=5.1|c0=c0|c1=c0|c2=c0|c3=c0|c4=c0|c5=c0",
            "-c:v",
            "mpeg4",
            "-c:a",
            "pcm_s16le",
            "-f",
            "avi",
        ],
    );
    let info = probe(&runner, Arc::new(MemorySource(avi.clone())), LIMITS)
        .await
        .unwrap();
    assert_eq!(info.format_name, "avi");
    let audio = info.audio(0).unwrap();
    assert_eq!((audio.channels, audio.sample_rate), (Some(6), Some(96_000)));
    let spec = RenditionSpec {
        audio_stream: 0,
        bitrate_kbps: 128,
        downmix_to_stereo: audio.channels.is_some_and(|c| c > 2),
        resample_to_48k: audio.sample_rate.is_some_and(|r| r > 48_000),
        max_bytes: 64 << 20,
    };
    let out = render(&runner, Arc::new(MemorySource(avi)), &spec, LIMITS)
        .await
        .unwrap();
    let bytes = std::fs::read(&out).unwrap();
    let moov = bytes.windows(4).position(|w| w == b"moov").unwrap();
    let mdat = bytes.windows(4).position(|w| w == b"mdat").unwrap();
    assert!(moov < mdat, "+faststart");
    let rendered = probe(&runner, Arc::new(MemorySource(bytes)), LIMITS)
        .await
        .unwrap();
    assert!(
        rendered.format_name.starts_with("mov,mp4,m4a"),
        "{}",
        rendered.format_name
    );
    assert_eq!(rendered.major_brand(), Some("M4A "));
    assert!(rendered.streams.iter().all(|s| s.kind == StreamKind::Audio));
    let a = rendered.audio(0).unwrap();
    assert_eq!(
        (a.codec.as_str(), a.channels, a.sample_rate),
        ("aac", Some(2), Some(48_000))
    );
    let path = out.to_path_buf();
    drop(out);
    assert!(
        !path.exists(),
        "the rendition is removed when its path drops"
    );
}

#[tokio::test]
async fn probe_and_render_refuse_broken_input_with_the_decode_sentences() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let noise: Vec<u8> = (0..512u32)
        .map(|i| (i.wrapping_mul(2_654_435_761) >> 24) as u8)
        .collect();
    let err = probe(&runner, Arc::new(MemorySource(noise)), LIMITS)
        .await
        .unwrap_err();
    assert!(matches!(err, DecodeError::Corrupt), "{err:?}");
    let err = probe(&runner, Arc::new(MemorySource(Vec::new())), LIMITS)
        .await
        .unwrap_err();
    assert!(matches!(err, DecodeError::EmptyInput), "{err:?}");
    let silent = make(
        "silent.mp4",
        &[
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=320x240:d=1",
            "-c:v",
            "libx264",
        ],
    );
    let spec = RenditionSpec {
        audio_stream: 0,
        bitrate_kbps: 128,
        downmix_to_stereo: false,
        resample_to_48k: false,
        max_bytes: 1 << 20,
    };
    let err = render(&runner, Arc::new(MemorySource(silent)), &spec, LIMITS)
        .await
        .unwrap_err();
    assert!(matches!(err, DecodeError::NoAudioStream), "{err:?}");
}

/// Runs the pinned ffmpeg or ffprobe from the same prefix (test setup, outside the sandbox).
fn pinned(tool: &str, args: &[&str]) -> Vec<u8> {
    let ffmpeg = common::ffmpeg();
    let prefix = ffmpeg.parent().unwrap().parent().unwrap();
    let out = std::process::Command::new(prefix.join("bin").join(tool))
        .args(args)
        .env("LD_LIBRARY_PATH", prefix.join("lib"))
        .output()
        .unwrap();
    assert!(out.status.success(), "{tool} {args:?}: {out:?}");
    out.stdout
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

#[tokio::test]
async fn the_probe_reports_what_ffprobe_reports() {
    // The playback tables of v0.7.0 were keyed on ffprobe's `format_name` and `codec_name`;
    // the engine's probe must name containers and codecs the same way.
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let a = ["-f", "lavfi", "-i", "sine=d=0.6:r=44100"];
    let cases: [(&str, Vec<&str>); 6] = [
        ("a.aiff", [&a[..], &["-c:a", "pcm_s16be"]].concat()),
        ("a.wma", [&a[..], &["-c:a", "wmav2"]].concat()),
        ("alac.m4a", [&a[..], &["-c:a", "alac"]].concat()),
        ("a.ac3", [&a[..], &["-c:a", "ac3"]].concat()),
        (
            "v.flv",
            [
                &["-f", "lavfi", "-i", "testsrc=s=64x48:r=10:d=0.6"][..],
                &a[..],
                &["-c:v", "libx264", "-c:a", "aac"],
            ]
            .concat(),
        ),
        (
            "v.3gp",
            [
                &["-f", "lavfi", "-i", "testsrc=s=64x48:r=10:d=0.6"][..],
                &a[..],
                &["-c:v", "libx264", "-c:a", "aac"],
            ]
            .concat(),
        ),
    ];
    for (name, args) in cases {
        let bytes = make(name, &args);
        let path = dir.path().join(name);
        std::fs::write(&path, &bytes).unwrap();
        let json: serde_json::Value = serde_json::from_slice(&pinned(
            "ffprobe",
            &[
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                path.to_str().unwrap(),
            ],
        ))
        .unwrap();
        let info = probe(&runner, Arc::new(MemorySource(bytes)), LIMITS)
            .await
            .unwrap();
        assert_eq!(
            info.format_name,
            json["format"]["format_name"].as_str().unwrap(),
            "{name}"
        );
        let streams = json["streams"].as_array().unwrap();
        assert_eq!(info.streams.len(), streams.len(), "{name}");
        for (ours, theirs) in info.streams.iter().zip(streams) {
            assert_eq!(ours.codec, theirs["codec_name"].as_str().unwrap(), "{name}");
            // The playback decision builds RFC 6381 codec strings from these.
            assert_eq!(
                ours.profile.as_deref(),
                theirs["profile"].as_str(),
                "{name}"
            );
            let level = theirs["level"].as_i64().and_then(|l| u32::try_from(l).ok());
            assert_eq!(ours.level, level, "{name}");
            assert_eq!(
                ours.pix_fmt.as_deref(),
                theirs["pix_fmt"].as_str(),
                "{name}"
            );
        }
        assert_eq!(
            info.major_brand(),
            json["format"]["tags"]["major_brand"].as_str(),
            "{name}"
        );
    }
}

#[tokio::test]
async fn a_rendition_carries_the_track_asked_for() {
    // v0.7.0's `test_playback_rendition_carries_the_chosen_track`: the track is told apart here
    // by its length (3 s first, 2 s second).
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let mkv = make(
        "two.mkv",
        &[
            "-f",
            "lavfi",
            "-i",
            "sine=f=440:d=3",
            "-f",
            "lavfi",
            "-i",
            "sine=f=880:d=2",
            "-map",
            "0:a",
            "-map",
            "1:a",
            "-c:a",
            "aac",
            "-f",
            "matroska",
        ],
    );
    for (track, seconds) in [(0, 3.0), (1, 2.0)] {
        let spec = RenditionSpec {
            audio_stream: track,
            bitrate_kbps: 128,
            downmix_to_stereo: false,
            resample_to_48k: false,
            max_bytes: 16 << 20,
        };
        let out = render(&runner, Arc::new(MemorySource(mkv.clone())), &spec, LIMITS)
            .await
            .unwrap();
        let info = probe(
            &runner,
            Arc::new(MemorySource(std::fs::read(&out).unwrap())),
            LIMITS,
        )
        .await
        .unwrap();
        let got = info.duration_s.unwrap();
        assert!((got - seconds).abs() < 0.1, "track {track}: {got} s");
    }
}

async fn info_of(
    runner: &ot_engine_audio::ffmpeg::runner::Runner,
    bytes: Vec<u8>,
) -> ot_engine_audio::ffmpeg::media::MediaInfo {
    probe(runner, Arc::new(MemorySource(bytes)), LIMITS)
        .await
        .unwrap()
}

#[tokio::test]
async fn the_probe_reports_dimensions_rates_tags_and_track_languages() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let video = make(
        "v.mp4",
        &[
            "-f",
            "lavfi",
            "-i",
            "testsrc=s=640x360:d=2:r=25",
            "-f",
            "lavfi",
            "-i",
            "sine=f=440:d=2:r=44100",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-metadata",
            "title=Weekly sync",
            "-metadata",
            "creation_time=2023-12-25T14:30:45Z",
            "-metadata:s:a:0",
            "language=por",
            "-f",
            "mp4",
        ],
    );
    let info = info_of(&runner, video).await;
    assert_eq!(
        info.tags.get("title").map(String::as_str),
        Some("Weekly sync")
    );
    assert!(
        info.tags["creation_time"].starts_with("2023-12-25T14:30:45"),
        "{:?}",
        info.tags
    );
    assert!(info.format_long_name.is_some() && info.bit_rate.is_some());
    let video = info
        .streams
        .iter()
        .find(|s| s.kind == StreamKind::Video)
        .unwrap();
    assert_eq!((video.width, video.height), (Some(640), Some(360)));
    assert_eq!(video.profile.as_deref(), Some("High"));
    assert!(video.level.is_some_and(|l| l > 0), "{:?}", video.level);
    assert_eq!(video.pix_fmt.as_deref(), Some("yuv420p"));
    assert_eq!(video.frame_rate, Some(25.0));
    assert_eq!(video.frame_count, Some(50));
    let audio = info.audio(0).unwrap();
    assert_eq!((audio.channels, audio.sample_rate), (Some(1), Some(44_100)));
    assert_eq!(audio.profile.as_deref(), Some("LC"));
    assert_eq!(audio.tags.get("language").map(String::as_str), Some("por"));
    assert!(audio.index > video.index);
}

#[tokio::test]
async fn cover_art_is_reported_as_an_attached_picture() {
    // An MP3's cover is a video stream to ffprobe; the playback route must judge the file as
    // the audio it is, so the probe says which video stream is only a picture.
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let mp3 = make(
        "cover.mp3",
        &[
            "-f",
            "lavfi",
            "-i",
            "sine=d=0.6:r=44100",
            "-f",
            "lavfi",
            "-i",
            "color=s=16x16:d=0.1",
            "-map",
            "0",
            "-map",
            "1",
            "-c:a",
            "libmp3lame",
            "-c:v",
            "png",
            "-frames:v",
            "1",
            "-disposition:v",
            "attached_pic",
            "-f",
            "mp3",
        ],
    );
    let info = info_of(&runner, mp3).await;
    let cover = info
        .streams
        .iter()
        .find(|s| s.kind == StreamKind::Video)
        .unwrap();
    assert!(cover.is_attached_picture, "{cover:?}");
    assert!(!info.audio(0).unwrap().is_attached_picture);
}

#[tokio::test]
async fn a_file_that_is_no_media_is_corrupt_for_the_probe_too() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let result = probe(
        &runner,
        Arc::new(MemorySource(b"this is not a media file at all".repeat(40))),
        LIMITS,
    )
    .await;
    assert!(matches!(result, Err(DecodeError::Corrupt)), "{result:?}");
}

fn two_track_mkv() -> Vec<u8> {
    make(
        "two.mkv",
        &[
            "-f",
            "lavfi",
            "-i",
            "sine=f=440:d=3:r=44100",
            "-f",
            "lavfi",
            "-i",
            "sine=f=880:d=2:r=44100",
            "-map",
            "0:a",
            "-map",
            "1:a",
            "-c:a",
            "aac",
            "-f",
            "matroska",
        ],
    )
}

#[tokio::test]
async fn the_wav_is_the_asked_track_at_16k_mono_s16() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    for (track, seconds) in [(0, 3.0), (1, 2.0)] {
        let out = wav(
            &runner,
            Arc::new(MemorySource(two_track_mkv())),
            track,
            1 << 30,
            LIMITS,
        )
        .await
        .unwrap();
        let info = info_of(&runner, std::fs::read(&out).unwrap()).await;
        assert_eq!(info.format_name, "wav");
        let a = info.audio(0).unwrap();
        assert_eq!(
            (a.codec.as_str(), a.sample_rate, a.channels),
            ("pcm_s16le", Some(16_000), Some(1))
        );
        let got = info.duration_s.unwrap();
        assert!((got - seconds).abs() < 0.1, "track {track}: {got} s");
    }
}

#[tokio::test]
async fn the_wav_names_a_missing_track_as_the_decode_does() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let out_of_range = wav(
        &runner,
        Arc::new(MemorySource(two_track_mkv())),
        5,
        1 << 30,
        LIMITS,
    )
    .await;
    assert!(
        matches!(
            out_of_range,
            Err(DecodeError::TrackOutOfRange { requested: 5 })
        ),
        "{out_of_range:?}"
    );
    let silent = make(
        "silent.mp4",
        &[
            "-f",
            "lavfi",
            "-i",
            "testsrc=s=64x48:d=1:r=10",
            "-c:v",
            "libx264",
            "-f",
            "mp4",
        ],
    );
    let none = wav(&runner, Arc::new(MemorySource(silent)), 0, 1 << 30, LIMITS).await;
    assert!(matches!(none, Err(DecodeError::NoAudioStream)), "{none:?}");
}

fn write_part(dir: &std::path::Path, name: &str, args: &[&str]) -> std::path::PathBuf {
    let path = dir.join(name);
    std::fs::write(&path, make(name, args)).unwrap();
    path
}

#[tokio::test]
async fn parts_that_share_codecs_are_joined_by_copy_in_order() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let args = [
        "-f",
        "lavfi",
        "-i",
        "testsrc=s=160x120:d=2:r=10",
        "-c:v",
        "libx264",
        "-f",
        "mp4",
    ];
    // A quote in a name must reach the concat list escaped, not end its line.
    let first = write_part(dir.path(), "it's part 1.mp4", &args);
    let second = write_part(dir.path(), "part 2.mp4", &args);
    let infos = [
        info_of(&runner, std::fs::read(&first).unwrap()).await,
        info_of(&runner, std::fs::read(&second).unwrap()).await,
    ];
    assert!(can_copy(&infos));
    let spec = StitchSpec::new("mp4", true, 1 << 30).unwrap();
    let out = stitch(&runner, &[first, second], &spec, LIMITS)
        .await
        .unwrap();
    assert!(out.to_string_lossy().ends_with(".mp4"));
    let joined = info_of(&runner, std::fs::read(&out).unwrap()).await;
    let got = joined.duration_s.unwrap();
    assert!((got - 4.0).abs() < 0.3, "{got} s");
    assert_eq!(joined.stitch_signature(), infos[0].stitch_signature());
}

#[tokio::test]
async fn parts_with_other_codecs_are_reencoded_to_one_stream() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let first = write_part(
        dir.path(),
        "a.m4a",
        &[
            "-f",
            "lavfi",
            "-i",
            "sine=f=440:d=2:r=44100",
            "-c:a",
            "aac",
            "-f",
            "ipod",
        ],
    );
    let second = write_part(
        dir.path(),
        "b.m4a",
        &[
            "-f",
            "lavfi",
            "-i",
            "sine=f=660:d=2:r=48000",
            "-c:a",
            "aac",
            "-f",
            "ipod",
        ],
    );
    let infos = [
        info_of(&runner, std::fs::read(&first).unwrap()).await,
        info_of(&runner, std::fs::read(&second).unwrap()).await,
    ];
    assert!(!can_copy(&infos), "44.1 and 48 kHz differ");
    let spec = StitchSpec::new("m4a", false, 1 << 30).unwrap();
    let out = stitch(&runner, &[first, second], &spec, LIMITS)
        .await
        .unwrap();
    let joined = info_of(&runner, std::fs::read(&out).unwrap()).await;
    let got = joined.duration_s.unwrap();
    assert!((got - 4.0).abs() < 0.5, "{got} s");
    assert_eq!(joined.audio(0).unwrap().codec, "aac");
}

#[tokio::test]
async fn a_part_path_with_a_line_break_is_never_listed() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let spec = StitchSpec::new("mp4", true, 1 << 30).unwrap();
    let hostile = std::path::PathBuf::from("/scratch/a\nfile '/etc/passwd'.mp4");
    let result = stitch(&runner, &[hostile], &spec, LIMITS).await;
    assert!(result.is_err(), "{result:?}");
    assert!(
        recorder.reaped.lock().unwrap().is_empty(),
        "no child was started"
    );
}

#[tokio::test]
async fn a_pipe_that_hides_the_length_is_probed_again_over_a_copy() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let mp3 = make(
        "a.mp3",
        &[
            "-f",
            "lavfi",
            "-i",
            "sine=d=3:r=44100",
            "-c:a",
            "libmp3lame",
            "-write_xing",
            "0",
        ],
    );
    let wav_file = make(
        "a.wav",
        &["-f", "lavfi", "-i", "sine=d=2:r=16000", "-c:a", "pcm_s16le"],
    );
    for (name, bytes, seconds) in [("mp3", mp3, 3.0), ("wav", wav_file, 2.0)] {
        let info = info_of(&runner, bytes).await;
        let got = info.duration_s.unwrap_or_default();
        assert!((got - seconds).abs() < 0.2, "{name}: {got} s");
    }
}

fn av_mp4() -> Vec<u8> {
    make(
        "av.mp4",
        &[
            "-f",
            "lavfi",
            "-i",
            "testsrc=s=160x120:d=2:r=10",
            "-f",
            "lavfi",
            "-i",
            "sine=f=440:d=2:r=44100",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            "-f",
            "mp4",
        ],
    )
}

fn silent_mp4() -> Vec<u8> {
    make(
        "silent.mp4",
        &[
            "-f",
            "lavfi",
            "-i",
            "testsrc=s=64x48:d=1:r=10",
            "-c:v",
            "libx264",
            "-f",
            "mp4",
        ],
    )
}

#[tokio::test]
async fn an_audio_export_is_the_asked_format_and_names_its_own_file() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    for (format, extension, content_type, codec, container) in [
        (ExportFormat::Mp3, "mp3", "audio/mpeg", "mp3", "mp3"),
        (ExportFormat::Wav, "wav", "audio/wav", "pcm_s16le", "wav"),
        (ExportFormat::Flac, "flac", "audio/flac", "flac", "flac"),
        // The AAC track is copied into M4A, not re-encoded.
        (
            ExportFormat::Original,
            "m4a",
            "audio/mp4",
            "aac",
            "mov,mp4,m4a,3gp,3g2,mj2",
        ),
    ] {
        let export = audio_export(
            &runner,
            Arc::new(MemorySource(av_mp4())),
            ExportRequest {
                format,
                audio_stream: 0,
                max_bytes: 1 << 30,
            },
            LIMITS,
        )
        .await
        .unwrap();
        assert_eq!(
            (export.extension, export.content_type),
            (extension, content_type)
        );
        assert!(
            export
                .path
                .to_string_lossy()
                .ends_with(&format!(".{extension}"))
        );
        let info = info_of(&runner, std::fs::read(&export.path).unwrap()).await;
        assert_eq!(info.format_name, container, "{format:?}");
        assert_eq!(info.audio(0).unwrap().codec, codec, "{format:?}");
        assert!(info.streams.iter().all(|s| s.kind == StreamKind::Audio));
        let got = info.duration_s.unwrap();
        assert!((got - 2.0).abs() < 0.3, "{format:?}: {got} s");
    }
}

#[tokio::test]
async fn an_original_export_of_a_codec_without_a_container_becomes_mp3() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let amr = make(
        "tone.mka",
        &[
            "-f",
            "lavfi",
            "-i",
            "sine=f=440:d=1:r=8000",
            "-c:a",
            "adpcm_ms",
            "-f",
            "matroska",
        ],
    );
    let export = audio_export(
        &runner,
        Arc::new(MemorySource(amr)),
        ExportRequest {
            format: ExportFormat::Original,
            audio_stream: 0,
            max_bytes: 1 << 30,
        },
        LIMITS,
    )
    .await
    .unwrap();
    assert_eq!(
        (export.extension, export.content_type),
        ("mp3", "audio/mpeg")
    );
}

#[tokio::test]
async fn an_audio_export_names_a_missing_track_as_the_decode_does() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    for format in [
        ExportFormat::Mp3,
        ExportFormat::Wav,
        ExportFormat::Flac,
        ExportFormat::Original,
    ] {
        let none = audio_export(
            &runner,
            Arc::new(MemorySource(silent_mp4())),
            ExportRequest {
                format,
                audio_stream: 0,
                max_bytes: 1 << 30,
            },
            LIMITS,
        )
        .await;
        assert!(
            matches!(none, Err(DecodeError::NoAudioStream)),
            "{format:?}: {none:?}"
        );
    }
    let out_of_range = audio_export(
        &runner,
        Arc::new(MemorySource(two_track_mkv())),
        ExportRequest {
            format: ExportFormat::Original,
            audio_stream: 5,
            max_bytes: 1 << 30,
        },
        LIMITS,
    )
    .await;
    assert!(
        matches!(
            out_of_range,
            Err(DecodeError::TrackOutOfRange { requested: 5 })
        ),
        "{out_of_range:?}"
    );
}

const SRT: &[u8] = b"1\n00:00:00,000 --> 00:00:01,000\nSpeaker 1: hello\n\n";

#[tokio::test]
async fn a_subtitle_mux_adds_a_default_english_track_and_copies_the_rest() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    for (target, suffix, codec) in [
        (SubtitleTarget::Mp4, ".mp4", "mov_text"),
        (SubtitleTarget::Mkv, ".mkv", "subrip"),
    ] {
        let spec = SubtitleMuxSpec {
            target,
            max_bytes: 1 << 30,
        };
        let out = subtitle_mux(
            &runner,
            Arc::new(MemorySource(av_mp4())),
            SRT,
            &spec,
            LIMITS,
        )
        .await
        .unwrap();
        assert!(out.to_string_lossy().ends_with(suffix));
        let info = info_of(&runner, std::fs::read(&out).unwrap()).await;
        let kinds: Vec<_> = info
            .streams
            .iter()
            .map(|s| (s.kind, s.codec.as_str()))
            .collect();
        assert!(kinds.contains(&(StreamKind::Video, "h264")), "{kinds:?}");
        assert!(kinds.contains(&(StreamKind::Audio, "aac")), "{kinds:?}");
        assert!(kinds.contains(&(StreamKind::Subtitle, codec)), "{kinds:?}");
        let track = info
            .streams
            .iter()
            .find(|s| s.kind == StreamKind::Subtitle)
            .unwrap();
        assert_eq!(track.tags.get("language").map(String::as_str), Some("eng"));
        assert!(track.is_default);
    }
}

#[tokio::test]
async fn an_audio_export_carries_the_track_asked_for() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    for (track, seconds) in [(0, 3.0), (1, 2.0)] {
        let export = audio_export(
            &runner,
            Arc::new(MemorySource(two_track_mkv())),
            ExportRequest {
                format: ExportFormat::Wav,
                audio_stream: track,
                max_bytes: 1 << 30,
            },
            LIMITS,
        )
        .await
        .unwrap();
        let info = info_of(&runner, std::fs::read(&export.path).unwrap()).await;
        let got = info.duration_s.unwrap();
        assert!((got - seconds).abs() < 0.1, "track {track}: {got} s");
    }
}

/// A 5 s mono ramp (`t / 10`, so the sample at second `t` is `t / 10`) in FLAC: a sample's value
/// says where in the recording it came from.
fn ramp() -> Vec<u8> {
    make(
        "ramp.flac",
        &[
            "-f",
            "lavfi",
            "-i",
            "aevalsrc=t/10:s=16000:d=5",
            "-c:a",
            "flac",
        ],
    )
}

#[tokio::test]
async fn a_span_decode_returns_only_that_stretch_of_the_recording() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let span = SpanSpec {
        audio_stream: 0,
        start_s: 2.0,
        duration_s: 1.0,
    };
    let pcm = decode_span(&runner, Arc::new(MemorySource(ramp())), &span, LIMITS)
        .await
        .unwrap();
    assert!(
        (15_990..=16_010).contains(&pcm.len()),
        "one second of 16 kHz samples, got {}",
        pcm.len()
    );
    assert!(
        (pcm[0] - 0.2).abs() < 0.002,
        "starts at second 2: {}",
        pcm[0]
    );
    let last = pcm[pcm.len() - 1];
    assert!((last - 0.3).abs() < 0.002, "ends at second 3: {last}");
}

#[tokio::test]
async fn a_span_that_runs_past_the_end_is_cut_there_and_one_that_starts_past_it_is_empty() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let tail = SpanSpec {
        audio_stream: 0,
        start_s: 4.5,
        duration_s: 10.0,
    };
    let pcm = decode_span(&runner, Arc::new(MemorySource(ramp())), &tail, LIMITS)
        .await
        .unwrap();
    assert!(
        (7_990..=8_010).contains(&pcm.len()),
        "half a second, got {}",
        pcm.len()
    );
    let beyond = SpanSpec {
        start_s: 9.0,
        ..tail
    };
    let error = decode_span(&runner, Arc::new(MemorySource(ramp())), &beyond, LIMITS)
        .await
        .unwrap_err();
    assert!(matches!(error, DecodeError::ZeroDuration), "{error:?}");
}
