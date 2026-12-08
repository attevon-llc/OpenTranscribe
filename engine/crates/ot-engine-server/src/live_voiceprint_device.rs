//! The device copies of the live voiceprint indexes (`[live.voiceprint]
//! device_index_above_profiles`): the live crate's [`DeviceMatrices`] over `ot_engine_gpu`'s
//! [`DeviceIndex`], leasing from the card's VRAM governor.
//!
//! `0` (the shipped value until the T10 measurement sets it) keeps every index in host memory.
//! A threshold on an engine without a card, or a build without the `voiceprint-device` feature,
//! is logged and runs on the host: identification never depends on the device copy.

use std::sync::Arc;

use ot_engine_config::EngineConfig;
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_live::voiceprint::device::DevicePlacement;

use crate::gpu_glue::CardLedger;

/// Where the live voiceprint indexes keep a device copy, from `[live.voiceprint]`; `None` keeps
/// them on the host.
pub(crate) fn placement(
    config: &EngineConfig,
    card: Option<&CardLedger>,
    metrics: &Arc<EngineMetrics>,
) -> Option<DevicePlacement> {
    let above = config.live.voiceprint.device_index_above_profiles;
    if above == 0 {
        return None;
    }
    let Some(card) = card else {
        tracing::warn!(
            "live.voiceprint.device_index_above_profiles is set but the engine has no card; \
             voiceprint indexes stay in host memory"
        );
        return None;
    };
    open(config, card, metrics)
        .inspect_err(|e| {
            tracing::warn!(error = %e, "voiceprint indexes stay in host memory");
        })
        .ok()
        .map(|matrices| DevicePlacement {
            above_profiles: usize::try_from(above).unwrap_or(usize::MAX),
            matrices,
        })
}

#[cfg(not(feature = "voiceprint-device"))]
fn open(
    _config: &EngineConfig,
    _card: &CardLedger,
    _metrics: &Arc<EngineMetrics>,
) -> Result<Arc<dyn ot_engine_live::voiceprint::device::DeviceMatrices>, String> {
    Err("this build has no device voiceprint index (feature `voiceprint-device`)".to_owned())
}

#[cfg(feature = "voiceprint-device")]
fn open(
    config: &EngineConfig,
    card: &CardLedger,
    metrics: &Arc<EngineMetrics>,
) -> Result<Arc<dyn ot_engine_live::voiceprint::device::DeviceMatrices>, String> {
    gpu::GpuMatrices::open(config, card, metrics)
        .map(|m| Arc::new(m) as Arc<dyn ot_engine_live::voiceprint::device::DeviceMatrices>)
}

#[cfg(feature = "voiceprint-device")]
mod gpu {
    use std::sync::Arc;

    use ot_engine_config::EngineConfig;
    use ot_engine_core::StageName;
    use ot_engine_core::metrics::EngineMetrics;
    use ot_engine_core::transfer::{TransferKind, TransferMeter};
    use ot_engine_gpu::index::{DeviceIndex, IndexCard, IndexShape};
    use ot_engine_gpu::runtime;
    use ot_engine_gpu::{EvictingGovernor, ModelId};
    use ot_engine_live::voiceprint::device::{
        CANDIDATES, DeviceError, DeviceMatrices, DeviceMatrix,
    };
    use ot_engine_live::voiceprint::source::DIM;

    use crate::card_rules::CardRules;
    use crate::gpu_glue::{CardLedger, PinnedTransfers};

    /// The governor's name for every voiceprint index lease.
    const LEASE: &str = "voiceprint-index";

    /// Opens [`DeviceIndex`]es on the engine's card.
    pub(super) struct GpuMatrices {
        card: IndexCard,
        governor: Arc<EvictingGovernor>,
    }

    impl std::fmt::Debug for GpuMatrices {
        fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
            f.debug_struct("GpuMatrices").finish_non_exhaustive()
        }
    }

    impl GpuMatrices {
        /// The engine's kernel runtime on the card the card rules select (the card `card` holds).
        pub(super) fn open(
            config: &EngineConfig,
            card: &CardLedger,
            metrics: &Arc<EngineMetrics>,
        ) -> Result<Self, String> {
            let selected = CardRules::from_config(&config.gpu)
                .map_err(|e| e.to_string())?
                .resolve_system(0)
                .map_err(|e| format!("the card cannot be selected: {e}"))?;
            let runtime = runtime::open(&selected, runtime::Options::default())
                .map_err(|e| format!("the kernel runtime cannot open: {e}"))?;
            Ok(Self {
                card: IndexCard {
                    runtime: Arc::new(runtime),
                    device: Arc::clone(&card.device),
                    sink: Arc::new(PinnedTransfers {
                        meter: TransferMeter::new(Arc::clone(metrics)),
                        job: None,
                        kind: TransferKind::Other,
                        stage: StageName::Embed,
                    }),
                },
                governor: Arc::clone(&card.governor),
            })
        }
    }

    impl DeviceMatrices for GpuMatrices {
        fn open(&self, capacity: usize) -> Result<Box<dyn DeviceMatrix>, DeviceError> {
            DeviceIndex::new(
                &self.card,
                self.governor.as_ref(),
                &ModelId::new(LEASE),
                IndexShape {
                    capacity,
                    dim: DIM,
                    k: CANDIDATES,
                },
            )
            .map(|index| Box::new(GpuMatrix(index)) as Box<dyn DeviceMatrix>)
            .map_err(|e| DeviceError(e.to_string()))
        }
    }

    #[derive(Debug)]
    struct GpuMatrix(DeviceIndex);

    impl DeviceMatrix for GpuMatrix {
        fn capacity(&self) -> usize {
            self.0.shape().capacity
        }

        fn write(&mut self, first: usize, rows: &[f32]) -> Result<(), DeviceError> {
            self.0
                .write(first, rows)
                .map_err(|e| DeviceError(e.to_string()))
        }

        fn candidates(&mut self, queries: &[f32], k: usize) -> Result<Vec<u32>, DeviceError> {
            if k != self.0.shape().k {
                return Err(DeviceError(format!(
                    "asked for {k} candidates of a copy sized for {}",
                    self.0.shape().k
                )));
            }
            self.0
                .candidates(queries)
                .map_err(|e| DeviceError(e.to_string()))
        }
    }
}

#[cfg(test)]
mod tests {
    use ot_engine_config::{LoadInputs, MapEnv};

    use super::*;

    #[test]
    fn an_engine_without_a_card_keeps_indexes_on_the_host_whatever_the_value() {
        let mut config = ot_engine_config::load(&LoadInputs {
            operator_file: None,
            env: &MapEnv::default(),
            gpu: None,
        })
        .unwrap()
        .config;
        let metrics = Arc::new(EngineMetrics::default());
        assert_eq!(config.live.voiceprint.device_index_above_profiles, 1000);
        assert!(placement(&config, None, &metrics).is_none());
        config.live.voiceprint.device_index_above_profiles = 0;
        assert!(placement(&config, None, &metrics).is_none());
        config.live.voiceprint.device_index_above_profiles = 10_000;
        assert!(placement(&config, None, &metrics).is_none());
    }
}
