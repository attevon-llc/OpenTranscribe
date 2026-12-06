//! The files `transcribe` writes beside its hypotheses, in the shapes
//! `oracle_real_faster_whisper.py hyp` writes them, so one reader takes both sides:
//! `timing.<system>.json` (`{system, files: [{recording_id, audio_s, wall_s}]}`) and
//! `tokens.<system>.json` (`{system, recordings: {<id>: [[token, ...] per window]}}`).
//!
//! Both are outside `<out>/<system>/`, the directory the scorer reads, and both merge with what
//! an earlier run into the same directory wrote, by recording, so a corpus decoded in parts
//! (one call per audio root) ends with one file per system.

use std::collections::BTreeMap;
use std::path::Path;

use ot_whisper::observe::{Direction, TransferCounts, TransferKind};
use ot_whisper::parity::ParityError;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use super::Args;

/// One recording's wall time.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub(crate) struct FileTiming {
    /// Recording id.
    pub recording_id: String,
    /// Audio seconds.
    pub audio_s: f64,
    /// Seconds from features to text, model loading excluded.
    pub wall_s: f64,
}

#[derive(Debug, Default, Serialize, Deserialize)]
struct TimingDoc {
    system: String,
    files: Vec<FileTiming>,
}

#[derive(Debug, Default, Serialize, Deserialize)]
struct TokensDoc {
    system: String,
    recordings: BTreeMap<String, Vec<Vec<u32>>>,
}

/// Bytes in a mebibyte, for the alignment transfer figure.
const MIB: f64 = 1_048_576.0;

/// Records what the alignments of a recording of `audio_s` seconds moved off the device:
/// `alignment_d2h_bytes` and `alignment_d2h_mib_per_audio_hour` (WN plan section 5.9 budgets
/// 80 MB per audio hour).
#[expect(clippy::cast_precision_loss, reason = "a byte count far below 2^52")]
pub(super) fn record_alignment(meta: &mut BTreeMap<String, Value>, d2h_bytes: usize, audio_s: f64) {
    meta.insert("alignment_d2h_bytes".to_owned(), json!(d2h_bytes));
    let per_hour = if audio_s > 0.0 {
        d2h_bytes as f64 / MIB * 3600.0 / audio_s
    } else {
        0.0
    };
    meta.insert(
        "alignment_d2h_mib_per_audio_hour".to_owned(),
        json!((per_hour * 1000.0).round() / 1000.0),
    );
}

/// Bytes a run copied, by direction and kind: a snapshot of a [`TransferCounts`].
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Transfers(Vec<(Direction, TransferKind, u64)>);

impl Transfers {
    /// What `counts` holds now.
    pub(super) fn of(counts: &TransferCounts) -> Self {
        Self(
            [Direction::H2d, Direction::D2h]
                .into_iter()
                .flat_map(|d| TransferKind::ALL.map(|k| (d, k, counts.bytes(d, k))))
                .collect(),
        )
    }

    /// What was copied after `before`.
    pub(super) fn since(&self, before: &Self) -> Self {
        Self(
            self.0
                .iter()
                .zip(&before.0)
                .map(|((d, k, now), (_, _, then))| (*d, *k, now.saturating_sub(*then)))
                .collect(),
        )
    }

    /// Records `h2d_bytes` and `d2h_bytes` by kind, and each direction's total without weights
    /// in MB (10^6 bytes, as [MP §3.11.1] budgets them) per audio hour of `audio_s` seconds.
    #[expect(clippy::cast_precision_loss, reason = "byte counts far below 2^52")]
    pub(super) fn record(&self, meta: &mut BTreeMap<String, Value>, audio_s: f64) {
        for (direction, key, per_hour_key) in [
            (Direction::H2d, "h2d_bytes", "h2d_mb_per_audio_hour"),
            (Direction::D2h, "d2h_bytes", "d2h_mb_per_audio_hour"),
        ] {
            let by_kind: BTreeMap<String, u64> = self
                .0
                .iter()
                .filter(|(d, _, _)| *d == direction)
                .map(|(_, k, b)| (format!("{k:?}").to_lowercase(), *b))
                .collect();
            let streamed: u64 = self
                .0
                .iter()
                .filter(|(d, k, _)| *d == direction && *k != TransferKind::Weights)
                .map(|(_, _, b)| *b)
                .sum();
            let per_hour = if audio_s > 0.0 {
                streamed as f64 / 1e6 * 3600.0 / audio_s
            } else {
                0.0
            };
            meta.insert(key.to_owned(), json!(by_kind));
            meta.insert(
                per_hour_key.to_owned(),
                json!((per_hour * 1000.0).round() / 1000.0),
            );
        }
    }
}

/// `system_meta` of a hypothesis: what was run.
pub(super) fn system_meta(args: &Args, device: &str, windows: usize) -> BTreeMap<String, Value> {
    BTreeMap::from([
        ("engine".to_owned(), json!("ot-whisper")),
        ("version".to_owned(), json!(env!("CARGO_PKG_VERSION"))),
        (
            "model".to_owned(),
            json!(args.model.file_name().map(|n| n.to_string_lossy())),
        ),
        ("beam".to_owned(), json!(args.beam)),
        ("device".to_owned(), json!(device)),
        ("groups".to_owned(), json!(args.groups)),
        ("windows".to_owned(), json!(windows)),
        ("limit_windows".to_owned(), json!(args.limit_windows)),
    ])
}

fn read_or_default<T: for<'de> Deserialize<'de> + Default>(path: &Path) -> Result<T, ParityError> {
    match std::fs::read_to_string(path) {
        Ok(text) => serde_json::from_str(&text).map_err(ParityError::Json),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(T::default()),
        Err(source) => Err(ParityError::Io {
            path: path.to_owned(),
            source,
        }),
    }
}

fn write_json(path: &Path, value: &impl Serialize) -> Result<(), ParityError> {
    let mut text = serde_json::to_string_pretty(value).map_err(ParityError::Json)?;
    text.push('\n');
    std::fs::create_dir_all(path.parent().unwrap_or(Path::new("."))).map_err(|source| {
        ParityError::Io {
            path: path.to_owned(),
            source,
        }
    })?;
    std::fs::write(path, text).map_err(|source| ParityError::Io {
        path: path.to_owned(),
        source,
    })
}

/// Writes (merging by recording) `timing.<system>.json` and `tokens.<system>.json` in `out`.
///
/// # Errors
///
/// An existing file that is not one of these documents, or a write that fails.
pub(crate) fn write_side_files(
    out: &Path,
    system: &str,
    timings: &[FileTiming],
    tokens: &BTreeMap<String, Vec<Vec<u32>>>,
) -> Result<(), ParityError> {
    let timing_path = out.join(format!("timing.{system}.json"));
    let mut timing: TimingDoc = read_or_default(&timing_path)?;
    timing.system = system.to_owned();
    timing
        .files
        .retain(|f| !timings.iter().any(|t| t.recording_id == f.recording_id));
    timing.files.extend(timings.iter().cloned());
    timing
        .files
        .sort_by(|a, b| a.recording_id.cmp(&b.recording_id));
    write_json(&timing_path, &timing)?;
    let tokens_path = out.join(format!("tokens.{system}.json"));
    let mut doc: TokensDoc = read_or_default(&tokens_path)?;
    doc.system = system.to_owned();
    doc.recordings
        .extend(tokens.iter().map(|(k, v)| (k.clone(), v.clone())));
    write_json(&tokens_path, &doc)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn timing(id: &str, wall_s: f64) -> FileTiming {
        FileTiming {
            recording_id: id.to_owned(),
            audio_s: 10.0,
            wall_s,
        }
    }

    #[test]
    fn a_second_call_merges_by_recording() -> Result<(), Box<dyn std::error::Error>> {
        let dir = tempfile::tempdir()?;
        let one = BTreeMap::from([("a".to_owned(), vec![vec![1, 2]])]);
        write_side_files(dir.path(), "s", &[timing("a", 1.0)], &one)?;
        let two = BTreeMap::from([("b".to_owned(), vec![vec![3]])]);
        write_side_files(dir.path(), "s", &[timing("b", 2.0), timing("a", 5.0)], &two)?;
        let doc: Value =
            serde_json::from_str(&std::fs::read_to_string(dir.path().join("timing.s.json"))?)?;
        assert_eq!(doc["system"], "s");
        let walls: Vec<f64> = doc["files"]
            .as_array()
            .ok_or("files")?
            .iter()
            .filter_map(|f| f["wall_s"].as_f64())
            .collect();
        assert_eq!(walls, [5.0, 2.0], "a replaced, b added, sorted by id");
        let tokens: Value =
            serde_json::from_str(&std::fs::read_to_string(dir.path().join("tokens.s.json"))?)?;
        assert_eq!(tokens["recordings"]["a"], json!([[1, 2]]));
        assert_eq!(tokens["recordings"]["b"], json!([[3]]));
        Ok(())
    }

    #[test]
    fn a_foreign_file_is_an_error_not_overwritten() -> Result<(), Box<dyn std::error::Error>> {
        let dir = tempfile::tempdir()?;
        std::fs::write(dir.path().join("timing.s.json"), "not json")?;
        let none = BTreeMap::new();
        assert!(write_side_files(dir.path(), "s", &[], &none).is_err());
        assert_eq!(
            std::fs::read_to_string(dir.path().join("timing.s.json"))?,
            "not json"
        );
        Ok(())
    }
}
