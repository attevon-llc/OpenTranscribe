//! FP32 host references of the `nn` kernels (every kernel lands with a host
//! reference, a parity test and a caller).
//!
//! Arithmetic is `f64`, rounded to `f32` where the PyTorch FP32 module stores a tensor, then to
//! FP16 where the kernel stores FP16 (`ot_whisper::reference::enc::round_f16`). The primitives
//! (`dot`, `softmax_inplace`, `layer_norm_eps`) are `ot_whisper::reference::ops`'; per-element
//! error scales of the accumulating kernels are in [`scale`]. Layouts are the device's:
//! row-major, channel-last activations `[rows][width]`. `tests/kernel_refs` checks each against
//! PyTorch CPU (`scripts/bench/encoder_oracle/kernel_refs.py`).

pub mod attn;
pub mod conv;
pub mod deberta;
pub mod embed;
pub mod head;
pub mod lstm;
pub mod lstm_head;
pub mod pool;
pub mod relbias;
pub mod scale;
pub mod span;
