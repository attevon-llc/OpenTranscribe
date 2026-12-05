//! Audio and corpus-file loading for the spikes: 16 kHz mono WAV (the ladder files and the
//! AMI/ICSI mixes are already in that form) and the `parity_*.json` corpus manifests.

use std::path::{Path, PathBuf};

use serde::Deserialize;
use sha2::{Digest, Sha256};

/// The only sample rate the ASR crates accept.
pub const SAMPLE_RATE: u32 = 16_000;

/// Loading failure.
#[derive(Debug, thiserror::Error)]
pub enum AudioError {
    /// File could not be opened or decoded.
    #[error("{path}: {reason}")]
    Read {
        /// File involved.
        path: PathBuf,
        /// Underlying message.
        reason: String,
    },
    /// The file is not 16 kHz mono.
    #[error("{path}: expected 16 kHz mono WAV, found {rate} Hz x {channels} ch; resample first")]
    Format {
        /// File involved.
        path: PathBuf,
        /// Found sample rate.
        rate: u32,
        /// Found channel count.
        channels: u16,
    },
}

/// A decoded recording.
#[derive(Debug, Clone)]
pub struct Audio {
    /// Mono samples in [-1, 1].
    pub samples: Vec<f32>,
    /// Hex SHA-256 of the file bytes.
    pub sha256: String,
}

impl Audio {
    /// Duration in seconds.
    #[must_use]
    pub fn duration_s(&self) -> f64 {
        self.samples.len() as f64 / f64::from(SAMPLE_RATE)
    }
}

/// Lowercase hex SHA-256 of `bytes`.
#[must_use]
pub fn sha256_hex(bytes: &[u8]) -> String {
    Sha256::digest(bytes)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

/// Reads a 16 kHz mono WAV (16-bit int or 32-bit float) and hashes the file.
///
/// # Errors
/// [`AudioError`] when the file is unreadable or not 16 kHz mono.
pub fn load_wav(path: &Path) -> Result<Audio, AudioError> {
    let read_err = |reason: String| AudioError::Read {
        path: path.to_path_buf(),
        reason,
    };
    let bytes = std::fs::read(path).map_err(|e| read_err(e.to_string()))?;
    let sha256 = sha256_hex(&bytes);
    let mut reader =
        hound::WavReader::new(std::io::Cursor::new(bytes)).map_err(|e| read_err(e.to_string()))?;
    let spec = reader.spec();
    if spec.sample_rate != SAMPLE_RATE || spec.channels != 1 {
        return Err(AudioError::Format {
            path: path.to_path_buf(),
            rate: spec.sample_rate,
            channels: spec.channels,
        });
    }
    let samples: Result<Vec<f32>, hound::Error> = match spec.sample_format {
        hound::SampleFormat::Float => reader.samples::<f32>().collect(),
        hound::SampleFormat::Int => {
            let scale = 1.0 / (1u64 << (spec.bits_per_sample - 1)) as f32;
            reader
                .samples::<i32>()
                .map(|s| s.map(|v| v as f32 * scale))
                .collect()
        }
    };
    Ok(Audio {
        samples: samples.map_err(|e| read_err(e.to_string()))?,
        sha256,
    })
}

/// One recording of a corpus manifest (the subset of `parity_*.json` the spikes read).
#[derive(Debug, Clone, Deserialize)]
pub struct CorpusFile {
    /// Recording id; derived from the filename when absent.
    #[serde(default)]
    pub recording_id: Option<String>,
    /// Path relative to the audio directory.
    pub filename: String,
    /// Expected duration in seconds.
    #[serde(default)]
    pub duration_s: Option<f64>,
}

impl CorpusFile {
    /// The recording id: the manifest's, else the filename stem up to its first dot
    /// (`ami/audio/ES2004a.Mix-Headset.wav` gives `ES2004a`).
    #[must_use]
    pub fn id(&self) -> String {
        if let Some(id) = &self.recording_id {
            return id.clone();
        }
        let name = Path::new(&self.filename)
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or(&self.filename);
        name.split('.').next().unwrap_or(name).to_owned()
    }
}

#[derive(Deserialize)]
struct Manifest {
    files: Vec<CorpusFile>,
}

/// Reads the `files` array of a corpus manifest.
///
/// # Errors
/// [`AudioError::Read`] on I/O or JSON failure.
pub fn load_manifest(path: &Path) -> Result<Vec<CorpusFile>, AudioError> {
    let read_err = |reason: String| AudioError::Read {
        path: path.to_path_buf(),
        reason,
    };
    let text = std::fs::read_to_string(path).map_err(|e| read_err(e.to_string()))?;
    serde_json::from_str::<Manifest>(&text)
        .map(|m| m.files)
        .map_err(|e| read_err(e.to_string()))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("spike-audio-{tag}-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn write_wav(path: &Path, rate: u32, channels: u16, samples: &[i16]) {
        let spec = hound::WavSpec {
            channels,
            sample_rate: rate,
            bits_per_sample: 16,
            sample_format: hound::SampleFormat::Int,
        };
        let mut writer = hound::WavWriter::create(path, spec).unwrap();
        for s in samples {
            writer.write_sample(*s).unwrap();
        }
        writer.finalize().unwrap();
    }

    #[test]
    fn loads_16k_mono_and_hashes_the_file() {
        let dir = temp_dir("ok");
        let path = dir.join("a.wav");
        write_wav(&path, 16_000, 1, &[0, 16_384, -16_384, 0]);
        let audio = load_wav(&path).unwrap();
        std::fs::remove_dir_all(&dir).unwrap();
        assert_eq!(audio.samples, vec![0.0, 0.5, -0.5, 0.0]);
        assert_eq!(audio.sha256.len(), 64);
        assert_eq!(audio.duration_s(), 4.0 / 16_000.0);
    }

    #[test]
    fn rejects_other_rates_and_stereo() {
        let dir = temp_dir("bad");
        let path = dir.join("b.wav");
        write_wav(&path, 44_100, 2, &[0, 0, 0, 0]);
        let err = load_wav(&path).unwrap_err();
        std::fs::remove_dir_all(&dir).unwrap();
        assert!(matches!(
            err,
            AudioError::Format {
                rate: 44_100,
                channels: 2,
                ..
            }
        ));
    }

    #[test]
    fn recording_id_falls_back_to_filename_stem() {
        let file = CorpusFile {
            recording_id: None,
            filename: "ami/audio/ES2004a.Mix-Headset.wav".into(),
            duration_s: None,
        };
        assert_eq!(file.id(), "ES2004a");
        let named = CorpusFile {
            recording_id: Some("X".into()),
            ..file
        };
        assert_eq!(named.id(), "X");
    }

    #[test]
    fn manifest_files_array_loads() {
        let dir = temp_dir("man");
        let path = dir.join("m.json");
        std::fs::write(
            &path,
            r#"{"name":"x","files":[{"filename":"a/b.wav","recording_id":"R1","duration_s":1.5,"uuid":"u"}]}"#,
        )
        .unwrap();
        let files = load_manifest(&path).unwrap();
        std::fs::remove_dir_all(&dir).unwrap();
        assert_eq!(files.len(), 1);
        assert_eq!(files[0].id(), "R1");
    }
}
