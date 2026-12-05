//! Input selection shared by the spike bins: a corpus manifest plus audio dir, or explicit files.

use std::path::{Path, PathBuf};

use anyhow::{Context, Result, bail};
use clap::Args;
use spike_asr_common::audio::load_manifest;

/// Which recordings a spike runs over.
#[derive(Debug, Clone, Args)]
pub struct InputArgs {
    /// `parity_*.json` corpus manifest (its `files` array).
    #[arg(long, requires = "audio_dir", conflicts_with = "files")]
    pub corpus: Option<PathBuf>,
    /// Root the manifest's `filename` values are relative to.
    #[arg(long)]
    pub audio_dir: Option<PathBuf>,
    /// Explicit 16 kHz mono WAV files (recording id = stem up to the first dot).
    #[arg(long, num_args = 1.., conflicts_with = "corpus")]
    pub files: Vec<PathBuf>,
    /// Use only the first N recordings.
    #[arg(long)]
    pub limit: Option<usize>,
}

/// One recording to process.
#[derive(Debug, Clone)]
pub struct Recording {
    /// Recording id.
    pub id: String,
    /// WAV path.
    pub path: PathBuf,
}

impl InputArgs {
    /// Resolves the recordings, applying `--limit`.
    ///
    /// # Errors
    /// Missing inputs or an unreadable manifest.
    pub fn recordings(&self) -> Result<Vec<Recording>> {
        let mut out = Vec::new();
        if let (Some(corpus), Some(dir)) = (&self.corpus, &self.audio_dir) {
            for file in load_manifest(corpus)? {
                out.push(Recording {
                    id: file.id(),
                    path: dir.join(&file.filename),
                });
            }
        } else {
            for path in &self.files {
                out.push(Recording {
                    id: stem_id(path),
                    path: path.clone(),
                });
            }
        }
        if out.is_empty() {
            bail!("no inputs: pass --corpus with --audio-dir, or --files");
        }
        if let Some(limit) = self.limit {
            out.truncate(limit);
        }
        Ok(out)
    }
}

fn stem_id(path: &Path) -> String {
    path.file_name()
        .and_then(|n| n.to_str())
        .and_then(|n| n.split('.').next())
        .unwrap_or("recording")
        .to_owned()
}

/// Writes a JSON value, creating parent directories.
///
/// # Errors
/// I/O failure.
pub fn write_json(path: &Path, value: &serde_json::Value) -> Result<()> {
    if let Some(parent) = path.parent().filter(|p| !p.as_os_str().is_empty()) {
        std::fs::create_dir_all(parent)
            .with_context(|| format!("creating {}", parent.display()))?;
    }
    std::fs::write(path, serde_json::to_string_pretty(value)? + "\n")
        .with_context(|| format!("writing {}", path.display()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn explicit_files_get_stem_ids_and_limit_applies() {
        let args = InputArgs {
            corpus: None,
            audio_dir: None,
            files: vec![
                "/a/ES2004a.Mix-Headset.wav".into(),
                "/a/0.5h_1899s.wav".into(),
            ],
            limit: Some(1),
        };
        let recs = args.recordings().unwrap();
        assert_eq!(recs.len(), 1);
        assert_eq!(recs[0].id, "ES2004a");
    }

    #[test]
    fn no_inputs_is_an_error() {
        let args = InputArgs {
            corpus: None,
            audio_dir: None,
            files: Vec::new(),
            limit: None,
        };
        assert!(args.recordings().is_err());
    }
}
