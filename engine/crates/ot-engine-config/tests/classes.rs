//! The shipped classes (`engine/config/classes/`): a VRAM-budget class and the light Whisper
//! models, layered over a profile and under the operator file.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

use std::io::Write;

use ot_engine_config::{
    GpuFacts, LoadInputs, Loaded, MapEnv, NativeDevice, ValueSource, check_file, class_text,
    known_classes, load,
};
use tempfile::NamedTempFile;

const LIGHT: [&str; 7] = [
    "light-tiny",
    "light-tiny-en",
    "light-base",
    "light-base-en",
    "light-small",
    "light-small-en",
    "light-distil-large-v3",
];

fn loaded(profile: &str, classes: &[&str], operator: Option<&str>) -> Result<Loaded, String> {
    let list = format!(
        "[{}]",
        classes
            .iter()
            .map(|c| format!("\"{c}\""))
            .collect::<Vec<_>>()
            .join(",")
    );
    let env = MapEnv::new([
        ("OT_ENGINE__GPU__PROFILE", profile),
        ("OT_ENGINE__GPU__CLASSES", list.as_str()),
    ]);
    let file = operator.map(|text| {
        let mut f = NamedTempFile::new().unwrap();
        f.write_all(text.as_bytes()).unwrap();
        f
    });
    load(&LoadInputs {
        operator_file: file.as_ref().map(NamedTempFile::path),
        env: &env,
        // The card the profile serves: a budget is checked against the card's memory.
        gpu: Some(match profile {
            "a6000-48g" => GpuFacts {
                name: "NVIDIA RTX A6000".into(),
                total_mb: 49_140,
                compute_capability: (8, 6),
                sm_count: 84,
            },
            _ => GpuFacts {
                name: "NVIDIA GeForce RTX 3080 Ti".into(),
                total_mb: 12_288,
                compute_capability: (8, 6),
                sm_count: 80,
            },
        }),
    })
    .map_err(|e| e.to_string())
}

#[test]
fn the_shipped_classes_are_the_budget_class_and_the_seven_light_models() {
    let mut names = known_classes();
    names.sort_unstable();
    let mut want: Vec<&str> = LIGHT.to_vec();
    want.push("vram-4g");
    want.sort_unstable();
    assert_eq!(names, want);
    let dir = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../config/classes");
    let mut on_disk: Vec<String> = std::fs::read_dir(dir)
        .unwrap()
        .map(|e| {
            e.unwrap()
                .path()
                .file_stem()
                .unwrap()
                .to_string_lossy()
                .into_owned()
        })
        .collect();
    on_disk.sort();
    assert_eq!(
        on_disk, names,
        "a class file the table does not list can never be named"
    );
}

#[test]
fn every_class_validates_over_every_gpu_profile() {
    for profile in ["rtx3080ti-12g", "a6000-48g"] {
        for class in known_classes() {
            // vram-4g alone refuses the default Whisper (below); the light classes carry their own.
            if class == "vram-4g" {
                continue;
            }
            let l = loaded(profile, &[class], None)
                .unwrap_or_else(|e| panic!("{profile} {class}: {e}"));
            assert_eq!(l.config.gpu.classes, [class]);
        }
    }
}

/// A light Whisper on a host with no card: the class sets the model, its export and its VRAM rows
/// as measured on a card, and the `cpu` profile still runs it on the CPU, so the 0 MB budget never
/// refuses it.
#[test]
fn every_light_class_validates_over_the_cpu_profile() {
    for class in LIGHT {
        let list = format!("[\"{class}\"]");
        let env = MapEnv::new([
            ("OT_ENGINE__GPU__PROFILE", "cpu"),
            ("OT_ENGINE__GPU__CLASSES", list.as_str()),
        ]);
        let l = load(&LoadInputs {
            operator_file: None,
            env: &env,
            gpu: None,
        })
        .unwrap_or_else(|e| panic!("cpu {class}: {e}"));
        let native = &l.config.models.whisper_large_v3_turbo.native;
        assert_eq!(native.device, NativeDevice::Cpu, "{class}");
        assert_eq!(
            l.budget.lazy_asr_mb, None,
            "{class}: no Whisper on the card"
        );
    }
}

#[test]
fn a_class_sits_over_the_profile_and_under_the_operator_file() {
    let plain = loaded("rtx3080ti-12g", &[], None).unwrap();
    let small = loaded("rtx3080ti-12g", &["light-small"], None).unwrap();
    let turbo = |l: &Loaded| l.config.models.whisper_large_v3_turbo.native.dir.clone();
    assert_ne!(turbo(&plain), turbo(&small));
    assert!(turbo(&small).contains("whisper-native/whisper-small/"));
    let operated = loaded(
        "rtx3080ti-12g",
        &["light-small"],
        Some("[models.whisper-large-v3-turbo.native.lane]\ngroups = 3\n"),
    )
    .unwrap();
    let order: Vec<&str> = operated.sources.iter().map(String::as_str).collect();
    let at = |needle: &str| order.iter().position(|s| s.contains(needle)).unwrap();
    assert!(
        at("profile rtx3080ti-12g") < at("class light-small"),
        "{order:?}"
    );
    assert!(at("class light-small") < at("operator file"), "{order:?}");
    assert_eq!(
        operated
            .config
            .models
            .whisper_large_v3_turbo
            .native
            .lane
            .groups,
        3
    );
}

#[test]
fn an_unknown_class_is_refused_and_the_known_ones_are_listed() {
    let err = loaded("rtx3080ti-12g", &["light-huge"], None).unwrap_err();
    assert!(
        err.contains("light-huge") && err.contains("gpu.classes"),
        "{err}"
    );
    for name in known_classes() {
        assert!(err.contains(name), "{err}");
    }
}

/// The 4 GB budget class: a 4096 MiB card is a 3716 MiB budget. Over the 12 GB profile it holds a
/// light Whisper, and large-v3-turbo only as a lane smaller than the default 8 groups (the
/// registry loads the largest lane that fits: 928 headroom + 2167 smallest lease of 3716), which
/// `config check` admits; a model whose smallest lease does not fit is refused with the message
/// about the lazy Whisper that can never load.
#[test]
fn a_four_gb_budget_admits_a_light_whisper_and_a_small_turbo_lane() {
    let turbo = loaded("rtx3080ti-12g", &["vram-4g"], None).unwrap();
    assert_eq!(turbo.budget.budget_mb, Some(3_716));
    assert_eq!(turbo.budget.lazy_asr_mb, Some(3_167), "the full lane");
    let err = loaded(
        "rtx3080ti-12g",
        &["vram-4g"],
        Some("[models.whisper-large-v3-turbo.native.lane]\ngroups = 1\nwidth = 5\n"),
    )
    .unwrap_err();
    assert!(err.contains("speech recognition could never load"), "{err}");
    assert!(err.contains("models.whisper-large-v3-turbo.vram"), "{err}");
    assert!(err.contains("gpu.vram_budget_mb is 3716"), "{err}");
    // Over the 12 GB profile's 928 MiB of headroom a 3716 MiB budget has 2788 MiB for the lazy
    // Whisper: the derived leases of the first five fit; whisper-small.en (19 alignment heads
    // widen its replay rows) and distil-large-v3 (1.4 GiB of weights) do not.
    let fits = |light: &str| loaded("rtx3080ti-12g", &["vram-4g", light], None);
    for light in [
        "light-tiny",
        "light-tiny-en",
        "light-base",
        "light-base-en",
        "light-small",
    ] {
        let l = fits(light).unwrap_or_else(|e| panic!("{light} on 4 GB: {e}"));
        let (budget, committed, lazy) = (
            l.budget.budget_mb.unwrap(),
            l.budget.committed_mb.unwrap(),
            l.budget.lazy_asr_mb.unwrap(),
        );
        assert_eq!(budget, 3716);
        assert!(
            committed + lazy <= budget,
            "{light}: {committed} + {lazy} of {budget}"
        );
    }
    for light in ["light-small-en", "light-distil-large-v3"] {
        let err = fits(light).unwrap_err();
        assert!(
            err.contains("speech recognition could never load"),
            "{light}: {err}"
        );
    }
}

#[test]
fn a_process_that_serves_no_diarization_does_not_commit_the_diarization_lease() {
    let both = loaded("rtx3080ti-12g", &["light-small"], None).unwrap();
    let asr_only = loaded(
        "rtx3080ti-12g",
        &["light-small"],
        Some("[server]\nroles = [\"asr\"]\n"),
    )
    .unwrap();
    let speakrs = both.budget.committed_mb.unwrap() - asr_only.budget.committed_mb.unwrap();
    assert_eq!(
        speakrs,
        33 + 2698 + 181 + 559 + 33 + 870,
        "speakrs's and the gender classifier's weights and workspace of the 12 GB profile, and the \
         live copy's lease"
    );
}

/// The values of a class that name what it serves; every other value is a number somebody
/// measured or derived.
const IDENTITY_KEYS: [&str; 2] = [
    "models.whisper-large-v3-turbo.native.model",
    "models.whisper-large-v3-turbo.native.dir",
];

/// The model each light class serves: its engine id in the model descriptors.
fn served_model(class: &str) -> String {
    match class.strip_prefix("light-").unwrap() {
        n if n.ends_with("-en") => format!("whisper-{}.en", n.trim_end_matches("-en")),
        n => format!("whisper-{n}"),
    }
}

#[test]
fn a_light_class_serves_the_model_it_is_named_for_and_the_default_serves_turbo() {
    let plain = loaded("rtx3080ti-12g", &[], None).unwrap();
    assert_eq!(
        plain.config.models.whisper_large_v3_turbo.native.model,
        "whisper-large-v3-turbo"
    );
    for class in LIGHT {
        let l = loaded("rtx3080ti-12g", &[class], None).unwrap();
        let native = &l.config.models.whisper_large_v3_turbo.native;
        assert_eq!(native.model, served_model(class), "{class}");
        assert!(
            native
                .dir
                .contains(&format!("whisper-native/{}/", native.model)),
            "{class}: the export dir is the model's: {}",
            native.dir
        );
    }
}

/// Every key of a class says where its value comes from, as a profile's keys do: measured, with the
/// row, the date and the command, or provisional, listed in `[gpu.class_sources]` with its
/// derivation written beside it. A class that says nothing would be read as measured.
#[test]
fn every_class_value_says_whether_it_was_measured_or_is_provisional() {
    for name in known_classes() {
        let text = class_text(name).unwrap();
        let sources: toml::Table = text.parse().unwrap();
        let typed = |path: &str| {
            sources
                .get("gpu")
                .and_then(|g| g.get("class_sources"))
                .and_then(|t| t.get(path))
                .and_then(toml::Value::as_str)
                == Some("provisional")
        };
        let mut table = String::new();
        let mut comment = String::new();
        for line in text.lines() {
            let t = line.trim();
            if t.starts_with('#') {
                comment.push_str(t);
                comment.push('\n');
                continue;
            }
            if t.is_empty() {
                comment.clear();
                continue;
            }
            if let Some(header) = t.strip_prefix('[') {
                table = header.trim_end_matches(']').to_owned();
                comment.clear();
                continue;
            }
            if table == "gpu.class_sources" {
                continue;
            }
            let key = t.split('=').next().unwrap().trim();
            let path = format!("{table}.{key}");
            let provisional = typed(&path) && comment.contains("derived");
            let measured = comment.contains("GPUM")
                && comment.contains("2026-")
                && comment.contains("measured by");
            assert!(
                provisional || measured || IDENTITY_KEYS.contains(&path.as_str()),
                "{name}: `{path}` is neither measured nor listed provisional in gpu.class_sources:\n{comment}"
            );
            comment.clear();
        }
    }
}

#[test]
fn a_loaded_light_class_reports_its_derived_values_as_provisional() {
    let l = loaded("rtx3080ti-12g", &["light-tiny"], None).unwrap();
    let keys: Vec<&str> = l
        .config
        .gpu
        .class_sources
        .iter()
        .filter(|(_, s)| **s == ValueSource::Provisional)
        .map(|(k, _)| k.as_str())
        .collect();
    assert_eq!(keys.len(), 7, "{keys:?}");
    assert!(keys.contains(&"models.whisper-large-v3-turbo.native.lane.groups"));
    assert!(keys.contains(&"models.whisper-large-v3-turbo.vram.workspace_mb"));
    let budget: toml::Table = class_text("vram-4g").unwrap().parse().unwrap();
    assert!(
        budget["gpu"].get("class_sources").is_none(),
        "a class whose numbers were measured lists nothing"
    );
    let plain = loaded("rtx3080ti-12g", &[], None).unwrap();
    assert!(plain.config.gpu.class_sources.is_empty());
}

/// A layer that sets a derived key back to pending is reported as pending, not as a misspelt
/// `class_sources` key.
#[test]
fn a_derived_key_set_back_to_pending_is_pending_not_unknown() {
    let l = loaded(
        "a6000-48g",
        &[],
        Some("[decode]\nconcurrency = { pending = \"S8\" }\n"),
    )
    .unwrap();
    assert!(
        l.pending.iter().any(|p| p.key_path == "decode.concurrency"),
        "{:?}",
        l.pending
    );
}

#[test]
fn a_class_source_must_name_a_key_the_configuration_has() {
    let err = loaded(
        "rtx3080ti-12g",
        &[],
        Some("[gpu.class_sources]\n\"models.whisper-large-v3-turbo.vram.workspace_mbb\" = \"provisional\"\n"),
    )
    .unwrap_err();
    assert!(err.contains("gpu.class_sources"), "{err}");
    assert!(err.contains("workspace_mbb"), "{err}");
}

#[test]
fn checking_a_file_that_names_a_class_applies_it() {
    let mut f = NamedTempFile::new().unwrap();
    f.write_all(b"[gpu]\nprofile = \"rtx3080ti-12g\"\nclasses = [\"vram-4g\", \"light-base\"]\n")
        .unwrap();
    let l = check_file(f.path()).unwrap();
    assert_eq!(l.config.gpu.vram_budget_mb.value(), Some(&3716));
    assert!(
        l.config
            .models
            .whisper_large_v3_turbo
            .native
            .dir
            .contains("whisper-base/")
    );
}
