//! The Whisper slot's VRAM lease for the configuration loader, from the export's own dimensions.
//!
//! `ot-engine-config` is pure and cannot size a model, so `config check`, `config print` and
//! `serve` all hand its loader this one [`WhisperSizer`] (`ot_engine_config::load_with`). It sizes
//! the slot with `ot_engine_asr`'s [`slot_lease`], the sizing the card's registry leases at load,
//! so the budget check and the first load see the same bytes.

use ot_engine_config::WhisperSizer;

/// The sizer of this build: over the native Whisper's sizing where the build has the backend,
/// none where it has not (the profile's rows stand).
#[must_use]
pub fn whisper_sizer() -> Option<&'static dyn WhisperSizer> {
    #[cfg(feature = "whisper-cpu")]
    {
        Some(&real::ExportSizer)
    }
    #[cfg(not(feature = "whisper-cpu"))]
    {
        None
    }
}

#[cfg(feature = "whisper-cpu")]
mod real {
    use std::path::Path;

    use ot_engine_asr::whisper::native::slot_lease;
    use ot_engine_config::{WhisperLease, WhisperModelConfig, WhisperSizer};

    use crate::asr::load::lane_sizes;

    const MIB: u64 = 1 << 20;

    /// Reads the manifest of `native.dir`; the INT8 export beside it has the same dimensions.
    pub(super) struct ExportSizer;

    impl WhisperSizer for ExportSizer {
        fn size(
            &self,
            slot: &WhisperModelConfig,
            device_input: bool,
            decode_capture: bool,
        ) -> Result<WhisperLease, String> {
            let sizes = lane_sizes(slot, decode_capture)?;
            let lease = slot_lease(Path::new(&slot.native.dir), sizes, device_input)?;
            Ok(WhisperLease {
                weights_mb: lease.weights.div_ceil(MIB),
                largest_mb: lease.largest.div_ceil(MIB),
                smallest_mb: lease.smallest.div_ceil(MIB),
            })
        }
    }
}
