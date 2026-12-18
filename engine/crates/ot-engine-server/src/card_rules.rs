//! The `[gpu] declared` and `[gpu] forbidden` keys, as the rules of `ot-engine-gpu`'s device
//! guard. The guard's own matcher decides every comparison here; this module only parses the
//! config strings with its [`CardRef`] parser and hands them to [`DeviceSelection::resolve`].

use ot_engine_config::{GpuConfig, GpuFacts};
use ot_engine_gpu::{
    CardRef, CudaIdentity, DeviceSelection, DriverIdentity, GpuError, NvmlLib, NvmlSource,
    SelectedDevice, VisibleDevices,
};

/// A `[gpu]` card key that names no card.
#[derive(Debug, thiserror::Error)]
#[error("{key} = {value:?}: {reason}")]
pub struct CardRulesError {
    /// The config key.
    key: String,
    /// The entry as written.
    value: String,
    /// What is wrong with it.
    reason: String,
}

/// The cards the engine must run on and must never open.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CardRules {
    declared: Option<CardRef>,
    forbidden: Vec<CardRef>,
}

impl CardRules {
    /// Parses `gpu.declared` (empty declares nothing) and every `gpu.forbidden` entry.
    ///
    /// # Errors
    ///
    /// [`CardRulesError`] naming the key and the entry that is not a host index, a PCI bus id
    /// or a `GPU-` UUID.
    pub fn from_config(gpu: &GpuConfig) -> Result<Self, CardRulesError> {
        let parse = |key: String, value: &str| {
            value.parse::<CardRef>().map_err(|reason| CardRulesError {
                key,
                value: value.to_owned(),
                reason,
            })
        };
        let declared = match gpu.declared.trim() {
            "" => None,
            value => Some(parse("gpu.declared".to_owned(), value)?),
        };
        let forbidden = gpu
            .forbidden
            .iter()
            .enumerate()
            .map(|(i, value)| parse(format!("gpu.forbidden[{i}]"), value))
            .collect::<Result<_, _>>()?;
        Ok(Self {
            declared,
            forbidden,
        })
    }

    /// Resolve `ordinal` against these rules: the guard runs once per forbidden card, and every
    /// run also checks the declared card, so the device is returned only if it is the declared
    /// card (when one is declared) and none of the forbidden ones.
    ///
    /// # Errors
    ///
    /// The guard's [`GpuError`]: [`GpuError::RefusedHostCard`] for a forbidden card,
    /// [`GpuError::CardMismatch`] for a card other than the declared one, and
    /// [`GpuError::UnverifiableDevice`] when a rule cannot be proven here.
    pub(crate) fn resolve(
        &self,
        ordinal: u32,
        env: &VisibleDevices,
        cuda: &dyn CudaIdentity,
        nvml: Option<&dyn NvmlSource>,
    ) -> Result<SelectedDevice, GpuError> {
        DeviceSelection {
            ordinal,
            declared: self.declared.clone(),
            forbidden: None,
        }
        .resolve_refusing(&self.forbidden, env, cuda, nvml)
    }

    /// [`Self::resolve`] on this host: the environment, the CUDA driver and NVML.
    ///
    /// # Errors
    ///
    /// As [`Self::resolve`]; [`GpuError::Nvml`] when NVML is present but fails to start.
    pub(crate) fn resolve_system(&self, ordinal: u32) -> Result<SelectedDevice, GpuError> {
        let nvml = NvmlLib::load()?;
        let nvml = nvml.as_ref().map(|n| n as &dyn NvmlSource);
        self.resolve(ordinal, &VisibleDevices::from_env(), &DriverIdentity, nvml)
    }
}

/// What `gpu.profile = "auto"` is resolved from: the name, total memory (MiB) and compute
/// capability NVML reports for the card CUDA numbers `ordinal`, the card the engine opens, and
/// the SM count the CUDA driver reports for it. `None` without NVML (the lite
/// image, a host without the driver) or without a visible device, which `auto` reads as `cpu`.
///
/// # Errors
///
/// A failed driver or NVML call, or [`GpuError::UnverifiableDevice`] when NVML does not know
/// the card CUDA reports.
pub(crate) fn card_facts(
    ordinal: u32,
    cuda: &dyn CudaIdentity,
    nvml: Option<&dyn NvmlSource>,
) -> Result<Option<GpuFacts>, GpuError> {
    let Some(nvml) = nvml else {
        return Ok(None);
    };
    let card = match cuda.card(ordinal) {
        Ok(card) => card,
        Err(GpuError::NoDevice { .. }) => return Ok(None),
        Err(e) => return Err(e),
    };
    let info = nvml
        .device(&card.uuid)?
        .ok_or_else(|| GpuError::UnverifiableDevice {
            ordinal,
            reason: format!(
                "NVML lists no card with the CUDA device's UUID {}",
                card.uuid
            ),
        })?;
    Ok(Some(GpuFacts {
        name: info.name,
        total_mb: info.total_bytes >> 20,
        compute_capability: info.compute_capability,
        sm_count: card.sm_count,
    }))
}

/// [`card_facts`] on this host: NVML first, so a host without the driver never loads CUDA.
///
/// # Errors
///
/// As [`card_facts`]; [`GpuError::Nvml`] when NVML is present but fails to start.
pub fn card_facts_system(ordinal: u32) -> Result<Option<GpuFacts>, GpuError> {
    let Some(nvml) = NvmlLib::load()? else {
        return Ok(None);
    };
    card_facts(ordinal, &DriverIdentity, Some(&nvml))
}

#[cfg(test)]
mod tests {
    use super::*;
    use ot_engine_config::{LoadInputs, MapEnv, load};
    use ot_engine_gpu::fake::{FakeCuda, FakeNvml};
    use ot_engine_gpu::nvml::NvmlDeviceInfo;
    use ot_engine_gpu::{CudaCard, NvmlCard, PciAddress};

    const A6000_03: &str = "GPU-2ca96ee7-c611-0ddb-8797-36b18f42f6d5";
    const TI_04: &str = "GPU-272aeadc-8082-a45f-3932-2624df4ec687";
    const A6000_84: &str = "GPU-5933f022-fb6f-4f45-adf9-43fb24237516";

    /// This host's cards in nvidia-smi order: index, PCI bus, UUID, name.
    const HOST: [(u32, u32, &str, &str); 3] = [
        (0, 0x03, A6000_03, "NVIDIA RTX A6000"),
        (1, 0x04, TI_04, "NVIDIA GeForce RTX 3080 Ti"),
        (2, 0x84, A6000_84, "NVIDIA RTX A6000"),
    ];

    fn pci(bus: u32) -> PciAddress {
        PciAddress {
            domain: 0,
            bus,
            device: 0,
        }
    }

    fn gpu(declared: &str, forbidden: &[&str]) -> GpuConfig {
        let loaded = load(&LoadInputs {
            operator_file: None,
            env: &MapEnv::default(),
            gpu: None,
        })
        .unwrap();
        let mut gpu = loaded.config.gpu;
        gpu.declared = declared.to_owned();
        gpu.forbidden = forbidden.iter().map(|s| (*s).to_owned()).collect();
        gpu
    }

    /// CUDA sees `host` as ordinal 0, the way `CUDA_VISIBLE_DEVICES` with PCI order would.
    fn open(rules: &CardRules, host: usize) -> Result<SelectedDevice, GpuError> {
        let (_, bus, uuid, name) = HOST[host];
        let cuda = FakeCuda::new(vec![CudaCard {
            pci: pci(bus),
            uuid: uuid.to_owned(),
            name: name.to_owned(),
            sm_count: 80,
        }]);
        let nvml = FakeNvml::with_cards(
            HOST.iter()
                .map(|&(index, bus, uuid, name)| NvmlCard {
                    index,
                    pci: pci(bus),
                    uuid: uuid.to_owned(),
                    name: name.to_owned(),
                })
                .collect(),
        );
        let env = VisibleDevices {
            cuda: Some(host.to_string()),
            order: Some("PCI_BUS_ID".to_owned()),
            ..VisibleDevices::default()
        };
        rules.resolve(0, &env, &cuda, Some(&nvml as &dyn NvmlSource))
    }

    fn rules(declared: &str, forbidden: &[&str]) -> CardRules {
        CardRules::from_config(&gpu(declared, forbidden)).unwrap()
    }

    #[test]
    fn a_declared_card_that_is_the_opened_one_passes() {
        let device = open(&rules("00000000:04:00.0", &["0"]), 1).unwrap();
        assert_eq!(device.card().uuid, TI_04);
    }

    #[test]
    fn a_declared_uuid_is_matched_without_regard_to_case() {
        let r = rules(&TI_04.to_uppercase(), &[]);
        assert_eq!(open(&r, 1).unwrap().card().uuid, TI_04);
    }

    #[test]
    fn a_declared_card_that_is_another_card_refuses() {
        let err = open(&rules(TI_04, &["0"]), 2).unwrap_err();
        let GpuError::CardMismatch {
            expected, actual, ..
        } = &err
        else {
            panic!("expected CardMismatch, got {err:?}");
        };
        assert!(
            expected.contains(TI_04) && actual.contains(A6000_84),
            "{err}"
        );
    }

    #[test]
    fn a_forbidden_card_refuses_even_when_it_is_the_declared_one() {
        let err = open(&rules("00000000:03:00.0", &["00000000:03:00.0"]), 0).unwrap_err();
        assert!(matches!(err, GpuError::RefusedHostCard { .. }), "{err:?}");
    }

    #[test]
    fn every_forbidden_entry_is_enforced_not_only_the_first() {
        let r = rules("", &["0", "00000000:84:00.0"]);
        assert!(matches!(
            open(&r, 2).unwrap_err(),
            GpuError::RefusedHostCard { .. }
        ));
        assert!(matches!(
            open(&r, 0).unwrap_err(),
            GpuError::RefusedHostCard { .. }
        ));
        assert_eq!(open(&r, 1).unwrap().card().uuid, TI_04);
    }

    #[test]
    fn an_empty_forbidden_list_and_no_declaration_open_any_card() {
        assert_eq!(open(&rules("", &[]), 0).unwrap().card().uuid, A6000_03);
    }

    #[test]
    fn malformed_ids_are_rejected_naming_the_key() {
        for (declared, forbidden, key) in [
            ("banana", vec![], "gpu.declared"),
            ("04:00.5", vec![], "gpu.declared"),
            ("", vec!["0", "x:y:z"], "gpu.forbidden[1]"),
            ("", vec![""], "gpu.forbidden[0]"),
        ] {
            let err = CardRules::from_config(&gpu(declared, &forbidden)).unwrap_err();
            assert!(err.to_string().starts_with(key), "{key}: {err}");
        }
    }

    fn info(uuid: &str, name: &str, total_mib: u64) -> NvmlDeviceInfo {
        NvmlDeviceInfo {
            name: name.to_owned(),
            uuid: uuid.to_owned(),
            total_bytes: total_mib << 20,
            compute_capability: (8, 6),
        }
    }

    fn cuda_sees(host: usize) -> FakeCuda {
        let (_, bus, uuid, name) = HOST[host];
        FakeCuda::new(vec![CudaCard {
            pci: pci(bus),
            uuid: uuid.to_owned(),
            name: name.to_owned(),
            sm_count: 80,
        }])
    }

    /// An earlier engine build read `auto` as `cpu` on the 3080 Ti because serve passed no card.
    #[test]
    fn the_facts_are_the_card_cuda_opens_as_nvml_reports_it() {
        let nvml = FakeNvml::new(vec![
            info(A6000_03, "NVIDIA RTX A6000", 49_140),
            info(TI_04, "NVIDIA GeForce RTX 3080 Ti", 12_288),
        ]);
        let facts = card_facts(0, &cuda_sees(1), Some(&nvml as &dyn NvmlSource))
            .unwrap()
            .unwrap();
        assert_eq!(facts.name, "NVIDIA GeForce RTX 3080 Ti");
        assert_eq!(facts.total_mb, 12_288);
        assert_eq!(facts.compute_capability, (8, 6));
        assert_eq!(facts.sm_count, 80);
        assert_eq!(
            ot_engine_config::resolve_profile("auto", Some(&facts)).unwrap(),
            "rtx3080ti-12g"
        );
    }

    #[test]
    fn without_nvml_or_a_visible_device_there_are_no_facts() {
        assert_eq!(card_facts(0, &cuda_sees(1), None).unwrap(), None);
        let nvml = FakeNvml::new(vec![info(TI_04, "NVIDIA GeForce RTX 3080 Ti", 12_288)]);
        let nothing = FakeCuda::new(Vec::new());
        assert_eq!(
            card_facts(0, &nothing, Some(&nvml as &dyn NvmlSource)).unwrap(),
            None
        );
    }

    #[test]
    fn a_card_nvml_does_not_know_is_an_error_not_a_cpu_profile() {
        let nvml = FakeNvml::new(vec![info(A6000_03, "NVIDIA RTX A6000", 49_140)]);
        let err = card_facts(0, &cuda_sees(1), Some(&nvml as &dyn NvmlSource)).unwrap_err();
        assert!(
            matches!(err, GpuError::UnverifiableDevice { .. }),
            "{err:?}"
        );
    }
}
