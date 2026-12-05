//! Memory-mapped safetensors files, read without copying the file.
//!
//! The pattern is the one the `safetensors` crate documents for `SafeTensors::deserialize` and
//! scriptrs uses in `src/native/weights.rs`: map the file read-only, parse the header once, and
//! hand out borrowed tensor views. A real checkpoint is 1.6 to 3.1 GB, so reading it into a heap
//! buffer would double the host memory of a load. This is the only `unsafe` outside the kernel
//! launchers and graph captures (plan section 5.0, rule 7), and it is one call.

use std::fs::File;
use std::path::{Path, PathBuf};

use memmap2::Mmap;
use safetensors::tensor::TensorView;
use safetensors::{Dtype, SafeTensors};
use thiserror::Error;

/// A safetensors file that cannot be opened or parsed, or a tensor that is not in it.
#[derive(Debug, Error)]
pub enum StError {
    /// The file could not be opened or mapped.
    #[error("{path}: {source}")]
    Io {
        /// The file.
        path: PathBuf,
        /// The cause.
        source: std::io::Error,
    },
    /// The header or the data offsets are malformed.
    #[error("{path}: {source}")]
    Format {
        /// The file.
        path: PathBuf,
        /// The cause.
        source: safetensors::SafeTensorError,
    },
    /// A tensor is absent or not of a type the caller reads.
    #[error("{path}: tensor `{name}`: {reason}")]
    Tensor {
        /// The file.
        path: PathBuf,
        /// The tensor.
        name: String,
        /// What is wrong.
        reason: String,
    },
}

/// A read-only mapped safetensors file whose header has been validated.
pub struct MappedSafetensors {
    path: PathBuf,
    mmap: Mmap,
}

impl std::fmt::Debug for MappedSafetensors {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("MappedSafetensors")
            .field("path", &self.path)
            .field("bytes", &self.mmap.len())
            .finish()
    }
}

impl MappedSafetensors {
    /// Maps `path` and validates its header and offsets.
    ///
    /// # Errors
    ///
    /// [`StError::Io`] when the file cannot be opened or mapped, [`StError::Format`] when it is
    /// not a well-formed safetensors file.
    pub fn open(path: &Path) -> Result<Self, StError> {
        let io = |source| StError::Io {
            path: path.to_path_buf(),
            source,
        };
        let file = File::open(path).map_err(io)?;
        let mmap = map_read_only(&file).map_err(io)?;
        SafeTensors::deserialize(&mmap).map_err(|source| StError::Format {
            path: path.to_path_buf(),
            source,
        })?;
        Ok(Self {
            path: path.to_path_buf(),
            mmap,
        })
    }

    /// The parsed file; cheap, the header is parsed again from the mapping.
    ///
    /// # Errors
    ///
    /// [`StError::Format`]; it cannot happen after [`Self::open`] succeeded on an unchanged file.
    pub fn tensors(&self) -> Result<SafeTensors<'_>, StError> {
        SafeTensors::deserialize(&self.mmap).map_err(|source| StError::Format {
            path: self.path.clone(),
            source,
        })
    }

    /// One entry of the header's `__metadata__` map.
    ///
    /// # Errors
    ///
    /// [`StError::Format`]; it cannot happen after [`Self::open`] succeeded on an unchanged file.
    pub fn metadata(&self, key: &str) -> Result<Option<String>, StError> {
        let (_, metadata) =
            SafeTensors::read_metadata(&self.mmap).map_err(|source| StError::Format {
                path: self.path.clone(),
                source,
            })?;
        Ok(metadata
            .metadata()
            .as_ref()
            .and_then(|m| m.get(key).cloned()))
    }

    /// The file's path.
    #[must_use]
    pub fn path(&self) -> &Path {
        &self.path
    }

    /// One tensor converted to `f32`, from F32, F16 or BF16 storage (exact for all three).
    ///
    /// # Errors
    ///
    /// [`StError::Tensor`] when the tensor is absent or of another type.
    pub fn f32(&self, name: &str) -> Result<(Vec<usize>, Vec<f32>), StError> {
        let parsed = self.tensors()?;
        let view = parsed
            .tensor(name)
            .map_err(|e| self.tensor_error(name, e))?;
        let values = view_to_f32(&view).ok_or_else(|| StError::Tensor {
            path: self.path.clone(),
            name: name.to_string(),
            reason: format!("{:?} is not F32, F16 or BF16", view.dtype()),
        })?;
        Ok((view.shape().to_vec(), values))
    }

    fn tensor_error(&self, name: &str, error: impl std::fmt::Display) -> StError {
        StError::Tensor {
            path: self.path.clone(),
            name: name.to_string(),
            reason: error.to_string(),
        }
    }
}

/// A float tensor view as `f32`, or `None` for a non-float type.
#[must_use]
pub fn view_to_f32(view: &TensorView<'_>) -> Option<Vec<f32>> {
    let data = view.data();
    let values = match view.dtype() {
        Dtype::F32 => data
            .chunks_exact(4)
            .map(|b| f32::from_le_bytes([b[0], b[1], b[2], b[3]]))
            .collect(),
        Dtype::F16 => data
            .chunks_exact(2)
            .map(|b| half::f16::from_le_bytes([b[0], b[1]]).to_f32())
            .collect(),
        Dtype::BF16 => data
            .chunks_exact(2)
            .map(|b| half::bf16::from_le_bytes([b[0], b[1]]).to_f32())
            .collect(),
        _ => return None,
    };
    Some(values)
}

#[expect(
    unsafe_code,
    reason = "memmap2 maps files only through an unsafe constructor"
)]
fn map_read_only(file: &File) -> std::io::Result<Mmap> {
    // SAFETY: the mapping is read-only and private to this process. Model files are written once
    // by the exporter and then only read; a file truncated or rewritten while it is mapped is
    // outside the supported use, as for every memory-mapped weight loader (memmap2's `Mmap::map`
    // contract; scriptrs `src/native/weights.rs` states the same).
    unsafe { Mmap::map(file) }
}
