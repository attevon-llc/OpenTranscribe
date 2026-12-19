//! The parts every fake `MediaBackend` of the playback tests shares: the source it "fetches",
//! the probe it answers and the settings of the service around it.

use std::path::Path;
use std::time::Duration;

use ot_engine_playback::backend::{BackendError, PixelFormat, Probe, VideoCodec};
use ot_engine_playback::settings::PlaybackSettings;

/// Writes a six-byte source at `dest`, as a fetch of a small file would.
pub(crate) async fn fetch_source(dest: &Path) -> Result<u64, BackendError> {
    tokio::fs::write(dest, b"source").await.unwrap();
    Ok(6)
}

/// An 11 s, 720p, one-audio-stream probe of a source with the given video codec and pixel format.
pub(crate) fn probe_of(video_codec: Option<VideoCodec>, pix_fmt: Option<PixelFormat>) -> Probe {
    Probe {
        duration_s: 11.0,
        has_video: true,
        video_codec,
        pix_fmt,
        resolution: Some((1280, 720)),
        audio_streams: 1,
    }
}

/// Settings of a service rooted at `dir`, with the three limits the tests differ in.
pub(crate) fn settings(
    dir: &Path,
    max_sessions: usize,
    ahead_segments: u32,
    copy_max_segment_s: u32,
) -> PlaybackSettings {
    PlaybackSettings {
        cache_dir: dir.to_owned(),
        cache_max_bytes: 1 << 30,
        cache_min_free_bytes: 1 << 30,
        cache_idle_ttl: Duration::from_secs(3600),
        sweep_interval: Duration::from_secs(60),
        source_max_bytes: 1 << 30,
        segment_seconds: 2,
        max_sessions,
        restart_gap_segments: 1,
        ahead_segments,
        session_idle: Duration::from_secs(30),
        session_ttl: Duration::from_secs(300),
        manifest_wait: Duration::from_secs(5),
        segment_wait: Duration::from_secs(5),
        max_box_bytes: 64 << 20,
        max_segment_bytes: 64 << 20,
        copy_max_segment_s,
        threads_per_session: 1,
        cpu_rt_factor: 3.0,
        address_space_mib: 3072,
        gpu_address_space_mib: 16384,
        nice: 10,
    }
}
