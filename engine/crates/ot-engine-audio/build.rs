//! Reads the pinned FFmpeg version from `backend/docker/ffmpeg.sh`, its one home, into the
//! constant `ffmpeg::verify::PINNED_VERSION`, so the engine checks the binary it runs against the
//! same pin the images build and no second copy of the number exists.

use std::error::Error;
use std::path::Path;

fn main() -> Result<(), Box<dyn Error>> {
    let script = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../backend/docker/ffmpeg.sh");
    println!("cargo:rerun-if-changed={}", script.display());
    let text = std::fs::read_to_string(&script)
        .map_err(|e| format!("cannot read {}: {e}", script.display()))?;
    let version = text
        .lines()
        .find_map(|line| line.strip_prefix("FFMPEG_VERSION="))
        .map(|v| v.trim().trim_matches('"'))
        .filter(|v| !v.is_empty() && v.chars().all(|c| c.is_ascii_digit() || c == '.'))
        .ok_or("ffmpeg.sh has no FFMPEG_VERSION=\"x.y.z\" line")?;
    println!("cargo:rustc-env=OT_FFMPEG_PINNED_VERSION={version}");
    Ok(())
}
