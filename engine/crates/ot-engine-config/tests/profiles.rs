//! The shipped profiles, automatic selection, and the profile derived for a card no shipped
//! profile names.

use ot_engine_config::{
    DerivedProfile, GpuFacts, KernelTier, LoadInputs, MapEnv, MathMode, ValueSource, check_file,
    known_profiles, load, resolve_profile,
};

/// A card as the engine reads it: name, NVML total MiB, compute capability, SM count.
fn gpu(name: &str, total_mb: u64, cc: (u32, u32), sm_count: u32) -> Option<GpuFacts> {
    Some(GpuFacts {
        name: name.into(),
        total_mb,
        compute_capability: cc,
        sm_count,
    })
}

/// An Ampere card of the 3080 Ti's shape under another name and size.
fn card(name: &str, total_mb: u64) -> Option<GpuFacts> {
    gpu(name, total_mb, (8, 6), 80)
}

#[test]
fn auto_selection_table() {
    let cases = [
        ("NVIDIA GeForce RTX 3080 Ti", 12_288, "rtx3080ti-12g"),
        ("NVIDIA RTX A6000", 49_140, "a6000-48g"),
        ("NVIDIA L4", 23_034, "l4-24g"),
        ("NVIDIA A10G", 22_731, "a10g-24g"),
        ("Tesla T4", 15_360, "t4-16g"),
        ("NVIDIA T4", 15_360, "t4-16g"),
    ];
    for (name, mb, want) in cases {
        assert_eq!(
            resolve_profile("auto", card(name, mb).as_ref()).unwrap(),
            want,
            "{name}"
        );
    }
    assert_eq!(resolve_profile("auto", None).unwrap(), "cpu");
}

#[test]
fn compute_capability_maps_to_the_cubin_tier() {
    for (cc, tier) in [
        ((7, 5), KernelTier::Sm75),
        ((8, 0), KernelTier::Sm80),
        ((8, 6), KernelTier::Sm86),
        ((8, 7), KernelTier::Sm86),
        ((8, 9), KernelTier::Sm89),
        ((9, 0), KernelTier::Sm90),
        ((12, 0), KernelTier::Sm120),
        ((12, 1), KernelTier::Sm120),
    ] {
        assert_eq!(KernelTier::from_capability(cc), Some(tier), "{cc:?}");
    }
    for cc in [(6, 1), (7, 0), (7, 2), (10, 0), (11, 0)] {
        assert_eq!(KernelTier::from_capability(cc), None, "{cc:?}");
    }
}

/// The card's load, with `gpu.classes` from the environment when given.
fn load_on(facts: Option<GpuFacts>, classes: &str) -> Result<ot_engine_config::Loaded, String> {
    load(&LoadInputs {
        operator_file: None,
        env: &MapEnv::new([("OT_ENGINE__GPU__CLASSES", classes)]),
        gpu: facts,
    })
    .map_err(|e| e.to_string())
}

/// A card no shipped profile names starts on a profile derived from its own memory, SM count and
/// compute capability by the rules the shipped derived profiles follow, every derived value typed
/// provisional.
#[test]
fn an_rtx_4090_starts_on_a_derived_provisional_profile() {
    let loaded = load_on(gpu("NVIDIA GeForce RTX 4090", 24_564, (8, 9), 128), "[]").unwrap();
    assert_eq!(loaded.profile, "derived-sm89-24564mib-128sm");
    loaded.require_resolved().unwrap();
    let c = &loaded.config;
    assert_eq!(c.gpu.kernel_tier, KernelTier::Sm89);
    // 24564 less ceil(24564 x 380 / 12288) = 760.
    assert_eq!(c.gpu.vram_budget_mb.value(), Some(&23_804));
    // ceil(3 x 128 / 80).
    assert_eq!(c.decode.concurrency.value(), Some(&5));
    assert!(!c.gpu.class_sources.is_empty());
    assert!(
        c.gpu
            .class_sources
            .values()
            .all(|s| *s == ValueSource::Provisional),
        "{:?}",
        c.gpu.class_sources
    );
    let (committed, budget) = (
        loaded.budget.committed_mb.unwrap(),
        loaded.budget.budget_mb.unwrap(),
    );
    assert!(committed <= budget, "{committed} of {budget} MB");
}

/// The derived rule's optional leases (review plan R6): the 512 MiB PCM arena where the budget
/// holds it beside the pinned speakrs lease and the smallest lazy Whisper lane, and the Whisper
/// slot and the live streaming model pinned on a 24 GB class card whose budget holds every pinned
/// lease, headroom, the arena, the live copy and the lazy Parakeet v3 once it loads. Parakeet v3
/// stays lazy (owner ruling D-061: one offline recognition model resident). All typed provisional.
#[test]
fn a_derived_24_gb_card_takes_the_arena_and_pins_only_the_whisper_slot() {
    use ot_engine_config::Residency;
    let loaded = load_on(gpu("NVIDIA GeForce RTX 4090", 24_564, (8, 9), 128), "[]").unwrap();
    let c = &loaded.config;
    assert_eq!(c.gpu.pcm_arena_mb, 512);
    assert_eq!(c.models.parakeet_tdt_0_6b_v3.residency, Residency::Lazy);
    assert_eq!(c.models.whisper_large_v3_turbo.residency, Residency::Pinned);
    assert_eq!(c.models.parakeet_tdt_0_6b_v2.residency, Residency::Lazy);
    assert_eq!(c.live.diar.workspace_mb, 870, "the live copy fits");
    assert_eq!(c.live.streaming.residency, Residency::Pinned);
    for key in [
        "gpu.pcm_arena_mb",
        "live.streaming.residency",
        "models.whisper-large-v3-turbo.residency",
    ] {
        assert_eq!(
            c.gpu.class_sources.get(key),
            Some(&ValueSource::Provisional),
            "{key}"
        );
    }
    assert!(
        !c.gpu
            .class_sources
            .contains_key("models.parakeet-tdt-0_6b-v3.residency")
    );
    // 928 headroom + 512 arena + (33 + 3791) speakrs + (181 + 559) gender + 903 live copy + 2852
    // Whisper + 60 live reserve (4 sessions x 15 MiB) + 2358 streaming model. The lazy Parakeet
    // v3 (1200 + 2580 MiB) is not committed.
    assert_eq!(
        loaded.budget.committed_mb,
        Some(928 + 512 + 3824 + 740 + 903 + 2852 + 60 + 2358)
    );
}

/// Owner ruling D-061 (2026-12-21): only one offline recognition model is resident. Every shipped
/// profile and the profile derived for a 24 GB and an 80 GB card pin at most one of them, and
/// where one is pinned it is the Whisper slot: every job reads it (language identification
/// before a Parakeet route, translation, the languages Parakeet lacks), Parakeet only some. The
/// other models load on their first job and are evicted when idle.
#[test]
fn every_profile_pins_at_most_one_offline_asr_model_and_it_is_the_whisper_slot() {
    use ot_engine_config::Residency;
    let mut configs: Vec<(String, ot_engine_config::EngineConfig)> = known_profiles()
        .into_iter()
        .map(|name| (name.to_owned(), shipped(name).unwrap().config))
        .collect();
    for (name, total, sms) in [
        ("NVIDIA GeForce RTX 4090", 24_564, 128),
        ("NVIDIA H100 80GB HBM3", 81_559, 132),
    ] {
        let loaded = load_on(gpu(name, total, (8, 9), sms), "[]").unwrap();
        configs.push((loaded.profile, loaded.config));
    }
    for (name, c) in configs {
        let whisper = c.models.whisper_large_v3_turbo.native.model.as_str();
        let pinned: Vec<&str> = c
            .models
            .placements()
            .into_iter()
            .filter(|(id, residency, _)| {
                *residency == Residency::Pinned && !matches!(*id, "speakrs-community1" | "gender")
            })
            .map(|(id, _, _)| id)
            .collect();
        assert!(
            pinned.is_empty() || pinned == [whisper],
            "{name} pins {pinned:?}: only the Whisper slot may be resident"
        );
    }
}

/// A 16 GB card takes the arena but stays lazy. An 8 GB card (a 7694 MB budget) keeps lazy models,
/// no live copy and no arena: beside headroom, speakrs' live-beside-batch lease (3824 MB), the
/// gender classifier (740 MB) and the live reserve (60 MB), 5552 MB, the budget holds the smallest
/// Whisper lane (2104 MB, 7656 MB in all) but not that lane and the 512 MB arena as well.
#[test]
fn a_derived_16_gb_card_takes_the_arena_only_and_an_8_gb_card_neither() {
    use ot_engine_config::Residency;
    let sixteen = load_on(gpu("Quadro RTX 5000", 16_384, (7, 5), 48), "[]").unwrap();
    assert_eq!(sixteen.config.gpu.pcm_arena_mb, 512);
    assert_eq!(
        sixteen.config.models.parakeet_tdt_0_6b_v3.residency,
        Residency::Lazy
    );
    assert_eq!(sixteen.config.live.streaming.residency, Residency::Lazy);
    assert!(
        !sixteen
            .config
            .gpu
            .class_sources
            .contains_key("live.streaming.residency")
    );
    let eight = load_on(gpu("NVIDIA GeForce RTX 4060", 7_940, (8, 9), 24), "[]").unwrap();
    let c = &eight.config;
    assert_eq!(eight.budget.budget_mb, Some(7694));
    assert_eq!(eight.budget.committed_mb, Some(928 + 3824 + 740 + 60));
    assert_eq!(c.gpu.pcm_arena_mb, 0);
    assert_eq!(c.live.diar.workspace_mb, 0, "no live copy");
    assert_eq!(c.models.parakeet_tdt_0_6b_v3.residency, Residency::Lazy);
    assert_eq!(c.models.whisper_large_v3_turbo.residency, Residency::Lazy);
    assert_eq!(c.live.streaming.residency, Residency::Lazy);
    assert!(!c.gpu.class_sources.contains_key("gpu.pcm_arena_mb"));
    assert!(
        !c.gpu
            .class_sources
            .contains_key("models.whisper-large-v3-turbo.residency")
    );
}

#[test]
fn an_h100_and_an_rtx_5090_derive_on_their_own_tiers() {
    let h100 = load_on(gpu("NVIDIA H100 80GB HBM3", 81_559, (9, 0), 132), "[]").unwrap();
    assert_eq!(h100.config.gpu.kernel_tier, KernelTier::Sm90);
    assert_eq!(h100.profile, "derived-sm90-81559mib-132sm");
    let rtx5090 = load_on(gpu("NVIDIA GeForce RTX 5090", 32_607, (12, 0), 170), "[]").unwrap();
    assert_eq!(rtx5090.config.gpu.kernel_tier, KernelTier::Sm120);
    let rtx3090 = load_on(gpu("NVIDIA GeForce RTX 3090", 24_576, (8, 6), 82), "[]").unwrap();
    assert_eq!(rtx3090.config.gpu.kernel_tier, KernelTier::Sm86);
}

/// A Turing card has no TF32, so its derived profile computes the embedding in FP32, as the
/// shipped T4 profile does.
#[test]
fn a_turing_card_derives_fp32_embedding_math() {
    let quadro = load_on(gpu("Quadro RTX 8000", 48_601, (7, 5), 72), "[]").unwrap();
    assert_eq!(quadro.config.gpu.kernel_tier, KernelTier::Sm75);
    assert_eq!(
        quadro
            .config
            .models
            .speakrs_community1
            .embedding_math
            .value(),
        Some(&MathMode::Fp32)
    );
}

#[test]
fn a_card_of_no_known_tier_is_refused_naming_its_capability() {
    for (name, cc) in [("Tesla V100-SXM2-32GB", (7, 0)), ("NVIDIA B200", (10, 0))] {
        let err = resolve_profile("auto", gpu(name, 32_000, cc, 80).as_ref())
            .unwrap_err()
            .to_string();
        assert!(err.contains(&format!("{}.{}", cc.0, cc.1)), "{name}: {err}");
        assert!(err.contains("gpu.profile"), "{err}");
        for profile in known_profiles() {
            assert!(err.contains(profile), "{err}");
        }
    }
}

/// Below the memory the models need the derived profile does not fit, and the budget check that
/// guards every profile refuses it; the 4 GB class with a light Whisper makes the same card start.
/// An 8 GB card fits once its live diarization shares the batch copy of speakrs: the copy's own
/// lease (903 MB) does not fit beside the pinned leases and the lazy Whisper there. A 10 GB card
/// keeps the copy.
#[test]
fn a_card_too_small_for_the_models_is_refused_by_the_budget_check() {
    let small = load_on(gpu("NVIDIA GeForce RTX 4060", 7_940, (8, 9), 24), "[]").unwrap();
    assert_eq!(
        small.config.live.diar.workspace_mb, 0,
        "no live copy on 8 GB"
    );
    assert_eq!(
        small.config.gpu.class_sources.get("live.diar.workspace_mb"),
        Some(&ValueSource::Provisional)
    );
    let ten = load_on(gpu("NVIDIA GeForce RTX 3080", 10_240, (8, 6), 68), "[]").unwrap();
    assert_eq!(
        ten.config.live.diar.workspace_mb, 870,
        "the copy fits on 10 GB"
    );
    let rtx3050 = || gpu("NVIDIA GeForce RTX 3050", 6_144, (8, 6), 18);
    let err = load_on(rtx3050(), "[]").unwrap_err();
    assert!(err.contains("gpu.vram_budget_mb"), "{err}");
    assert!(err.contains("derived-sm86-6144mib-18sm"), "{err}");
    load_on(rtx3050(), r#"["vram-4g","light-small"]"#).unwrap();
}

#[test]
fn a_right_name_on_the_wrong_size_derives_instead_of_taking_the_shipped_profile() {
    assert_eq!(
        resolve_profile("auto", card("NVIDIA GeForce RTX 3080 Ti", 8_192).as_ref()).unwrap(),
        "derived-sm86-8192mib-80sm"
    );
}

/// A derived profile's name describes the card, so `gpu.profile` can name it on any host (and
/// `config check` can check it) and it loads the same values.
#[test]
fn a_derived_profile_can_be_named_explicitly() {
    let by_card = load_on(gpu("NVIDIA GeForce RTX 4090", 24_564, (8, 9), 128), "[]").unwrap();
    let by_name = shipped("derived-sm89-24564mib-128sm").unwrap();
    assert_eq!(by_name.config, by_card.config);
    assert!(resolve_profile("derived-sm88-1mib-1sm", None).is_err());
    assert!(resolve_profile("derived-sm89-24564mib", None).is_err());
}

#[test]
fn an_explicit_name_always_wins_and_unknown_names_fail() {
    assert_eq!(
        resolve_profile("t4-16g", gpu("NVIDIA H100", 81_559, (9, 0), 132).as_ref()).unwrap(),
        "t4-16g"
    );
    assert!(
        resolve_profile("t5", None)
            .unwrap_err()
            .to_string()
            .contains("known profiles")
    );
}

#[test]
fn every_shipped_profile_validates() {
    let dir = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../config/profiles");
    let mut on_disk = Vec::new();
    for entry in std::fs::read_dir(&dir).unwrap() {
        let path = entry.unwrap().path();
        let stem = path.file_stem().unwrap().to_string_lossy().into_owned();
        // A file here that the table does not list is a profile that auto-selection and
        // `gpu.profile = <name>` can never reach.
        assert!(
            known_profiles().contains(&stem.as_str()),
            "{stem}.toml is not in the profile table"
        );
        check_file(&path).unwrap_or_else(|e| panic!("{stem}: {e}"));
        on_disk.push(stem);
    }
    on_disk.sort();
    let mut table = known_profiles();
    table.sort_unstable();
    assert_eq!(on_disk, table);
}

#[test]
fn every_profile_loads_by_name_with_matching_facts() {
    for (name, facts) in [
        ("rtx3080ti-12g", card("NVIDIA GeForce RTX 3080 Ti", 12_288)),
        ("a6000-48g", card("NVIDIA RTX A6000", 49_140)),
        ("cpu", None),
    ] {
        let env = MapEnv::new([("OT_ENGINE__GPU__PROFILE", name)]);
        let loaded = load(&LoadInputs {
            operator_file: None,
            env: &env,
            gpu: facts,
        })
        .unwrap();
        assert_eq!(loaded.profile, name);
        assert_eq!(loaded.config.gpu.profile, name);
    }
}

#[test]
fn the_cpu_profile_has_nothing_pending_that_a_cpu_run_does_not_need() {
    let loaded = load(&LoadInputs {
        operator_file: None,
        env: &MapEnv::default(),
        gpu: None,
    })
    .unwrap();
    assert_eq!(loaded.budget.committed_mb, Some(0));
    assert!(
        loaded
            .pending
            .iter()
            .all(|p| !p.key_path.starts_with("gpu.")),
        "{:?}",
        loaded.pending
    );
}

fn profile_3080ti() -> std::path::PathBuf {
    std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../config/profiles/rtx3080ti-12g.toml")
}

#[test]
fn the_3080ti_profile_resolves_every_row_and_fits_the_card() {
    let loaded = check_file(&profile_3080ti()).unwrap();
    assert!(loaded.pending.is_empty(), "{:?}", loaded.pending);
    let by_card = load(&LoadInputs {
        operator_file: None,
        env: &MapEnv::default(),
        gpu: card("NVIDIA GeForce RTX 3080 Ti", 12_288),
    })
    .unwrap();
    assert_eq!(by_card.profile, "rtx3080ti-12g");
    by_card.require_resolved().unwrap();
    let (committed, budget) = (
        by_card.budget.committed_mb.unwrap(),
        by_card.budget.budget_mb.unwrap(),
    );
    assert!(committed <= budget, "{committed} of {budget} MB");
}

/// The key paths `defaults.toml` writes `{ pending = "<row>" }`: the values a card's measurement
/// supplies.
fn pending_in_defaults() -> Result<Vec<String>, toml::de::Error> {
    fn walk(value: &toml::Value, path: &mut Vec<String>, found: &mut Vec<String>) {
        let Some(table) = value.as_table() else {
            return;
        };
        if table.len() == 1 && table.contains_key("pending") {
            found.push(path.join("."));
            return;
        }
        for (key, child) in table {
            path.push(key.clone());
            walk(child, path, found);
            path.pop();
        }
    }
    let mut found = Vec::new();
    let defaults = ot_engine_config::DEFAULTS.parse::<toml::Table>()?;
    walk(&defaults.into(), &mut Vec::new(), &mut found);
    Ok(found)
}

/// A shipped profile loaded the way the engine loads it when `gpu.profile` names it.
fn shipped(name: &str) -> Result<ot_engine_config::Loaded, String> {
    let mut f = tempfile::NamedTempFile::new().map_err(|e| e.to_string())?;
    std::io::Write::write_all(&mut f, format!("[gpu]\nprofile = \"{name}\"\n").as_bytes())
        .map_err(|e| e.to_string())?;
    check_file(f.path()).map_err(|e| format!("{name}: {e}"))
}

/// Every shipped profile starts as shipped: no value waits for a measurement row (the engine
/// refuses to serve with one), and the committed leases fit the budget. A card the project has not
/// measured starts on values derived from the measured RTX 3080 Ti profile.
#[test]
fn every_shipped_profile_starts_with_nothing_pending() {
    for name in known_profiles() {
        let loaded = shipped(name).unwrap();
        assert!(
            loaded.pending.is_empty(),
            "{name} cannot start, pending: {:?}",
            loaded
                .pending
                .iter()
                .map(|p| &p.key_path)
                .collect::<Vec<_>>()
        );
        loaded.require_resolved().unwrap();
        let (committed, budget) = (
            loaded.budget.committed_mb.unwrap(),
            loaded.budget.budget_mb.unwrap(),
        );
        assert!(committed <= budget, "{name}: {committed} of {budget} MB");
    }
}

/// The owner's rule (2026-12-13): the live streaming model (2358 MiB) is pinned resident on the
/// profiles of 24 GB and up and lazy below, so a first session on a big card never waits for the
/// load. Each profile's committed sum is asserted, so a lease moving shows here. On the 24 GB and
/// up profiles the sum is the small cards' 6967 plus the pinned Whisper slot (2852 MiB; the
/// A6000's speakrs workspace is 9 MiB larger), then the streaming model; Parakeet v3 is lazy
/// (owner ruling D-061), so its 3780 MiB is not committed.
#[test]
fn the_streaming_model_is_pinned_from_24_gb_up_and_lazy_below() {
    use ot_engine_config::Residency::{Lazy, Pinned};
    // (profile, residency, committed MiB, budget MiB)
    for (name, want, committed, budget) in [
        ("rtx3080ti-12g", Lazy, 6967, 11_908),
        ("t4-16g", Lazy, 6967, 14_885),
        ("a10g-24g", Pinned, 9_819 + 2358, 22_028),
        ("l4-24g", Pinned, 9_819 + 2358, 22_321),
        ("a6000-48g", Pinned, 9_828 + 2358, 47_620),
    ] {
        let loaded = shipped(name).unwrap();
        assert_eq!(loaded.config.live.streaming.residency, want, "{name}");
        assert_eq!(loaded.config.live.streaming.weights_mb, 2358, "{name}");
        assert_eq!(loaded.budget.committed_mb, Some(committed), "{name}");
        assert_eq!(loaded.budget.budget_mb, Some(budget), "{name}");
        assert_eq!(
            loaded
                .config
                .gpu
                .class_sources
                .contains_key("live.streaming.residency"),
            want == Pinned,
            "{name}"
        );
    }
}

/// A profile for a card the project has not measured says so in typed provenance: every value it
/// sets that `defaults.toml` leaves pending is listed `provisional` in `[gpu.class_sources]`, so the
/// engine warns at start and `/healthz` reports the profile provisional. The measured 3080 Ti
/// profile lists none; the CPU profile's VRAM rows are 0 because a CPU run holds no VRAM, a fact
/// rather than a derivation, so only they may go unlisted.
#[test]
fn every_derived_profile_value_is_typed_provisional() {
    let pending = pending_in_defaults().unwrap();
    assert!(pending.len() > 20, "{pending:?}");
    for name in known_profiles() {
        let sources = shipped(name).unwrap().config.gpu.class_sources;
        if name == "rtx3080ti-12g" {
            assert!(sources.is_empty(), "{name}: {sources:?}");
            continue;
        }
        for key in &pending {
            let no_card = name == "cpu"
                && (key.starts_with("gpu.")
                    || key.contains(".vram.")
                    || key == "models.speakrs-community1.embedding_math");
            if no_card {
                continue;
            }
            assert_eq!(
                sources.get(key).copied(),
                Some(ValueSource::Provisional),
                "{name}: `{key}` is derived, not measured on this card"
            );
        }
    }
}

/// The shipped provisional profiles are the derivation for their card: each loads exactly the
/// configuration `DerivedProfile` derives from the card's NVML total, SM count and tier (the VRAM
/// budget is the NVML total less the 3080 Ti's measured driver share, 380 of 12288 MiB, scaled
/// and rounded up; the decoder count is the 3080 Ti's 3 scaled by SMs from its 80, rounded up;
/// Turing computes the embedding in FP32; every other derived row is copied). So a shipped file
/// cannot drift from the rule the engine applies to a card it has no file for.
#[test]
fn derived_profiles_follow_their_rules() {
    let base = shipped("rtx3080ti-12g").unwrap().config;
    // (profile, NVML total MiB, SM count, tier)
    for (name, total, sms, tier) in [
        ("a6000-48g", 49_140_u64, 84_u32, KernelTier::Sm86),
        ("l4-24g", 23_034, 58, KernelTier::Sm89),
        ("a10g-24g", 22_731, 72, KernelTier::Sm86),
        ("t4-16g", 15_360, 40, KernelTier::Sm75),
    ] {
        let rule = DerivedProfile {
            tier,
            total_mb: total,
            sm_count: sms,
        };
        let mut want = shipped(&rule.name()).unwrap().config;
        let mut have = shipped(name).unwrap().config;
        assert_eq!(
            have.gpu.vram_budget_mb.value(),
            Some(&rule.vram_budget_mb()),
            "{name}"
        );
        assert_eq!(
            have.decode.concurrency.value(),
            Some(&rule.decoders()),
            "{name}"
        );
        if name == "a6000-48g" {
            // The one value the file takes from an observation on the card instead of the
            // rule (its comment gives the lease watch it came from).
            assert_eq!(
                want.models.speakrs_community1.vram.workspace_mb,
                base.models.speakrs_community1.vram.workspace_mb
            );
            want.models.speakrs_community1.vram.workspace_mb =
                have.models.speakrs_community1.vram.workspace_mb.clone();
        }
        if name == "a6000-48g" {
            // The live slots were measured on the card (the test below pins that): the rule
            // derived the same counts, so only their provenance differs.
            assert_eq!(
                have.live.max_redecode_sessions,
                want.live.max_redecode_sessions
            );
            want.live.capacity_source = have.live.capacity_source;
            for key in [
                "live.max_redecode_sessions.parakeet",
                "live.max_redecode_sessions.whisper",
            ] {
                have.gpu.class_sources.remove(key);
            }
        }
        have.gpu.profile.clone_from(&want.gpu.profile);
        assert_eq!(have, want, "{name} is not the derivation for its card");
    }
}

/// Every value is a measurement: the comment above it names the row, the date it ran and the
/// figure, so a number cannot land in the profile without its evidence.
#[test]
fn every_3080ti_value_cites_its_row_date_and_command() {
    let text = std::fs::read_to_string(profile_3080ti()).unwrap();
    let mut comment = String::new();
    for line in text.lines() {
        let t = line.trim();
        if t.starts_with('#') {
            comment.push_str(t);
            comment.push('\n');
            continue;
        }
        if t.is_empty() || t.starts_with('[') {
            comment.clear();
            continue;
        }
        let key = t.split('=').next().unwrap().trim();
        if key == "kernel_tier" {
            // The card's cubin tier (compute capability), not a measurement row.
            comment.clear();
            continue;
        }
        if key == "capacity_source" && t.ends_with("\"provisional\"") {
            // The marker that says the live slots are NOT a measurement; it is checked by
            // `every_profile_marks_its_live_capacity_measured_or_provisional`.
            comment.clear();
            continue;
        }
        let row = [
            "S1",
            "S4",
            "S4b",
            "S8",
            "S14",
            "GPU-BUDGET",
            "S3",
            "S7",
            "N3",
            "GPUM",
        ]
        .iter()
        .any(|r| comment.contains(r));
        let dated = comment.contains("2026-");
        let command = comment.contains("measured by");
        assert!(
            row && dated && command,
            "`{key}` lacks its row, date or command:\n{comment}"
        );
        comment.clear();
    }
}

/// Live runs out of the box on every card the engine ships a profile for: each GPU profile has
/// re-decode slots for both engines (with 0 everywhere no stack can open a live session), and NVIDIA
/// streaming slots, so an operator who installs a streaming model set gets the streaming engine
/// without editing a file (the slots are counted only once a set is provisioned). The CPU profile
/// serves none: a re-decode window every second is GPU work, and the CPU build has no streaming
/// backend. No card's streaming capacity is measured yet, so a profile with streaming slots says
/// its capacity is provisional.
#[test]
fn every_gpu_profile_serves_live_re_decode_and_the_cpu_profile_none() {
    for name in known_profiles() {
        // Defaults, then the profile, loaded the way `config check` loads a file naming it.
        let mut f = tempfile::NamedTempFile::new().unwrap();
        std::io::Write::write_all(&mut f, format!("[gpu]\nprofile = \"{name}\"\n").as_bytes())
            .unwrap();
        let live = check_file(f.path()).unwrap().config.live;
        let r = live.max_redecode_sessions;
        if name == "cpu" {
            assert!(!live.enabled(), "{name}: {r:?}");
            assert_eq!(live.max_streams, 0, "{name}");
        } else {
            assert!(r.parakeet > 0 && r.whisper > 0, "{name}: {r:?}");
            assert!(live.max_streams > 0, "{name}: no streaming slot");
            assert_eq!(
                live.capacity_source,
                ot_engine_config::CapacitySource::Provisional,
                "{name}: the streaming slots are not measured on any card"
            );
        }
    }
}

/// The value of `[live] capacity_source` in a profile's own text and the comment above it.
fn capacity_source(text: &str) -> Option<(String, String)> {
    let mut in_live = false;
    let mut comment = String::new();
    for line in text.lines() {
        let t = line.trim();
        if t.starts_with('#') {
            comment.push_str(t);
            comment.push('\n');
            continue;
        }
        if t.starts_with('[') {
            in_live = t == "[live]";
        } else if in_live && t.starts_with("capacity_source") {
            let value = t.split('=').nth(1)?.trim().trim_matches('"').to_owned();
            return Some((value, comment));
        }
        comment.clear();
    }
    None
}

/// Every live slot count of every profile says where it comes from: measured, with the row, date
/// and command that measured it, or provisional, with the derivation written beside it. A profile
/// that says nothing would be read as measured.
#[test]
fn every_profile_marks_its_live_capacity_measured_or_provisional() {
    for name in known_profiles() {
        let text = ot_engine_config::profile_text(name).unwrap();
        let (value, comment) = capacity_source(&text)
            .unwrap_or_else(|| panic!("{name}: [live] capacity_source is not set in the profile"));
        match value.as_str() {
            "provisional" => assert!(
                comment.contains("PROVISIONAL") && comment.contains("derived"),
                "{name}: a provisional capacity names its derivation:\n{comment}"
            ),
            "measured" => assert!(
                comment.contains("2026-")
                    && comment.contains("measured by")
                    && comment.contains("live-capacity"),
                "{name}: a measured capacity cites its date and command:\n{comment}"
            ),
            other => {
                panic!("{name}: capacity_source `{other}` is neither measured nor provisional")
            }
        }
    }
}

#[test]
fn defaults_document_every_field() {
    let mut previous = "";
    for (n, line) in ot_engine_config::DEFAULTS.lines().enumerate() {
        let is_key = line
            .split_once(" = ")
            .is_some_and(|(k, _)| !k.starts_with('#') && !k.contains(' ') && !k.is_empty());
        if is_key {
            assert!(
                previous.starts_with('#'),
                "defaults.toml line {}: `{line}` has no comment above it",
                n + 1
            );
        }
        previous = line;
    }
}

/// The RTX A6000's live re-decode slots were measured on the card (2026-12-08): the profile says so
/// in `[live]` and in typed provenance for exactly those two keys, and every other derived value of
/// the card stays provisional.
#[test]
fn the_a6000_live_slots_are_measured_and_nothing_else_is() {
    let loaded = shipped("a6000-48g").unwrap();
    let live = &loaded.config.live;
    assert_eq!(
        (
            live.max_redecode_sessions.parakeet,
            live.max_redecode_sessions.whisper
        ),
        (2, 1)
    );
    let sources = &loaded.config.gpu.class_sources;
    let measured: Vec<&str> = sources
        .iter()
        .filter(|(_, s)| **s == ValueSource::Measured)
        .map(|(k, _)| k.as_str())
        .collect();
    assert_eq!(
        measured,
        [
            "live.max_redecode_sessions.parakeet",
            "live.max_redecode_sessions.whisper"
        ]
    );
}
