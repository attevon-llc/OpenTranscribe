//! `ot-engine models convert`: the files a set makes at provisioning from the ones it pulled.
//!
//! Policy: download what upstream publishes, and convert locally only where the runtime cannot read
//! it. GLiNER-PII is published as a PyTorch pickle (`pytorch_model.bin`) and the native runtime
//! reads safetensors, so its manifest entry lists `[[sets.gliner-pii.converted]]`. For each such
//! file:
//!
//! 1. every source is re-hashed against its pin, and a pickle is only ever opened when it is
//!    byte for byte the file the manifest pins;
//! 2. an output already on disk with the pinned size and hash is kept;
//! 3. otherwise the conversion writes `<name>.partial`, whose size and sha256 must equal the
//!    pins before it is renamed into place, so a different library version can never leave a
//!    file the engine would serve.
//!
//! The pickle is read by candle's `pickle` module
//! (<https://docs.rs/candle-core/0.11.1/candle_core/pickle/index.html>), not by CPython and not
//! by code of ours. Its reader is a data-only interpreter of the opcodes `torch.save` writes:
//! `GLOBAL` becomes a pair of strings, `REDUCE` becomes an inert node (only `collections.
//! OrderedDict` is given meaning), tensor storages are read out of the zip by name. Nothing is
//! imported, called or evaluated, so a pickle cannot run code; the pin on the source is what
//! also bounds what it can ask for.
//!
//! A NeMo streaming checkpoint (`.nemo`, a tar) becomes scriptrs' native `model.safetensors`
//! and `vocab.txt` ([`super::nemo`]); its pickle is read by the same candle reader.
//!
//! A `zip-member` file is the member of the same path inside the one pinned zip it is made from
//! (the Punkt models, which NLTK publishes only as `punkt_tab.zip`), read with the `zip` crate
//! (<https://docs.rs/zip/9.9.0/zip/read/struct.ZipArchive.html>) and copied out unchanged; its
//! own size and sha256 are pinned like any other converted file's.
//!
//! The output is `safetensors::serialize_to_file` with the `format = pt` metadata PyTorch's
//! `safetensors.torch.save_file` writes, over the same crate's header layout (tensors ordered by
//! dtype, then name), so the bytes equal what `convert_for_mirror.pickle_to_safetensors` wrote
//! for the project mirror (format spec: <https://github.com/huggingface/safetensors#format>).

use std::collections::HashMap;
use std::io::Read;
use std::path::Path;

use candle_core::pickle;

use super::ModelsError;
use super::manifest::{ConvertedFile, Manifest, ModelSet, PICKLE_TO_SAFETENSORS, ZIP_MEMBER};
use super::nemo::{self, STREAMING_VOCAB, STREAMING_WEIGHTS, TDT_VOCAB, TDT_WEIGHTS};
use super::provision::{file_digest, file_matches};

/// What a conversion did for one output.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Converted {
    /// The output's name in the set directory.
    pub name: String,
    /// True when the output was already there with the pinned bytes.
    pub already: bool,
}

fn failed(what: impl std::fmt::Display) -> ModelsError {
    ModelsError::Convert(what.to_string())
}

/// Makes every converted file of `set_name` under `root` and returns what was done, in manifest
/// order.
///
/// # Errors
///
/// [`ModelsError::Missing`] or [`ModelsError::Mismatch`] for a source that is absent or is not
/// its pin (nothing is read from it); [`ModelsError::Convert`] when the conversion fails or its
/// output is not the pinned bytes (the partial file is removed); an I/O error.
pub fn convert_set(
    root: &Path,
    manifest: &Manifest,
    set_name: &str,
) -> Result<Vec<Converted>, ModelsError> {
    let set = manifest.set(set_name)?;
    let dir = set.path_under(root);
    let mut done = Vec::with_capacity(set.converted.len());
    for entry in &set.converted {
        check_sources(&dir, set, set_name, entry)?;
        let target = dir.join(&entry.name);
        if file_matches(&target, entry.size, &entry.sha256) {
            done.push(Converted {
                name: entry.name.clone(),
                already: true,
            });
            continue;
        }
        let partial = dir.join(format!("{}.partial", entry.name));
        if let Some(parent) = partial.parent() {
            std::fs::create_dir_all(parent)
                .map_err(|e| ModelsError::io(format!("creating {}", parent.display()), e))?;
        }
        let _ = std::fs::remove_file(&partial);
        if let Err(e) = write_pinned(&dir, set, entry, &partial) {
            let _ = std::fs::remove_file(&partial);
            return Err(e);
        }
        std::fs::rename(&partial, &target)
            .map_err(|e| ModelsError::io(format!("moving {} into place", target.display()), e))?;
        done.push(Converted {
            name: entry.name.clone(),
            already: false,
        });
    }
    Ok(done)
}

/// Re-hashes every source of `entry` against the set's pin for it.
fn check_sources(
    dir: &Path,
    set: &ModelSet,
    set_name: &str,
    entry: &ConvertedFile,
) -> Result<(), ModelsError> {
    for source in &entry.from {
        let pin = set
            .files
            .iter()
            .find(|f| &f.name == source)
            .ok_or_else(|| {
                failed(format!(
                    "{}: `{source}` is not a file of the set",
                    entry.name
                ))
            })?;
        let path = dir.join(source);
        let (size, sha) = file_digest(&path).map_err(|e| {
            if e.kind() == std::io::ErrorKind::NotFound {
                ModelsError::Missing {
                    path: path.clone(),
                    set: set_name.to_owned(),
                }
            } else {
                ModelsError::io(format!("reading {}", path.display()), e)
            }
        })?;
        if size != pin.size || sha != pin.sha256 {
            return Err(ModelsError::Mismatch {
                file: source.clone(),
                what: format!(
                    "is {size} bytes with sha256 {sha}; the manifest pins {} bytes and {}, so it \
                     is not opened",
                    pin.size, pin.sha256
                ),
            });
        }
    }
    Ok(())
}

/// Writes `entry` to `partial` and checks it is the pinned size and hash.
fn write_pinned(
    dir: &Path,
    set: &ModelSet,
    entry: &ConvertedFile,
    partial: &Path,
) -> Result<(), ModelsError> {
    // The pinned hash of a source names the NeMo checkpoint (check_sources compared the file).
    let pinned = |source: &str| {
        set.files
            .iter()
            .find(|f| f.name == source)
            .map_or("", |f| f.sha256.as_str())
    };
    match (entry.kind.as_str(), entry.from.as_slice()) {
        (PICKLE_TO_SAFETENSORS, [source]) => pickle_to_safetensors(&dir.join(source), partial)?,
        (ZIP_MEMBER, [source]) => zip_member(&dir.join(source), entry, partial)?,
        (STREAMING_WEIGHTS, [source]) => {
            nemo::streaming_weights(&dir.join(source), pinned(source), partial)?;
        }
        (STREAMING_VOCAB, [source]) => {
            nemo::streaming_vocab(&dir.join(source), pinned(source), partial)?;
        }
        (TDT_WEIGHTS, [source]) => {
            nemo::tdt_weights(&dir.join(source), pinned(source), partial)?;
        }
        (TDT_VOCAB, [source]) => {
            nemo::tdt_vocab(&dir.join(source), pinned(source), partial)?;
        }
        (
            kind @ (PICKLE_TO_SAFETENSORS
            | ZIP_MEMBER
            | STREAMING_WEIGHTS
            | STREAMING_VOCAB
            | TDT_WEIGHTS
            | TDT_VOCAB),
            _,
        ) => {
            return Err(failed(format!(
                "{}: `{kind}` converts exactly one file",
                entry.name
            )));
        }
        (kind, _) => {
            return Err(failed(format!(
                "{}: unknown conversion kind `{kind}`",
                entry.name
            )));
        }
    }
    let (size, sha) = file_digest(partial)
        .map_err(|e| ModelsError::io(format!("reading {}", partial.display()), e))?;
    if size != entry.size || sha != entry.sha256 {
        return Err(failed(format!(
            "{}: the conversion wrote {size} bytes with sha256 {sha}, the manifest pins {} bytes \
             and {}; nothing was moved into place",
            entry.name, entry.size, entry.sha256
        )));
    }
    Ok(())
}

/// The member `entry.name` of the zip `source`, written to `target` as stored, reading at most one
/// byte more than the pin so a member larger than it is never written out whole.
///
/// # Errors
///
/// [`ModelsError::Convert`] when the zip cannot be read or has no such member; an I/O error.
fn zip_member(source: &Path, entry: &ConvertedFile, target: &Path) -> Result<(), ModelsError> {
    let file = std::fs::File::open(source)
        .map_err(|e| ModelsError::io(format!("opening {}", source.display()), e))?;
    let mut archive = zip::ZipArchive::new(file)
        .map_err(|e| failed(format!("reading {}: {e}", source.display())))?;
    let member = archive.by_name(&entry.name).map_err(|e| {
        failed(format!(
            "{}: no member `{}`: {e}",
            source.display(),
            entry.name
        ))
    })?;
    if !member.is_file() {
        return Err(failed(format!(
            "{}: `{}` is not a file",
            source.display(),
            entry.name
        )));
    }
    let mut out = std::fs::File::create(target)
        .map_err(|e| ModelsError::io(format!("creating {}", target.display()), e))?;
    std::io::copy(&mut member.take(entry.size.saturating_add(1)), &mut out)
        .map_err(|e| ModelsError::io(format!("writing {}", target.display()), e))?;
    out.sync_all()
        .map_err(|e| ModelsError::io(format!("flushing {}", target.display()), e))?;
    Ok(())
}

/// A PyTorch pickle checkpoint of tensors written as safetensors.
///
/// # Errors
///
/// [`ModelsError::Convert`] when the file is not a flat state dict of tensors candle can read or
/// the safetensors cannot be written; an I/O error.
pub(crate) fn pickle_to_safetensors(source: &Path, target: &Path) -> Result<(), ModelsError> {
    let tensors = pickle::read_all(source)
        .map_err(|e| failed(format!("reading {}: {e}", source.display())))?;
    if tensors.is_empty() {
        return Err(failed(format!(
            "{}: no tensors in the pickle",
            source.display()
        )));
    }
    let metadata = HashMap::from([("format".to_owned(), "pt".to_owned())]);
    safetensors::serialize_to_file(tensors, Some(metadata), target)
        .map_err(|e| failed(format!("writing {}: {e}", target.display())))?;
    // `serialize_to_file` creates the file 0600; the pulled files of the set are 0666 under the
    // process umask, and the serving container runs as another account of the same group.
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(target, std::fs::Permissions::from_mode(0o644))
            .map_err(|e| ModelsError::io(format!("setting the mode of {}", target.display()), e))?;
    }
    Ok(())
}
