//! Strided batches of row-major FP16 products as one cuBLAS call each:
//! `cublasGemmStridedBatchedEx` with FP16 operands, FP32 compute and an FP32 or FP16 output
//! (<https://docs.nvidia.com/cuda/cublas/#cublasgemmstridedbatchedex>). cudakit's `MatmulPlan`
//! has no batch dimension and its `sgemm_batched` takes FP32 operands only, so the unfused path
//! calls the entry point through cudakit's shared cuBLAS handle ([`cudakit::Gpu::blas`]), which
//! [`crate::kernels::PROFILE`] lists in its extra symbols.

use std::ffi::c_void;

use cudakit::cudarc::cublas::{result, sys};
use cudakit::cudarc::driver::{DevicePtr, DevicePtrMut, DeviceRepr};
use cudakit::{Error, Gpu, Math, to_c_int};

/// cuBLAS's name of an output element type.
pub(super) trait OutType: DeviceRepr {
    /// `cudaDataType` of the output.
    const TYPE: sys::cudaDataType;
}

impl OutType for f32 {
    const TYPE: sys::cudaDataType = sys::cudaDataType::CUDA_R_32F;
}

/// FP16 bits.
impl OutType for u16 {
    const TYPE: sys::cudaDataType = sys::cudaDataType::CUDA_R_16F;
}

/// `count` row-major products `C_i = A_i · op(B_i)`, `A_i` `[m × k]` and `C_i` `[m × n]`; `B_i`
/// is `[n × k]` (`trans_b`, the product takes its transpose) or `[k × n]`. Leading dimensions
/// and strides are in elements; matrix `i` starts `i · stride` after the operand's offset.
#[derive(Debug, Clone, Copy)]
pub(super) struct Strided {
    pub m: usize,
    pub n: usize,
    pub k: usize,
    pub trans_b: bool,
    pub ld: [usize; 3],
    pub stride: [usize; 3],
    pub count: usize,
}

impl Strided {
    /// Elements from the first matrix's start to the last matrix's end, per operand.
    fn spans(&self) -> [usize; 3] {
        let last = self.count.saturating_sub(1);
        let (b_rows, b_cols) = if self.trans_b {
            (self.n, self.k)
        } else {
            (self.k, self.n)
        };
        let [lda, ldb, ldc] = self.ld;
        let [sa, sb, sc] = self.stride;
        let one = |rows: usize, cols: usize, ld: usize| (rows - 1) * ld + cols;
        [
            last * sa + one(self.m, self.k, lda),
            last * sb + one(b_rows, b_cols, ldb),
            last * sc + one(self.m, self.n, ldc),
        ]
    }
}

/// An operand: a device buffer and the element its first matrix starts at.
pub(super) type At<'a, P> = (&'a P, usize);

/// Checks that `[offset, offset + span)` lies inside a buffer of `len` elements.
fn inside(context: &'static str, (offset, span): (usize, usize), len: usize) -> Result<(), Error> {
    let end = offset.saturating_add(span);
    if end > len {
        return Err(Error::BufferLength {
            context,
            expected: end,
            actual: len,
        });
    }
    Ok(())
}

/// Queues `spec` on `gpu`'s stream.
///
/// # Errors
///
/// [`Error::BufferLength`] for an operand its matrices overrun; a dimension past `i32`;
/// cuBLAS's error.
pub(super) fn gemm<A, B, C, T>(
    gpu: &Gpu,
    spec: Strided,
    (a, a_at): At<'_, A>,
    (b, b_at): At<'_, B>,
    (c, c_at): (&mut C, usize),
) -> Result<(), Error>
where
    A: DevicePtr<u16>,
    B: DevicePtr<u16>,
    C: DevicePtrMut<T>,
    T: OutType,
{
    if spec.count == 0 || spec.m == 0 || spec.n == 0 || spec.k == 0 {
        return Ok(());
    }
    let [sa, sb, sc] = spec.spans();
    inside("strided gemm a", (a_at, sa), a.len())?;
    inside("strided gemm b", (b_at, sb), b.len())?;
    inside("strided gemm c", (c_at, sc), c.len())?;
    let [sa, sb, sc] = spec.stride.map(|s| s as i64);
    let int = |what: &'static str, v: usize| to_c_int(what, v);
    let (m, n, k) = (int("m", spec.m)?, int("n", spec.n)?, int("k", spec.k)?);
    let [lda, ldb, ldc] = [
        int("lda", spec.ld[0])?,
        int("ldb", spec.ld[1])?,
        int("ldc", spec.ld[2])?,
    ];
    let count = int("batch count", spec.count)?;
    let op_b = if spec.trans_b {
        sys::cublasOperation_t::CUBLAS_OP_T
    } else {
        sys::cublasOperation_t::CUBLAS_OP_N
    };
    let (alpha, beta) = (1.0f32, 0.0f32);
    let stream = gpu.stream();
    let (a_ptr, _a_sync) = a.device_ptr(stream);
    let (b_ptr, _b_sync) = b.device_ptr(stream);
    let (c_ptr, _c_sync) = c.device_ptr_mut(stream);
    let half = size_of::<u16>() as u64;
    let a_ptr = (a_ptr + a_at as u64 * half) as *const c_void;
    let b_ptr = (b_ptr + b_at as u64 * half) as *const c_void;
    let c_ptr = (c_ptr + c_at as u64 * size_of::<T>() as u64) as *mut c_void;
    // SAFETY: the guard keeps the shared handle's pointer mode (host), math mode, stream (this
    // GPU's) and workspace as cudakit set them, which is all this call relies on.
    let blas = unsafe { gpu.blas(Math::Fp32) }?;
    // SAFETY: every matrix of every operand lies inside its buffer (checked above), the output
    // matrices do not overlap (callers' strides), the buffers are ordered on this GPU's stream
    // by the sync guards, and alpha and beta are FP32 host scalars as CUBLAS_COMPUTE_32F reads
    // them. Row-major `C = A · op(B)` is column-major `Cᵀ = op(B)ᵀ · Aᵀ`: operands swapped.
    unsafe {
        result::gemm_strided_batched_ex(
            *blas.handle(),
            op_b,
            sys::cublasOperation_t::CUBLAS_OP_N,
            n,
            m,
            k,
            (&raw const alpha).cast(),
            b_ptr,
            sys::cudaDataType::CUDA_R_16F,
            ldb,
            sb,
            a_ptr,
            sys::cudaDataType::CUDA_R_16F,
            lda,
            sa,
            (&raw const beta).cast(),
            c_ptr,
            T::TYPE,
            ldc,
            sc,
            count,
            sys::cublasComputeType_t::CUBLAS_COMPUTE_32F,
            sys::cublasGemmAlgo_t::CUBLAS_GEMM_DEFAULT,
        )
    }?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_spans_cover_the_last_matrix_of_each_operand() {
        let spec = Strided {
            m: 4,
            n: 3,
            k: 2,
            trans_b: true,
            ld: [6, 2, 3],
            stride: [2, 0, 12],
            count: 3,
        };
        // A: 2·2 + 3·6 + 2; B (broadcast): 2·2 + 2; C: 2·12 + 3·3 + 3.
        assert_eq!(spec.spans(), [24, 6, 36]);
        let plain = Strided {
            trans_b: false,
            ..spec
        };
        // B: one row of 2 apart, then 3 columns.
        assert_eq!(plain.spans()[1], 5);
    }
}
