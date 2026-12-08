//! A device-resident search index: rows of unit vectors in half precision on the card, and the
//! `k` best rows of each query, `Q · Pᵀ` by cuBLASLt then the engine's top-k kernels.
//!
//! The live voiceprint matcher uses it above `[live.voiceprint] device_index_above_profiles`
//! (prior-art plan §2.6, G-1) as a candidate generator; the host re-scores the candidates in f32,
//! so precision here decides which rows are looked at, never the score a session sees.
//!
//! - The matrix is `capacity × dim` FP16 (`u16` bit patterns, cudakit's `Operands::F16`), the
//!   product accumulates in FP32 and writes FP32 scores (`Output::F32`): cudakit's `Matmul`
//!   on cuBLASLt, one plan (a fixed algorithm, so fixed numerics) per query bucket
//!   (<https://docs.rs/cudakit/0.3.0/cudakit/struct.Matmul.html>,
//!   <https://docs.nvidia.com/cuda/cublas/#cublasltmatmul>).
//! - A row that is not a live vector is written as NaN: its scores are NaN and the top-k contract
//!   never selects a NaN ([`crate::topk`]). Unused capacity is NaN from the start.
//! - Queries are padded to a fixed bucket of rows ([`Q_BUCKETS`]), so a handful of plans and
//!   score matrices serve every call; padding queries are zero and their results are dropped.
//! - Everything runs on the runtime's stream, in order: a row written before a lookup is seen
//!   by it. The memory is leased from the VRAM governor as [`LeaseKind::Index`] for the life of
//!   the index.
//!
//! [`LeaseKind::Index`]: crate::LeaseKind::Index

use std::future::Future;
use std::pin::pin;
use std::sync::Arc;
use std::task::{Context, Poll, Waker};

use cudakit::cudarc::driver::CudaSlice;
use cudakit::{DeviceTensor, Library, Matmul, MatmulPlan, Operands, Output, Scale};

use crate::cuda::driver;
use crate::runtime::OtRuntime;
use crate::topk::{TopK, TopKShape};
use crate::{CudaDevice, Download, Governor, GpuError, Lease, ModelId, PinnedPool, TransferSink};

/// Query rows per product: a call is split into chunks of the largest and padded to the
/// smallest bucket that holds the rest.
pub const Q_BUCKETS: [usize; 3] = [1, 8, 64];
/// Half precision NaN: a cleared row.
const F16_NAN: u16 = 0x7E00;
/// Bytes of one FP16 value and one FP32 value.
const F16_BYTES: u64 = 2;
const F32_BYTES: u64 = 4;
/// Bytes per top-k result slot (id and score), as [`TopK`] downloads them.
const PAIR_BYTES: u64 = 8;

/// The libraries the index's products run on. cudakit loads a library only when it is prepared
/// (its handle and workspace are made then, never during a product), and a plan built from an
/// unprepared one fails.
const LIBRARIES: &[Library] = &[Library::CublasLt];

/// Asks `prepare` for each of [`LIBRARIES`], stopping at the first refusal: an index that cannot
/// get its library must not open, and nothing falls back to another path.
fn prepare_libraries<E>(mut prepare: impl FnMut(Library) -> Result<(), E>) -> Result<(), E> {
    LIBRARIES.iter().try_for_each(|&library| prepare(library))
}

/// What a [`DeviceIndex`] holds.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct IndexShape {
    /// Rows.
    pub capacity: usize,
    /// Values per row.
    pub dim: usize,
    /// Results per query (at most [`crate::topk::MAX_K`]).
    pub k: usize,
}

impl IndexShape {
    /// Device bytes an index of this shape leases: the FP16 matrix, each bucket's FP16 queries
    /// and FP32 scores, and the top-k's chunk scratch and result pairs.
    #[must_use]
    pub fn device_bytes(&self) -> u64 {
        let (n, dim) = (self.capacity as u64, self.dim as u64);
        let bucket_rows: u64 = Q_BUCKETS.iter().map(|&q| q as u64).sum();
        n * dim * F16_BYTES
            + bucket_rows * (dim * F16_BYTES + n * F32_BYTES)
            + self.topk().device_bytes()
    }

    /// The top-k this index selects with.
    fn topk(&self) -> TopKShape {
        TopKShape {
            max_q: *Q_BUCKETS.last().unwrap_or(&1),
            max_n: self.capacity,
            k: self.k,
        }
    }
}

/// Where indexes live: the engine's kernel runtime, its card's copy device (the same card),
/// and where the result copies are reported.
#[derive(Clone)]
pub struct IndexCard {
    /// The kernel runtime; its library policy allows cuBLASLt with this feature.
    pub runtime: Arc<OtRuntime>,
    /// The copy device of the runtime's card.
    pub device: Arc<CudaDevice>,
    /// Where each result download is reported.
    pub sink: Arc<dyn TransferSink>,
}

impl std::fmt::Debug for IndexCard {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("IndexCard").finish_non_exhaustive()
    }
}

/// One query bucket: its queries, its scores and the product's plan.
struct Bucket {
    q: usize,
    queries: CudaSlice<u16>,
    scores: DeviceTensor<f32>,
    plan: MatmulPlan,
}

/// The index; see the module docs. Not `Sync`: one caller at a time, as the matcher thread is.
pub struct DeviceIndex {
    runtime: Arc<OtRuntime>,
    topk: TopK,
    sink: Arc<dyn TransferSink>,
    matrix: CudaSlice<u16>,
    buckets: Vec<Bucket>,
    shape: IndexShape,
    _lease: Lease,
}

impl std::fmt::Debug for DeviceIndex {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("DeviceIndex")
            .field("shape", &self.shape)
            .finish_non_exhaustive()
    }
}

fn to_f16(values: &[f32]) -> Vec<u16> {
    values
        .iter()
        .map(|&x| half::f16::from_f32(x).to_bits())
        .collect()
}

impl DeviceIndex {
    /// Leases [`IndexShape::device_bytes`] from `governor` under the name `name`, then allocates
    /// a matrix of `shape.capacity` cleared rows, the buckets and the top-k on `card`; results
    /// come back through a pinned block reported to the card's sink.
    ///
    /// # Errors
    ///
    /// The governor refuses the memory; [`GpuError::Limit`] for a `k` or capacity the top-k does
    /// not take; a failed allocation, plan or kernel load.
    pub fn new(
        card: &IndexCard,
        governor: &dyn Governor,
        name: &ModelId,
        shape: IndexShape,
    ) -> Result<Self, GpuError> {
        let IndexCard {
            runtime,
            device,
            sink,
        } = card;
        let lease = governor
            .lease_index(name, shape.device_bytes())
            .map_err(|e| GpuError::Cudakit {
                call: "lease_index",
                message: e.to_string(),
            })?;
        let selection = shape.topk();
        let results = Arc::new(PinnedPool::<CudaDevice, Download>::new(
            Arc::clone(device),
            (PAIR_BYTES as usize) * selection.max_q * selection.k,
            1,
        )?);
        let topk = TopK::new(runtime, device, &results, selection)?;
        prepare_libraries(|library| runtime.gpu().prepare(library)).map_err(|e| {
            GpuError::Cudakit {
                call: "Gpu::prepare",
                message: e.to_string(),
            }
        })?;
        let stream = runtime.stream();
        let matrix = stream
            .clone_htod(&vec![F16_NAN; shape.capacity * shape.dim])
            .map_err(driver("cuMemcpyHtoDAsync"))?;
        let mut buckets = Vec::with_capacity(Q_BUCKETS.len());
        for q in Q_BUCKETS {
            let spec = Matmul::new(q, shape.capacity, shape.dim, Operands::F16)
                .transposed(false, true)
                .with_output(Output::F32);
            buckets.push(Bucket {
                q,
                queries: stream
                    .alloc_zeros::<u16>(q * shape.dim)
                    .map_err(driver("cuMemAllocAsync"))?,
                scores: DeviceTensor::zeros(stream, &[q, shape.capacity]).map_err(|e| {
                    GpuError::Cudakit {
                        call: "DeviceTensor::zeros",
                        message: e.to_string(),
                    }
                })?,
                plan: runtime.matmul_plan(spec).map_err(|e| GpuError::Cudakit {
                    call: "Gpu::matmul_plan",
                    message: e.to_string(),
                })?,
            });
        }
        Ok(Self {
            runtime: Arc::clone(runtime),
            topk,
            sink: Arc::clone(sink),
            matrix,
            buckets,
            shape,
            _lease: lease,
        })
    }

    /// What it holds.
    #[must_use]
    pub const fn shape(&self) -> IndexShape {
        self.shape
    }

    /// Writes `rows.len() / dim` rows from row `first` on; a NaN row is a cleared row.
    ///
    /// # Errors
    ///
    /// [`GpuError::Shape`] when `rows` is not whole rows or runs past the capacity; a failed
    /// copy.
    pub fn write(&mut self, first: usize, rows: &[f32]) -> Result<(), GpuError> {
        let dim = self.shape.dim;
        let count = rows.len() / dim;
        if !rows.len().is_multiple_of(dim) || first + count > self.shape.capacity {
            return Err(GpuError::Shape {
                what: "index rows",
                len: rows.len(),
                rows: first + count,
                cols: dim,
            });
        }
        let mut at = self.matrix.slice_mut(first * dim..(first + count) * dim);
        self.runtime
            .stream()
            .memcpy_htod(&to_f16(rows), &mut at)
            .map_err(driver("cuMemcpyHtoDAsync"))
    }

    /// The `k` best rows of each of the `queries.len() / dim` queries, row-major `[q, k]`,
    /// [`crate::topk::PAD_ID`] where a query has fewer than `k` rows that are not NaN.
    ///
    /// # Errors
    ///
    /// [`GpuError::Shape`] when `queries` is not whole rows; a failed copy, product or
    /// selection.
    pub fn candidates(&mut self, queries: &[f32]) -> Result<Vec<u32>, GpuError> {
        let (dim, k) = (self.shape.dim, self.shape.k);
        if !queries.len().is_multiple_of(dim) {
            return Err(GpuError::Shape {
                what: "queries",
                len: queries.len(),
                rows: queries.len() / dim,
                cols: dim,
            });
        }
        let max_q = *Q_BUCKETS.last().unwrap_or(&1);
        let mut out = Vec::with_capacity(queries.len() / dim * k);
        for chunk in queries.chunks(max_q * dim) {
            let q = chunk.len() / dim;
            out.extend_from_slice(&self.chunk(chunk, q)?[..q * k]);
        }
        Ok(out)
    }

    /// One product and selection for at most the largest bucket of queries.
    fn chunk(&mut self, queries: &[f32], q: usize) -> Result<Vec<u32>, GpuError> {
        let dim = self.shape.dim;
        let n = self.shape.capacity;
        let at = self
            .buckets
            .iter()
            .position(|b| b.q >= q)
            .ok_or(GpuError::Limit {
                what: "queries per product",
                value: q,
                limit: *Q_BUCKETS.last().unwrap_or(&1),
            })?;
        let bucket = &mut self.buckets[at];
        let mut padded = to_f16(queries);
        padded.resize(bucket.q * dim, 0);
        let stream = self.runtime.stream();
        stream
            .memcpy_htod(&padded, &mut bucket.queries)
            .map_err(driver("cuMemcpyHtoDAsync"))?;
        self.runtime
            .gpu()
            .matmul(
                &bucket.plan,
                Scale::OVERWRITE,
                &bucket.queries,
                &self.matrix,
                bucket.scores.data_mut(),
            )
            .map_err(|e| GpuError::Cudakit {
                call: "Gpu::matmul",
                message: e.to_string(),
            })?;
        let select = self
            .topk
            .select(&bucket.scores, bucket.q, n, self.sink.as_ref());
        // The result pool is this index's own and holds one block, and calls are serialised
        // by `&mut self`: the block is always free, so the selection never waits on the pool.
        // One poll with a no-op waker runs it to the end (std::task::Waker::noop).
        match pin!(select).poll(&mut Context::from_waker(Waker::noop())) {
            Poll::Ready(found) => Ok(found?.ids),
            Poll::Pending => Err(GpuError::Cudakit {
                call: "TopK::select",
                message: "the result block was busy".to_owned(),
            }),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_index_prepares_cublaslt_before_its_first_plan() {
        let mut asked = Vec::new();
        prepare_libraries(|library| {
            asked.push(library);
            Ok::<(), ()>(())
        })
        .unwrap();
        assert_eq!(asked, [Library::CublasLt]);
    }

    #[test]
    fn a_library_that_will_not_prepare_fails_the_open_instead_of_continuing() {
        let mut asked = 0;
        let refused = prepare_libraries(|_| {
            asked += 1;
            Err("no cuBLASLt on this card")
        });
        assert_eq!(refused, Err("no cuBLASLt on this card"));
        assert_eq!(asked, 1);
    }
}
