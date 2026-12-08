//! [`TopK`]: the device top-k over a score matrix already on the GPU.

use std::sync::Arc;

use cudakit::DeviceTensor;
use cudakit::cudarc::driver::{CudaFunction, CudaSlice, LaunchConfig, PushKernelArg};

use super::{MAX_K, MAX_N, TopKResult, check_shape, cudakit, device_entries, within};
use crate::cuda::driver;
use crate::runtime::{OtKernels, OtRuntime};
use crate::{CudaDevice, DeviceBackend, Download, GpuError, PinnedPool, TransferSink};

/// Threads per block; must equal `THREADS` in the kernel crate.
const THREADS: u32 = 256;
/// Scores per chunk of `topk_chunks`; must equal `CHUNK` in the kernel crate.
const CHUNK: usize = 2048;
/// The largest grid y dimension, which carries the rows of `topk_chunks`.
const MAX_Q: usize = 65_535;
/// Bytes per result slot: a `u32` id and the `u32` bits of its score.
const PAIR_BYTES: usize = 8;

fn to_u32(what: &'static str, value: usize) -> Result<u32, GpuError> {
    u32::try_from(value).map_err(|_| GpuError::Limit {
        what,
        value,
        limit: u32::MAX as usize,
    })
}

/// What a [`TopK`] is sized for: at most `max_q` rows of at most `max_n` scores, `k` results
/// per row.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct TopKShape {
    /// The most rows one call selects over.
    pub max_q: usize,
    /// The most scores per row.
    pub max_n: usize,
    /// Results per row.
    pub k: usize,
}

impl TopKShape {
    /// Device bytes a [`TopK`] of this shape allocates: the chunk scratch and the result pairs.
    #[must_use]
    pub fn device_bytes(&self) -> u64 {
        let keys = self.max_q * self.max_n.div_ceil(CHUNK) * self.k;
        (keys * size_of::<u64>() + PAIR_BYTES * self.max_q * self.k) as u64
    }
}

/// Selects the `k` best of each score row on the device, sized once for at most
/// `max_q × max_n` scores.
///
/// [`TopK::new`] allocates the chunk scratch and the `[q, k]` result pairs on the device, so a
/// selection allocates nothing. The kernels run on the runtime's stream; the result comes back
/// with one copy of `8 · q · k` bytes through a block of the engine's download pool (L1-G2a's
/// [`PinnedPool`]), on the copy stream of the [`CudaDevice`], ordered after the kernels by an
/// event, and reported to the caller's [`TransferSink`] like every other engine copy. A score
/// matrix written on another stream must be ordered before [`TopK::launch`] by the caller.
pub struct TopK {
    runtime: Arc<OtRuntime>,
    device: Arc<CudaDevice>,
    results: Arc<PinnedPool<CudaDevice, Download>>,
    chunks_fn: CudaFunction,
    merge_fn: CudaFunction,
    partial: CudaSlice<u64>,
    /// `2 · max_q · k` `u32` words, allocated as the copy backend's byte buffer.
    pairs: CudaSlice<u8>,
    max_q: usize,
    max_n: usize,
    k: usize,
}

impl std::fmt::Debug for TopK {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("TopK")
            .field("max_q", &self.max_q)
            .field("max_n", &self.max_n)
            .field("k", &self.k)
            .finish_non_exhaustive()
    }
}

impl TopK {
    /// Loads the `topk` area and allocates for `shape`.
    ///
    /// `device` must be the runtime's card, and each block of `results` must hold
    /// `8 · max_q · k` bytes.
    ///
    /// # Errors
    ///
    /// [`GpuError::Limit`] when `k` is 0 or above [`MAX_K`], `max_q` above the grid limit
    /// (65 535), `max_n` above [`MAX_N`], or the pool's blocks are too small;
    /// [`GpuError::Cudakit`] when the area cannot load (for example a build without the
    /// `kernels-*` features) or `device` is another card; [`GpuError::Driver`] when an
    /// allocation fails.
    pub fn new(
        runtime: &Arc<OtRuntime>,
        device: &Arc<CudaDevice>,
        results: &Arc<PinnedPool<CudaDevice, Download>>,
        shape: TopKShape,
    ) -> Result<Self, GpuError> {
        let TopKShape { max_q, max_n, k } = shape;
        within("k", k, MAX_K, false)?;
        within("max_q", max_q, MAX_Q, false)?;
        within("max_n", max_n, MAX_N, false)?;
        let result_bytes = PAIR_BYTES * max_q * k;
        if results.block_bytes() < result_bytes {
            return Err(GpuError::Limit {
                what: "top-k result bytes per download block",
                value: result_bytes,
                limit: results.block_bytes(),
            });
        }
        let (ours, theirs) = (runtime.context().ordinal(), device.context().ordinal());
        if ours != theirs {
            return Err(GpuError::Cudakit {
                call: "TopK::new",
                message: format!("the runtime is on ordinal {ours}, the copy device on {theirs}"),
            });
        }
        let kernels = runtime
            .load_embedded(OtKernels::TopK)
            .map_err(cudakit("load_embedded(topk)"))?;
        let chunks_fn = kernels
            .function(device_entries::CHUNKS)
            .map_err(cudakit("function(topk_chunks)"))?;
        let merge_fn = kernels
            .function(device_entries::MERGE)
            .map_err(cudakit("function(topk_merge)"))?;
        let max_chunks = max_n.div_ceil(CHUNK);
        let partial = runtime
            .stream()
            .alloc_zeros::<u64>(max_q * max_chunks * k)
            .map_err(driver("cuMemAllocAsync"))?;
        let pairs = device.alloc(result_bytes)?;
        // `alloc` zeroes on the copy stream; the kernels run on the runtime's stream.
        device
            .stream()
            .synchronize()
            .map_err(driver("cuStreamSynchronize"))?;
        Ok(Self {
            runtime: Arc::clone(runtime),
            device: Arc::clone(device),
            results: Arc::clone(results),
            chunks_fn,
            merge_fn,
            partial,
            pairs,
            max_q,
            max_n,
            k,
        })
    }

    /// Results per row.
    pub fn k(&self) -> usize {
        self.k
    }

    /// Queues both kernels for `scores` (`[q, n]`) on the runtime's stream, without reading
    /// the result back; [`Self::select`] is `launch` plus the one copy. `n == 0` queues nothing.
    ///
    /// # Errors
    ///
    /// [`GpuError::Shape`] or [`GpuError::Limit`] for a matrix that does not fit;
    /// [`GpuError::Driver`] when a launch fails.
    pub fn launch(
        &mut self,
        scores: &DeviceTensor<f32>,
        q: usize,
        n: usize,
    ) -> Result<(), GpuError> {
        check_shape(scores.len(), q, n)?;
        within("q", q, self.max_q, true)?;
        within("n", n, self.max_n, true)?;
        if q == 0 || n == 0 {
            return Ok(());
        }
        let chunks = to_u32("chunks", n.div_ceil(CHUNK))?;
        let (n32, k32, q32) = (to_u32("n", n)?, to_u32("k", self.k)?, to_u32("q", q)?);
        let scores_len = scores.len() as u64;
        let partial_len = self.partial.len() as u64;
        let pairs_words = (self.pairs.len() / 4) as u64;
        let stream = self.runtime.stream();

        let mut first = stream.launch_builder(&self.chunks_fn);
        first
            .arg(scores.data())
            .arg(&scores_len)
            .arg(&n32)
            .arg(&chunks)
            .arg(&k32)
            .arg(&mut self.partial)
            .arg(&partial_len);
        let grid = LaunchConfig {
            grid_dim: (chunks, q32, 1),
            block_dim: (THREADS, 1, 1),
            shared_mem_bytes: 0,
        };
        // SAFETY: the arguments follow `topk_chunks(scores: &[f32], n, chunks, k,
        // partial: DisjointSlice<u64>)`, each slice as pointer then u64 length (cuda-oxide's
        // ABI); `scores` holds q·n values and `partial` at least q·chunks·k keys (sized for
        // max_q and max_n in `new`); the grid is (chunks, q) blocks of THREADS threads with
        // static shared memory only, as the kernel documents.
        unsafe { first.launch(grid) }.map_err(driver("cuLaunchKernel(topk_chunks)"))?;

        let mut second = stream.launch_builder(&self.merge_fn);
        second
            .arg(scores.data())
            .arg(&scores_len)
            .arg(&n32)
            .arg(&chunks)
            .arg(&k32)
            .arg(&self.partial)
            .arg(&partial_len)
            .arg(&mut self.pairs)
            .arg(&pairs_words);
        let rows = LaunchConfig {
            grid_dim: (q32, 1, 1),
            block_dim: (THREADS, 1, 1),
            shared_mem_bytes: 0,
        };
        // SAFETY: the arguments follow `topk_merge(scores, n, chunks, k, partial: &[u64],
        // out: DisjointSlice<u32>)` in cuda-oxide's ABI; `pairs` is a device allocation (256-byte
        // aligned) of 8·max_q·k bytes, passed with its length in u32 words, at least 2·q·k; the
        // kernel runs after `topk_chunks` on the same stream, so `partial` is complete.
        unsafe { second.launch(rows) }.map_err(driver("cuLaunchKernel(topk_merge)"))?;
        Ok(())
    }

    /// The `k` best of each row of `scores` (`[q, n]`): [`Self::launch`], then one
    /// device-to-host copy of `8 · q · k` bytes through a block of the download pool, reported
    /// to `sink`, and a wait for that copy.
    ///
    /// Waits for a free block when the pool has none (the pool's backpressure).
    ///
    /// # Errors
    ///
    /// As [`Self::launch`]; [`GpuError::Driver`] when ordering, the copy or the wait fails.
    pub async fn select(
        &mut self,
        scores: &DeviceTensor<f32>,
        q: usize,
        n: usize,
        sink: &dyn TransferSink,
    ) -> Result<TopKResult, GpuError> {
        self.launch(scores, q, n)?;
        let mut result = TopKResult::padding(q, self.k);
        if q == 0 || n == 0 {
            return Ok(result);
        }
        // The copy stream waits for the kernels: an explicit event, so the order does not
        // depend on cudarc's per-buffer event tracking across the two stream owners.
        let kernels_done = self
            .runtime
            .stream()
            .record_event(None)
            .map_err(driver("cuEventRecord"))?;
        self.device
            .stream()
            .wait(&kernels_done)
            .map_err(driver("cuStreamWaitEvent"))?;
        let bytes = PAIR_BYTES * q * self.k;
        let mut block = self.results.acquire().await?;
        block.download(&self.pairs, 0..bytes, sink)?;
        // `as_slice` waits for the download before handing out the bytes.
        for (slot, pair) in block.as_slice()?.chunks_exact(PAIR_BYTES).enumerate() {
            let word = |at: usize| {
                u32::from_ne_bytes([pair[at], pair[at + 1], pair[at + 2], pair[at + 3]])
            };
            result.ids[slot] = word(0);
            result.scores[slot] = f32::from_bits(word(4));
        }
        Ok(result)
    }
}
