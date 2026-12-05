//! The result envelope: one JSON document per spike run.
//!
//! ```json
//! {"schema": "ot-spike/v1", "spike": "S1", "bin": "spike-speakrs-diarize",
//!  "started_unix_s": 1765000000, "args": ["--mode", "cuda"],
//!  "gpu": {"physical_index": 1}, "vram": {"baseline_bytes": 0, ...},
//!  "data": { ...the spike's own schema, documented in its module... }}
//! ```

use std::path::Path;

use serde::Serialize;

use crate::error::{Result, SpikeError};
use crate::gpu::GpuTarget;
use crate::vram::VramStats;

/// Envelope schema tag.
pub const SCHEMA: &str = "ot-spike/v1";

/// One run's result, generic over the spike's own payload.
#[derive(Debug, Serialize)]
pub struct RunRecord<T: Serialize> {
    /// Always [`SCHEMA`].
    pub schema: &'static str,
    /// Spike id from the plan (`S1`, `S4b`, ...).
    pub spike: &'static str,
    /// Binary that produced the record.
    pub bin: &'static str,
    /// Wall-clock start, seconds since the Unix epoch.
    pub started_unix_s: u64,
    /// The command-line arguments after the program name.
    pub args: Vec<String>,
    /// The card the run used, when it used one.
    pub gpu: Option<GpuTarget>,
    /// VRAM statistics sampled during the run, when it was sampled.
    pub vram: Option<VramStats>,
    /// The spike's own payload.
    pub data: T,
}

impl<T: Serialize> RunRecord<T> {
    /// Build a record stamped with the current time and the process arguments.
    pub fn new(spike: &'static str, bin: &'static str, data: T) -> Self {
        Self {
            schema: SCHEMA,
            spike,
            bin,
            started_unix_s: unix_now_s(),
            args: std::env::args().skip(1).collect(),
            gpu: None,
            vram: None,
            data,
        }
    }

    /// Attach the GPU target and the VRAM statistics of the run.
    #[must_use]
    pub fn with_gpu(mut self, gpu: GpuTarget, vram: VramStats) -> Self {
        self.gpu = Some(gpu);
        self.vram = Some(vram);
        self
    }

    /// Write the record as pretty JSON, creating parent directories. The file appears
    /// atomically (temp file in the same directory, then rename) so an interrupted run never
    /// leaves half a result.
    ///
    /// # Errors
    ///
    /// Returns [`SpikeError::Json`] or [`SpikeError::Io`].
    pub fn write_json(&self, path: &Path) -> Result<()> {
        let text = serde_json::to_string_pretty(self).map_err(|source| SpikeError::Json {
            context: format!("serialise {}", path.display()),
            source,
        })?;
        write_atomic(path, text.as_bytes())
    }
}

fn unix_now_s() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |elapsed| elapsed.as_secs())
}

/// Write `bytes` to `path` through a sibling temp file.
///
/// # Errors
///
/// Returns [`SpikeError::Io`] on any filesystem failure.
pub fn write_atomic(path: &Path, bytes: &[u8]) -> Result<()> {
    if let Some(parent) = path.parent().filter(|p| !p.as_os_str().is_empty()) {
        std::fs::create_dir_all(parent).map_err(|source| SpikeError::Io {
            op: "create dir",
            path: parent.to_path_buf(),
            source,
        })?;
    }
    let mut tmp = path.as_os_str().to_owned();
    tmp.push(".tmp");
    let tmp = std::path::PathBuf::from(tmp);
    std::fs::write(&tmp, bytes).map_err(|source| SpikeError::Io {
        op: "write",
        path: tmp.clone(),
        source,
    })?;
    std::fs::rename(&tmp, path).map_err(|source| SpikeError::Io {
        op: "rename to",
        path: path.to_path_buf(),
        source,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn round_trips_the_envelope_and_leaves_no_temp_file() {
        let dir = std::env::temp_dir().join(format!("spike-common-result-{}", std::process::id()));
        let path = dir.join("nested").join("out.json");
        RunRecord::new("S0", "spike-test", serde_json::json!({"x": 1}))
            .write_json(&path)
            .unwrap();
        let value: serde_json::Value =
            serde_json::from_slice(&std::fs::read(&path).unwrap()).unwrap();
        assert_eq!(value["schema"], SCHEMA);
        assert_eq!(value["spike"], "S0");
        assert_eq!(value["data"]["x"], 1);
        assert!(!path.with_extension("json.tmp").exists());
        std::fs::remove_dir_all(&dir).unwrap();
    }
}
