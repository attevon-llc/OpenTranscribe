//! `ot-engine models export-whisper` (LN-D, WN plan DN-7): a pulled Whisper set converted into
//! the native runtime's layout at provisioning.
//!
//! 1. Every source file is re-hashed against the manifest ([`provision::verify`]), so an export
//!    from a file whose hash differs from the pin is refused before anything is written.
//! 2. `ot_whisper::export::export_whisper` converts the snapshot (FP16, round to nearest even)
//!    and writes `weights.safetensors` and `manifest.json` with a sha256 per tensor and the
//!    source repository, revision and licence; the tokenizer is copied beside them.
//! 3. The result is opened as the backend opens it (`ModelWeights::open`, which re-hashes every
//!    tensor) and only then moved into place, so a half-written export is never served.

use std::path::{Path, PathBuf};

use ot_whisper::export::{ExportOptions, export_whisper as convert};
use ot_whisper::manifest::WeightDtype;
use ot_whisper::weights::ModelWeights;

use super::ModelsError;
use super::manifest::Manifest;
use super::provision;

/// Directory under the models root the native layouts go to.
pub const NATIVE_DIR: &str = "whisper-native";

/// The tokenizer file copied beside the exported weights.
pub const TOKENIZER: &str = "tokenizer.json";

/// The manifest set holding the checkpoint the native runtime of `model` (an engine id) exports
/// from: `<model>-native` (the set named `<model>` is the catalog's CTranslate2 snapshot).
#[must_use]
pub fn native_set(model: &str) -> String {
    format!("{model}-native")
}

/// Where the native layout of `model` at `revision` lives under `root`; the engine's
/// `models.<id>.native.dir` names this directory.
#[must_use]
pub fn native_dir(root: &Path, model: &str, revision: &str) -> PathBuf {
    root.join(NATIVE_DIR).join(model).join(revision)
}

fn failed(what: impl std::fmt::Display) -> ModelsError {
    ModelsError::Export(what.to_string())
}

/// Exports the pulled checkpoint of `model` (its set [`native_set`]) under `root` and returns
/// the directory written.
///
/// # Errors
///
/// [`provision::verify`]'s errors for a source that is not on disk or not the pinned bytes;
/// [`ModelsError::Export`] when the conversion or its check fails; an I/O error.
pub fn export_whisper(
    root: &Path,
    manifest: &Manifest,
    model: &str,
) -> Result<PathBuf, ModelsError> {
    let set_name = native_set(model);
    let set = manifest.set(&set_name)?;
    provision::verify(root, manifest, &set_name)?;
    let source = set.path_under(root);
    let out = native_dir(root, model, &set.revision);
    let partial = out.with_extension("partial");
    if partial.exists() {
        std::fs::remove_dir_all(&partial)
            .map_err(|e| ModelsError::io(format!("removing {}", partial.display()), e))?;
    }
    let options = ExportOptions {
        dtype: WeightDtype::F16,
        repository: Some(set.repository.clone()),
        revision: Some(set.revision.clone()),
        license: set.license.clone(),
    };
    convert(&source, &partial, &options).map_err(failed)?;
    std::fs::copy(source.join(TOKENIZER), partial.join(TOKENIZER))
        .map_err(|e| ModelsError::io(format!("copying {TOKENIZER}"), e))?;
    ModelWeights::open(&partial).map_err(|e| failed(format!("the export does not load: {e}")))?;
    if out.exists() {
        std::fs::remove_dir_all(&out)
            .map_err(|e| ModelsError::io(format!("replacing {}", out.display()), e))?;
    }
    std::fs::rename(&partial, &out)
        .map_err(|e| ModelsError::io(format!("moving the export to {}", out.display()), e))?;
    Ok(out)
}
