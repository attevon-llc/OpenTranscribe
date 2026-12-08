//! The one-JSON-result-per-run envelope every spike writes (`ot-spike-result/v1`).

use std::collections::BTreeMap;
use std::path::Path;
use std::time::{SystemTime, UNIX_EPOCH};

use serde::Serialize;
use serde_json::Value;

use crate::vram::VramSummary;

/// Schema tag of the envelope.
pub const SCHEMA: &str = "ot-spike-result/v1";

/// Envelope around a spike's own `metrics` object.
#[derive(Debug, Clone, Serialize)]
pub struct SpikeResult {
    /// Always [`SCHEMA`].
    pub schema: &'static str,
    /// Spike id from the measurement plan, e.g. `S2`.
    pub spike: String,
    /// Binary that produced the result.
    pub bin: String,
    /// Seconds since the Unix epoch at write time.
    pub unix_time: u64,
    /// `CUDA_VISIBLE_DEVICES` as seen by the run (`null` for CPU-only spikes).
    pub cuda_visible_devices: Option<String>,
    /// Pinned crate versions and model revisions the run used.
    pub pins: BTreeMap<String, String>,
    /// The command-line arguments, as a JSON object.
    pub args: Value,
    /// VRAM floor and peak sampled during the run, when a GPU was in use.
    pub vram: Option<VramSummary>,
    /// Spike-specific metrics; the schema is in the bin's module docs.
    pub metrics: Value,
    /// Free-text findings the run wants on the record (licence lines, caveats).
    pub notes: Vec<String>,
}

impl SpikeResult {
    /// Starts an envelope for `spike`/`bin` with empty metrics.
    #[must_use]
    pub fn new(spike: &str, bin: &str, args: Value) -> Self {
        Self {
            schema: SCHEMA,
            spike: spike.to_owned(),
            bin: bin.to_owned(),
            unix_time: SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map_or(0, |d| d.as_secs()),
            cuda_visible_devices: std::env::var("CUDA_VISIBLE_DEVICES").ok(),
            pins: BTreeMap::new(),
            args,
            vram: None,
            metrics: Value::Null,
            notes: Vec::new(),
        }
    }

    /// Records a pin (crate version, model revision, licence line source).
    pub fn pin(&mut self, key: &str, value: impl Into<String>) {
        self.pins.insert(key.to_owned(), value.into());
    }

    /// Writes the envelope as pretty JSON, creating parent directories.
    ///
    /// # Errors
    /// I/O or serialisation failure.
    pub fn write(&self, path: &Path) -> std::io::Result<()> {
        write_json_value(
            path,
            &serde_json::to_value(self).map_err(std::io::Error::other)?,
        )
    }
}

/// Writes any JSON value as pretty JSON, creating parent directories.
///
/// # Errors
/// I/O or serialisation failure.
pub fn write_json_value(path: &Path, value: &Value) -> std::io::Result<()> {
    if let Some(parent) = path.parent().filter(|p| !p.as_os_str().is_empty()) {
        std::fs::create_dir_all(parent)?;
    }
    let json = serde_json::to_string_pretty(value).map_err(std::io::Error::other)?;
    std::fs::write(path, json + "\n")
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    #[test]
    fn envelope_round_trips_with_schema_and_pins() {
        let mut result = SpikeResult::new("S2", "spike-parakeet", json!({"model": "v2"}));
        result.pin("scriptrs", "0.5.1");
        result.metrics = json!({"rtfx": 12.5});
        let dir = std::env::temp_dir().join(format!("spike-result-test-{}", std::process::id()));
        let path = dir.join("nested/out.json");
        result.write(&path).unwrap();
        let back: Value = serde_json::from_str(&std::fs::read_to_string(&path).unwrap()).unwrap();
        std::fs::remove_dir_all(&dir).unwrap();
        assert_eq!(back["schema"], SCHEMA);
        assert_eq!(back["pins"]["scriptrs"], "0.5.1");
        assert_eq!(back["metrics"]["rtfx"], 12.5);
        assert_eq!(back["spike"], "S2");
    }
}
