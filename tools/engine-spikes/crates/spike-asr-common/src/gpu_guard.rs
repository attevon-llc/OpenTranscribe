//! The GPU-0 guard. Root `CLAUDE.md`: GPU 0 runs unrelated work and is never a target.
//!
//! Every GPU spike calls [`GpuTarget::from_env`] before it touches CUDA. It refuses to run when
//! `CUDA_DEVICE_ORDER` is not `PCI_BUS_ID` (otherwise indices do not match `nvidia-smi`), when
//! `CUDA_VISIBLE_DEVICES` is unset (the process would see every card, GPU 0 included) or when any
//! listed device resolves to a physical index in `OT_FORBIDDEN_GPUS` (default `0`, the same
//! variable and default as `scripts/bench/run_benchmark.py`).

use std::collections::BTreeSet;

use nvml_wrapper::Nvml;

/// Environment variable naming the physical GPU indices a spike must never use.
pub const FORBIDDEN_ENV: &str = "OT_FORBIDDEN_GPUS";
/// Environment variable that sets CUDA's device numbering.
pub const ORDER_ENV: &str = "CUDA_DEVICE_ORDER";
/// The only accepted value of [`ORDER_ENV`].
pub const PCI_ORDER: &str = "PCI_BUS_ID";
/// Environment variable CUDA reads to choose the visible devices.
pub const VISIBLE_ENV: &str = "CUDA_VISIBLE_DEVICES";

/// Why a spike refused to start on a GPU.
#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum GuardError {
    /// `CUDA_VISIBLE_DEVICES` is unset or empty: the process would see GPU 0.
    #[error(
        "{VISIBLE_ENV} is not set; run with e.g. {ORDER_ENV}={PCI_ORDER} {VISIBLE_ENV}=1 so only the intended card is visible"
    )]
    VisibleDevicesUnset,
    /// `CUDA_DEVICE_ORDER` is not `PCI_BUS_ID`: CUDA indices would not match `nvidia-smi`.
    #[error(
        "{ORDER_ENV} must be {PCI_ORDER} (got {0:?}); set {ORDER_ENV}={PCI_ORDER} because CUDA's default order is fastest-first, so {VISIBLE_ENV} indices otherwise do not match nvidia-smi and can select the wrong card"
    )]
    DeviceOrder(Option<String>),
    /// A device entry is neither an index nor a `GPU-`/`MIG-` UUID.
    #[error("cannot parse {VISIBLE_ENV} entry {0:?}")]
    BadEntry(String),
    /// A listed device is a forbidden physical GPU.
    #[error("physical GPU {0} is forbidden by {FORBIDDEN_ENV}; this spike never targets it")]
    Forbidden(u32),
    /// `OT_FORBIDDEN_GPUS` holds something that is not a comma-separated list of indices.
    #[error("cannot parse {FORBIDDEN_ENV} entry {0:?}")]
    BadForbidden(String),
    /// NVML could not resolve a UUID entry or the device.
    #[error("NVML: {0}")]
    Nvml(String),
}

/// One entry of `CUDA_VISIBLE_DEVICES`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum DeviceRef {
    /// A physical index.
    Index(u32),
    /// A `GPU-...` or `MIG-...` UUID.
    Uuid(String),
}

/// Parses `CUDA_VISIBLE_DEVICES`.
///
/// # Errors
/// [`GuardError::VisibleDevicesUnset`] for an empty value, [`GuardError::BadEntry`] for an
/// unparseable entry.
pub fn parse_visible(raw: &str) -> Result<Vec<DeviceRef>, GuardError> {
    let entries: Vec<&str> = raw
        .split(',')
        .map(str::trim)
        .filter(|e| !e.is_empty())
        .collect();
    if entries.is_empty() {
        return Err(GuardError::VisibleDevicesUnset);
    }
    entries
        .into_iter()
        .map(|entry| {
            if entry.starts_with("GPU-") || entry.starts_with("MIG-") {
                Ok(DeviceRef::Uuid(entry.to_owned()))
            } else {
                entry
                    .parse()
                    .map(DeviceRef::Index)
                    .map_err(|_| GuardError::BadEntry(entry.to_owned()))
            }
        })
        .collect()
}

/// Requires `CUDA_DEVICE_ORDER` to be exactly `PCI_BUS_ID`.
///
/// # Errors
/// [`GuardError::DeviceOrder`] for an unset or different value.
pub fn check_order(order: Option<&str>) -> Result<(), GuardError> {
    match order {
        Some(PCI_ORDER) => Ok(()),
        other => Err(GuardError::DeviceOrder(other.map(str::to_owned))),
    }
}

/// Parses `OT_FORBIDDEN_GPUS` (default `0`).
///
/// # Errors
/// [`GuardError::BadForbidden`] for an entry that is not an index.
pub fn parse_forbidden(raw: Option<&str>) -> Result<BTreeSet<u32>, GuardError> {
    raw.unwrap_or("0")
        .split(',')
        .map(str::trim)
        .filter(|e| !e.is_empty())
        .map(|e| {
            e.parse()
                .map_err(|_| GuardError::BadForbidden(e.to_owned()))
        })
        .collect()
}

/// Rejects the first resolved physical index that is forbidden.
///
/// # Errors
/// [`GuardError::Forbidden`] naming the index.
pub fn check_allowed(physical: &[u32], forbidden: &BTreeSet<u32>) -> Result<(), GuardError> {
    match physical.iter().find(|index| forbidden.contains(index)) {
        Some(index) => Err(GuardError::Forbidden(*index)),
        None => Ok(()),
    }
}

/// The physical GPU a spike runs on, after the guard passed.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GpuTarget {
    /// Physical (NVML) index of the first visible device, which is CUDA ordinal 0.
    pub physical_index: u32,
    /// The raw `CUDA_VISIBLE_DEVICES` value.
    pub visible: String,
}

impl GpuTarget {
    /// Resolves and checks the process environment.
    ///
    /// # Errors
    /// Any [`GuardError`]; the caller must exit without touching CUDA.
    pub fn from_env() -> Result<Self, GuardError> {
        Self::from_values(
            &std::env::var(VISIBLE_ENV).unwrap_or_default(),
            std::env::var(ORDER_ENV).ok().as_deref(),
            std::env::var(FORBIDDEN_ENV).ok().as_deref(),
        )
    }

    /// Checks `CUDA_DEVICE_ORDER` and `CUDA_VISIBLE_DEVICES` against `OT_FORBIDDEN_GPUS`,
    /// with the values passed in.
    ///
    /// # Errors
    /// Any [`GuardError`].
    pub fn from_values(
        visible: &str,
        order: Option<&str>,
        forbidden: Option<&str>,
    ) -> Result<Self, GuardError> {
        check_order(order)?;
        let refs = parse_visible(visible)?;
        let forbidden = parse_forbidden(forbidden)?;
        let physical = resolve(&refs)?;
        check_allowed(&physical, &forbidden)?;
        let physical_index = *physical.first().ok_or(GuardError::VisibleDevicesUnset)?;
        Ok(Self {
            physical_index,
            visible: visible.to_owned(),
        })
    }
}

fn resolve(refs: &[DeviceRef]) -> Result<Vec<u32>, GuardError> {
    let mut nvml = None;
    let mut out = Vec::with_capacity(refs.len());
    for entry in refs {
        match entry {
            DeviceRef::Index(index) => out.push(*index),
            DeviceRef::Uuid(uuid) => {
                if nvml.is_none() {
                    nvml = Some(Nvml::init().map_err(|e| GuardError::Nvml(e.to_string()))?);
                }
                let nvml = nvml
                    .as_ref()
                    .ok_or_else(|| GuardError::Nvml("NVML not initialised".into()))?;
                let device = nvml
                    .device_by_uuid(uuid.clone())
                    .map_err(|e| GuardError::Nvml(e.to_string()))?;
                out.push(
                    device
                        .index()
                        .map_err(|e| GuardError::Nvml(e.to_string()))?,
                );
            }
        }
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unset_or_blank_is_refused() {
        assert_eq!(parse_visible(""), Err(GuardError::VisibleDevicesUnset));
        assert_eq!(parse_visible(" , "), Err(GuardError::VisibleDevicesUnset));
    }

    #[test]
    fn indices_and_uuids_parse() {
        let parsed = parse_visible("1, GPU-abc").unwrap();
        assert_eq!(
            parsed,
            vec![DeviceRef::Index(1), DeviceRef::Uuid("GPU-abc".into())]
        );
        assert_eq!(
            parse_visible("x"),
            Err(GuardError::BadEntry("x".to_owned()))
        );
    }

    #[test]
    fn gpu_zero_is_forbidden_by_default() {
        let forbidden = parse_forbidden(None).unwrap();
        assert_eq!(
            check_allowed(&[0], &forbidden),
            Err(GuardError::Forbidden(0))
        );
        assert_eq!(
            check_allowed(&[1, 0], &forbidden),
            Err(GuardError::Forbidden(0))
        );
        assert_eq!(check_allowed(&[1, 2], &forbidden), Ok(()));
    }

    #[test]
    fn forbidden_list_is_configurable_and_validated() {
        let forbidden = parse_forbidden(Some("0, 2")).unwrap();
        assert_eq!(
            check_allowed(&[2], &forbidden),
            Err(GuardError::Forbidden(2))
        );
        assert_eq!(
            parse_forbidden(Some("0,zero")),
            Err(GuardError::BadForbidden("zero".to_owned()))
        );
    }

    #[test]
    fn order_must_be_pci_bus_id() {
        assert_eq!(
            GpuTarget::from_values("1", None, None),
            Err(GuardError::DeviceOrder(None))
        );
        assert_eq!(
            GpuTarget::from_values("1", Some("FASTEST_FIRST"), None),
            Err(GuardError::DeviceOrder(Some("FASTEST_FIRST".to_owned())))
        );
        assert_eq!(
            GpuTarget::from_values("1", Some("pci_bus_id"), None),
            Err(GuardError::DeviceOrder(Some("pci_bus_id".to_owned())))
        );
        let msg = check_order(None).unwrap_err().to_string();
        assert!(msg.contains("CUDA_DEVICE_ORDER") && msg.contains("PCI_BUS_ID"));
        assert!(msg.contains("nvidia-smi"));
    }

    #[test]
    fn pci_order_with_valid_device_passes() {
        let target = GpuTarget::from_values("1", Some("PCI_BUS_ID"), None).unwrap();
        assert_eq!(target.physical_index, 1);
        assert_eq!(
            GpuTarget::from_values("0", Some("PCI_BUS_ID"), None),
            Err(GuardError::Forbidden(0))
        );
    }
}
