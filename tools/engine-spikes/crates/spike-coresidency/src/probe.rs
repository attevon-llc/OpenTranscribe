//! What can be observed about the CUDA context from safe code.
//!
//! cudakit re-exports cudarc, whose `CudaContext::new` retains the device's primary context and
//! whose `cu_ctx()` returns that context's handle. Two independent opens returning the same handle
//! shows the primary context is shared in this process; the engines' own contexts are not
//! reachable from outside, so the nsys query printed with the result checks them on the timeline.

use cudakit::cudarc::driver::{CudaContext, result::stream::get_priority_range};
use serde::Serialize;
use spike_common::{Result, SpikeError};

/// Observations from two independent opens of the target card.
#[derive(Debug, Serialize)]
pub struct ContextProbe {
    /// Handle of the first open's context.
    pub first_context: String,
    /// Handle of the second open's context.
    pub second_context: String,
    /// Whether the two handles are equal: the primary context is shared.
    pub shared_primary_context: bool,
    /// `(least, greatest)` stream priority of the device; numerically smaller is higher priority.
    /// `(0, 0)` means priorities are unsupported.
    pub stream_priority_range: (i32, i32),
}

/// Open the target card (ordinal 0 under `CUDA_VISIBLE_DEVICES`) twice and compare the contexts.
///
/// # Errors
///
/// Returns [`SpikeError::Engine`] when the driver or card is unavailable.
pub fn probe_context() -> Result<ContextProbe> {
    let open = || CudaContext::new(0).map_err(|e| SpikeError::engine("open CUDA context", e));
    let first = open()?;
    let second = open()?;
    let range = get_priority_range().map_err(|e| SpikeError::engine("stream priority range", e))?;
    let (a, b) = (first.cu_ctx(), second.cu_ctx());
    Ok(ContextProbe {
        first_context: format!("{a:p}"),
        second_context: format!("{b:p}"),
        shared_primary_context: a == b,
        stream_priority_range: range,
    })
}
