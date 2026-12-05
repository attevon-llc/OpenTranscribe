//! The Whisper kernels on cudakit: the kernel areas, the build policy and the launchers.
//!
//! The device code is `engine/kernels/ot-whisper-kernels` (WN-11), built offline by
//! `cargo xtask kernels build --project whisper` into the `ot-whisper-ptx-<tier>` crates and
//! embedded through the generated `embedded` module when the `kernels-*` features are on. [`WhisperRuntime`] is
//! `cudakit::Runtime<WhisperKernels>`: it retains the device's primary context (the one every
//! cudakit crate in a process shares) and owns one stream. Modules load by exact identity: the
//! cubin for the device when the build ships one, else the PTX for the driver to JIT, never a
//! silent substitute (cudakit's guide, section 4). An area that is still source-only embeds
//! nothing, so loading it fails with cudakit's typed `AreaTierNotCompiledIn`.
//!
//! One launcher file per area, so the kernel lanes never share a file (WN plan section 6):
//! [`enc`] (`wenc`, `wgelu`), [`attn`] (`wattn`), [`dec`] (`wdec`), [`search`] (`wsearch`,
//! `walign`) and [`mel`] (`wmel`). Launchers are the only `unsafe` of the crate (plan section
//! 5.0, rule 7): each launch states the kernel's parameter list it follows in a `// SAFETY:`
//! note, and checks every buffer against the shape first, because kernels index unchecked.
//! cuda-oxide passes every `&[T]` and `DisjointSlice<T>` parameter as a device pointer followed
//! by its `u64` element count, so a launcher pushes both.

use cudakit::{AreaPtx, ExtraSymbols, KernelArea, LibraryPolicy, Profile, PtxTier, TierSet};

#[expect(
    unsafe_code,
    reason = "kernel launches are driver FFI; each carries a SAFETY note"
)]
pub mod attn;
pub mod dec;
mod embedded;
#[expect(
    unsafe_code,
    reason = "kernel launches are driver FFI; each carries a SAFETY note"
)]
pub mod enc;
pub mod launch;
pub mod leg;
#[expect(
    unsafe_code,
    reason = "kernel launches are driver FFI; each carries a SAFETY note"
)]
pub mod mel;
pub mod search;

/// The build policy: the tiers the `kernels-*` features embed, the tiers with shipped kernels,
/// and the feature to name when a tier is missing. GEMMs are cuBLASLt `MatmulPlan`s (plan F7),
/// so the numerical libraries may load.
pub static PROFILE: Profile = Profile {
    consumer: "ot-whisper",
    compiled: TierSet::EMPTY
        .with_if(PtxTier::Sm75, cfg!(feature = "kernels-sm75"))
        .with_if(PtxTier::Sm80, cfg!(feature = "kernels-sm80")),
    shipped: TierSet::of(&[PtxTier::Sm75, PtxTier::Sm80]),
    tier_features: &[
        (PtxTier::Sm75, "kernels-sm75"),
        (PtxTier::Sm80, "kernels-sm80"),
    ],
    libraries: LibraryPolicy::Allowed,
    extra_symbols: ExtraSymbols::NONE,
};

/// The Whisper kernel areas, one PTX module each (`engine/kernels/manifest.toml`, project
/// `whisper`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
#[non_exhaustive]
pub enum WhisperKernels {
    /// Encoder glue: im2col, positions, layer norms, bias fill, cross K/V packing.
    Enc,
    /// Exact-erf GELU through libdevice.
    Gelu,
    /// Fused encoder self-attention; sm_80 and newer only.
    Attn,
    /// Decoder step kernels.
    Dec,
    /// Logit rules, greedy choice, beam search, sampling, token probabilities.
    Search,
    /// Alignment-head post-processing.
    Align,
    /// Device log-mel.
    Mel,
}

impl WhisperKernels {
    /// Every area, in manifest order.
    pub const ALL: [Self; 7] = [
        Self::Enc,
        Self::Gelu,
        Self::Attn,
        Self::Dec,
        Self::Search,
        Self::Align,
        Self::Mel,
    ];

    /// The entry points the host looks up in this area; `tests/kernel_entries.rs` keeps them
    /// inside the manifest's list.
    pub fn host_entry_points(self) -> &'static [&'static str] {
        match self {
            Self::Enc => enc::ENC_ENTRIES,
            Self::Gelu => enc::GELU_ENTRIES,
            Self::Attn => attn::ENTRIES,
            Self::Dec => dec::ENTRIES,
            Self::Search => search::SEARCH_ENTRIES,
            Self::Align => search::ALIGN_ENTRIES,
            Self::Mel => mel::ENTRIES,
        }
    }
}

impl KernelArea for WhisperKernels {
    const PROFILE: &'static Profile = &PROFILE;

    fn name(self) -> &'static str {
        match self {
            Self::Enc => "wenc",
            Self::Gelu => "wgelu",
            Self::Attn => "wattn",
            Self::Dec => "wdec",
            Self::Search => "wsearch",
            Self::Align => "walign",
            Self::Mel => "wmel",
        }
    }

    // Without this every calling codegen unit gets its own copy of every embedded file
    // (cudakit's guide, section 3).
    #[inline(never)]
    fn variants(self) -> AreaPtx {
        match self {
            Self::Enc => embedded::wenc(),
            Self::Gelu => embedded::wgelu(),
            // The sm75 variant of `wattn` exists only because cudakit-build requires every area
            // to ship the baseline; its kernels trap. Dropping it makes an sm_75 device fail to
            // load the area with a typed error, which selects the unfused path (LN-K), as
            // scriptrs declares its attention area.
            Self::Attn => {
                AreaPtx::EMPTY.with(PtxTier::Sm80, embedded::wattn().embedded(PtxTier::Sm80))
            }
            Self::Dec => embedded::wdec(),
            Self::Search => embedded::wsearch(),
            Self::Align => embedded::walign(),
            Self::Mel => embedded::wmel(),
        }
    }
}

/// The runtime of the Whisper kernels: one device, its primary context and one stream.
pub type WhisperRuntime = cudakit::Runtime<WhisperKernels>;

#[cfg(test)]
mod tests {
    use cudakit::{ComputeCapability, KernelArea, PtxTier};

    use super::WhisperKernels;

    #[test]
    fn area_names_carry_the_whisper_prefix_and_are_unique() {
        let names: Vec<&str> = WhisperKernels::ALL.iter().map(|k| k.name()).collect();
        assert_eq!(
            names,
            [
                "wenc", "wgelu", "wattn", "wdec", "wsearch", "walign", "wmel"
            ]
        );
        for area in WhisperKernels::ALL {
            for entry in area.host_entry_points() {
                assert!(
                    entry.starts_with(&format!("{}_", area.name())),
                    "{entry} lacks its area prefix"
                );
            }
        }
    }

    #[test]
    fn the_attention_area_never_offers_an_sm75_variant() {
        // Even a build that embeds every tier must not hand the trapping sm75 PTX to a Turing
        // device: the area has no runnable tier there.
        let variants = WhisperKernels::Attn.variants();
        assert!(variants.embedded(PtxTier::Sm75).is_none());
        let turing = ComputeCapability::new(7, 5);
        assert_eq!(variants.runnable_tier(PtxTier::Sm120, turing), None);
    }
}
