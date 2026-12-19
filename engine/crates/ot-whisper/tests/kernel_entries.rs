//! The host and `engine/kernels/manifest.toml` agree on the Whisper kernel areas: every area the
//! host declares is a `whisper` area of the manifest, and every entry point a launcher looks up
//! is listed there. `cargo xtask kernels check` proves the other half: each listed entry is a
//! `#[kernel] pub fn` of the area's source and an `.entry` of every built PTX variant.

use cudakit::KernelArea;
use ot_whisper::kernels::WhisperKernels;

/// `(area, entry points)` of every `whisper` area in the manifest.
fn manifest_areas() -> Vec<(String, Vec<String>)> {
    let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../kernels/manifest.toml");
    ot_test_support::manifest::areas(&path, "whisper")
}

#[test]
fn the_host_areas_are_the_manifests_whisper_areas() {
    let listed: Vec<String> = manifest_areas().into_iter().map(|(name, _)| name).collect();
    let host: Vec<&str> = WhisperKernels::ALL.iter().map(|area| area.name()).collect();
    assert_eq!(listed, host);
}

#[test]
fn the_manifest_lists_every_entry_point_the_host_looks_up() {
    let areas = manifest_areas();
    for area in WhisperKernels::ALL {
        let (_, listed) = areas
            .iter()
            .find(|(name, _)| name == area.name())
            .unwrap_or_else(|| {
                panic!(
                    "kernels/manifest.toml has no whisper area `{}`",
                    area.name()
                )
            });
        for entry in area.host_entry_points() {
            assert!(
                listed.iter().any(|name| name == entry),
                "the host looks up `{entry}` in `{}`, which kernels/manifest.toml does not list",
                area.name()
            );
        }
    }
}
