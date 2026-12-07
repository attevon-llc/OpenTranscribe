//! Fixtures shared by the end-to-end tests: WAVs and a corpus manifest.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

use std::path::{Path, PathBuf};

/// A mono 16-bit 16 kHz WAV of `seconds` seconds.
pub(crate) fn wav(path: &Path, seconds: u32) {
    let spec = hound::WavSpec {
        channels: 1,
        sample_rate: 16_000,
        bits_per_sample: 16,
        sample_format: hound::SampleFormat::Int,
    };
    let mut writer = hound::WavWriter::create(path, spec).unwrap();
    for n in 0..16_000 * seconds {
        writer.write_sample(((n % 100) as i16 - 50) * 100).unwrap();
    }
    writer.finalize().unwrap();
}

/// A parity-format manifest of `n` recordings of `seconds` seconds, WAVs under `dir/audio`.
/// Returns `(manifest, root)`.
pub(crate) fn corpus(dir: &Path, n: usize, seconds: u32) -> (PathBuf, PathBuf) {
    let audio = dir.join("audio");
    std::fs::create_dir_all(&audio).unwrap();
    let mut files = Vec::new();
    for i in 0..n {
        let name = format!("R{i}.wav");
        wav(&audio.join(&name), seconds);
        files.push(serde_json::json!({
            "recording_id": format!("R{i}"), "filename": format!("audio/{name}"),
            "duration_s": f64::from(seconds)
        }));
    }
    let manifest = dir.join("manifest.json");
    std::fs::write(&manifest, serde_json::json!({ "files": files }).to_string()).unwrap();
    (manifest, dir.to_path_buf())
}
