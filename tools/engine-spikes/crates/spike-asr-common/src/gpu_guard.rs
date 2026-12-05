//! The GPU-0 guard. Root `CLAUDE.md`: GPU 0 runs unrelated work and is never a target.
//!
//! Every GPU spike calls [`GpuTarget::from_env`] before it touches CUDA. It refuses to run when
//! `CUDA_VISIBLE_DEVICES` is unset (the process would see every card, GPU 0 included) or when any
//! listed device resolves to a physical index in `OT_FORBIDDEN_GPUS` (default `0`, the same
//! variable and default as `scripts/run_benchmark.py`).

use std::collections::BTreeSet;

use nvml_wrapper::Nvml;

/// Environment variable naming the physical GPU indices a spike must never use.
pub const FORBIDDEN_ENV: &str = "OT_FORBIDDEN_GPUS";
/// Environment variable CUDA reads to choose the visible devices.
pub const VISIBLE_ENV: &str = "CUDA_VISIBLE_DEVICES";

/// Why a spike refused to start on a GPU.
#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum GuardError {
    /// `CUDA_VISIBLE_DEVICES` is unset or empty: the process would see GPU 0.
    #[error(
        "{VISIBLE_ENV} is not set; run with e.g. {VISIBLE_ENV}=1 so only the intended card is visible"
    )]
    VisibleDevicesUnset,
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
    /// Resolves and checks `CUDA_VISIBLE_DEVICES` against `OT_FORBIDDEN_GPUS`.
    ///
    /// # Errors
    /// Any [`GuardError`]; the caller must exit without touching CUDA.
    pub fn from_env() -> Result<Self, GuardError> {
        let visible = std::env::var(VISIBLE_ENV).unwrap_or_default();
        let refs = parse_visible(&visible)?;
        let forbidden = parse_forbidden(std::env::var(FORBIDDEN_ENV).ok().as_deref())?;
        let physical = resolve(&refs)?;
        check_allowed(&physical, &forbidden)?;
        let physical_index = *physical.first().ok_or(GuardError::VisibleDevicesUnset)?;
        Ok(Self {
            physical_index,
            visible,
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
}
