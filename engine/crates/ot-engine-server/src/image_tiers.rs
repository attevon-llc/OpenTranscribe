//! Whether this engine build carries the speaker-model kernels for the card it opened.
//!
//! Each CUDA image is built with one speakrs card-family feature (`scripts/lib/component-platforms.sh`),
//! and that feature fixes the PTX tiers compiled in: `cuda-rtx20` sm75; `cuda-rtx30`, `cuda-rtx40`
//! and `cuda-sm90` sm75 and sm80; `cuda-rtx50` sm75, sm80 and sm120; `cuda` all of them (speakrs
//! 0.8.1's `Cargo.toml`). cudakit loads the highest compiled tier a card supports (cudakit 0.3.0,
//! `Profile::select`), so an image whose tiers stop below the card's own tier would run the card
//! on older kernels than the image built for it. The engine refuses that at start and names the
//! image built for the card. The speakrs tiers are sm75, sm80 and sm120; sm86, sm89 and sm90 cards
//! run the sm80 tier.

use ot_engine_config::KernelTier;

/// The speakrs PTX tiers a build compiles in.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum ImageFamily {
    /// No CUDA backend (the CPU image, a test build): it runs no card kernels, so it has none
    /// to be missing and is never refused here.
    Cpu,
    /// `cuda-rtx20`: sm75.
    Turing,
    /// `cuda-rtx30`, `cuda-rtx40`, `cuda-sm90`: sm75 and sm80.
    Ampere,
    /// `cuda-rtx50`: sm75, sm80 and sm120.
    Blackwell,
    /// `cuda`: every tier.
    Every,
}

impl ImageFamily {
    /// The family this binary was built as.
    pub(crate) const BUILT: Self = if cfg!(feature = "cuda") {
        Self::Every
    } else if cfg!(feature = "cuda-rtx50") {
        Self::Blackwell
    } else if cfg!(any(
        feature = "cuda-rtx30",
        feature = "cuda-rtx40",
        feature = "cuda-sm90"
    )) {
        Self::Ampere
    } else if cfg!(feature = "cuda-rtx20") {
        Self::Turing
    } else {
        Self::Cpu
    };

    /// Whether the build carries the speakrs tier a card of `tier` loads (a CPU build loads
    /// none, so it is not refused).
    #[must_use]
    pub(crate) const fn serves(self, tier: KernelTier) -> bool {
        match (self, tier) {
            (_, KernelTier::NoGpu) | (Self::Every | Self::Blackwell | Self::Cpu, _) => true,
            (Self::Ampere, t) => !matches!(t, KernelTier::Sm120),
            (Self::Turing, t) => matches!(t, KernelTier::Sm75),
        }
    }
}

/// The published image built for cards of `tier`.
#[must_use]
pub(crate) const fn image_for(tier: KernelTier) -> &'static str {
    match tier {
        KernelTier::Sm75 => "opentranscribe-engine-sm75",
        KernelTier::Sm80 | KernelTier::Sm86 => "opentranscribe-engine",
        KernelTier::Sm89 => "opentranscribe-engine-rtx40",
        KernelTier::Sm90 => "opentranscribe-engine-sm90",
        KernelTier::Sm120 => "opentranscribe-engine-rtx50",
        KernelTier::NoGpu => "opentranscribe-engine-lite",
    }
}

/// Refuse a card of `tier` (the resolved profile's) that `family` has no kernels for.
///
/// # Errors
/// A message naming the card, its tier and the image to run instead.
pub(crate) fn check(family: ImageFamily, tier: KernelTier, card: &str) -> Result<(), String> {
    if family.serves(tier) {
        return Ok(());
    }
    Err(format!(
        "this engine image has no {} speaker-model kernels for the card `{card}`; run the {} \
         image (OT_ENGINE_IMAGE=<registry>/{}:<tag>), or name a profile of a tier this image \
         serves with gpu.profile",
        tier.as_str(),
        image_for(tier),
        image_for(tier),
    ))
}

/// [`check`] for this build, against the card the engine opened.
///
/// # Errors
/// As [`check`].
pub fn check_built(tier: KernelTier, card: &str) -> Result<(), String> {
    check(ImageFamily::BUILT, tier, card)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_family_serves_the_tiers_its_speakrs_feature_compiles() {
        use KernelTier::{NoGpu, Sm75, Sm80, Sm86, Sm89, Sm90, Sm120};
        let all = [Sm75, Sm80, Sm86, Sm89, Sm90, Sm120];
        for t in all {
            assert!(ImageFamily::Every.serves(t));
            assert!(ImageFamily::Blackwell.serves(t));
            assert!(ImageFamily::Cpu.serves(t));
            assert_eq!(ImageFamily::Ampere.serves(t), t != Sm120, "{t:?}");
            assert_eq!(ImageFamily::Turing.serves(t), t == Sm75, "{t:?}");
        }
        assert!(ImageFamily::Cpu.serves(NoGpu));
    }

    #[test]
    fn an_rtx_50_card_on_the_default_image_is_refused_naming_the_rtx50_image() {
        let err = check(
            ImageFamily::Ampere,
            KernelTier::Sm120,
            "NVIDIA GeForce RTX 5090",
        )
        .unwrap_err();
        assert!(err.contains("opentranscribe-engine-rtx50"), "{err}");
        assert!(err.contains("sm120"), "{err}");
        assert!(err.contains("RTX 5090"), "{err}");
    }

    #[test]
    fn an_h100_runs_on_the_default_image_and_an_ampere_card_not_on_the_turing_one() {
        check(ImageFamily::Ampere, KernelTier::Sm90, "NVIDIA H100").unwrap();
        let err = check(ImageFamily::Turing, KernelTier::Sm86, "RTX 3090").unwrap_err();
        assert!(err.contains("run the opentranscribe-engine image"), "{err}");
    }
}
