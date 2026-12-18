//! The engine's own kernels on cudakit: the kernel areas, the build policy and the runtime.
//!
//! `OtRuntime` is `cudakit::Runtime<OtKernels>`: it retains the device's primary context (the
//! one every cudakit crate in the process shares, plan F1) and creates its own stream, beside
//! speakrs' and scriptrs' streams. Modules load by exact identity: the cubin for the device
//! when the build ships one, else the PTX for the driver to JIT, never a silent substitute
//! (cudakit's guide, section 4). The profile is driver-only, the kernels call no library, except
//! with the `index` feature: the device index's product runs on cuBLASLt through this runtime.

use cudakit::{AreaPtx, ExtraSymbols, KernelArea, LibraryPolicy, Profile, PtxTier, TierSet};

use crate::{GpuError, SelectedDevice};

/// How to open the runtime (tier limit, forced PTX JIT), re-exported so callers need no
/// direct cudakit dependency.
pub use cudakit::Options;

/// The build policy: the tiers these features embed, the tiers with shipped kernels, and the
/// feature to name when a tier is missing.
pub(crate) static PROFILE: Profile = Profile {
    consumer: "ot-engine",
    compiled: TierSet::EMPTY
        .with_if(PtxTier::Sm75, cfg!(feature = "kernels-sm75"))
        .with_if(PtxTier::Sm80, cfg!(feature = "kernels-sm80"))
        .with_if(PtxTier::Sm120, cfg!(feature = "kernels-sm120")),
    // Every area ships the sm75 baseline; a higher tier is listed when an area ships one.
    shipped: TierSet::of(&[PtxTier::Sm75]),
    tier_features: &[
        (PtxTier::Sm75, "kernels-sm75"),
        (PtxTier::Sm80, "kernels-sm80"),
        (PtxTier::Sm120, "kernels-sm120"),
    ],
    libraries: if cfg!(feature = "index") {
        LibraryPolicy::Allowed
    } else {
        LibraryPolicy::DriverOnly
    },
    extra_symbols: ExtraSymbols::NONE,
};

/// The engine's kernel areas, one PTX module each (`engine/kernels/manifest.toml`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
#[non_exhaustive]
pub enum OtKernels {
    /// Top-k selection over score rows: `topk_chunks`, `topk_merge`.
    TopK,
}

impl KernelArea for OtKernels {
    const PROFILE: &'static Profile = &PROFILE;

    fn name(self) -> &'static str {
        match self {
            Self::TopK => "topk",
        }
    }

    // Without this every calling codegen unit gets its own copy of every embedded file
    // (cudakit's guide, section 3).
    #[inline(never)]
    fn variants(self) -> AreaPtx {
        match self {
            Self::TopK => crate::embedded::topk(),
        }
    }
}

/// The runtime of the engine's kernels.
pub type OtRuntime = cudakit::Runtime<OtKernels>;

/// Opens the engine's kernel runtime on the selected device: the same card, ordinal and
/// primary context as [`crate::CudaDevice::open`], so a [`crate::DeviceSelection`] that refuses
/// host card 0 guards both.
///
/// # Errors
///
/// [`GpuError::Cudakit`] when the driver or device is missing, or the device's tier is not
/// compiled in; [`GpuError::CardMismatch`] when the device opened is not the card selection
/// proved.
pub fn open(selected: &SelectedDevice, options: Options) -> Result<OtRuntime, GpuError> {
    let ordinal = usize::try_from(selected.ordinal()).map_err(|_| GpuError::NoDevice {
        ordinal: selected.ordinal(),
        visible: 0,
    })?;
    let runtime = OtRuntime::open(ordinal, options).map_err(|e| GpuError::Cudakit {
        call: "Runtime::open",
        message: e.to_string(),
    })?;
    crate::cuda::check_opened(runtime.context(), selected)?;
    Ok(runtime)
}
