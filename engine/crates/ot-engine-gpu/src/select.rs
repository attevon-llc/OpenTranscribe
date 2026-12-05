//! Which card the engine uses, decided from config and the environment before any device is
//! opened or probed.
//!
//! The engine runs one process per card [MP §3.3]. The CUDA ordinal comes from config; the
//! host card it maps to is worked out from `NVIDIA_VISIBLE_DEVICES` (the container's view of
//! the host) and `CUDA_VISIBLE_DEVICES` (this process's view of the container), or from the
//! host index the deployment declares. A host card the config refuses is refused here, with no
//! driver or NVML call, and when the mapping cannot be proven without probing a device the
//! selection fails closed. [`SelectedDevice`] has private fields, so the only way to open a
//! device is through [`DeviceSelection::resolve`].

use crate::GpuError;

/// The `[gpu]` device keys of the engine config.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DeviceSelection {
    /// The CUDA ordinal inside this process.
    pub ordinal: u32,
    /// The host card the deployment says this ordinal is; used when the environment does not
    /// remap devices (for example `docker --gpus device=N`, which sets no variable).
    pub declared_host_index: Option<u32>,
    /// Refuse to run on host card 0.
    pub refuse_host_zero: bool,
}

/// The device-visibility variables, as read from the environment.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct VisibleDevices {
    /// `NVIDIA_VISIBLE_DEVICES`: the host cards the container runtime exposes.
    pub nvidia: Option<String>,
    /// `CUDA_VISIBLE_DEVICES`: the subset and order CUDA shows this process.
    pub cuda: Option<String>,
}

impl VisibleDevices {
    /// Read both variables from this process's environment.
    pub fn from_env() -> Self {
        Self {
            nvidia: std::env::var("NVIDIA_VISIBLE_DEVICES").ok(),
            cuda: std::env::var("CUDA_VISIBLE_DEVICES").ok(),
        }
    }
}

/// A device that passed selection: the only input [`crate::CudaDevice::open`] accepts.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct SelectedDevice {
    ordinal: u32,
    host_index: Option<u32>,
}

impl SelectedDevice {
    /// The CUDA ordinal inside this process.
    pub fn ordinal(&self) -> u32 {
        self.ordinal
    }

    /// The host card, when it is known.
    pub fn host_index(&self) -> Option<u32> {
        self.host_index
    }
}

/// One entry of a visibility list.
#[derive(Debug, Clone, PartialEq, Eq)]
enum Entry {
    Index(u32),
    /// A UUID or MIG name: naming it does not say which host index it is.
    Opaque(String),
}

/// What a visibility variable does to the ordinal it is applied to.
#[derive(Debug, Clone, PartialEq, Eq)]
enum Mapping {
    /// Unset, empty after trimming, or `all`: ordinals pass through.
    PassThrough,
    /// `none` or `void`: no device at all.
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

/// Where an ordinal stands after one mapping is applied.
enum Step {
    Index(u32),
    Opaque(String),
}

fn apply(mapping: &Mapping, index: u32, ordinal: u32) -> Result<Step, GpuError> {
    match mapping {
        Mapping::PassThrough => Ok(Step::Index(index)),
        Mapping::NoDevices => Err(GpuError::NoDevice {
            ordinal,
            visible: 0,
        }),
        Mapping::List(entries) => {
            let entry = usize::try_from(index)
                .ok()
                .and_then(|i| entries.get(i))
                .ok_or(GpuError::NoDevice {
                    ordinal,
                    visible: u32::try_from(entries.len()).unwrap_or(u32::MAX),
                })?;
            Ok(match entry {
                Entry::Index(i) => Step::Index(*i),
                Entry::Opaque(name) => Step::Opaque(name.clone()),
            })
        }
    }
}

impl DeviceSelection {
    /// Work out the host card of the configured ordinal and refuse it if the config says so.
    ///
    /// No driver or NVML call is made: the decision rests on config and environment only.
    ///
    /// # Errors
    ///
    /// - [`GpuError::NoDevice`] when the visibility lists leave no device at the ordinal.
    /// - [`GpuError::RefusedHostCard`] when the ordinal maps to host card 0 and
    ///   `refuse_host_zero` is set.
    /// - [`GpuError::UnverifiableDevice`] when `refuse_host_zero` is set and the host card
    ///   cannot be proven (a UUID entry, or a declared index that disagrees with the
    ///   environment).
    pub fn resolve(&self, env: &VisibleDevices) -> Result<SelectedDevice, GpuError> {
        let cuda = parse(env.cuda.as_deref());
        let nvidia = parse(env.nvidia.as_deref());
        let remapped = !matches!(
            (&cuda, &nvidia),
            (Mapping::PassThrough, Mapping::PassThrough)
        );
        let host = match apply(&cuda, self.ordinal, self.ordinal)? {
            Step::Index(i) => match apply(&nvidia, i, self.ordinal)? {
                Step::Index(h) => Ok(h),
                Step::Opaque(name) => Err(name),
            },
            Step::Opaque(name) => Err(name),
        };
        let host_index = match (host, self.declared_host_index, remapped) {
            (Ok(_), Some(declared), false) => Some(declared),
            (Ok(h), Some(declared), true) if h != declared => {
                return self.unverifiable(format!(
                    "the environment maps it to host card {h} but config declares {declared}"
                ));
            }
            (Ok(h), _, _) => Some(h),
            (Err(_), Some(declared), _) => Some(declared),
            (Err(name), None, _) => {
                if self.refuse_host_zero {
                    return self.unverifiable(format!(
                        "visible device `{name}` is not a numeric index; list cards by index \
                         or set the declared host index"
                    ));
                }
                None
            }
        };
        if self.refuse_host_zero && host_index == Some(0) {
            return Err(GpuError::RefusedHostCard {
                ordinal: self.ordinal,
                host_index: 0,
            });
        }
        Ok(SelectedDevice {
            ordinal: self.ordinal,
            host_index,
        })
    }

    fn unverifiable(&self, reason: String) -> Result<SelectedDevice, GpuError> {
        Err(GpuError::UnverifiableDevice {
            ordinal: self.ordinal,
            reason,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn env(nvidia: Option<&str>, cuda: Option<&str>) -> VisibleDevices {
        VisibleDevices {
            nvidia: nvidia.map(str::to_owned),
            cuda: cuda.map(str::to_owned),
        }
    }

    fn sel(ordinal: u32, declared: Option<u32>) -> DeviceSelection {
        DeviceSelection {
            ordinal,
            declared_host_index: declared,
            refuse_host_zero: true,
        }
    }

    #[test]
    fn bare_host_ordinal_zero_is_refused() {
        let err = sel(0, None).resolve(&env(None, None)).unwrap_err();
        assert!(matches!(err, GpuError::RefusedHostCard { .. }), "{err:?}");
    }

    #[test]
    fn container_ordinal_zero_on_host_card_one_is_accepted() {
        let d = sel(0, None).resolve(&env(Some("1"), None)).unwrap();
        assert_eq!((d.ordinal(), d.host_index()), (0, Some(1)));
    }

    #[test]
    fn cuda_list_indexes_into_the_nvidia_list() {
        // The container sees host cards 2 and 0; CUDA shows it the second of those first.
        let err = sel(0, None)
            .resolve(&env(Some("2,0"), Some("1")))
            .unwrap_err();
        assert!(matches!(err, GpuError::RefusedHostCard { .. }), "{err:?}");
        let d = sel(1, None)
            .resolve(&env(Some("2,0"), Some("1,0")))
            .unwrap();
        assert_eq!(d.host_index(), Some(2));
    }

    #[test]
    fn declared_index_covers_a_runtime_that_sets_no_variable() {
        let d = sel(0, Some(1)).resolve(&env(None, None)).unwrap();
        assert_eq!(d.host_index(), Some(1));
    }

    #[test]
    fn declared_index_that_disagrees_with_the_environment_fails_closed() {
        let err = sel(0, Some(1)).resolve(&env(Some("0"), None)).unwrap_err();
        assert!(
            matches!(err, GpuError::UnverifiableDevice { .. }),
            "{err:?}"
        );
    }

    #[test]
    fn uuid_entries_fail_closed_unless_declared() {
        let e = env(Some("GPU-1234"), None);
        let err = sel(0, None).resolve(&e).unwrap_err();
        assert!(
            matches!(err, GpuError::UnverifiableDevice { .. }),
            "{err:?}"
        );
        assert_eq!(sel(0, Some(2)).resolve(&e).unwrap().host_index(), Some(2));
        let open = DeviceSelection {
            refuse_host_zero: false,
            ..sel(0, None)
        };
        assert_eq!(open.resolve(&e).unwrap().host_index(), None);
    }

    #[test]
    fn missing_or_hidden_devices_are_reported() {
        assert!(matches!(
            sel(2, None).resolve(&env(Some("1,2"), None)),
            Err(GpuError::NoDevice { visible: 2, .. })
        ));
        assert!(matches!(
            sel(0, None).resolve(&env(Some("none"), None)),
            Err(GpuError::NoDevice { visible: 0, .. })
        ));
    }

    #[test]
    fn refusal_is_off_when_config_turns_it_off() {
        let open = DeviceSelection {
            refuse_host_zero: false,
            ..sel(0, None)
        };
        assert_eq!(
            open.resolve(&env(None, None)).unwrap().host_index(),
            Some(0)
        );
    }
}
