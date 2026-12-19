//! Rewriting the FP32 safetensors checkpoint of the synthetic Whisper fixtures.

use std::path::Path;

use safetensors::{Dtype, SafeTensorError, View};

/// One stored FP32 tensor of a rewritten checkpoint.
#[derive(Debug)]
pub(crate) struct Owned {
    shape: Vec<usize>,
    bytes: Vec<u8>,
}

impl Owned {
    /// A tensor of `shape` holding `values`.
    #[must_use]
    pub(crate) fn new(shape: Vec<usize>, values: &[f32]) -> Self {
        Self {
            shape,
            bytes: values.iter().flat_map(|v| v.to_le_bytes()).collect(),
        }
    }
}

impl View for &Owned {
    fn dtype(&self) -> Dtype {
        Dtype::F32
    }

    fn shape(&self) -> &[usize] {
        &self.shape
    }

    fn data(&self) -> std::borrow::Cow<'_, [u8]> {
        std::borrow::Cow::Borrowed(&self.bytes)
    }

    fn data_len(&self) -> usize {
        self.bytes.len()
    }
}

/// Writes `tensors` (name, shape, values) to the safetensors file `path`.
///
/// # Errors
/// Whatever `safetensors` reports for the write.
pub fn write(
    tensors: impl IntoIterator<Item = (String, Vec<usize>, Vec<f32>)>,
    path: &Path,
) -> Result<(), SafeTensorError> {
    let owned: Vec<(String, Owned)> = tensors
        .into_iter()
        .map(|(name, shape, values)| (name, Owned::new(shape, &values)))
        .collect();
    let views: Vec<(String, &Owned)> = owned.iter().map(|(n, t)| (n.clone(), t)).collect();
    safetensors::serialize_to_file(views, None, path)
}

/// The mel bins of the wide front end of large-v3 and its distillations.
const WIDE_BINS: usize = 128;

/// `conv1` of the fixture widened from its 80 input channels to 128: the fixture's weights
/// first, then a fixed pattern. Returns `(shape, values)` unchanged for any other tensor.
///
/// # Panics
/// When `conv1`'s shape is not rank 3.
#[must_use]
pub fn widen_conv1(name: &str, shape: Vec<usize>, values: Vec<f32>) -> (Vec<usize>, Vec<f32>) {
    if !name.ends_with("encoder.conv1.weight") {
        return (shape, values);
    }
    let (out, inp, k) = (shape[0], shape[1], shape[2]);
    let mut wide = vec![0.0_f32; out * WIDE_BINS * k];
    for o in 0..out {
        for c in 0..WIDE_BINS {
            for t in 0..k {
                wide[(o * WIDE_BINS + c) * k + t] = if c < inp {
                    values[(o * inp + c) * k + t]
                } else {
                    let i = u16::try_from((o * 131 + c * 7 + t) % 97).unwrap_or(0);
                    (f32::from(i) - 48.0) / 480.0
                };
            }
        }
    }
    (vec![out, WIDE_BINS, k], wide)
}
