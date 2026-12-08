//! Which card the engine uses: the configured ordinal, proven by identity.
//!
//! The engine runs one process per card [MP §3.3]. Selection has two steps. From config and
//! the environment alone it refuses what is refused outright (a visibility list that names the
//! forbidden card, `none`) and works out which card the deployment expects. Then it reads the
//! ordinal's PCI address and UUID from the CUDA driver, without creating a context, looks the
//! same card up in NVML by PCI bus id, and refuses it if it is the forbidden card or is not the
//! expected one. Index arithmetic alone is never trusted: CUDA numbers devices in
//! `CUDA_DEVICE_ORDER`, whose default is `FASTEST_FIRST`, while nvidia-smi, NVML and
//! `NVIDIA_VISIBLE_DEVICES` use PCI bus order (CUDA C++ Programming Guide, "CUDA Environment
//! Variables"). On the development host `CUDA_VISIBLE_DEVICES=1` with the order unset is the
//! A6000 at 84:00, nvidia-smi's card 2, not card 1.
//!
//! A host index is checked against the NVML index, which is the nvidia-smi index only when
//! NVML sees the host's cards: a process outside a container with `NVIDIA_VISIBLE_DEVICES`
//! unset. Inside a container NVML numbers only the cards it was given (NVML API reference,
//! `nvmlDeviceGetIndex`), so a host-index rule cannot be proven there and selection fails
//! closed; name the cards by PCI bus id or UUID instead. [`SelectedDevice`] has private
//! fields, so the only way to open a device is through [`DeviceSelection::resolve`].

use std::path::Path;

use crate::card::{CardRef, CudaIdentity, VerifiedCard};
use crate::{DriverIdentity, GpuError, NvmlLib, NvmlSource};

/// The `[gpu]` device keys of the engine config.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DeviceSelection {
    /// The CUDA ordinal inside this process.
    pub ordinal: u32,
    /// The card the deployment says this ordinal is. A PCI bus id or UUID proves the card on
    /// its own; a host index must agree with any remapping in the environment.
    pub declared: Option<CardRef>,
    /// The card selection refuses; `None` turns the refusal off.
    pub forbidden: Option<CardRef>,
}

impl DeviceSelection {
    /// `ordinal`, nothing declared and nothing refused: which cards a deployment may not open is
    /// its configuration's (`gpu.forbidden`), never a built-in card.
    pub fn new(ordinal: u32) -> Self {
        Self {
            ordinal,
            declared: None,
            forbidden: None,
        }
    }
}

/// The device-visibility variables, as read from the environment.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct VisibleDevices {
    /// `NVIDIA_VISIBLE_DEVICES`: the host cards the container runtime exposes.
    pub nvidia: Option<String>,
    /// `CUDA_VISIBLE_DEVICES`: the subset and order CUDA shows this process.
    pub cuda: Option<String>,
    /// `CUDA_DEVICE_ORDER`: `PCI_BUS_ID`, or CUDA's `FASTEST_FIRST` when unset.
    pub order: Option<String>,
    /// Whether this process runs in a container, where NVML numbers only the given cards.
    pub in_container: bool,
}

impl VisibleDevices {
    /// Read the variables from this process's environment.
    pub fn from_env() -> Self {
        Self {
            nvidia: std::env::var("NVIDIA_VISIBLE_DEVICES").ok(),
            cuda: std::env::var("CUDA_VISIBLE_DEVICES").ok(),
            order: std::env::var("CUDA_DEVICE_ORDER").ok(),
            in_container: Path::new("/.dockerenv").exists()
                || Path::new("/run/.containerenv").exists(),
        }
    }

    /// Whether NVML's index is the host's nvidia-smi index here.
    fn host_view(&self) -> bool {
        self.nvidia.is_none() && !self.in_container
    }

    fn pci_order(&self) -> bool {
        self.order.as_deref().map(str::trim) == Some("PCI_BUS_ID")
    }
}

/// A device that passed selection: the only input [`crate::CudaDevice::open`] accepts.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SelectedDevice {
    ordinal: u32,
    card: VerifiedCard,
}

impl SelectedDevice {
    /// The CUDA ordinal inside this process.
    pub fn ordinal(&self) -> u32 {
        self.ordinal
    }

    /// The host card, when it is known.
    pub fn host_index(&self) -> Option<u32> {
        self.card.host_index
    }

    /// The card's identity, as the driver and NVML reported it.
    pub fn card(&self) -> &VerifiedCard {
        &self.card
    }
}

/// One entry of a visibility list.
#[derive(Debug, Clone, PartialEq, Eq)]
enum Entry {
    Index(u32),
    /// A UUID or MIG name.
    Opaque(String),
}

/// What a visibility variable does to the ordinal it is applied to.
#[derive(Debug, Clone, PartialEq, Eq)]
enum Mapping {
    /// Unset, empty after trimming, or `all`: ordinals pass through.
    PassThrough,
    /// `none` or `void`: no device at all (`void` only for `CUDA_VISIBLE_DEVICES`; see
    /// [`parse_nvidia`]).
    NoDevices,
    List(Vec<Entry>),
}

fn parse(value: Option<&str>) -> Mapping {
    let Some(value) = value.map(str::trim) else {
        return Mapping::PassThrough;
    };
    match value {
        "" | "all" => Mapping::PassThrough,
        "none" | "void" => Mapping::NoDevices,
        list => Mapping::List(
            list.split(',')
                .map(str::trim)
                .map(|e| {
                    e.parse::<u32>()
                        .map_or_else(|_| Entry::Opaque(e.to_owned()), Entry::Index)
                })
                .collect(),
        ),
    }
}

/// `NVIDIA_VISIBLE_DEVICES` as the container toolkit means it. `void` is the toolkit's "act as
/// plain runc": with CDI injection (docker `--gpus`, compose `devices`) the device request has
/// already put the card in the container and the variable is set to `void` so the runtime does
/// not inject it twice. It says nothing about what CUDA sees, which never reads this variable
/// (NVIDIA Container Toolkit docs, "Specialized Configurations with Docker",
/// `NVIDIA_VISIBLE_DEVICES`). Every other value parses as [`parse`] does.
fn parse_nvidia(value: Option<&str>) -> Mapping {
    match value.map(str::trim) {
        Some("void") => Mapping::PassThrough,
        other => parse(other),
    }
}

fn apply(mapping: &Mapping, index: u32, ordinal: u32) -> Result<Entry, GpuError> {
    match mapping {
        Mapping::PassThrough => Ok(Entry::Index(index)),
        Mapping::NoDevices => Err(GpuError::NoDevice {
            ordinal,
            visible: 0,
        }),
        Mapping::List(entries) => usize::try_from(index)
            .ok()
            .and_then(|i| entries.get(i))
            .cloned()
            .ok_or(GpuError::NoDevice {
                ordinal,
                visible: u32::try_from(entries.len()).unwrap_or(u32::MAX),
            }),
    }
}

/// The card a visibility entry names, if it names one: a MIG name does not.
fn named(entry: Entry) -> Option<CardRef> {
    match entry {
        Entry::Index(h) => Some(CardRef::HostIndex(h)),
        Entry::Opaque(name) => name.parse().ok(),
    }
}

impl DeviceSelection {
    /// Resolve the ordinal on this host: the environment, the CUDA driver and NVML.
    ///
    /// # Errors
    ///
    /// As [`Self::resolve`]; [`GpuError::Nvml`] when NVML is present but fails to start.
    pub fn resolve_system(&self) -> Result<SelectedDevice, GpuError> {
        self.resolve_system_refusing(&[])
    }

    /// [`Self::resolve_refusing`] on this host: the environment, the CUDA driver and NVML.
    ///
    /// # Errors
    ///
    /// As [`Self::resolve_refusing`]; [`GpuError::Nvml`] when NVML is present but fails to start.
    pub fn resolve_system_refusing(
        &self,
        forbidden: &[CardRef],
    ) -> Result<SelectedDevice, GpuError> {
        let nvml = NvmlLib::load()?;
        let nvml = nvml.as_ref().map(|n| n as &dyn NvmlSource);
        self.resolve_refusing(
            forbidden,
            &VisibleDevices::from_env(),
            &DriverIdentity,
            nvml,
        )
    }

    /// [`Self::resolve`] once per card of `forbidden`, each as the selection's forbidden card,
    /// so the device is returned only if it is none of them (and the declared card, when one is
    /// declared); with `forbidden` empty, [`Self::resolve`] as it is.
    ///
    /// # Errors
    ///
    /// As [`Self::resolve`], for the first rule the device breaks.
    pub fn resolve_refusing(
        &self,
        forbidden: &[CardRef],
        env: &VisibleDevices,
        cuda: &dyn CudaIdentity,
        nvml: Option<&dyn NvmlSource>,
    ) -> Result<SelectedDevice, GpuError> {
        let mut selected = None;
        for rule in forbidden {
            let one = Self {
                forbidden: Some(rule.clone()),
                ..self.clone()
            };
            selected = Some(one.resolve(env, cuda, nvml)?);
        }
        match selected {
            Some(device) => Ok(device),
            None => self.resolve(env, cuda, nvml),
        }
    }

    /// Prove which card the ordinal is and refuse it if the config says so.
    ///
    /// The environment is checked first, with no driver call; then the CUDA driver's PCI
    /// address and UUID for the ordinal are matched with NVML's card at that address.
    ///
    /// # Errors
    ///
    /// - [`GpuError::NoDevice`] when no device is visible at the ordinal.
    /// - [`GpuError::RefusedHostCard`] when the ordinal is the forbidden card.
    /// - [`GpuError::CardMismatch`] when the ordinal is not the card the config or the
    ///   environment names, as when `CUDA_VISIBLE_DEVICES` holds indices and
    ///   `CUDA_DEVICE_ORDER` is not `PCI_BUS_ID`.
    /// - [`GpuError::UnverifiableDevice`] when a rule cannot be decided: a host index without
    ///   the host's NVML numbering, NVML and CUDA disagreeing, or a declared host index the
    ///   environment contradicts.
    /// - A failed driver or NVML call.
    pub fn resolve(
        &self,
        env: &VisibleDevices,
        cuda: &dyn CudaIdentity,
        nvml: Option<&dyn NvmlSource>,
    ) -> Result<SelectedDevice, GpuError> {
        let expected = self.expected(env)?;
        let found = cuda.card(self.ordinal)?;
        let listed = match nvml {
            Some(nvml) => nvml.card_by_pci(found.pci)?,
            None => None,
        };
        if let Some(l) = &listed
            && (l.pci != found.pci || !l.uuid.eq_ignore_ascii_case(&found.uuid))
        {
            return self.unverifiable(format!(
                "CUDA reports {} at PCI {} but NVML reports {} there",
                found.uuid, found.pci, l.uuid
            ));
        }
        let card = VerifiedCard {
            host_index: listed.filter(|_| env.host_view()).map(|l| l.index),
            pci: found.pci,
            uuid: found.uuid,
            name: found.name,
        };
        if let Some(rule) = &self.forbidden {
            match card.is(rule) {
                Some(false) => {}
                Some(true) => return self.refused(card.to_string(), rule),
                None => return self.unproven(rule, env, nvml.is_some()),
            }
        }
        for want in &expected {
            match card.is(want) {
                Some(true) => {}
                Some(false) => {
                    let hint = if matches!(want, CardRef::HostIndex(_)) && !env.pci_order() {
                        "; CUDA numbers devices in CUDA_DEVICE_ORDER (unset means FASTEST_FIRST), \
                         not in nvidia-smi's PCI order: set CUDA_DEVICE_ORDER=PCI_BUS_ID"
                    } else {
                        ""
                    };
                    return Err(GpuError::CardMismatch {
                        ordinal: self.ordinal,
                        expected: want.to_string(),
                        actual: card.to_string(),
                        hint: hint.to_owned(),
                    });
                }
                None => return self.unproven(want, env, nvml.is_some()),
            }
        }
        Ok(SelectedDevice {
            ordinal: self.ordinal,
            card,
        })
    }

    /// The cards the ordinal must be, from config and environment; refuses outright when the
    /// environment itself names the forbidden card.
    fn expected(&self, env: &VisibleDevices) -> Result<Vec<CardRef>, GpuError> {
        let cuda = parse(env.cuda.as_deref());
        let nvidia = parse_nvidia(env.nvidia.as_deref());
        let remapped = !matches!(
            (&cuda, &nvidia),
            (Mapping::PassThrough, Mapping::PassThrough)
        );
        let entry = match apply(&cuda, self.ordinal, self.ordinal)? {
            Entry::Index(i) => apply(&nvidia, i, self.ordinal)?,
            opaque @ Entry::Opaque(_) => opaque,
        };
        // Pass-through in a container says nothing about the host's numbering.
        let from_env = named(entry).filter(|_| remapped || env.host_view());
        if let (Some(rule), Some(named)) = (&self.forbidden, &from_env)
            && rule == named
        {
            return self.refused(format!("{named} by the visibility variables"), rule);
        }
        Ok(match (&self.declared, from_env) {
            (Some(pin @ (CardRef::Pci(_) | CardRef::Uuid(_))), _) => vec![pin.clone()],
            (Some(CardRef::HostIndex(d)), Some(CardRef::HostIndex(h))) if remapped && h != *d => {
                return self.unverifiable(format!(
                    "the environment maps it to host card {h} but config declares {d}"
                ));
            }
            (Some(declared), Some(env_uuid @ CardRef::Uuid(_))) => {
                vec![declared.clone(), env_uuid]
            }
            (Some(declared), _) => vec![declared.clone()],
            (None, from_env) => from_env.into_iter().collect(),
        })
    }

    fn refused<T>(&self, card: String, rule: &CardRef) -> Result<T, GpuError> {
        Err(GpuError::RefusedHostCard {
            ordinal: self.ordinal,
            card,
            rule: format!("refuses {rule}"),
        })
    }

    fn unproven<T>(
        &self,
        rule: &CardRef,
        env: &VisibleDevices,
        has_nvml: bool,
    ) -> Result<T, GpuError> {
        let why = if !env.host_view() {
            "NVML numbers only the cards this container or NVIDIA_VISIBLE_DEVICES gives it; \
             name the card by PCI bus id or UUID"
        } else if has_nvml {
            "NVML lists no card at the CUDA device's PCI address"
        } else {
            "NVML is not available to look the card up"
        };
        self.unverifiable(format!("cannot tell whether it is {rule}: {why}"))
    }

    fn unverifiable<T>(&self, reason: String) -> Result<T, GpuError> {
        Err(GpuError::UnverifiableDevice {
            ordinal: self.ordinal,
            reason,
        })
    }
}
