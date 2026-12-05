//! [`TopK`]: the device top-k over a score matrix already on the GPU.

use std::sync::Arc;

use cudakit::DeviceTensor;
use cudakit::cudarc::driver::{
    CudaFunction, CudaSlice, LaunchConfig, PinnedHostSlice, PushKernelArg,
};

use super::{MAX_K, MAX_N, TopKResult, check_shape, cudakit, device_entries, within};
use crate::GpuError;
use crate::cuda::driver;
use crate::runtime::{OtKernels, OtRuntime};

/// Threads per block; must equal `THREADS` in the kernel crate.
const THREADS: u32 = 256;
/// Scores per chunk of `topk_chunks`; must equal `CHUNK` in the kernel crate.
const CHUNK: usize = 2048;
/// The largest grid y dimension, which carries the rows of `topk_chunks`.
const MAX_Q: usize = 65_535;

fn to_u32(what: &'static str, value: usize) -> Result<u32, GpuError> {
    u32::try_from(value).map_err(|_| GpuError::Limit {
        what,
        value,
        limit: u32::MAX as usize,
    })
}

/// Selects the `k` best of each score row on the device, sized once for at most
/// `max_q × max_n` scores.
///
/// Everything is allocated in [`TopK::new`]: the chunk scratch, the `[q, k]` result pairs on the
/// device, and a pinned (not write-combined: it is read back) host block, so a selection
/// allocates nothing and copies `8 · q · k` bytes once. Launches go on the runtime's stream;
/// a score matrix written on another stream must be ordered before [`TopK::select`] by the
/// caller (an event wait). When L1-G2a's pinned pool lands, the result block comes from its
/// download pool so the copy is metered with every other transfer.
pub struct TopK {
    runtime: Arc<OtRuntime>,
    chunks_fn: CudaFunction,
    merge_fn: CudaFunction,
    partial: CudaSlice<u64>,
    pairs: CudaSlice<u32>,
    host: PinnedHostSlice<u32>,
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
    /// Loads the `topk` area and allocates for `max_q` rows of at most `max_n` scores.
    ///
    /// # Errors
    ///
    /// [`GpuError::Limit`] when `k` is 0 or above [`MAX_K`], `max_q` above the grid limit
    /// (65 535) or `max_n` above [`MAX_N`]; [`GpuError::Cudakit`] when the area cannot load (for
    /// example a build without the `kernels-*` features); [`GpuError::Driver`] when an
    /// allocation fails.
    pub fn new(
        runtime: &Arc<OtRuntime>,
        max_q: usize,
        max_n: usize,
        k: usize,
    ) -> Result<Self, GpuError> {
        within("k", k, MAX_K, false)?;
        within("max_q", max_q, MAX_Q, false)?;
        within("max_n", max_n, MAX_N, false)?;
        let kernels = runtime
            .load_embedded(OtKernels::TopK)
            .map_err(cudakit("load_embedded(topk)"))?;
        let chunks_fn = kernels
            .function(device_entries::CHUNKS)
            .map_err(cudakit("function(topk_chunks)"))?;
        let merge_fn = kernels
            .function(device_entries::MERGE)
            .map_err(cudakit("function(topk_merge)"))?;
        let stream = runtime.stream();
        let max_chunks = max_n.div_ceil(CHUNK).max(1);
        let partial = stream
            .alloc_zeros::<u64>(max_q.max(1) * max_chunks * k)
            .map_err(driver("cuMemAllocAsync"))?;
        let pairs = stream
            .alloc_zeros::<u32>(2 * max_q.max(1) * k)
            .map_err(driver("cuMemAllocAsync"))?;
        // SAFETY: the block is plain (not write-combined) pinned memory of `u32`s; it is
        // zero-filled below before anything reads it.
        let mut host = unsafe {
            runtime
                .context()
                .alloc_pinned_with_flags::<u32>(2 * max_q.max(1) * k, 0)
        }
        .map_err(driver("cuMemHostAlloc"))?;
        host.as_mut_slice()
            .map_err(driver("cuEventSynchronize"))?
            .fill(0);
        Ok(Self {
            runtime: Arc::clone(runtime),
            chunks_fn,
            merge_fn,
            partial,
            pairs,
            host,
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
        let pairs_len = self.pairs.len() as u64;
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
            .arg(&pairs_len);
        let rows = LaunchConfig {
            grid_dim: (q32, 1, 1),
            block_dim: (THREADS, 1, 1),
            shared_mem_bytes: 0,
        };
        // SAFETY: the arguments follow `topk_merge(scores, n, chunks, k, partial: &[u64],
        // out: DisjointSlice<u32>)` in cuda-oxide's ABI; `pairs` holds at least 2·q·k words;
        // the kernel runs after `topk_chunks` on the same stream, so `partial` is complete.
        unsafe { second.launch(rows) }.map_err(driver("cuLaunchKernel(topk_merge)"))?;
        Ok(())
    }

    /// The `k` best of each row of `scores` (`[q, n]`): [`Self::launch`], one device-to-host
    /// copy of `8 · q · k` bytes into the pinned block, and a wait for that copy.
    ///
    /// # Errors
    ///
    /// As [`Self::launch`]; [`GpuError::Driver`] when the copy or the wait fails.
    pub fn select(
        &mut self,
        scores: &DeviceTensor<f32>,
        q: usize,
        n: usize,
    ) -> Result<TopKResult, GpuError> {
        self.launch(scores, q, n)?;
        let mut result = TopKResult::padding(q, self.k);
        if q == 0 || n == 0 {
            return Ok(result);
        }
        let words = 2 * q * self.k;
        let stream = self.runtime.stream();
        stream
            .memcpy_dtoh(&self.pairs.slice(..words), &mut self.host)
            .map_err(driver("cuMemcpyDtoHAsync"))?;
        // `as_slice` waits for the copy's event before handing out the memory.
        let host = self.host.as_slice().map_err(driver("cuEventSynchronize"))?;
        for (slot, pair) in host[..words].chunks_exact(2).enumerate() {
            result.ids[slot] = pair[0];
            result.scores[slot] = f32::from_bits(pair[1]);
        }
        Ok(result)
    }
}
