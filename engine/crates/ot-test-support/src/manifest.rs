//! Reading `engine/kernels/manifest.toml` in the kernel-entry tests.

use std::path::Path;

/// `(area, entry points)` of every area of `project` in the manifest at `path`.
///
/// # Panics
/// When the manifest is unreadable or malformed.
#[must_use]
pub fn areas(path: &Path, project: &str) -> Vec<(String, Vec<String>)> {
    let text = std::fs::read_to_string(path).expect("the kernel manifest is readable");
    let doc: toml::Table = toml::from_str(&text).expect("the kernel manifest is TOML");
    doc["area"]
        .as_array()
        .expect("`area` is an array")
        .iter()
        .filter(|area| area["project"].as_str() == Some(project))
        .map(|area| {
            let entries = area["entry_points"]
                .as_array()
                .expect("`entry_points` is an array")
                .iter()
                .map(|entry| {
                    entry
                        .as_str()
                        .expect("an entry point is a string")
                        .to_owned()
                })
                .collect();
            (
                area["name"]
                    .as_str()
                    .expect("an area has a name")
                    .to_owned(),
                entries,
            )
        })
        .collect()
}
