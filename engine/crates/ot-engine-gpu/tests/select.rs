//! Device selection on fakes of this host's three cards (incident of
//! 2026-12-05): nvidia-smi 0 is the A6000 at 03:00 that runs unrelated work, 1 the 3080 Ti at
//! 04:00, 2 the A6000 at 84:00. CUDA's default `FASTEST_FIRST` order puts both A6000s ahead of
//! the 3080 Ti, so `CUDA_VISIBLE_DEVICES=1` with the order unset is the card at 84:00.

use ot_engine_gpu::fake::{FakeCuda, FakeNvml};
use ot_engine_gpu::{
    CardRef, CudaCard, DeviceSelection, GpuError, NvmlCard, NvmlSource, PciAddress, SelectedDevice,
    VisibleDevices,
};

const A6000_03: &str = "GPU-2ca96ee7-c611-0ddb-8797-36b18f42f6d5";
const TI_04: &str = "GPU-272aeadc-8082-a45f-3932-2624df4ec687";
const A6000_84: &str = "GPU-5933f022-fb6f-4f45-adf9-43fb24237516";

fn pci(bus: u32) -> PciAddress {
    PciAddress {
        domain: 0,
        bus,
        device: 0,
    }
}

/// nvidia-smi index, PCI bus, UUID and name of each card, in PCI order.
const HOST: [(u32, u32, &str, &str); 3] = [
    (0, 0x03, A6000_03, "NVIDIA RTX A6000"),
    (1, 0x04, TI_04, "NVIDIA GeForce RTX 3080 Ti"),
    (2, 0x84, A6000_84, "NVIDIA RTX A6000"),
];

fn cuda_card(host: u32) -> CudaCard {
    let (_, bus, uuid, name) = HOST[host as usize];
    CudaCard {
        pci: pci(bus),
        uuid: uuid.to_owned(),
        name: name.to_owned(),
        sm_count: 80,
    }
}

/// CUDA's numbering after visibility: ordinal `i` is host card `order[i]`.
fn cuda(order: &[u32]) -> FakeCuda {
    FakeCuda::new(order.iter().map(|&h| cuda_card(h)).collect())
}

/// NVML seeing `hosts`, numbered from 0 in that order (a container renumbers).
fn nvml(hosts: &[u32]) -> FakeNvml {
    FakeNvml::with_cards(
        hosts
            .iter()
            .zip(0..)
            .map(|(&h, index)| {
                let card = cuda_card(h);
                NvmlCard {
                    index,
                    pci: card.pci,
                    uuid: card.uuid,
                    name: card.name,
                }
            })
            .collect(),
    )
}

fn host_nvml() -> FakeNvml {
    nvml(&[0, 1, 2])
}

fn env(cuda: Option<&str>, order: Option<&str>) -> VisibleDevices {
    VisibleDevices {
        cuda: cuda.map(str::to_owned),
        order: order.map(str::to_owned),
        ..VisibleDevices::default()
    }
}

fn container(nvidia: &str) -> VisibleDevices {
    VisibleDevices {
        nvidia: Some(nvidia.to_owned()),
        in_container: true,
        ..VisibleDevices::default()
    }
}

/// A selection on this host as its deployment configures it: host card 0 refused
/// (`gpu.forbidden = ["0"]`), the rule every test below exercises.
fn guarded(ordinal: u32) -> DeviceSelection {
    DeviceSelection {
        forbidden: Some(CardRef::HostIndex(0)),
        ..DeviceSelection::new(ordinal)
    }
}

fn run(
    sel: &DeviceSelection,
    e: &VisibleDevices,
    cuda: &FakeCuda,
    nvml: &FakeNvml,
) -> Result<SelectedDevice, GpuError> {
    sel.resolve(e, cuda, Some(nvml as &dyn NvmlSource))
}

#[test]
fn pci_order_and_index_one_is_the_3080_ti() {
    let n = host_nvml();
    let d = run(
        &guarded(0),
        &env(Some("1"), Some("PCI_BUS_ID")),
        &cuda(&[1]),
        &n,
    )
    .unwrap();
    assert_eq!(d.host_index(), Some(1));
    assert_eq!(d.card().uuid, TI_04);
    assert_eq!(d.card().pci, pci(0x04));
    // NVML is asked about the selected card only, never about card 0.
    assert_eq!(n.asked(), ["00000000:04:00.0"]);
}

#[test]
fn fastest_first_mismatch_is_refused_naming_both_cards() {
    let err = run(
        &guarded(0),
        &env(Some("1"), Some("FASTEST_FIRST")),
        &cuda(&[2]),
        &host_nvml(),
    )
    .unwrap_err();
    let GpuError::CardMismatch {
        expected,
        actual,
        hint,
        ..
    } = &err
    else {
        panic!("expected CardMismatch, got {err:?}");
    };
    assert_eq!(expected, "host card 1");
    assert!(actual.contains("00000000:84:00.0") && actual.contains(A6000_84));
    assert!(hint.contains("CUDA_DEVICE_ORDER=PCI_BUS_ID"), "{hint}");
}

#[test]
fn index_arithmetic_that_lands_on_gpu_zero_is_refused_by_identity() {
    // The environment says host card 2, but the driver's ordinal 0 is the card at 03:00.
    let err = run(
        &guarded(0),
        &env(Some("2"), None),
        &cuda(&[0]),
        &host_nvml(),
    )
    .unwrap_err();
    assert!(matches!(err, GpuError::RefusedHostCard { .. }), "{err:?}");
}

#[test]
fn gpu_zero_by_pci_bus_id_is_refused() {
    let sel = DeviceSelection {
        forbidden: Some("0000:03:00.0".parse().unwrap()),
        ..guarded(0)
    };
    // No variables and the order unset: ordinal 0 is whichever card CUDA ranks fastest.
    let err = run(&sel, &env(None, None), &cuda(&[0, 2, 1]), &host_nvml()).unwrap_err();
    let GpuError::RefusedHostCard { card, rule, .. } = &err else {
        panic!("expected RefusedHostCard, got {err:?}");
    };
    assert!(
        card.contains(A6000_03) && rule.contains("00000000:03:00.0"),
        "{err}"
    );
}

#[test]
fn gpu_zero_by_uuid_is_refused_without_nvml() {
    let sel = DeviceSelection {
        forbidden: Some(CardRef::Uuid(A6000_03.to_uppercase())),
        declared: Some(CardRef::Uuid(A6000_03.to_owned())),
        ..guarded(0)
    };
    let err = sel
        .resolve(&env(None, None), &cuda(&[0]), None)
        .unwrap_err();
    assert!(matches!(err, GpuError::RefusedHostCard { .. }), "{err:?}");
}

#[test]
fn a_uuid_pinned_card_is_accepted() {
    let sel = DeviceSelection {
        declared: Some(CardRef::Uuid(TI_04.to_owned())),
        ..guarded(0)
    };
    // The pin proves the card whatever the order, and the environment may name it by UUID.
    let d = run(&sel, &env(Some(TI_04), None), &cuda(&[1]), &host_nvml()).unwrap();
    assert_eq!((d.host_index(), d.card().uuid.as_str()), (Some(1), TI_04));
    // A pin is a pin: the same card under a numeric list and no order is proven, not guessed.
    let d = run(&sel, &env(Some("1"), None), &cuda(&[1]), &host_nvml()).unwrap();
    assert_eq!(d.card().pci, pci(0x04));
    // And the pin refuses any other card.
    let err = run(&sel, &env(Some("1"), None), &cuda(&[2]), &host_nvml()).unwrap_err();
    assert!(matches!(err, GpuError::CardMismatch { .. }), "{err:?}");
}

#[test]
fn order_unset_with_a_numeric_list_is_refused() {
    // CUDA's default order gives the A6000 at 84:00 for "1".
    let err = run(
        &guarded(0),
        &env(Some("1"), None),
        &cuda(&[2]),
        &host_nvml(),
    )
    .unwrap_err();
    assert!(
        matches!(&err, GpuError::CardMismatch { hint, .. } if hint.contains("FASTEST_FIRST")),
        "{err:?}"
    );
    // Without NVML the mapping cannot be proven, so it is refused too.
    let err = guarded(0)
        .resolve(&env(Some("1"), None), &cuda(&[1]), None)
        .unwrap_err();
    assert!(
        matches!(err, GpuError::UnverifiableDevice { .. }),
        "{err:?}"
    );
}

#[test]
fn bare_host_ordinal_zero_is_refused_before_any_driver_call() {
    // An empty CUDA fake would answer NoDevice: refusal comes first.
    let err = run(
        &guarded(0),
        &env(None, None),
        &FakeCuda::default(),
        &host_nvml(),
    )
    .unwrap_err();
    assert!(matches!(err, GpuError::RefusedHostCard { .. }), "{err:?}");
    // The CUDA list indexes into the NVIDIA list: "1" of "2,0" is host card 0.
    let e = VisibleDevices {
        nvidia: Some("2,0".to_owned()),
        ..env(Some("1"), Some("PCI_BUS_ID"))
    };
    let err = run(&guarded(0), &e, &FakeCuda::default(), &host_nvml()).unwrap_err();
    assert!(matches!(err, GpuError::RefusedHostCard { .. }), "{err:?}");
}

#[test]
fn a_container_must_name_cards_by_identity() {
    // Inside a container NVML numbers the one card it was given 0, so host indices prove
    // nothing there.
    let n = nvml(&[1]);
    let err = run(&guarded(0), &container("1"), &cuda(&[1]), &n).unwrap_err();
    assert!(
        matches!(err, GpuError::UnverifiableDevice { .. }),
        "{err:?}"
    );
    let pinned = DeviceSelection {
        ordinal: 0,
        declared: Some(CardRef::Pci(pci(0x04))),
        forbidden: Some(CardRef::Pci(pci(0x03))),
    };
    let d = run(&pinned, &container("1"), &cuda(&[1]), &n).unwrap();
    assert_eq!((d.host_index(), d.card().uuid.as_str()), (None, TI_04));
}

#[test]
fn a_declared_index_the_environment_contradicts_fails_closed() {
    let sel = DeviceSelection {
        declared: Some(CardRef::HostIndex(1)),
        ..guarded(0)
    };
    let err = run(
        &sel,
        &env(Some("2"), Some("PCI_BUS_ID")),
        &cuda(&[2]),
        &host_nvml(),
    )
    .unwrap_err();
    assert!(
        matches!(err, GpuError::UnverifiableDevice { .. }),
        "{err:?}"
    );
    let d = run(
        &sel,
        &env(Some("1"), Some("PCI_BUS_ID")),
        &cuda(&[1]),
        &host_nvml(),
    )
    .unwrap();
    assert_eq!(d.host_index(), Some(1));
}

#[test]
fn cuda_and_nvml_disagreeing_fails_closed() {
    let mut liar = cuda_card(1);
    liar.uuid = A6000_84.to_owned();
    let err = run(
        &guarded(0),
        &env(Some("1"), Some("PCI_BUS_ID")),
        &FakeCuda::new(vec![liar]),
        &host_nvml(),
    )
    .unwrap_err();
    assert!(
        matches!(err, GpuError::UnverifiableDevice { .. }),
        "{err:?}"
    );
}

#[test]
fn missing_or_hidden_devices_are_reported() {
    let sel = guarded(2);
    let e = VisibleDevices {
        nvidia: Some("1,2".to_owned()),
        ..VisibleDevices::default()
    };
    assert!(matches!(
        run(&sel, &e, &cuda(&[1, 2]), &host_nvml()),
        Err(GpuError::NoDevice { visible: 2, .. })
    ));
    let none = VisibleDevices {
        nvidia: Some("none".to_owned()),
        ..VisibleDevices::default()
    };
    assert!(matches!(
        run(&guarded(0), &none, &cuda(&[]), &host_nvml()),
        Err(GpuError::NoDevice { visible: 0, .. })
    ));
}

/// Docker's `--gpus` / compose `devices` with the NVIDIA Container Toolkit's CDI injection sets
/// `NVIDIA_VISIBLE_DEVICES=void` in the container: the toolkit's "do nothing through this
/// variable", not "no device" (CUDA never reads it). The card the device request injected is
/// CUDA's ordinal 0 and must be selected, by the PCI ids the deployment declares.
#[test]
fn void_from_the_container_toolkit_hides_no_device() {
    let sel = DeviceSelection {
        declared: Some(CardRef::Pci(pci(0x04))),
        forbidden: Some(CardRef::Pci(pci(0x03))),
        ..guarded(0)
    };
    let d = run(&sel, &container("void"), &cuda(&[1]), &nvml(&[1])).unwrap();
    assert_eq!(d.card().uuid, TI_04);
    // In a container NVML numbers only the given card, so no host index is claimed.
    assert_eq!(d.host_index(), None);
}

#[test]
fn refusal_is_off_when_config_turns_it_off() {
    let open = DeviceSelection {
        forbidden: None,
        ..guarded(0)
    };
    let d = run(
        &open,
        &env(None, Some("PCI_BUS_ID")),
        &cuda(&[0, 1, 2]),
        &host_nvml(),
    )
    .unwrap();
    assert_eq!(d.host_index(), Some(0));
}

/// No card is refused unless the deployment names it: on a host with one card, or one whose
/// card 0 is free, the engine opens host card 0.
#[test]
fn a_selection_refuses_no_card_by_default() {
    let d = run(
        &DeviceSelection::new(0),
        &env(Some("0"), Some("PCI_BUS_ID")),
        &cuda(&[0]),
        &host_nvml(),
    )
    .unwrap();
    assert_eq!(
        (d.host_index(), d.card().uuid.as_str()),
        (Some(0), A6000_03)
    );
}

/// Several forbidden cards: the device is refused when it is any of them.
#[test]
fn resolve_refusing_checks_every_forbidden_card() {
    let forbidden = [CardRef::HostIndex(2), CardRef::Pci(pci(0x03))];
    let sel = DeviceSelection::new(0);
    let e = env(Some("0"), Some("PCI_BUS_ID"));
    let err = sel
        .resolve_refusing(&forbidden, &e, &cuda(&[0]), Some(&host_nvml()))
        .unwrap_err();
    assert!(matches!(err, GpuError::RefusedHostCard { .. }), "{err:?}");
    let e = env(Some("1"), Some("PCI_BUS_ID"));
    let d = sel
        .resolve_refusing(&forbidden, &e, &cuda(&[1]), Some(&host_nvml()))
        .unwrap();
    assert_eq!(d.card().uuid, TI_04);
}
