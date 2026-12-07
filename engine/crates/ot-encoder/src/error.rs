//! The error of a forward pass.

use thiserror::Error;

use crate::weights::WeightsError;

/// A batch the model cannot take, or weights it cannot read.
#[derive(Debug, Error)]
pub enum EncoderError {
    /// A batch whose buffers disagree with its row count or sequence length.
    #[error("batch shape: {0}")]
    Shape(String),
    /// A token id outside the vocabulary.
    #[error("row {row}: token {id} is outside the vocabulary of {vocab}")]
    Token {
        /// The row.
        row: usize,
        /// The id.
        id: u32,
        /// The vocabulary size.
        vocab: usize,
    },
    /// A token type id outside the type table, or types given to a family without them.
    #[error("token types: {0}")]
    TokenType(String),
    /// A row longer than the model takes.
    #[error("row of {len} tokens exceeds the model's {max}")]
    TooLong {
        /// The row's length.
        len: usize,
        /// The manifest's `max_seq_length`.
        max: usize,
    },
    /// A model the backend cannot run (the device kernels' limits).
    #[error("unsupported: {0}")]
    Unsupported(String),
    /// The device refused a call, a kernel area is not built for it, or the driver failed.
    #[error("device: {0}")]
    Device(String),
    /// The CPU backend refused an operation or its thread pool did not start.
    #[error("cpu: {0}")]
    Cpu(#[from] ot_cpu::CpuError),
    /// Weights that cannot be read.
    #[error(transparent)]
    Weights(#[from] WeightsError),
}

impl EncoderError {
    /// Whether the device ran out of memory: a caller that holds a lease may free memory and try
    /// once more, where any other device error is a fault.
    #[must_use]
    pub fn is_out_of_memory(&self) -> bool {
        matches!(self, Self::Device(m) if out_of_memory(m))
    }
}

/// Whether a device error's text is an allocation the device refused: the driver's
/// `CUDA_ERROR_OUT_OF_MEMORY` as cudarc prints it, or an allocator's "out of memory".
#[must_use]
pub fn out_of_memory(message: &str) -> bool {
    let m = message.to_ascii_lowercase();
    m.contains("out_of_memory") || m.contains("out of memory")
}

impl From<cudakit::Error> for EncoderError {
    fn from(e: cudakit::Error) -> Self {
        Self::Device(e.to_string())
    }
}

impl From<cudakit::cudarc::driver::DriverError> for EncoderError {
    fn from(e: cudakit::cudarc::driver::DriverError) -> Self {
        Self::Device(e.to_string())
    }
}
