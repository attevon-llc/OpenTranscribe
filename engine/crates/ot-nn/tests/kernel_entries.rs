//! The host and `engine/kernels/manifest.toml` agree on the `nn` kernel areas: every `nn` area
//! the host declares is a manifest area of project `nn`, and every entry point a launcher looks
//! up is listed there. `cargo xtask kernels check` proves the other half (each listed entry is a
//! `#[kernel] pub fn` of the area's source and an `.entry` of every built PTX variant).

#![expect(
    clippy::unwrap_used,
    reason = "helpers outside #[test] fns: a malformed manifest must fail the test"
)]

use cudakit::KernelArea;
use ot_nn::kernels::NnKernels;

/// `(area, entry points)` of every area of `project` in the manifest.
fn manifest_areas(project: &str) -> Vec<(String, Vec<String>)> {
    let path = concat!(env!("CARGO_MANIFEST_DIR"), "/../../kernels/manifest.toml");
    let text = std::fs::read_to_string(path).unwrap();
    let doc: toml::Table = toml::from_str(&text).unwrap();
    doc["area"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|area| area["project"].as_str() == Some(project))
        .map(|area| {
            let entries = area["entry_points"]
                .as_array()
                .unwrap()
                .iter()
                .map(|entry| entry.as_str().unwrap().to_owned())
                .collect();
            (area["name"].as_str().unwrap().to_owned(), entries)
        })
        .collect()
}

#[test]
fn the_host_nn_areas_are_the_manifests_nn_areas() {
    let listed: Vec<String> = manifest_areas("nn")
        .into_iter()
        .map(|(name, _)| name)
        .collect();
    let host: Vec<&str> = NnKernels::NN.iter().map(|area| area.name()).collect();
    assert_eq!(listed, host);
}

#[test]
fn the_manifest_lists_every_entry_point_the_host_looks_up() {
    let areas = manifest_areas("nn");
    for area in NnKernels::NN {
        let (_, listed) = areas
            .iter()
            .find(|(name, _)| name == area.name())
            .unwrap_or_else(|| panic!("kernels/manifest.toml has no nn area `{}`", area.name()));
        for entry in area.host_entry_points() {
            assert!(
                listed.iter().any(|name| name == entry),
                "the host looks up `{entry}` in `{}`, which kernels/manifest.toml does not list",
                area.name()
            );
        }
    }
}

#[test]
fn the_shared_areas_are_built_whisper_areas_with_their_own_names() {
    // FD-1: the nn runtime loads the Whisper project's modules, so their names and entries are
    // the Whisper manifest's, and they are built (a source-only area would embed nothing).
    let path = concat!(env!("CARGO_MANIFEST_DIR"), "/../../kernels/manifest.toml");
    let doc: toml::Table = toml::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
    let whisper = manifest_areas("whisper");
    for area in NnKernels::SHARED {
        assert!(
            whisper.iter().any(|(name, _)| name == area.name()),
            "{} is not a whisper area",
            area.name()
        );
        let state = doc["area"]
            .as_array()
            .unwrap()
            .iter()
            .find(|a| a["name"].as_str() == Some(area.name()))
            .and_then(|a| a["state"].as_str());
        assert_eq!(state, Some("built"), "{}", area.name());
    }
}
