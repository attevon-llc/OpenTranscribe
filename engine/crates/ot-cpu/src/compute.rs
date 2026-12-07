//! The pool the CPU backends run their parallel work on, and the linear layer.
//!
//! [`Compute`] owns one rayon pool of the size the `[cpu]` budget gives the engine; every
//! operation of every CPU model runs on it, so concurrent calls share the budget instead of each
//! starting threads (rayon's work stealing also makes a call from inside the pool safe). The
//! pool's threads are created by the thread that builds it and inherit its niceness (Linux,
//! setpriority(2)), so building it after the budget lowered the process's priority is what
//! applies `cpu.<profile>.nice` to them.
//!
//! Splitting is by **rows**: a product's rows are independent, so cutting them across threads
//! changes nothing in any element ([`crate::gemm`]); the same holds for the row-wise helpers.
//! Work below [`INLINE_MACS`] multiply-adds runs on the calling thread, where a hand-off would
//! cost more than the work.

use rayon::prelude::*;
use rayon::{ThreadPool, ThreadPoolBuilder};

use crate::CpuError;
use crate::gemm::{Beta, Mat, MatMut, gemm_nt};

/// Multiply-adds under which a product is not worth handing to the pool.
pub const INLINE_MACS: usize = 1 << 20;

/// Fewest rows a thread takes of a split product, so a block still fills the micro-kernel's
/// tiles.
const MIN_BLOCK_ROWS: usize = 16;

/// Elements an element-wise helper hands to one task.
const ELEMENT_BLOCK: usize = 8192;

/// Multiply-adds one element of a row-wise operation (a layer norm's, an `erf`'s or `exp`'s) is
/// worth when deciding whether to split it.
const ELEMENT_COST: usize = 64;

/// A bounded pool of CPU threads and the products that run on it.
#[derive(Debug)]
pub struct Compute {
    pool: ThreadPool,
    threads: usize,
}

impl Compute {
    /// A pool of `threads` threads (at least one).
    ///
    /// # Errors
    ///
    /// [`CpuError::Pool`] when the operating system refuses a thread.
    pub fn new(threads: usize) -> Result<Self, CpuError> {
        let threads = threads.max(1);
        let pool = ThreadPoolBuilder::new()
            .num_threads(threads)
            .thread_name(|i| format!("ot-cpu-{i}"))
            .build()
            .map_err(|e| CpuError::Pool(e.to_string()))?;
        Ok(Self { pool, threads })
    }

    /// The pool's size.
    #[must_use]
    pub fn threads(&self) -> usize {
        self.threads
    }

    /// `x · wᵀ + bias` for `x: [rows][inputs]`, `w: [outputs][inputs]`, `bias: [outputs]`, in
    /// `f32`: the linear layer of every model, rows split across the pool.
    ///
    /// # Errors
    ///
    /// [`CpuError::Shape`] when a buffer is not a whole number of rows of `inputs`, or the bias
    /// is not one value per output.
    pub fn linear(
        &self,
        x: &[f32],
        inputs: usize,
        w: &[f32],
        bias: Option<&[f32]>,
    ) -> Result<Vec<f32>, CpuError> {
        if inputs == 0 || !x.len().is_multiple_of(inputs) || !w.len().is_multiple_of(inputs) {
            return Err(CpuError::Shape(format!(
                "linear over {inputs} inputs: x holds {}, w holds {}",
                x.len(),
                w.len()
            )));
        }
        let (rows, outputs) = (x.len() / inputs, w.len() / inputs);
        if bias.is_some_and(|b| b.len() != outputs) {
            return Err(CpuError::Shape(format!(
                "a bias of {} for {outputs} outputs",
                bias.map_or(0, <[f32]>::len)
            )));
        }
        let mut y = vec![0.0f32; rows * outputs];
        if y.is_empty() {
            return Ok(y);
        }
        let beta = match bias {
            Some(b) => {
                y.chunks_exact_mut(outputs)
                    .for_each(|r| r.copy_from_slice(b));
                Beta::Accumulate
            }
            None => Beta::Overwrite,
        };
        let block = self.block_rows(rows, rows * outputs * inputs);
        let product = |(i, out): (usize, &mut [f32])| {
            let first = i * block;
            let n = out.len() / outputs;
            let a = Mat::dense(&x[first * inputs..(first + n) * inputs], n, inputs);
            gemm_nt(
                a,
                Mat::dense(w, outputs, inputs),
                MatMut::dense(out, n, outputs),
                beta,
            )
        };
        if block >= rows {
            product((0, &mut y[..]))?;
            return Ok(y);
        }
        self.pool.install(|| {
            y.par_chunks_mut(block * outputs)
                .enumerate()
                .try_for_each(product)
        })?;
        Ok(y)
    }

    /// `f(input rows, output rows)` over blocks of whole rows of `width`, for the row-wise
    /// operations (layer norm, softmax) whose rows are independent; `out` has the length of `x`.
    ///
    /// # Errors
    ///
    /// The first error `f` returns, or [`CpuError::Shape`] when `x` is not whole rows.
    pub fn map_rows<F>(&self, x: &[f32], width: usize, f: F) -> Result<Vec<f32>, CpuError>
    where
        F: Fn(&[f32], &mut [f32]) -> Result<(), CpuError> + Sync,
    {
        if width == 0 || !x.len().is_multiple_of(width) {
            return Err(CpuError::Shape(format!(
                "{} values are not whole rows of {width}",
                x.len()
            )));
        }
        let mut out = vec![0.0f32; x.len()];
        let rows = x.len() / width;
        let block = self.block_rows(rows, x.len().saturating_mul(ELEMENT_COST));
        if block >= rows {
            f(x, &mut out)?;
            return Ok(out);
        }
        self.pool.install(|| {
            x.par_chunks(block * width)
                .zip(out.par_chunks_mut(block * width))
                .try_for_each(|(i, o)| f(i, o))
        })?;
        Ok(out)
    }

    /// `f` over every element of `x` in place, split across the pool.
    pub fn map_in_place<F>(&self, x: &mut [f32], f: F)
    where
        F: Fn(f32) -> f32 + Sync,
    {
        if x.len() <= ELEMENT_BLOCK || self.threads == 1 {
            x.iter_mut().for_each(|v| *v = f(*v));
            return;
        }
        self.pool.install(|| {
            x.par_chunks_mut(ELEMENT_BLOCK)
                .for_each(|c| c.iter_mut().for_each(|v| *v = f(*v)));
        });
    }

    /// `f(0)..f(n)` in index order, items spread across the pool.
    ///
    /// # Errors
    ///
    /// The first error any item returns.
    pub fn collect<T, F>(&self, n: usize, f: F) -> Result<Vec<T>, CpuError>
    where
        T: Send,
        F: Fn(usize) -> Result<T, CpuError> + Sync,
    {
        if n <= 1 || self.threads == 1 {
            return (0..n).map(f).collect();
        }
        self.pool
            .install(|| (0..n).into_par_iter().map(&f).collect())
    }

    /// Rows per block when `rows` rows of `work` multiply-adds are split: one block (inline)
    /// for small work, else a multiple of the tile height that gives every thread a block.
    fn block_rows(&self, rows: usize, work: usize) -> usize {
        if self.threads == 1 || work < INLINE_MACS {
            return rows.max(1);
        }
        rows.div_ceil(self.threads)
            .max(MIN_BLOCK_ROWS)
            .next_multiple_of(8)
    }
}
