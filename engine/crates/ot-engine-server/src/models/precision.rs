//! The weight precision an administrator chose per native Whisper model
//! (`AdminService.SetModelPrecision`), recorded under the models root so it outlives a restart.
//!
//! The record is `<models root>/model-precision.json` (`ot-model-precision/v1`): one entry per
//! engine model id, `"f16"` or `"i8"`. A model with no entry is served at the default (FP16 for an
//! on-demand model, `native.weights` for the Whisper slot's model). The file is replaced whole (a
//! temporary file synced, then renamed over it), so a reader never sees half a record. A record
//! that does not parse reads as empty: every model falls back to its default, which is always a
//! precision the engine can serve.

use std::collections::BTreeMap;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, PoisonError};

use ot_engine_config::NativeWeights;
use serde::{Deserialize, Serialize};

use super::ModelsError;

/// A precision a native Whisper model can be served at.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Precision {
    /// FP32 arithmetic: the CPU lane (from the FP16 export). The CUDA kernels have no FP32 path.
    Fp32,
    /// FP16 weights and operands: the CUDA lane's default.
    Fp16,
    /// The INT8 W8A8 encoder, FP16 elsewhere: the CUDA lane of a build with the INT8 encoder.
    Int8,
}

impl Precision {
    /// The `native.weights` storage that serves it on the CUDA lane; `None` for FP32.
    #[must_use]
    pub(crate) const fn weights(self) -> Option<NativeWeights> {
        match self {
            Self::Fp32 => None,
            Self::Fp16 => Some(NativeWeights::F16),
            Self::Int8 => Some(NativeWeights::I8),
        }
    }

    /// The precision a CUDA model stored as `weights` is served at.
    #[must_use]
    pub(crate) const fn of(weights: NativeWeights) -> Self {
        match weights {
            NativeWeights::F16 => Self::Fp16,
            NativeWeights::I8 => Self::Int8,
        }
    }
}

/// Where the engine runs its native Whisper models, which decides the precisions it can serve.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Lane {
    /// The native CPU backend: FP32 only.
    Cpu,
    /// The CUDA kernels: FP16, and INT8 when the build has the INT8 encoder.
    Cuda {
        /// The build has the INT8 encoder (feature `int8-whisper`).
        int8: bool,
    },
}

impl Lane {
    /// The precisions this lane serves, the default first.
    #[must_use]
    pub(crate) fn precisions(self) -> Vec<Precision> {
        match self {
            Self::Cpu => vec![Precision::Fp32],
            Self::Cuda { int8: false } => vec![Precision::Fp16],
            Self::Cuda { int8: true } => vec![Precision::Fp16, Precision::Int8],
        }
    }
}

/// The storage each native Whisper model was started at, as its loader resolved it: a chosen
/// precision it could not serve (no INT8 export, or a build without the INT8 encoder) falls back
/// to the default, so this is what the card runs, not what the record says. The loaders note it,
/// the installer reports it. Clones share the map.
#[derive(Debug, Clone, Default)]
pub struct StartedAt(Arc<Mutex<BTreeMap<String, NativeWeights>>>);

impl StartedAt {
    /// `model` was started at `weights`.
    #[cfg(any(test, feature = "whisper-cpu", feature = "native-whisper"))]
    pub(crate) fn note(&self, model: &str, weights: NativeWeights) {
        self.0
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .insert(model.to_owned(), weights);
    }

    /// The storage `model` was last started at, `None` when it has not been started.
    #[must_use]
    pub(crate) fn get(&self, model: &str) -> Option<NativeWeights> {
        self.0
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .get(model)
            .copied()
    }
}

/// File name of the record under the models root.
pub(crate) const FILE: &str = "model-precision.json";
/// `schema` of the record.
pub(crate) const SCHEMA: &str = "ot-model-precision/v1";

#[derive(Debug, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Record {
    schema: String,
    models: BTreeMap<String, NativeWeights>,
}

fn path(root: &Path) -> PathBuf {
    root.join(FILE)
}

fn read(root: &Path) -> BTreeMap<String, NativeWeights> {
    let Ok(text) = std::fs::read_to_string(path(root)) else {
        return BTreeMap::new();
    };
    match serde_json::from_str::<Record>(&text) {
        Ok(r) if r.schema == SCHEMA => r.models,
        Ok(r) => {
            tracing::warn!(schema = %r.schema, "the model precision record has another schema; every model is served at its default");
            BTreeMap::new()
        }
        Err(e) => {
            tracing::warn!(error = %e, "the model precision record does not parse; every model is served at its default");
            BTreeMap::new()
        }
    }
}

/// The precision recorded for `model`, or `None` when none was chosen.
#[must_use]
pub(crate) fn chosen(root: &Path, model: &str) -> Option<NativeWeights> {
    read(root).get(model).copied()
}

fn write(root: &Path, models: BTreeMap<String, NativeWeights>) -> Result<(), ModelsError> {
    let record = Record {
        schema: SCHEMA.to_owned(),
        models,
    };
    let text = serde_json::to_string_pretty(&record).map_err(|e| {
        ModelsError::io("serialising the precision record", std::io::Error::other(e))
    })?;
    let target = path(root);
    let partial = target.with_extension("json.partial");
    let io = |what: &str, e| ModelsError::io(format!("{what} {}", partial.display()), e);
    let mut file = std::fs::File::create(&partial).map_err(|e| io("creating", e))?;
    file.write_all(text.as_bytes())
        .and_then(|()| file.sync_all())
        .map_err(|e| io("writing", e))?;
    std::fs::rename(&partial, &target).map_err(|e| io("moving into place", e))
}

/// Records `weights` for `model`. FP16 is recorded too (not removed), so an explicit FP16 choice
/// overrides an operator's `native.weights = "i8"` for the slot's model.
///
/// # Errors
///
/// The record cannot be written (an I/O error).
pub(crate) fn record(root: &Path, model: &str, weights: NativeWeights) -> Result<(), ModelsError> {
    let mut models = read(root);
    models.insert(model.to_owned(), weights);
    write(root, models)
}

/// Drops the entry of `model` (its set was removed, so a later install starts at the default).
///
/// # Errors
///
/// The record cannot be written (an I/O error).
pub(crate) fn forget(root: &Path, model: &str) -> Result<(), ModelsError> {
    let mut models = read(root);
    if models.remove(model).is_none() {
        return Ok(());
    }
    write(root, models)
}

#[cfg(test)]
mod tests {
    use super::{FILE, NativeWeights, chosen, forget, record};

    type Res = Result<(), Box<dyn std::error::Error>>;

    #[test]
    fn a_choice_is_recorded_per_model_and_survives_a_new_reader() -> Res {
        let root = tempfile::tempdir()?;
        assert_eq!(chosen(root.path(), "whisper-small"), None);
        record(root.path(), "whisper-small", NativeWeights::I8)?;
        record(root.path(), "whisper-large-v3-turbo", NativeWeights::F16)?;
        assert_eq!(
            chosen(root.path(), "whisper-small"),
            Some(NativeWeights::I8)
        );
        assert_eq!(
            chosen(root.path(), "whisper-large-v3-turbo"),
            Some(NativeWeights::F16),
            "an explicit FP16 choice is kept, so it overrides an operator's i8"
        );
        record(root.path(), "whisper-small", NativeWeights::F16)?;
        assert_eq!(
            chosen(root.path(), "whisper-small"),
            Some(NativeWeights::F16)
        );
        forget(root.path(), "whisper-small")?;
        assert_eq!(chosen(root.path(), "whisper-small"), None);
        assert!(!root.path().join(format!("{FILE}.partial")).exists());
        Ok(())
    }

    #[test]
    fn a_record_that_does_not_parse_reads_as_no_choice() -> Res {
        let root = tempfile::tempdir()?;
        std::fs::write(
            root.path().join(FILE),
            b"{\"schema\":\"x\",\"models\":{\"m\":\"i8\"}}",
        )?;
        assert_eq!(
            chosen(root.path(), "m"),
            None,
            "another schema is not trusted"
        );
        std::fs::write(root.path().join(FILE), b"not json")?;
        assert_eq!(chosen(root.path(), "m"), None);
        record(root.path(), "m", NativeWeights::I8)?;
        assert_eq!(chosen(root.path(), "m"), Some(NativeWeights::I8));
        Ok(())
    }
}
