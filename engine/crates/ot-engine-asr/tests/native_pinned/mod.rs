//! The pinned-in-the-registry backend of the two native real-card tests that serve as the engine
//! does.

use std::sync::Arc;

use ot_engine_asr::whisper::native::{
    Budget, LaneSizes, NativeConfig, NativeDevice, NativeResidence, NativeWhisper, OnFault,
};
use ot_engine_core::Class;
use ot_engine_gpu::Residency;

use crate::native_gpu_support::{open_card, registry_on};
use crate::native_support::{Res, batcher, descriptor};

/// The backend as the engine serves it: pinned in the card's registry, the decode lane of the
/// engine's defaults (8 groups, beam width 5, graphs).
pub(crate) fn pinned_backend(
    dir: &tempfile::TempDir,
    decode_capture: bool,
    budget: Budget,
    class: Class,
) -> Res<NativeWhisper> {
    let registry = registry_on(open_card()?)?;
    let on_fault: OnFault = Arc::new(|reason| eprintln!("FAULT: {reason}"));
    Ok(NativeWhisper::start(
        descriptor()?,
        &NativeConfig {
            dir: dir.path().to_path_buf(),
            device: NativeDevice::Cuda { graphs: true },
            sizes: LaneSizes {
                groups: 8,
                width: 5,
                steps_per_check: 8,
                decode_capture,
            },
            batcher: batcher(256),
            budget,
            residence: NativeResidence::Registry {
                registry,
                residency: Residency::Pinned,
                class,
            },
        },
        on_fault,
    )?)
}
