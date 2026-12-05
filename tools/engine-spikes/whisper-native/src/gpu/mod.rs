//! The device path (feature `cuda`): Whisper FP16 on cudakit
//!
//! - [`mem`]: arenas and typed views every launch and GEMM takes
//! - [`kernels`]: the kernel module and checked launches
//! - [`weights`]: an exported model on the device
//! - [`frontend`]: log-mel on the device (DFT and mel filters as FP32 GEMMs)
//! - [`encoder`]: conv stem, transformer blocks, cross k/v per window
//! - [`decoder`]: batched greedy decoding, one CUDA graph per batch size
//! - [`pipeline`]: windows to words
//!
//! The linear layers run through [`Device::linear`]: mimizuku's GEMV kernels for up to 8 rows
//! (it measured them faster than cuBLAS there; survey §7 "decode-step overhead"), cudakit's
//! cuBLASLt `MatmulPlan` with a fused bias above (FP16 operands and output, FP32 accumulate,
//! one rounding of `acc + bias` like `torch.addmm`).

pub mod decoder;
pub mod encoder;
pub mod frontend;
pub mod kernels;
pub mod mem;
pub mod pipeline;
pub mod weights;

use cudakit::{Epilogue, Math, Matmul, MatmulCache, Operands, Output, Scale};

use self::kernels::{Arg, Kernels, int, long};
use self::mem::{Buf, cuda};
use self::weights::{Linear, Norm};
use crate::error::Result;

/// Layer-norm epsilon of every Whisper model
const EPS: f32 = 1e-5;

/// Kernels plus the GEMM plans
pub struct Device {
    /// Runtime and kernels
    pub k: Kernels,
    plans: MatmulCache,
    /// Use cuBLASLt for every GEMM, never the GEMV kernels (a comparison switch)
    pub cublas_only: bool,
}

impl Device {
    /// Wraps loaded kernels; `tune` times cuBLASLt candidates per shape (cudakit guide §5)
    pub fn new(k: Kernels, tune: bool) -> Self {
        Self {
            k,
            plans: MatmulCache::new(tune.then(cudakit::Tuning::default)),
            cublas_only: false,
        }
    }

    /// `y[m, n] (rows ldy apart) = x[m, k] (rows ldx apart) . W^T + b` for a linear layer
    ///
    /// # Errors
    ///
    /// When a view does not fit its buffer or the launch fails
    pub fn linear(
        &self,
        x: Buf<u16>,
        ldx: usize,
        l: &Linear,
        y: Buf<u16>,
        ldy: usize,
        m: usize,
    ) -> Result<()> {
        self.gemm(x, ldx, l.w, Some(l.b), y, ldy, m, l.n, l.k)
    }

    /// [`Self::linear`] for a weight without bias, or a sub-block of one
    ///
    /// # Errors
    ///
    /// When a view does not fit its buffer or the launch fails
    pub fn gemm(
        &self,
        x: Buf<u16>,
        ldx: usize,
        w: Buf<u16>,
        bias: Option<Buf<u16>>,
        y: Buf<u16>,
        ldy: usize,
        m: usize,
        n: usize,
        k: usize,
    ) -> Result<()> {
        let xv = x.sub(0, (m - 1) * ldx + k)?;
        let yv = y.sub(0, (m - 1) * ldy + n)?;
        let wv = w.sub(0, n * k)?;
        if m <= 8 && !self.cublas_only {
            let (name, mr, kc) = match m {
                1 => ("gemv_1", 1, 2048),
                2 => ("gemv_2", 2, 2048),
                3..=4 => ("gemv_4", 4, 1024),
                _ => ("gemv_8", 8, 1024),
            };
            let per_block = 8 * 4; // 8 warps x 4 columns
            let blocks = u32::try_from(n.div_ceil(per_block)).map_err(cuda)?;
            return self.k.launch(
                name,
                (blocks, 1, 1),
                256,
                u32::try_from(mr * kc * 2).map_err(cuda)?,
                &[
                    Arg::P(xv.ptr()),
                    int(ldx)?,
                    Arg::P(wv.ptr()),
                    Arg::P(yv.ptr()),
                    int(ldy)?,
                    int(m)?,
                    int(n)?,
                    int(k)?,
                    Arg::P(bias.map_or(0, |b| b.ptr())),
                ],
            );
        }
        let stride = |ld: usize, cols: usize| (ld != cols).then_some(ld);
        let spec = Matmul::linear(m, n, k, Operands::F16)
            .with_output(Output::F16)
            .with_epilogue(if bias.is_some() {
                Epilogue::Bias
            } else {
                Epilogue::None
            })
            .with_strides(stride(ldx, k), None, stride(ldy, n));
        let plan = self.plans.plan(&self.k.rt, spec).map_err(cuda)?;
        let s = self.k.stream();
        let mut c = yv.on(s);
        match bias {
            Some(b) => self.k.rt.matmul_bias(
                &plan,
                Scale::OVERWRITE,
                &xv.on(s),
                &wv.on(s),
                &b.sub(0, n)?.on(s),
                &mut c,
            ),
            None => self
                .k
                .rt
                .matmul(&plan, Scale::OVERWRITE, &xv.on(s), &wv.on(s), &mut c),
        }
        .map_err(cuda)
    }

    /// `c[m, n] = a[m, k] . b[n, k]^T` in FP32 (the log-mel DFT and filter products)
    ///
    /// # Errors
    ///
    /// When a view does not fit its buffer or the product fails
    pub fn gemm_f32(
        &self,
        a: Buf<f32>,
        b: Buf<f32>,
        c: Buf<f32>,
        m: usize,
        n: usize,
        k: usize,
    ) -> Result<()> {
        let spec = Matmul::linear(m, n, k, Operands::F32(Math::Fp32));
        let plan = self.plans.plan(&self.k.rt, spec).map_err(cuda)?;
        let s = self.k.stream();
        self.k
            .rt
            .matmul(
                &plan,
                Scale::OVERWRITE,
                &a.sub(0, m * k)?.on(s),
                &b.sub(0, n * k)?.on(s),
                &mut c.sub(0, m * n)?.on(s),
            )
            .map_err(cuda)
    }

    /// `y = layernorm(x)` over `rows` rows of `d`
    ///
    /// # Errors
    ///
    /// When the launch fails
    pub fn layernorm(
        &self,
        x: Buf<u16>,
        n: &Norm,
        y: Buf<u16>,
        rows: usize,
        d: usize,
    ) -> Result<()> {
        let rows = u32::try_from(rows).map_err(cuda)?;
        self.k.launch(
            "layernorm",
            (rows, 1, 1),
            128,
            0,
            &[
                Arg::P(x.ptr()),
                Arg::P(n.w.ptr()),
                Arg::P(n.b.ptr()),
                Arg::P(y.ptr()),
                int(d)?,
                Arg::F(EPS),
            ],
        )
    }

    /// `x += dx; y = layernorm(x)` (`y` may be `dx`)
    ///
    /// # Errors
    ///
    /// When the launch fails
    pub fn add_layernorm(
        &self,
        x: Buf<u16>,
        dx: Buf<u16>,
        n: &Norm,
        y: Buf<u16>,
        rows: usize,
        d: usize,
    ) -> Result<()> {
        let rows = u32::try_from(rows).map_err(cuda)?;
        self.k.launch(
            "add_layernorm",
            (rows, 1, 1),
            128,
            0,
            &[
                Arg::P(x.ptr()),
                Arg::P(dx.ptr()),
                Arg::P(n.w.ptr()),
                Arg::P(n.b.ptr()),
                Arg::P(y.ptr()),
                int(d)?,
                Arg::F(EPS),
            ],
        )
    }

    /// Exact (erf) GELU in place over `n` values
    ///
    /// # Errors
    ///
    /// When the launch fails
    pub fn gelu(&self, x: Buf<u16>, n: usize) -> Result<()> {
        self.k
            .launch1("gelu_inplace", n / 2, &[Arg::P(x.ptr()), long(n / 2)])
    }

    /// Waits for the stream
    ///
    /// # Errors
    ///
    /// When the device reports an error
    pub fn sync(&self) -> Result<()> {
        self.k.rt.synchronize().map_err(cuda)
    }
}
