//! The Whisper slot's VRAM lease from a caller's `WhisperSizer`: the loader replaces the profile's
//! hand-kept rows with it, the budget check and a derived profile's placement use it, and a
//! build without a sizer keeps the rows. A fake sizer stands in for the model's dimensions here;
//! `ot-engine-server`'s tests/whisper_lease.rs runs the real one over real dimensions.

use std::cell::RefCell;

use ot_engine_config::{
    GpuFacts, LoadInputs, MapEnv, NativeDevice, Residency, SpeakrsMode, TextDevice, WhisperLease,
    WhisperLeaseSource, WhisperModelConfig, WhisperSizer, load, load_with,
};

/// Answers each ask with a lease by whether the lane reads the arena, and records the asks.
struct Fake {
    on: Result<WhisperLease, String>,
    off: Result<WhisperLease, String>,
    asked: RefCell<Vec<(String, u32, bool, bool)>>,
}

impl Fake {
    fn same(lease: WhisperLease) -> Self {
        Self {
            on: Ok(lease),
            off: Ok(lease),
            asked: RefCell::default(),
        }
    }
}

impl WhisperSizer for Fake {
    fn size(
        &self,
        slot: &WhisperModelConfig,
        device_input: bool,
        decode_capture: bool,
    ) -> Result<WhisperLease, String> {
        self.asked.borrow_mut().push((
            slot.native.model.clone(),
            slot.native.lane.groups,
            device_input,
            decode_capture,
        ));
        if device_input {
            self.on.clone()
        } else {
            self.off.clone()
        }
    }
}

const LEASE: WhisperLease = WhisperLease {
    weights_mb: 1600,
    largest_mb: 4000,
    smallest_mb: 2200,
};

fn on(profile: &str, gpu: Option<GpuFacts>) -> LoadInputs<'static> {
    // A leaked map keeps the borrow simple for a test.
    let env: &'static MapEnv = Box::leak(Box::new(MapEnv::new([(
        "OT_ENGINE__GPU__PROFILE",
        profile,
    )])));
    LoadInputs {
        operator_file: None,
        env,
        gpu,
    }
}

fn card(name: &str, total_mb: u64, cc: (u32, u32), sm_count: u32) -> Option<GpuFacts> {
    Some(GpuFacts {
        name: name.into(),
        total_mb,
        compute_capability: cc,
        sm_count,
    })
}

#[test]
fn the_sized_lease_replaces_the_profiles_rows_and_the_budget_sums_it() {
    let rows = load(&on("rtx3080ti-12g", None)).unwrap();
    assert_eq!(rows.whisper_lease, WhisperLeaseSource::Rows);
    let slot = &rows.config.models.whisper_large_v3_turbo.vram;
    assert_eq!(
        (slot.weights_mb.value(), slot.workspace_mb.value()),
        (Some(&1545), Some(&1307)),
        "the measured rows"
    );

    let sizer = Fake::same(LEASE);
    let sized = load_with(&on("rtx3080ti-12g", None), Some(&sizer)).unwrap();
    assert_eq!(sized.whisper_lease, WhisperLeaseSource::Dimensions(LEASE));
    let vram = &sized.config.models.whisper_large_v3_turbo.vram;
    assert_eq!(vram.weights_mb.value(), Some(&1600));
    assert_eq!(
        vram.workspace_mb.value(),
        Some(&2400),
        "largest less weights"
    );
    assert_eq!(sized.budget.lazy_asr_mb, Some(4000));
    assert_ne!(sized.sha256, rows.sha256);
    // The 3080 Ti profile arena is on, and the sizer is asked for exactly that lane.
    assert_eq!(
        sizer.asked.borrow().last(),
        Some(&("whisper-large-v3-turbo".to_owned(), 8, true, true)),
        "AlignAtt ships with live Whisper slots, so the lane keeps its decode-capture rows"
    );
}

#[test]
fn without_alignatt_the_sizer_is_asked_for_a_lane_without_capture_rows() {
    let dir = tempfile::tempdir().unwrap();
    let file = dir.path().join("engine.toml");
    std::fs::write(
        &file,
        "[live.redecode.whisper]\ncommit_policy = \"local_agreement\"\n",
    )
    .unwrap();
    let sizer = Fake::same(LEASE);
    load_with(
        &LoadInputs {
            operator_file: Some(&file),
            ..on("rtx3080ti-12g", None)
        },
        Some(&sizer),
    )
    .unwrap();
    assert_eq!(sizer.asked.borrow().last().map(|a| a.3), Some(false));

    std::fs::write(&file, "[live.max_redecode_sessions]\nwhisper = 0\n").unwrap();
    let sizer = Fake::same(LEASE);
    load_with(
        &LoadInputs {
            operator_file: Some(&file),
            ..on("rtx3080ti-12g", None)
        },
        Some(&sizer),
    )
    .unwrap();
    assert_eq!(
        sizer.asked.borrow().last().map(|a| a.3),
        Some(false),
        "no live Whisper slots: no AlignAtt"
    );
}

#[test]
fn a_slot_the_sizer_cannot_size_keeps_the_rows_and_says_why() {
    let sizer = Fake {
        on: Err("no export at /models/x".into()),
        off: Err("no export at /models/x".into()),
        asked: RefCell::default(),
    };
    let loaded = load_with(&on("rtx3080ti-12g", None), Some(&sizer)).unwrap();
    assert_eq!(
        loaded.whisper_lease,
        WhisperLeaseSource::Unsized("no export at /models/x".into())
    );
    let vram = &loaded.config.models.whisper_large_v3_turbo.vram;
    assert_eq!(vram.workspace_mb.value(), Some(&1307));
}

#[test]
fn a_slot_off_the_card_is_not_sized() {
    let dir = tempfile::tempdir().unwrap();
    let file = dir.path().join("engine.toml");
    std::fs::write(
        &file,
        "[models.whisper-large-v3-turbo.native]\ndevice = \"cpu\"\n",
    )
    .unwrap();
    let sizer = Fake::same(LEASE);
    let loaded = load_with(
        &LoadInputs {
            operator_file: Some(&file),
            ..on("cpu", None)
        },
        Some(&sizer),
    )
    .unwrap();
    assert_eq!(loaded.whisper_lease, WhisperLeaseSource::Rows);
    assert!(sizer.asked.borrow().is_empty());
}

/// A budget the real lease does not fit is refused, where the rows alone passed it: the lazy
/// Whisper's smallest lane is the sizer's, not the turbo rows' two-group bound.
#[test]
fn the_budget_check_refuses_a_lease_the_rows_would_have_let_through() {
    let tight = |smallest_mb| {
        let sizer = Fake::same(WhisperLease {
            weights_mb: 1600,
            largest_mb: 9000,
            smallest_mb,
        });
        load_with(&on("rtx3080ti-12g", None), Some(&sizer))
    };
    assert!(tight(2200).is_ok());
    let err = tight(11_000).unwrap_err().to_string();
    assert!(err.contains("speech recognition could never load"), "{err}");
    assert!(
        err.contains("at least 11000 MB (9000 MB at its full lane)"),
        "{err}"
    );
}

/// A derived profile places the arena, the pinned set and the live copy against the real lease:
/// the same 24 GB card pins Whisper with a small lease and keeps it lazy with a large one.
#[test]
fn a_derived_profile_is_placed_against_the_sized_lease() {
    let ada = || card("NVIDIA GeForce RTX 4090", 24_564, (8, 9), 128);
    let rows = load(&on("auto", ada())).unwrap();
    let pinned = |l: &ot_engine_config::Loaded| l.config.models.whisper_large_v3_turbo.residency;
    assert_eq!(pinned(&rows), Residency::Pinned);

    let small = Fake::same(WhisperLease {
        weights_mb: 462,
        largest_mb: 2500,
        smallest_mb: 1500,
    });
    let small = load_with(&on("auto", ada()), Some(&small)).unwrap();
    assert_eq!(pinned(&small), Residency::Pinned);
    assert_eq!(small.config.gpu.pcm_arena_mb, 512);
    let vram = &small.config.models.whisper_large_v3_turbo.vram;
    assert_eq!(vram.workspace_mb.value(), Some(&2038));

    // Too big to pin beside Parakeet and the live copy, small enough to load lazily.
    let large = Fake::same(WhisperLease {
        weights_mb: 3200,
        largest_mb: 18_000,
        smallest_mb: 5000,
    });
    let large = load_with(&on("auto", ada()), Some(&large)).unwrap();
    assert_eq!(pinned(&large), Residency::Lazy);
    assert_eq!(large.config.gpu.pcm_arena_mb, 512);
}

/// A lease that does not fit with the arena on turns the arena off for a derived profile, and the
/// slot is then sized for host features.
#[test]
fn a_derived_profile_drops_the_arena_when_the_lease_with_it_does_not_fit() {
    let sizer = Fake {
        on: Ok(WhisperLease {
            weights_mb: 1600,
            largest_mb: 9000,
            smallest_mb: 7500,
        }),
        off: Ok(WhisperLease {
            weights_mb: 1600,
            largest_mb: 8800,
            smallest_mb: 3000,
        }),
        asked: RefCell::default(),
    };
    let card = card("NVIDIA GeForce RTX 3080", 10_240, (8, 6), 68);
    let loaded = load_with(&on("auto", card), Some(&sizer)).unwrap();
    assert_eq!(loaded.config.gpu.pcm_arena_mb, 0);
    assert_eq!(
        loaded.whisper_lease,
        WhisperLeaseSource::Dimensions(WhisperLease {
            weights_mb: 1600,
            largest_mb: 8800,
            smallest_mb: 3000,
        })
    );
}

/// What the sizer reports for large-v3-turbo's FP16 export at the default lane (the figures the
/// lite engine printed when it refused to start with the full model set provisioned).
const TURBO: WhisperLease = WhisperLease {
    weights_mb: 1545,
    largest_mb: 2956,
    smallest_mb: 1949,
};

/// The lite deployment's environment, verbatim from `docker-compose.yml`'s `ot-engine` service
/// (the lite overlay changes only the image): no card, the `cpu` profile.
fn lite_env() -> MapEnv {
    MapEnv::new([
        ("OT_ENGINE__GPU__PROFILE", "cpu"),
        ("OT_ENGINE__CPU__PROFILE", "server"),
        ("OT_ENGINE__CATALOG__PROFILE", "self_hosted"),
    ])
}

/// The `cpu` profile is the engine with no card: every model it serves runs on the CPU and none
/// leases VRAM, so the budget of 0 MB it declares holds every model. A profile that left a model
/// on the card would hand a CPU-only engine a device it does not have.
#[test]
fn the_cpu_profile_puts_every_model_on_the_cpu() {
    let env = lite_env();
    let loaded = load(&LoadInputs {
        operator_file: None,
        env: &env,
        gpu: None,
    })
    .unwrap();
    let models = &loaded.config.models;
    assert_eq!(
        models.whisper_large_v3_turbo.native.device,
        NativeDevice::Cpu
    );
    assert_eq!(models.speakrs_community1.mode, SpeakrsMode::Cpu);
    assert_eq!(loaded.config.text.device, TextDevice::Cpu);
    assert_eq!(loaded.config.gpu.vram_budget_mb.value(), Some(&0));
    for (id, _, vram) in models.placements() {
        assert_eq!(
            (vram.weights_mb.value(), vram.workspace_mb.value()),
            (Some(&0), Some(&0)),
            "{id} leases VRAM on the cpu profile"
        );
    }
    assert_eq!(loaded.budget.lazy_asr_mb, None, "no Whisper on the card");
}

/// The lite engine crash-looped with the full model set provisioned: the CPU build's sizer sized
/// the Whisper export for a CUDA lane, and the 0 MB budget then refused it ("speech recognition
/// could never load"). On the `cpu` profile the slot is on the CPU, so it is not sized and the
/// configuration validates.
#[test]
fn the_lite_environment_validates_with_the_whisper_export_present() {
    let env = lite_env();
    let sizer = Fake::same(TURBO);
    let loaded = load_with(
        &LoadInputs {
            operator_file: None,
            env: &env,
            gpu: None,
        },
        Some(&sizer),
    )
    .unwrap_or_else(|e| panic!("the lite environment must validate: {e}"));
    assert_eq!(loaded.profile, "cpu");
    assert_eq!(loaded.whisper_lease, WhisperLeaseSource::Rows);
    assert!(sizer.asked.borrow().is_empty(), "a CPU slot is never sized");
    loaded.require_resolved().unwrap();
}
