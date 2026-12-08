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
            "L0-G item 3a",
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
/// re-decode slots for both engines (with 0 everywhere no stack can open a live session). The CPU
/// profile serves none: a re-decode window every second is GPU work. No profile has NVIDIA
/// streaming slots: the streaming backend is built and its model set is provisioned on demand,
/// but a card's capacity is not measured yet, so `max_streams` stays provisional at 0
/// (`backend/tests/unit/test_engine_provision_manifest.py`).
#[test]
fn every_gpu_profile_serves_live_re_decode_and_the_cpu_profile_none() {
    for name in known_profiles() {
        // Defaults, then the profile, loaded the way `config check` loads a file naming it.
        let mut f = tempfile::NamedTempFile::new().unwrap();
        std::io::Write::write_all(&mut f, format!("[gpu]\nprofile = \"{name}\"\n").as_bytes())
            .unwrap();
        let live = check_file(f.path()).unwrap().config.live;
        assert_eq!(
            live.max_streams, 0,
            "{name}: streaming slots stay provisional until a card is measured"
        );
        let r = live.max_redecode_sessions;
        if name == "cpu" {
            assert!(!live.enabled(), "{name}: {r:?}");
        } else {
            assert!(r.parakeet > 0 && r.whisper > 0, "{name}: {r:?}");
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
        let (value, comment) = capacity_source(text)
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
