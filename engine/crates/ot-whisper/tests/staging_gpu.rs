//! A page-locked staging buffer dropped while a copy into it is still queued: the drop must wait
//! for the copy before the memory is freed (`ot_whisper::cuda::staging`, `impl Drop for
//! Staging`). cudarc 0.19.10 records no event of the buffer's own for a copy through a plain
//! slice, so without that wait `cuMemFreeHost` runs under the DMA.
//!
//! Pending GPU smoke: `#[ignore]`d, and refused on a card the host forbids
//! (`OT_FORBIDDEN_GPUS`, `ot_engine_core::gpu_guard`). Run it under compute-sanitizer, which must
//! report no error:
//!
//!   CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 compute-sanitizer --tool memcheck \
//!     cargo test -p ot-whisper --test staging_gpu -- --ignored --nocapture

use cudakit::cudarc::driver::CudaContext;
use ot_whisper::cuda::staging::{Staging, Way};

/// Values of one copy: 256 MiB of f32.
const VALUES: usize = 64 << 20;
/// Copies queued before the drop, so the last is still running when the buffer is dropped.
const COPIES: usize = 8;

#[test]
#[ignore = "needs a CUDA card: pending GPU smoke (run under compute-sanitizer)"]
fn a_staging_buffer_dropped_with_a_copy_queued_waits_for_it() {
    if let Err(refused) = ot_engine_core::gpu_guard::check_visible_from_env() {
        panic!("{refused}");
    }
    let context = CudaContext::new(0).unwrap();
    let stream = context.new_stream().unwrap();
    let device = stream.alloc_zeros::<f32>(VALUES).unwrap();
    let mut staging = Staging::<f32>::new(&stream, VALUES, Way::Download).unwrap();
    for _ in 0..COPIES {
        staging.download(&stream, &device.as_view()).unwrap();
    }
    let queued = stream.record_event(None).unwrap();
    drop(staging);
    assert!(
        queued.is_complete(),
        "the drop returned before the copies into the buffer finished"
    );
    stream.synchronize().unwrap();
}
