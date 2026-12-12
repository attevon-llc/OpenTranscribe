//! The engine's CPU compute layer (`ot-cpu`, part of v0.8.0's full Rust pipeline).
//!
//! The lite image and every host without a card run the models on native Rust CPU code,
//! with no C++ ML runtime, on one maintained GEMM kernel.
//!
//! - [`gemm`]: single-threaded `f32` products over strided views (`matrixmultiply`'s sgemm
//!   through ndarray), the building block of every linear layer, attention head and convolution.
//! - [`Compute`]: the bounded thread pool sized by the `[cpu]` budget, the linear layer split by
//!   rows across it, and the row-wise helpers the models' other operations use.
//!
//! - [`PackedWeight`]: a linear layer's weight packed once at load (`rten-gemm`), for the
//!   decode products, which read a large weight for a few rows: the same bits as the unpacked
//!   [`Compute::linear`].
//!
//! - [`Compute::produce_in_order`]: items made on the pool, used in order on the calling thread
//!   (a recurrence fed by a parallel encoder).
//! - [`Compute::run`]: a closure run on one of the pool's threads, at their priority, while the
//!   caller waits; [`thread_cpu_time`]: the CPU time the calling thread has used.
//!
//! The crate knows no model. `ot-encoder` builds the encoders on it, and the CPU Whisper path
//! uses the same products.

#![forbid(unsafe_code)]

mod compute;
mod error;
pub mod gemm;
mod ordered;
mod packed;
mod thread_time;

pub use compute::{Compute, INLINE_MACS};
pub use error::CpuError;
pub use packed::PackedWeight;
pub use thread_time::thread_cpu_time;
