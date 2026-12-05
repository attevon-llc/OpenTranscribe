//! The shipped profiles and automatic selection.

use ot_engine_config::{
    GpuFacts, LoadInputs, MapEnv, check_file, known_profiles, load, resolve_profile,
};

fn card(name: &str, total_mb: u64) -> Option<GpuFacts> {
    Some(GpuFacts {
        name: name.into(),
        total_mb,
    })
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
fn an_unknown_card_is_an_error_that_lists_the_profiles() {
    let err = resolve_profile("auto", card("NVIDIA H100", 81_559).as_ref())
        .unwrap_err()
        .to_string();
    for name in known_profiles() {
        assert!(err.contains(name), "{err}");
    }
    assert!(err.contains("gpu.profile"), "{err}");
}

#[test]
fn a_right_name_on_the_wrong_size_is_an_error() {
    assert!(resolve_profile("auto", card("NVIDIA GeForce RTX 3080 Ti", 8_192).as_ref()).is_err());
}

#[test]
fn an_explicit_name_always_wins_and_unknown_names_fail() {
    assert_eq!(
        resolve_profile("t4-16g", card("NVIDIA H100", 81_559).as_ref()).unwrap(),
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

#[test]
fn the_3080ti_profile_waits_on_m0_instead_of_inventing_numbers() {
    let loaded = check_file(
        &std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../config/profiles/rtx3080ti-12g.toml"),
    )
    .unwrap();
    let rows: Vec<_> = loaded.pending.iter().map(|p| p.row.as_str()).collect();
    for row in ["S1", "S4", "S4b", "S8", "S14", "L0-G item 3a"] {
        assert!(rows.contains(&row), "{row} missing from {rows:?}");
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
