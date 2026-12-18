//! `ot-engine models export-whisper` (WN plan DN-7): a pulled Whisper set converted into
//! the native runtime's layout at provisioning.
//!
//! 1. Every source file is re-hashed against the manifest ([`provision::verify`]), so an export
//!    from a file whose hash differs from the pin is refused before anything is written.
//! 2. `ot_whisper::export::export_whisper` converts the snapshot at the chosen storage type
//!    (FP16, round to nearest even; or the W8A8 encoder's INT8 products with an FP32 scale per
//!    row and FP16 for the rest) and writes `weights.safetensors` and `manifest.json` with a
//!    sha256 per tensor and the source repository, revision and licence, and the tokenizer beside
//!    them (the snapshot's own, or one built from a fine-tune's slow tokenizer files). The one
//!    exporter `ot-whisper-bench export-whisper` calls too.
//! 3. The result is opened as the backend opens it (`ModelWeights::open`, which re-hashes every
//!    tensor) and only then moved into place, so a half-written export is never served.

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

use ot_engine_config::NativeWeights;
use ot_whisper::export::{ExportOptions, export_whisper_with_progress as convert};
use ot_whisper::manifest::{Manifest as ExportManifest, WeightDtype};
use ot_whisper::weights::ModelWeights;

use super::ModelsError;
use super::manifest::Manifest;
use super::provision;

/// Directory under the models root the native layouts go to.
pub const NATIVE_DIR: &str = "whisper-native";

/// The tokenizer file the export writes beside the weights.
pub const TOKENIZER: &str = ot_whisper::export::TOKENIZER_FILE;

/// The manifest set holding the checkpoint the native runtime of `model` (an engine id) exports
/// from: `<model>-native`.
#[must_use]
pub(crate) fn native_set(model: &str) -> String {
    format!("{model}-native")
}

/// Where the native layout of `model` at `revision`, stored as `dtype`, lives under `root`; the
/// engine's `models.<id>.native.dir` names the FP16 one. An INT8 export goes beside it
/// (`<revision>-i8`), so both can be provisioned and `native.weights` picks between them
/// ([`served_dir`]).
#[must_use]
pub fn native_dir(root: &Path, model: &str, revision: &str, dtype: WeightDtype) -> PathBuf {
    let fp16 = root.join(NATIVE_DIR).join(model).join(revision);
    match dtype {
        WeightDtype::I8 => int8_beside(&fp16),
        WeightDtype::F16 | WeightDtype::F32 => fp16,
    }
}

/// The INT8 export's directory beside the FP16 export at `fp16` (`<fp16>-i8`).
fn int8_beside(fp16: &Path) -> PathBuf {
    let mut leaf = fp16.as_os_str().to_owned();
    leaf.push("-i8");
    PathBuf::from(leaf)
}

/// The exports provisioning writes (`models export-whisper` without `--dtype`) when the engine
/// serves `default` out of the box: always the FP16 one, which the CPU backend and
/// `native.weights = "f16"` serve, and the INT8 one beside it when the default is `"i8"`.
#[must_use]
pub fn provisioned_dtypes(default: NativeWeights) -> Vec<WeightDtype> {
    match default {
        NativeWeights::F16 => vec![WeightDtype::F16],
        NativeWeights::I8 => vec![WeightDtype::F16, WeightDtype::I8],
    }
}

/// The export the engine serves for `native.weights = weights` and `native.dir = dir`: `dir`
/// itself when it holds that storage, or, for `"i8"` and a `dir` holding the FP16 export (the
/// default), the INT8 export provisioning writes beside it. So `weights` alone switches a
/// deployment that keeps the default `dir`.
///
/// # Errors
///
/// A message naming the directory when `dir` holds no export, when `"f16"` is asked of an INT8
/// export, or when `"i8"` finds no INT8 export in or beside `dir`.
pub fn served_dir(dir: &Path, weights: NativeWeights) -> Result<PathBuf, String> {
    let dtype = |d: &Path| {
        ExportManifest::load(d)
            .map(|m| m.dtype)
            .map_err(|e| format!("native.dir {}: {e}", d.display()))
    };
    match (weights, dtype(dir)?) {
        (NativeWeights::F16, WeightDtype::F16 | WeightDtype::F32)
        | (NativeWeights::I8, WeightDtype::I8) => Ok(dir.to_owned()),
        (NativeWeights::F16, WeightDtype::I8) => Err(format!(
            "native.weights = \"f16\" but native.dir {} holds a I8 export",
            dir.display()
        )),
        (NativeWeights::I8, held) => {
            let beside = int8_beside(dir);
            match dtype(&beside) {
                Ok(WeightDtype::I8) => Ok(beside),
                _ => Err(format!(
                    "native.weights = \"i8\" but native.dir {} holds a {held:?} export and {} no \
                     INT8 one (`ot-engine models export-whisper --dtype i8` writes it there)",
                    dir.display(),
                    beside.display()
                )),
            }
        }
    }
}

fn failed(what: impl std::fmt::Display) -> ModelsError {
    ModelsError::Export(what.to_string())
}

/// How far an export is: `(steps done, steps in all)`, a step per tensor stored and one for the
/// files written (`ot_whisper::export::export_whisper_with_progress`).
pub(crate) type Progress<'a> = &'a (dyn Fn(u64, u64) + Sync);

/// Exports the pulled checkpoint of `model` (its set `native_set`) under `root`, stored as
/// `dtype`, reporting each step to `progress`, and returns the directory written ([`native_dir`]).
///
/// # Errors
///
/// [`provision::verify`]'s errors for a source that is not on disk or not the pinned bytes;
/// [`ModelsError::Export`] when the conversion or its check fails; an I/O error.
pub fn export_whisper(
    root: &Path,
    manifest: &Manifest,
    model: &str,
    dtype: WeightDtype,
    progress: Progress<'_>,
) -> Result<PathBuf, ModelsError> {
    let set_name = native_set(model);
    let set = manifest.set(&set_name)?;
    provision::verify(root, manifest, &set_name)?;
    let source = set.path_under(root);
    let out = native_dir(root, model, &set.revision, dtype);
    let partial = out.with_extension("partial");
    if partial.exists() {
        std::fs::remove_dir_all(&partial)
            .map_err(|e| ModelsError::io(format!("removing {}", partial.display()), e))?;
    }
    let options = ExportOptions {
        dtype,
        repository: Some(set.repository.clone()),
        revision: Some(set.revision.clone()),
        license: set.license.clone(),
    };
    let mut report = |done: usize, total: usize| {
        progress(
            u64::try_from(done).unwrap_or(u64::MAX),
            u64::try_from(total).unwrap_or(u64::MAX),
        );
    };
    convert(&source, &partial, &options, &mut report).map_err(failed)?;
    ModelWeights::open(&partial).map_err(|e| failed(format!("the export does not load: {e}")))?;
    if out.exists() {
        std::fs::remove_dir_all(&out)
            .map_err(|e| ModelsError::io(format!("replacing {}", out.display()), e))?;
    }
    std::fs::rename(&partial, &out)
        .map_err(|e| ModelsError::io(format!("moving the export to {}", out.display()), e))?;
    Ok(out)
}

/// Writes every export provisioning makes of `model` for an engine whose `native.weights` is
/// `weights` ([`provisioned_dtypes`]), reporting their steps to `progress` as one count (each
/// export's after the ones before it, so the count only rises): what `models export-whisper`
/// without `--dtype` and an install from the admin surface both run. Returns each storage type
/// with the directory written.
///
/// # Errors
///
/// As [`export_whisper`], for the first export that fails.
pub fn export_provisioned(
    root: &Path,
    manifest: &Manifest,
    model: &str,
    weights: NativeWeights,
    progress: Progress<'_>,
) -> Result<Vec<(WeightDtype, PathBuf)>, ModelsError> {
    let steps = Sequence::new(progress);
    provisioned_dtypes(weights)
        .into_iter()
        .map(|dtype| {
            let written = export_whisper(root, manifest, model, dtype, &|done, total| {
                steps.report(done, total);
            });
            steps.next();
            written.map(|dir| (dtype, dir))
        })
        .collect()
}

/// The steps of work run one after another, reported as one count: each part's steps follow
/// the earlier parts' (their totals added to its done and its total), so the done count never
/// goes back within the phase.
struct Sequence<'a> {
    progress: Progress<'a>,
    /// Steps of the parts finished.
    before: AtomicU64,
    /// The running part's total.
    total: AtomicU64,
}

impl<'a> Sequence<'a> {
    fn new(progress: Progress<'a>) -> Self {
        Self {
            progress,
            before: AtomicU64::new(0),
            total: AtomicU64::new(0),
        }
    }

    /// The running part has done `done` of its `total` steps.
    fn report(&self, done: u64, total: u64) {
        self.total.store(total, Ordering::Relaxed);
        let before = self.before.load(Ordering::Relaxed);
        (self.progress)(before.saturating_add(done), before.saturating_add(total));
    }

    /// The running part ended; the next one's steps follow it.
    fn next(&self) {
        let total = self.total.swap(0, Ordering::Relaxed);
        self.before.fetch_add(total, Ordering::Relaxed);
    }
}

/// Whether the FP16 export of `model` at `revision` is in place under `root` (its manifest is
/// written last, by the move into place), which every native Whisper model is served from.
#[must_use]
pub(crate) fn is_exported(root: &Path, model: &str, revision: &str) -> bool {
    native_dir(root, model, revision, WeightDtype::F16)
        .join("manifest.json")
        .is_file()
}

#[cfg(test)]
mod tests {
    use std::sync::{Mutex, PoisonError};

    use super::Sequence;

    #[test]
    fn the_second_export_s_steps_follow_the_first_s() {
        let seen = Mutex::new(Vec::new());
        let record = |done: u64, total: u64| {
            seen.lock()
                .unwrap_or_else(PoisonError::into_inner)
                .push((done, total));
        };
        let steps = Sequence::new(&record);
        steps.report(1, 3);
        steps.report(3, 3);
        steps.next();
        steps.report(0, 2);
        steps.report(2, 2);
        steps.next();
        let seen = seen.into_inner().unwrap_or_else(PoisonError::into_inner);
        assert_eq!(seen, [(1, 3), (3, 3), (3, 5), (5, 5)]);
    }
}
