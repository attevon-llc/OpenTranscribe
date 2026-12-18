//! Which physical card a CUDA ordinal is, by identity rather than by index.
//!
//! CUDA numbers devices in the order `CUDA_DEVICE_ORDER` names, and the default is
//! `FASTEST_FIRST`; nvidia-smi, NVML and the container runtime's `NVIDIA_VISIBLE_DEVICES` number
//! them by PCI bus id (CUDA C++ Programming Guide, "CUDA Environment Variables"). On a host
//! with mixed cards the two orders differ, so an index never proves a card. The PCI address and
//! the UUID do: the CUDA driver reports both for an ordinal without creating a context
//! (`cuDeviceGetAttribute(CU_DEVICE_ATTRIBUTE_PCI_*)`, `cuDeviceGetUuid`), and NVML finds the
//! same card by PCI bus id (`nvmlDeviceGetHandleByPciBusId_v2`) and reports its NVML index
//! (`nvmlDeviceGetIndex`), which is the index nvidia-smi prints.

use std::fmt;
use std::str::FromStr;

use crate::GpuError;

/// A PCI address in NVML's `domain:bus:device.function` form; GPUs are function 0.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct PciAddress {
    /// PCI domain.
    pub domain: u32,
    /// Bus number.
    pub bus: u32,
    /// Device number on the bus.
    pub device: u32,
}

impl fmt::Display for PciAddress {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "{:08x}:{:02x}:{:02x}.0",
            self.domain, self.bus, self.device
        )
    }
}

impl FromStr for PciAddress {
    type Err = String;

    /// `[domain:]bus:device[.0]` in hex: NVML's `00000000:04:00.0`, CUDA's `0000:04:00.0`
    /// and nvidia-smi's forms all parse to the same address.
    fn from_str(s: &str) -> Result<Self, Self::Err> {
        let bad = || format!("`{s}` is not a PCI bus id like 00000000:04:00.0");
        let (rest, function) = s.trim().rsplit_once('.').unwrap_or((s.trim(), "0"));
        if function != "0" {
            return Err(bad());
        }
        let hex = |v: &str| u32::from_str_radix(v, 16).map_err(|_| bad());
        let parts: Vec<&str> = rest.split(':').collect();
        match parts.as_slice() {
            [domain, bus, device] => Ok(Self {
                domain: hex(domain)?,
                bus: hex(bus)?,
                device: hex(device)?,
            }),
            [bus, device] => Ok(Self {
                domain: 0,
                bus: hex(bus)?,
                device: hex(device)?,
            }),
            _ => Err(bad()),
        }
    }
}

/// A way to name one card.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CardRef {
    /// The nvidia-smi (NVML) index on the host.
    HostIndex(u32),
    /// The card's PCI address.
    Pci(PciAddress),
    /// The card's `GPU-...` UUID, compared without regard to case.
    Uuid(String),
}

impl fmt::Display for CardRef {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::HostIndex(i) => write!(f, "host card {i}"),
            Self::Pci(p) => write!(f, "the card at PCI {p}"),
            Self::Uuid(u) => write!(f, "the card {u}"),
        }
    }
}

impl FromStr for CardRef {
    type Err = String;

    /// A bare number is a host index, `GPU-...` a UUID, anything with a colon a PCI bus id.
    fn from_str(s: &str) -> Result<Self, Self::Err> {
        let s = s.trim();
        if let Ok(i) = s.parse::<u32>() {
            return Ok(Self::HostIndex(i));
        }
        if s.len() > 4 && s[..4].eq_ignore_ascii_case("GPU-") {
            return Ok(Self::Uuid(s.to_owned()));
        }
        if s.contains(':') {
            return s.parse().map(Self::Pci);
        }
        Err(format!(
            "`{s}` names no card: use a host index, a PCI bus id or a GPU- UUID"
        ))
    }
}

/// What the CUDA driver says an ordinal is.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CudaCard {
    /// The card's PCI address.
    pub pci: PciAddress,
    /// `GPU-xxxxxxxx-...`, in NVML's form.
    pub uuid: String,
    /// Marketing name.
    pub name: String,
    /// Streaming multiprocessors (`CU_DEVICE_ATTRIBUTE_MULTIPROCESSOR_COUNT`).
    pub sm_count: u32,
}

/// What NVML says the card at a PCI address is.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct NvmlCard {
    /// The NVML index: the nvidia-smi index when NVML sees the host's cards.
    pub index: u32,
    /// The card's PCI address.
    pub pci: PciAddress,
    /// `GPU-xxxxxxxx-...`.
    pub uuid: String,
    /// Marketing name.
    pub name: String,
}

/// Reads an ordinal's identity from the CUDA driver. The real one creates no context; the
/// fake in `crate::fake` serves the tests.
pub trait CudaIdentity: Send + Sync {
    /// The card at `ordinal` in this process's CUDA numbering.
    ///
    /// # Errors
    ///
    /// [`GpuError::NoDevice`] when no device is at the ordinal; a failed driver call.
    fn card(&self, ordinal: u32) -> Result<CudaCard, GpuError>;
}

/// The card a selection settled on, proven by identity.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct VerifiedCard {
    /// The card's PCI address.
    pub pci: PciAddress,
    /// `GPU-xxxxxxxx-...`.
    pub uuid: String,
    /// Marketing name.
    pub name: String,
    /// The nvidia-smi index, when NVML sees the host's cards and listed this one.
    pub host_index: Option<u32>,
}

impl VerifiedCard {
    /// Whether this is the card `card` names; `None` when that cannot be decided (a host index
    /// without the host's NVML numbering).
    pub(crate) fn is(&self, card: &CardRef) -> Option<bool> {
        match card {
            CardRef::HostIndex(i) => self.host_index.map(|h| h == *i),
            CardRef::Pci(p) => Some(self.pci == *p),
            CardRef::Uuid(u) => Some(self.uuid.eq_ignore_ascii_case(u)),
        }
    }
}

impl fmt::Display for VerifiedCard {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{} at PCI {} ({}", self.name, self.pci, self.uuid)?;
        match self.host_index {
            Some(h) => write!(f, ", host card {h})"),
            None => write!(f, ", host index unknown)"),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cuda_and_nvml_bus_id_forms_are_one_address() {
        let nvml: PciAddress = "00000000:84:00.0".parse().unwrap();
        let cuda: PciAddress = "0000:84:00.0".parse().unwrap();
        assert_eq!(nvml, cuda);
        assert_eq!(nvml.to_string(), "00000000:84:00.0");
        assert_eq!("84:00".parse::<PciAddress>().unwrap(), nvml);
        assert!("0000:84:00.1".parse::<PciAddress>().is_err());
        assert!("zz:00.0".parse::<PciAddress>().is_err());
    }

    #[test]
    fn card_refs_parse_by_shape() {
        assert_eq!("0".parse::<CardRef>().unwrap(), CardRef::HostIndex(0));
        assert!(matches!(
            "00000000:03:00.0".parse::<CardRef>().unwrap(),
            CardRef::Pci(PciAddress { bus: 3, .. })
        ));
        assert_eq!(
            "GPU-2ca96ee7".parse::<CardRef>().unwrap(),
            CardRef::Uuid("GPU-2ca96ee7".to_owned())
        );
        assert!("fastest".parse::<CardRef>().is_err());
    }
}
