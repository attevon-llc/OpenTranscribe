//! The serving path has no download code and none of the speakrs APIs that hide the models or
//! load a second weight copy (wave-1 plan section 7.9; each has its reason in section 2.6).

use std::path::{Path, PathBuf};

fn engine_root() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../..")
}

fn rust_sources(dir: &Path, out: &mut Vec<PathBuf>) {
    let Ok(entries) = std::fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() {
            rust_sources(&path, out);
        } else if path.extension().is_some_and(|e| e == "rs") {
            out.push(path);
        }
    }
}

#[test]
fn speakrs_is_built_without_its_download_feature() {
    use cargo_metadata::{CargoOpt, MetadataCommand};
    let metadata = MetadataCommand::new()
        .manifest_path(engine_root().join("Cargo.toml"))
        .features(CargoOpt::AllFeatures)
        .exec()
        .unwrap();
    let resolve = metadata.resolve.as_ref().expect("a resolved graph");
    let node = resolve
        .nodes
        .iter()
        .find(|n| metadata[&n.id].name == "speakrs")
        .expect("speakrs is in the graph");
    assert!(
        !node.features.iter().any(|f| f.as_str() == "online"),
        "speakrs' `online` feature is on: the serving path could download models (D2): {:?}",
        node.features
    );
    assert!(
        node.features.iter().any(|f| f.as_str() == "cpu"),
        "{:?}",
        node.features
    );
}

#[test]
fn no_code_calls_the_forbidden_speakrs_apis() {
    const FORBIDDEN: [&str; 4] = [
        "from_pretrained",
        "clone_shared",
        "into_queued",
        "run_batch_stream",
    ];
    let mut files = Vec::new();
    for krate in ["ot-engine-diar", "ot-engine-server"] {
        rust_sources(
            &engine_root().join("crates").join(krate).join("src"),
            &mut files,
        );
    }
    assert!(
        files.len() > 10,
        "found {} sources: the walk is broken",
        files.len()
    );
    for file in files {
        let text = std::fs::read_to_string(&file).unwrap();
        for (n, line) in text.lines().enumerate() {
            let code = line.trim_start();
            if code.starts_with("//") {
                continue;
            }
            for name in FORBIDDEN {
                assert!(
                    !code.contains(name),
                    "{}:{} uses {name}",
                    file.display(),
                    n + 1
                );
            }
        }
    }
}
