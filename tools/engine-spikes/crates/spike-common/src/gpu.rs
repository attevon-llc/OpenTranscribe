//! GPU target guard.
//!
//! Every GPU spike runs on exactly one physical card, named by `CUDA_VISIBLE_DEVICES` as a
//! single integer. NVML numbers devices in PCI bus order while CUDA's default order is
//! fastest-first, so the run also requires `CUDA_DEVICE_ORDER=PCI_BUS_ID`; without it the same
//! integer can name two different cards. Indices in `OT_FORBIDDEN_GPUS` (default `0`) are
//! refused: GPU 0 on this host runs unrelated work and is never a target.

use crate::error::{Result, SpikeError};

/// The default set of cards no spike may use.
const DEFAULT_FORBIDDEN: &str = "0";

/// The physical card a spike runs on (NVML / `nvidia-smi` index).
#[derive(Debug, Clone, Copy, PartialEq, Eq, serde::Serialize)]
pub struct GpuTarget {
    /// Physical index in PCI bus order. Inside the process the card is CUDA ordinal 0.
    pub physical_index: u32,
}

impl GpuTarget {
    /// Resolve the target from the process environment.
    ///
    /// # Errors
    ///
    /// Returns [`SpikeError::GpuTarget`] when the environment does not name exactly one
    /// allowed card in PCI bus order.
    pub fn from_process_env() -> Result<Self> {
        Self::from_env(|name| std::env::var(name).ok())
    }

    /// Resolve the target from an environment lookup (injectable for tests).
    ///
    /// # Errors
    ///
    /// Returns [`SpikeError::GpuTarget`] when `CUDA_VISIBLE_DEVICES` is not a single integer,
    /// `CUDA_DEVICE_ORDER` is not `PCI_BUS_ID`, or the index is forbidden.
    pub fn from_env(env: impl Fn(&str) -> Option<String>) -> Result<Self> {
        let visible = env("CUDA_VISIBLE_DEVICES").ok_or_else(|| {
            SpikeError::GpuTarget("CUDA_VISIBLE_DEVICES is not set; name one card".into())
        })?;
        let physical_index = visible.trim().parse::<u32>().map_err(|_| {
            SpikeError::GpuTarget(format!(
                "CUDA_VISIBLE_DEVICES={visible:?} is not a single integer index"
            ))
        })?;
        if env("CUDA_DEVICE_ORDER").as_deref() != Some("PCI_BUS_ID") {
            return Err(SpikeError::GpuTarget(
                "CUDA_DEVICE_ORDER must be PCI_BUS_ID so the CUDA and NVML indices agree".into(),
            ));
        }
        let forbidden = env("OT_FORBIDDEN_GPUS").unwrap_or_else(|| DEFAULT_FORBIDDEN.to_owned());
        if parse_index_list(&forbidden)?.contains(&physical_index) {
            return Err(SpikeError::GpuTarget(format!(
                "GPU {physical_index} is in OT_FORBIDDEN_GPUS ({forbidden})"
            )));
        }
        Ok(Self { physical_index })
    }
}

fn parse_index_list(list: &str) -> Result<Vec<u32>> {
    list.split(',')
        .map(str::trim)
        .filter(|part| !part.is_empty())
        .map(|part| {
            part.parse::<u32>().map_err(|_| {
                SpikeError::GpuTarget(format!(
                    "OT_FORBIDDEN_GPUS entry {part:?} is not an integer"
                ))
            })
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn env_of<'a>(pairs: &'a [(&'a str, &'a str)]) -> impl Fn(&str) -> Option<String> + 'a {
        move |name| {
            pairs
                .iter()
                .find(|(key, _)| *key == name)
                .map(|(_, value)| (*value).to_owned())
        }
    }

    #[test]
    fn accepts_a_single_allowed_card() {
        let env = env_of(&[
            ("CUDA_VISIBLE_DEVICES", "1"),
            ("CUDA_DEVICE_ORDER", "PCI_BUS_ID"),
        ]);
        assert_eq!(GpuTarget::from_env(env).unwrap().physical_index, 1);
    }

    #[test]
    fn refuses_gpu_zero_by_default() {
        let env = env_of(&[
            ("CUDA_VISIBLE_DEVICES", "0"),
            ("CUDA_DEVICE_ORDER", "PCI_BUS_ID"),
        ]);
        assert!(matches!(
            GpuTarget::from_env(env),
            Err(SpikeError::GpuTarget(_))
        ));
    }

    #[test]
    fn refuses_a_list_and_an_unset_variable() {
        let list = env_of(&[
            ("CUDA_VISIBLE_DEVICES", "1,2"),
            ("CUDA_DEVICE_ORDER", "PCI_BUS_ID"),
        ]);
        assert!(GpuTarget::from_env(list).is_err());
        assert!(GpuTarget::from_env(env_of(&[])).is_err());
    }

    #[test]
    fn refuses_a_default_device_order() {
        let env = env_of(&[("CUDA_VISIBLE_DEVICES", "1")]);
        assert!(GpuTarget::from_env(env).is_err());
    }

    #[test]
    fn forbidden_list_is_overridable_but_still_enforced() {
        let env = env_of(&[
            ("CUDA_VISIBLE_DEVICES", "2"),
            ("CUDA_DEVICE_ORDER", "PCI_BUS_ID"),
            ("OT_FORBIDDEN_GPUS", "0, 2"),
        ]);
        assert!(GpuTarget::from_env(env).is_err());
    }
}
