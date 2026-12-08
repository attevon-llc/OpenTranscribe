//! The GPU rig: two streams in one context, kernels compiled with NVRTC.
//!
//! Docs for the pinned versions: cudakit 0.3.0 <https://docs.rs/cudakit/0.3.0>, cudakit-cudarc
//! 0.19.10 (the cudarc fork cudakit builds on): `CudaContext::new_stream_with_priority`
//! (<https://docs.rs/cudarc/0.19.10/cudarc/driver/safe/struct.CudaContext.html>),
//! `driver::result::stream::get_priority_range`
//! (<https://docs.rs/cudarc/0.19.10/cudarc/driver/result/stream/fn.get_priority_range.html>),
//! `nvrtc::compile_ptx` and `CudaStream::launch_builder`. Lower numbers are higher priority.
//!
//! A is a compute-bound FMA kernel over many blocks, its iteration count calibrated so one launch
//! takes the requested time; a heavy FP16 GEMM would also do, but this one is exactly tunable
//! with no library. B is `chain_kernels` one-warp kernels plus one host read.
#![allow(unsafe_code)] // kernel launches are `unsafe fn` in cudarc; arguments match the kernel signatures below.

use std::sync::Arc;
use std::time::Instant;

use cudakit::cudarc::driver::result::stream::get_priority_range;
use cudakit::cudarc::driver::{
    CudaContext, CudaFunction, CudaSlice, CudaStream, LaunchConfig, PushKernelArg, sys,
};
use cudakit::cudarc::nvrtc::compile_ptx;
use spike_common::{Result, SpikeError};

use crate::harness::Rig;
use crate::{Mode, scale_iters};

const SOURCE: &str = r#"
extern "C" __global__ void spin(float* out, int iters) {
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    float a = 1.0f + i * 1e-6f;
    for (int k = 0; k < iters; ++k) { a = fmaf(a, 1.0000001f, 1e-7f); }
    out[i] = a;
}
extern "C" __global__ void tick(float* x) { x[threadIdx.x] += 1.0f; }
"#;

const BLOCK: u32 = 256;
const BLOCKS_PER_SM: u32 = 16;

/// Compiled kernels and the device facts shared by every cell.
pub struct Device {
    ctx: Arc<CudaContext>,
    spin: CudaFunction,
    tick: CudaFunction,
    blocks: u32,
    range: (i32, i32),
}

fn dev<T>(what: &'static str) -> impl FnOnce(T) -> SpikeError
where
    T: std::fmt::Display,
{
    move |e| SpikeError::engine(what, e)
}

impl Device {
    /// Open CUDA ordinal 0 (the card named by `CUDA_VISIBLE_DEVICES`) and compile the kernels.
    ///
    /// # Errors
    ///
    /// On a missing driver or card, or an NVRTC failure.
    pub fn open() -> Result<Self> {
        let ctx = CudaContext::new(0).map_err(dev("open CUDA context"))?;
        let sms = ctx
            .attribute(sys::CUdevice_attribute::CU_DEVICE_ATTRIBUTE_MULTIPROCESSOR_COUNT)
            .map_err(dev("SM count"))?;
        let ptx = compile_ptx(SOURCE).map_err(dev("nvrtc"))?;
        let module = ctx.load_module(ptx).map_err(dev("load module"))?;
        let spin = module.load_function("spin").map_err(dev("load spin"))?;
        let tick = module.load_function("tick").map_err(dev("load tick"))?;
        let range = get_priority_range().map_err(dev("stream priority range"))?;
        Ok(Self {
            ctx,
            spin,
            tick,
            blocks: u32::try_from(sms).unwrap_or(1) * BLOCKS_PER_SM,
            range,
        })
    }

    /// `(least, greatest)` stream priority; `(0, 0)` means priorities are unsupported.
    #[must_use]
    pub fn priority_range(&self) -> (i32, i32) {
        self.range
    }

    /// Build a rig for `mode` with heavy kernels of `heavy_ms`.
    ///
    /// # Errors
    ///
    /// On any CUDA failure while creating streams, buffers or calibrating.
    pub fn rig(
        &self,
        mode: Mode,
        heavy_ms: u32,
        batch: u32,
        chain_kernels: u32,
    ) -> Result<CudaRig<'_>> {
        let (heavy_prio, chain_prio) = mode.priorities(self.range);
        let heavy_stream = self
            .ctx
            .new_stream_with_priority(heavy_prio)
            .map_err(dev("heavy stream"))?;
        let chain_stream = self
            .ctx
            .new_stream_with_priority(chain_prio)
            .map_err(dev("chain stream"))?;
        let threads = (self.blocks * BLOCK) as usize;
        let heavy_buf = heavy_stream
            .alloc_zeros::<f32>(threads)
            .map_err(dev("heavy buffer"))?;
        let chain_buf = chain_stream
            .alloc_zeros::<f32>(32)
            .map_err(dev("chain buffer"))?;
        let mut rig = CudaRig {
            device: self,
            heavy_stream,
            chain_stream,
            heavy_buf: std::sync::Mutex::new(heavy_buf),
            chain_buf: std::sync::Mutex::new(chain_buf),
            iters: 1,
            batch,
            chain_kernels,
        };
        if mode.runs_heavy() {
            rig.iters = rig.calibrate(f64::from(heavy_ms))?;
        }
        Ok(rig)
    }
}

/// One cell's streams, buffers and calibrated heavy kernel.
pub struct CudaRig<'d> {
    device: &'d Device,
    heavy_stream: Arc<CudaStream>,
    chain_stream: Arc<CudaStream>,
    heavy_buf: std::sync::Mutex<CudaSlice<f32>>,
    chain_buf: std::sync::Mutex<CudaSlice<f32>>,
    iters: u32,
    batch: u32,
    chain_kernels: u32,
}

impl CudaRig<'_> {
    /// Iterations per heavy kernel after calibration.
    #[must_use]
    pub fn iters(&self) -> u32 {
        self.iters
    }

    fn launch_heavy(&self, iters: u32) -> Result<()> {
        let mut buf = self
            .heavy_buf
            .lock()
            .map_err(|_| SpikeError::Invalid("heavy buffer lock poisoned".into()))?;
        let iters = i32::try_from(iters).unwrap_or(i32::MAX);
        let cfg = LaunchConfig {
            grid_dim: (self.device.blocks, 1, 1),
            block_dim: (BLOCK, 1, 1),
            shared_mem_bytes: 0,
        };
        let mut launch = self.heavy_stream.launch_builder(&self.device.spin);
        launch.arg(&mut *buf).arg(&iters);
        // SAFETY: `spin(float*, int)` is given a buffer of blocks * BLOCK floats and an i32.
        unsafe { launch.launch(cfg) }.map_err(dev("launch spin"))?;
        Ok(())
    }

    /// Time probe launches and scale the iteration count to `target_ms` (two passes).
    fn calibrate(&self, target_ms: f64) -> Result<u32> {
        let mut iters = 20_000_u32;
        for _ in 0..2 {
            self.launch_heavy(iters)?;
            self.heavy_stream.synchronize().map_err(dev("sync"))?;
            let t = Instant::now();
            self.launch_heavy(iters)?;
            self.heavy_stream.synchronize().map_err(dev("sync"))?;
            iters = scale_iters(iters, t.elapsed().as_secs_f64() * 1e3, target_ms);
        }
        Ok(iters)
    }
}

impl Rig for CudaRig<'_> {
    fn heavy_batch(&self) -> Result<u32> {
        for _ in 0..self.batch {
            self.launch_heavy(self.iters)?;
        }
        self.heavy_stream.synchronize().map_err(dev("sync heavy"))?;
        Ok(self.batch)
    }

    fn chain(&self) -> Result<()> {
        let mut buf = self
            .chain_buf
            .lock()
            .map_err(|_| SpikeError::Invalid("chain buffer lock poisoned".into()))?;
        let cfg = LaunchConfig {
            grid_dim: (1, 1, 1),
            block_dim: (32, 1, 1),
            shared_mem_bytes: 0,
        };
        for _ in 0..self.chain_kernels {
            let mut launch = self.chain_stream.launch_builder(&self.device.tick);
            launch.arg(&mut *buf);
            // SAFETY: `tick(float*)` is given a 32-float buffer and one warp writes x[0..32].
            unsafe { launch.launch(cfg) }.map_err(dev("launch tick"))?;
        }
        let host = self
            .chain_stream
            .clone_dtoh(&*buf)
            .map_err(dev("read back"))?;
        if host.first().is_none_or(|v| !v.is_finite()) {
            return Err(SpikeError::Invalid("chain read back a bad value".into()));
        }
        Ok(())
    }
}
