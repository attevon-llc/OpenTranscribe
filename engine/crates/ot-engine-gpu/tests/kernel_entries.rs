//! The host and engine/kernels/manifest.toml agree on every entry point the host looks up.

use ot_engine_gpu::HOST_ENTRY_POINTS;

#[test]
fn manifest_lists_every_entry_point_the_host_names() {
    let path = concat!(env!("CARGO_MANIFEST_DIR"), "/../../kernels/manifest.toml");
    let doc: toml_edit::DocumentMut = std::fs::read_to_string(path).unwrap().parse().unwrap();
    let areas = doc["area"].as_array_of_tables().unwrap();
    for (area, entries) in HOST_ENTRY_POINTS {
        let table = areas
            .iter()
            .find(|t| {
                t.get("project").and_then(|v| v.as_str()) == Some("ot-engine")
                    && t.get("name").and_then(|v| v.as_str()) == Some(*area)
            })
            .unwrap_or_else(|| panic!("kernels/manifest.toml has no ot-engine area `{area}`"));
        let listed: Vec<&str> = table["entry_points"]
            .as_array()
            .unwrap()
            .iter()
            .filter_map(|v| v.as_str())
            .collect();
        for entry in *entries {
            assert!(
                listed.contains(entry),
                "the host looks up `{entry}` in `{area}`, which kernels/manifest.toml does not list"
            );
        }
    }
}
