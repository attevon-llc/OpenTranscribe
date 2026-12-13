//! A pass shape recorded once as a CUDA graph (cudakit guide section 6), as the text passes are
//! (`crate::device::exec`).
//!
//! The first run of a [`PassKey`] is eager: it plans every product (cuBLASLt plans are made on
//! the host, and tuning is off, so a plan could also be met inside a capture) and its result is
//! the one used. The same operations are then captured, and later runs of the shape upload the
//! waves and the length buffers and replay. Nothing the pass reads from the host is captured:
//! the uploads are outside it, and the pass's output is downloaded after it.

use cudakit::cudarc::driver::CudaSlice;

use super::plan::{Packed, PassKey};
use super::{DeviceWav2vec2, State, device};
use crate::error::EncoderError;

impl DeviceWav2vec2 {
    /// Uploads `packed` and runs the pass of `key` over it: the captured graph when there is one,
    /// else eagerly followed by the capture.
    pub(super) fn execute(
        &self,
        st: &mut State,
        key: PassKey,
        packed: &Packed,
    ) -> Result<(), EncoderError> {
        let stream = self.runtime.gpu().stream();
        let s = &mut st.scratch;
        stream
            .memcpy_htod(&packed.wave, &mut s.wave.slice_mut(..packed.wave.len()))
            .map_err(device)?;
        upload_lens(self, &packed.conv_frames, &mut s.conv_lens)?;
        upload_lens(self, &packed.frames, &mut s.lens)?;
        // The scratch never moves, so every graph of a shape is valid for the model's life.
        if let Some(graph) = st.graphs.get(key, 0) {
            return graph.launch().map_err(device);
        }
        self.pass(&mut st.scratch, key)?;
        // SAFETY: every buffer the pass touches is allocated before the capture and stays at its
        // address while a graph can be launched: the scratch is a field of `State`, which this
        // model declares before the weights, plans, kernels and runtime, so the graphs (also in
        // `State`, declared before the scratch) drop first, then the scratch, then what they
        // reference. The weights are never reallocated. Every buffer is used on the runtime's one
        // stream only, the `State` lock is held through the capture and every replay, and `pass`
        // returns errors rather than panicking.
        let graph = unsafe {
            self.runtime
                .gpu()
                .capture_nonempty(|| self.pass(&mut st.scratch, key))
        }?;
        st.graphs.insert(key, 0, graph);
        Ok(())
    }
}

/// `lens` (one value per clip of the pass) into the device buffer `to`.
fn upload_lens(
    model: &DeviceWav2vec2,
    lens: &[u32],
    to: &mut CudaSlice<u32>,
) -> Result<(), EncoderError> {
    model
        .runtime
        .gpu()
        .stream()
        .memcpy_htod(lens, &mut to.slice_mut(..lens.len()))
        .map_err(device)
}
