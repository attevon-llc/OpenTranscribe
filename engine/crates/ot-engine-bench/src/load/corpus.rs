//! The recordings a mix draws from.
//!
//! A [`Recording`] is a path and, when the manifest says, its length. The parity manifests
//! (`docs/results/benchmark-corpus/parity_*.json`) are read by [`crate::schedule::load_meetings`], the
//! reader the live simulator already uses; a `sha256sum` list (the S13 video fixtures) is read
//! here. A manifest marked `optional` that is missing is reported as skipped, never as empty.

use std::path::{Path, PathBuf};

use serde::Serialize;

use super::mix::{Corpus, CorpusFormat};
use crate::schedule::load_meetings;

/// One recording of a corpus.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct Recording {
    /// Stable name: the recording id, or the file name.
    pub id: String,
    /// The file on disk.
    pub path: PathBuf,
    /// Its file name, which an object key is built from.
    pub file_name: String,
    /// Length in seconds when the manifest has it.
    pub duration_s: Option<f64>,
}

/// A manifest that was left out, and why.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct Skipped {
    /// The manifest.
    pub manifest: String,
    /// Why.
    pub reason: String,
}

/// What a corpus came to.
#[derive(Debug, Clone, PartialEq)]
pub(crate) enum Loaded {
    /// The recordings, in manifest order.
    Recordings(Vec<Recording>),
    /// An optional manifest that is not there.
    Skipped(Skipped),
}

/// Reads `corpus`; a relative manifest is looked for under `base`.
///
/// # Errors
///
/// A message naming a manifest that is unreadable, malformed or empty, or that is missing and not
/// optional.
pub(crate) fn load(corpus: &Corpus, base: &Path) -> Result<Loaded, String> {
    let manifest = if corpus.manifest.is_absolute() {
        corpus.manifest.clone()
    } else {
        base.join(&corpus.manifest)
    };
    if corpus.optional && !manifest.exists() {
        return Ok(Loaded::Skipped(Skipped {
            manifest: manifest.display().to_string(),
            reason: "optional manifest not present".to_owned(),
        }));
    }
    let recordings = match corpus.format {
        CorpusFormat::Parity => load_meetings(&manifest, &corpus.root)?
            .into_iter()
            .map(|m| Recording {
                file_name: file_name(&m.audio),
                id: m.recording_id,
                path: m.audio,
                duration_s: Some(m.duration_s),
            })
            .collect(),
        CorpusFormat::Sha256List => sha256_list(&manifest, &corpus.root)?,
    };
    if recordings.is_empty() {
        return Err(format!("{}: no recordings", manifest.display()));
    }
    Ok(Loaded::Recordings(recordings))
}

fn file_name(path: &Path) -> String {
    path.file_name()
        .map_or_else(String::new, |n| n.to_string_lossy().into_owned())
}

/// `<hex>  <name>` lines, as `sha256sum` writes them (a `*` before the name marks binary mode).
fn sha256_list(manifest: &Path, root: &Path) -> Result<Vec<Recording>, String> {
    let text = std::fs::read_to_string(manifest)
        .map_err(|e| format!("reading {}: {e}", manifest.display()))?;
    text.lines()
        .filter(|l| !l.trim().is_empty() && !l.starts_with('#'))
        .map(|line| {
            let (hash, name) = line.split_once(char::is_whitespace).ok_or_else(|| {
                format!("{}: `{line}` is not `<sha256>  <name>`", manifest.display())
            })?;
            let name = name.trim().trim_start_matches('*');
            if hash.len() != 64 || !hash.bytes().all(|b| b.is_ascii_hexdigit()) || name.is_empty() {
                return Err(format!(
                    "{}: `{line}` is not `<sha256>  <name>`",
                    manifest.display()
                ));
            }
            Ok(Recording {
                id: name.to_owned(),
                path: root.join(name),
                file_name: file_name(Path::new(name)),
                duration_s: None,
            })
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn corpus(manifest: &Path, root: &str, format: CorpusFormat, optional: bool) -> Corpus {
        Corpus {
            manifest: manifest.to_path_buf(),
            root: PathBuf::from(root),
            format,
            optional,
        }
    }

    #[test]
    fn the_shipped_ami_manifest_gives_sixteen_recordings_with_lengths() {
        let dir =
            Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../docs/results/benchmark-corpus");
        let c = corpus(
            Path::new("parity_ami_test16.json"),
            "/audio",
            CorpusFormat::Parity,
            false,
        );
        let Loaded::Recordings(r) = load(&c, &dir).unwrap() else {
            panic!("skipped")
        };
        assert_eq!(r.len(), 16);
        assert!(r[0].duration_s.is_some_and(|d| d > 0.0));
        assert!(r[0].path.starts_with("/audio"));
    }

    #[test]
    fn a_sha256_list_gives_recordings_without_lengths() {
        let dir = tempfile::tempdir().unwrap();
        let hash = "ab".repeat(32);
        let list = dir.path().join("videos.sha256");
        std::fs::write(&list, format!("{hash}  v1.mp4\n\n# note\n{hash} *v2.mkv\n")).unwrap();
        let c = corpus(&list, "/videos", CorpusFormat::Sha256List, false);
        let Loaded::Recordings(r) = load(&c, dir.path()).unwrap() else {
            panic!("skipped")
        };
        let names: Vec<&str> = r.iter().map(|x| x.file_name.as_str()).collect();
        assert_eq!(names, ["v1.mp4", "v2.mkv"]);
        assert_eq!(r[1].path, Path::new("/videos/v2.mkv"));
        assert!(r.iter().all(|x| x.duration_s.is_none()));
    }

    #[test]
    fn a_missing_optional_manifest_is_skipped_and_a_missing_required_one_is_an_error() {
        let dir = tempfile::tempdir().unwrap();
        let missing = Path::new("video_fixtures.sha256");
        let optional = corpus(missing, "/v", CorpusFormat::Sha256List, true);
        assert!(matches!(
            load(&optional, dir.path()),
            Ok(Loaded::Skipped(_))
        ));
        let required = corpus(missing, "/v", CorpusFormat::Sha256List, false);
        assert!(load(&required, dir.path()).is_err());
    }

    #[test]
    fn a_malformed_hash_line_is_numbered_by_its_text() {
        let dir = tempfile::tempdir().unwrap();
        let list = dir.path().join("bad.sha256");
        std::fs::write(&list, "nothash  v1.mp4\n").unwrap();
        let c = corpus(&list, "/v", CorpusFormat::Sha256List, false);
        assert!(load(&c, dir.path()).unwrap_err().contains("nothash"));
    }
}
