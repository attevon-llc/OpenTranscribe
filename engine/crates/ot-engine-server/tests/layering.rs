//! The layering of the engine workspace, read from `cargo metadata`.
//!
//! A new crate, or a dependency that points the wrong way, fails here instead of in review.
//! Only normal and build dependencies count: a dev-dependency does not reach a shipped binary.
//! The same map is the table in `engine/README.md`, which is checked against this file.

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;

use cargo_metadata::{DependencyKind, MetadataCommand};

/// Crates that never name a tonic, axum or CUDA crate as a dependency.
const CORE_BANNED_PREFIXES: [&str; 4] = ["tonic", "axum", "cudarc", "cudakit"];

/// The CPU-only model crates: they never name a
/// CUDA crate.
/// Span export crates: the server wires the exporter, every other crate only opens `tracing`
/// spans (no OpenTelemetry type crosses a crate boundary).
const EXPORTER_PREFIXES: [&str; 2] = ["opentelemetry", "tracing-opentelemetry"];

const CUDA_BANNED_CRATES: [&str; 6] = [
    "ot-pii",
    "ot-spacy",
    "ot-spacy-nn",
    "ot-cluster",
    "ot-cpu",
    "ot-diart",
];
const CUDA_PREFIXES: [&str; 2] = ["cudarc", "cudakit"];

/// Live sessions. The metric families live in the core
/// registry; the server turns `[live]` into its settings and wires the model parts in, so the
/// crate itself names no config or GPU crate. The re-decode adapters submit live windows
/// through the `AsrBackend` trait of ot-engine-asr (no backend feature) and read them through
/// ot-engine-audio's `PcmRead`. A session's speech start and end come from the shared
/// endpointer, which lives in ot-engine-vad beside the probability stream it reads
/// (the live transcription prior-art notes, V-1). Online diarization runs diart's
/// clustering from ot-diart, which is pure (no model, no engine crate) and has the live crate as
/// its one consumer; the models stay behind the live crate's `LiveDiarModels` trait, which the
/// server implements over the speakrs runner, so the live crate still names no GPU crate.
/// A live word gets its speaker by the batch assembly's overlap rule (
/// "no second assignment rule"), so the live crate uses ot-engine-assemble, which is pure (no
/// engine crate, no I/O). Live consolidation re-clusters a session's recent speech with
/// ot-cluster's complete linkage (pure CPU, no engine crate), the same clustering as cross-file
/// speaker grouping, instead of a second implementation.
const LIVE_DEPS: &[&str] = &[
    "ot-engine-core",
    "ot-engine-asr",
    "ot-engine-audio",
    "ot-engine-vad",
    "ot-diart",
    "ot-engine-assemble",
    "ot-cluster",
];

/// workspace crate -> the workspace crates it may depend on. `None` means "any" (the binary).
fn allowed_internal() -> BTreeMap<&'static str, Option<&'static [&'static str]>> {
    BTreeMap::from([
        ("ot-engine-proto", Some(&[][..])),
        ("ot-engine-config", Some(&[][..])),
        ("ot-engine-core", Some(&[][..])),
        ("ot-engine-audio", Some(&["ot-engine-core"][..])),
        (
            "ot-engine-gpu",
            Some(
                &[
                    // The registry and batchers read their `[models.<id>]`, `[registry]`
                    // and batching keys from the (pure) config crate.
                    "ot-engine-config",
                    "ot-engine-core",
                    "ot-ptx-sm75",
                    "ot-ptx-sm80",
                    "ot-ptx-sm120",
                ][..],
            ),
        ),
        (
            "ot-engine-diar",
            // The gender model (`gender` feature) runs on ot-encoder's wav2vec2.
            Some(&["ot-engine-core", "ot-engine-gpu", "ot-encoder"][..]),
        ),
        // The VAD scan, the ASR traits and backends, post-processing.
        // The Silero scan encodes its windows on the engine's one CPU pool (ot-cpu, a leaf crate
        // with no engine or GPU dependency), so it runs inside the [cpu] budget.
        // The GPU scan (`[vad] device = "cuda"`) launches ot-nn's fused LSTM-with-head kernel and
        // checks it against ot-nn's host references: a model crate running on the shared encoder
        // kernels, as ot-engine-diar does on ot-encoder. The kernels are embedded only with the
        // `kernels` feature, and ot-nn names no engine crate, so no cycle or engine edge appears.
        (
            "ot-engine-vad",
            Some(&["ot-engine-audio", "ot-cpu", "ot-nn"][..]),
        ),
        (
            "ot-engine-asr",
            Some(
                &[
                    "ot-engine-core",
                    "ot-engine-audio",
                    "ot-engine-gpu",
                    "ot-engine-vad",
                    // The native Whisper backend drives ot-whisper's decode lane.
                    "ot-whisper",
                ][..],
            ),
        ),
        ("ot-engine-assemble", Some(&[][..])),
        // Word timing by CTC forced alignment runs its wav2vec2 model on ot-encoder.
        ("ot-engine-align", Some(&["ot-encoder"][..])),
        ("ot-engine-live", Some(LIVE_DEPS)),
        // The live load harness is a leaf tool that speaks the wire protocol and shares
        // no engine code (its fake server is for tests; nothing in the engine depends on it).
        // The profile tuner reads and checks profiles with the engine's own (pure) config
        // crate, so a proposed profile is validated by the code that will load it.
        // The load generator's batch side is a gRPC client of the published contract, so it
        // uses the generated types of ot-engine-proto (no logic) and nothing of the engine core.
        (
            "ot-engine-bench",
            Some(&["ot-engine-config", "ot-engine-proto"][..]),
        ),
        ("ot-engine-server", None),
        // The native Whisper runtime stands alone so it can be measured and handed
        // upstream without the engine.
        // Its internal dependencies are its own generated kernel artifact crates and,
        // for its CPU backend, the engine's CPU products and pool.
        (
            "ot-whisper",
            Some(&["ot-whisper-ptx-sm75", "ot-whisper-ptx-sm80", "ot-cpu"][..]),
        ),
        // The bench is a leaf tool: it also uses the shared Whisper word module in ot-engine-asr
        // to turn native alignments into word timestamps.
        (
            "ot-whisper-bench",
            Some(&["ot-whisper", "ot-engine-asr", "ot-engine-core"][..]),
        ),
        // The encoder runtime
        // reuses ot-whisper's safetensors mapping, parity metrics and operation references, and
        // ot-nn's kernels and their references (the BERT-family and wav2vec2 device
        // paths); it depends on no engine crate.
        // Its CPU backend runs on ot-cpu's products and thread pool.
        ("ot-encoder", Some(&["ot-whisper", "ot-nn", "ot-cpu"][..])),
        ("ot-encoder-bench", Some(&["ot-encoder"][..])),
        ("ot-ptx-sm75", Some(&[][..])),
        ("ot-ptx-sm80", Some(&[][..])),
        ("ot-ptx-sm120", Some(&[][..])),
        ("ot-whisper-ptx-sm75", Some(&[][..])),
        ("ot-whisper-ptx-sm80", Some(&[][..])),
        // The shared encoder kernels: the Whisper runtime for
        // the reused areas, the parity metric and the references, and its own artifact crates.
        (
            "ot-nn",
            Some(&["ot-whisper", "ot-nn-ptx-sm75", "ot-nn-ptx-sm80"][..]),
        ),
        ("ot-nn-ptx-sm75", Some(&[][..])),
        ("ot-nn-ptx-sm80", Some(&[][..])),
        // SpaCy's thinc layers, tagger and transition systems, CPU only.
        ("ot-spacy-nn", Some(&[][..])),
        // The CPU spaCy port (package, tokenizer, attribute ruler, lemmatizer,
        // the whole pipeline) on the model components of ot-spacy-nn. Both stay CUDA-banned.
        ("ot-spacy", Some(&["ot-spacy-nn"][..])),
        // The Text service glue. It reaches the model
        // runtimes (ot-encoder, ot-spacy, ot-pii) when they are wired in, and the governor's
        // leases through ot-engine-gpu; it is not CUDA-banned, the device encoders run under it.
        (
            "ot-engine-text",
            Some(
                &[
                    "ot-engine-core",
                    "ot-engine-config",
                    "ot-engine-gpu",
                    "ot-encoder",
                    "ot-spacy",
                    "ot-pii",
                    // Text.Sentences on the transcript assembly's Punkt port.
                    "ot-engine-assemble",
                ][..],
            ),
        ),
        // The Presidio pattern recognizers, CPU only. They read CPython's Unicode
        // predicates and `str.lower` from ot-spacy, which also supplies the lemmas.
        ("ot-pii", Some(&["ot-spacy"][..])),
        // Cross-file speaker clustering, CPU only; it depends on no engine crate. The server
        // (Cluster RPC) and the live crate (consolidation) depend on it.
        ("ot-cluster", Some(&[][..])),
        // The CPU compute layer (GEMM and the budgeted thread pool) of the CPU backends;
        // it knows no model, no engine crate and no CUDA crate.
        ("ot-cpu", Some(&[][..])),
        // PB-E: on-demand HLS playback (the media playback design notes). It
        // runs its probes and jobs on ot-engine-audio's sandboxed ffmpeg runner.
        ("ot-engine-playback", Some(&["ot-engine-audio"][..])),
        // Diart's online diarization, CPU only and pure: no engine crate, no model, no
        // audio. ot-engine-live is its only consumer.
        ("ot-diart", Some(&[][..])),
        // Test helpers shared across crates; a dev-dependency only (dev edges are not counted
        // here), and a leaf: it names no engine or model crate, so it can never form a cycle.
        ("ot-test-support", Some(&[][..])),
        ("xtask", Some(&[][..])),
    ])
}

/// The crates that may speak the wire contract: the server, and the load harness, which is a
/// gRPC client of that contract. No engine crate may: they stay transport-agnostic.
const PROTO_USERS: [&str; 2] = ["ot-engine-server", "ot-engine-bench"];

/// What one workspace crate depends on, split into workspace crates and everything else.
#[derive(Debug, Default)]
struct Deps {
    internal: BTreeSet<String>,
    external: BTreeSet<String>,
}

fn violations(graph: &BTreeMap<String, Deps>) -> Vec<String> {
    let allowed = allowed_internal();
    let mut found = Vec::new();
    let names: BTreeSet<&str> = graph.keys().map(String::as_str).collect();
    let expected: BTreeSet<&str> = allowed.keys().copied().collect();
    for extra in names.difference(&expected) {
        found.push(format!("{extra} is not in the crate map"));
    }
    for missing in expected.difference(&names) {
        found.push(format!(
            "{missing} is in the crate map but not in the workspace"
        ));
    }
    for (name, deps) in graph {
        if let Some(Some(permitted)) = allowed.get(name.as_str()) {
            for dep in deps
                .internal
                .iter()
                .filter(|d| !permitted.contains(&d.as_str()))
            {
                found.push(format!("{name} must not depend on {dep}"));
            }
        }
        if !PROTO_USERS.contains(&name.as_str()) && deps.internal.contains("ot-engine-proto") {
            found.push(format!(
                "{name} depends on ot-engine-proto; only {} may",
                PROTO_USERS.join(" and ")
            ));
        }
        if CUDA_BANNED_CRATES.contains(&name.as_str()) {
            for dep in &deps.external {
                if CUDA_PREFIXES.iter().any(|p| dep.starts_with(p)) {
                    found.push(format!("{name} is CPU-only and must not depend on {dep}"));
                }
            }
        }
        if name != "ot-engine-server" {
            for dep in &deps.external {
                if EXPORTER_PREFIXES.iter().any(|p| dep.starts_with(p)) {
                    found.push(format!("{name} must not depend on the span exporter {dep}"));
                }
            }
        }
        if name == "ot-engine-core" {
            for dep in &deps.external {
                if CORE_BANNED_PREFIXES.iter().any(|p| dep.starts_with(p)) {
                    found.push(format!("ot-engine-core must not depend on {dep}"));
                }
            }
        }
    }
    found
}

fn workspace_graph() -> Result<BTreeMap<String, Deps>, cargo_metadata::Error> {
    let metadata = MetadataCommand::new().exec()?;
    let members: BTreeSet<_> = metadata.workspace_members.iter().collect();
    let in_workspace: BTreeSet<&str> = metadata
        .packages
        .iter()
        .filter(|p| members.contains(&p.id))
        .map(|p| p.name.as_str())
        .collect();
    let mut graph = BTreeMap::new();
    for package in metadata.packages.iter().filter(|p| members.contains(&p.id)) {
        let mut deps = Deps::default();
        for dep in package
            .dependencies
            .iter()
            .filter(|d| d.kind != DependencyKind::Development)
        {
            let set = if in_workspace.contains(dep.name.as_str()) {
                &mut deps.internal
            } else {
                &mut deps.external
            };
            set.insert(dep.name.clone());
        }
        graph.insert(package.name.to_string(), deps);
    }
    Ok(graph)
}

/// The manifest of every workspace member, by crate name.
fn member_manifests() -> Result<BTreeMap<String, String>, Box<dyn std::error::Error>> {
    let metadata = MetadataCommand::new().no_deps().exec()?;
    let mut manifests = BTreeMap::new();
    for package in metadata.workspace_packages() {
        let text = std::fs::read_to_string(&package.manifest_path)?;
        manifests.insert(package.name.to_string(), text);
    }
    Ok(manifests)
}

/// Whether a member manifest takes the workspace lint table (`[lints] workspace = true`).
fn inherits_workspace_lints(manifest: &str) -> Result<bool, toml::de::Error> {
    let manifest: toml::Table = manifest.parse()?;
    Ok(manifest
        .get("lints")
        .and_then(|lints| lints.get("workspace"))
        .and_then(toml::Value::as_bool)
        == Some(true))
}

fn graph_of(edges: &[(&str, &[&str], &[&str])]) -> BTreeMap<String, Deps> {
    edges
        .iter()
        .map(|(name, internal, external)| {
            let deps = Deps {
                internal: internal.iter().map(|s| (*s).to_owned()).collect(),
                external: external.iter().map(|s| (*s).to_owned()).collect(),
            };
            ((*name).to_owned(), deps)
        })
        .collect()
}

fn clean_edges() -> Vec<(
    &'static str,
    &'static [&'static str],
    &'static [&'static str],
)> {
    allowed_internal()
        .into_keys()
        .map(|name| (name, &[][..], &[][..]))
        .collect()
}

#[test]
fn the_workspace_follows_the_crate_map() -> Result<(), cargo_metadata::Error> {
    let found = violations(&workspace_graph()?);
    assert!(found.is_empty(), "layering violations: {found:#?}");
    Ok(())
}

#[test]
fn core_depending_on_tonic_is_reported() {
    let mut edges = clean_edges();
    edges.retain(|(n, _, _)| *n != "ot-engine-core");
    edges.push(("ot-engine-core", &[], &["tonic"]));
    let found = violations(&graph_of(&edges));
    assert_eq!(found, ["ot-engine-core must not depend on tonic"]);
}

#[test]
fn a_crate_other_than_the_server_depending_on_an_exporter_is_reported() {
    let graph = graph_of(&[
        ("ot-engine-core", &[], &["opentelemetry_sdk"]),
        ("ot-engine-server", &[], &["opentelemetry-otlp"]),
    ]);
    let found = violations(&graph);
    assert!(
        found
            .iter()
            .any(|f| f.contains("ot-engine-core") && f.contains("opentelemetry_sdk")),
        "{found:?}"
    );
    assert!(
        !found.iter().any(|f| f.contains("ot-engine-server")),
        "{found:?}"
    );
}

#[test]
fn core_depending_on_an_internal_crate_is_reported() {
    let mut edges = clean_edges();
    edges.retain(|(n, _, _)| *n != "ot-engine-core");
    edges.push(("ot-engine-core", &["ot-engine-gpu"], &[]));
    let found = violations(&graph_of(&edges));
    assert_eq!(found, ["ot-engine-core must not depend on ot-engine-gpu"]);
}

#[test]
fn only_the_server_and_the_bench_may_depend_on_the_proto_crate() {
    let mut edges = clean_edges();
    edges.retain(|(n, _, _)| *n != "ot-engine-diar");
    edges.push(("ot-engine-diar", &["ot-engine-proto"], &[]));
    let found = violations(&graph_of(&edges));
    assert!(found.contains(
        &"ot-engine-diar depends on ot-engine-proto; only ot-engine-server and ot-engine-bench may"
            .to_owned()
    ));
}

#[test]
fn the_bench_may_depend_on_the_proto_crate_and_nothing_else_of_the_engine() {
    let mut edges = clean_edges();
    edges.retain(|(n, _, _)| *n != "ot-engine-bench");
    edges.push((
        "ot-engine-bench",
        &["ot-engine-config", "ot-engine-proto"],
        &[],
    ));
    assert_eq!(violations(&graph_of(&edges)), Vec::<String>::new());
    edges.retain(|(n, _, _)| *n != "ot-engine-bench");
    edges.push((
        "ot-engine-bench",
        &["ot-engine-proto", "ot-engine-core"],
        &[],
    ));
    assert_eq!(
        violations(&graph_of(&edges)),
        ["ot-engine-bench must not depend on ot-engine-core"]
    );
}

#[test]
fn the_whisper_runtime_depending_on_an_engine_crate_is_reported() {
    let mut edges = clean_edges();
    edges.retain(|(n, _, _)| *n != "ot-whisper");
    edges.push(("ot-whisper", &["ot-engine-core"], &[]));
    let found = violations(&graph_of(&edges));
    assert_eq!(found, ["ot-whisper must not depend on ot-engine-core"]);
}

#[test]
fn the_vad_depending_on_the_asr_crate_is_reported() {
    let mut edges = clean_edges();
    edges.retain(|(n, _, _)| *n != "ot-engine-vad");
    edges.push(("ot-engine-vad", &["ot-engine-audio", "ot-engine-asr"], &[]));
    let found = violations(&graph_of(&edges));
    assert_eq!(found, ["ot-engine-vad must not depend on ot-engine-asr"]);
}

#[test]
fn the_spacy_layers_depending_on_cuda_are_reported() {
    let mut edges = clean_edges();
    edges.retain(|(n, _, _)| *n != "ot-spacy-nn");
    edges.push(("ot-spacy-nn", &[], &["cudakit"]));
    let found = violations(&graph_of(&edges));
    assert_eq!(
        found,
        ["ot-spacy-nn is CPU-only and must not depend on cudakit"]
    );
}

#[test]
fn a_cpu_model_crate_depending_on_cuda_is_reported() {
    let mut edges = clean_edges();
    edges.retain(|(n, _, _)| *n != "ot-spacy");
    edges.push(("ot-spacy", &[], &["cudakit"]));
    let found = violations(&graph_of(&edges));
    assert_eq!(
        found,
        ["ot-spacy is CPU-only and must not depend on cudakit"]
    );
}

#[test]
fn a_crate_missing_from_the_map_is_reported() {
    let mut edges = clean_edges();
    edges.push(("ot-engine-surprise", &[], &[]));
    let found = violations(&graph_of(&edges));
    assert_eq!(found, ["ot-engine-surprise is not in the crate map"]);
}

const MAP_BEGIN: &str = "<!-- BEGIN CRATE MAP -->";
const MAP_END: &str = "<!-- END CRATE MAP -->";

/// What the binary's row says in the README table's "may depend on" cell.
const ANY: &str = "any (the binary)";

fn engine_readme() -> std::io::Result<String> {
    std::fs::read_to_string(Path::new(env!("CARGO_MANIFEST_DIR")).join("../../README.md"))
}

/// The README crate map: crate -> its "may depend on" cell (`None` is the binary's "any").
/// The table has four columns: crate, family, purpose, may depend on.
fn readme_map(readme: &str) -> Result<BTreeMap<String, Option<BTreeSet<String>>>, String> {
    let (_, rest) = readme
        .split_once(MAP_BEGIN)
        .ok_or_else(|| format!("engine/README.md has no {MAP_BEGIN}"))?;
    let (table, _) = rest
        .split_once(MAP_END)
        .ok_or_else(|| format!("engine/README.md has no {MAP_END}"))?;
    let mut map = BTreeMap::new();
    // The header and its rule line come first.
    for row in table.lines().filter(|l| l.starts_with('|')).skip(2) {
        let cells: Vec<&str> = row.trim_matches('|').split('|').map(str::trim).collect();
        let [name, _family, _purpose, deps] = cells[..] else {
            return Err(format!("not a four-column row: {row}"));
        };
        let deps = match deps {
            ANY => None,
            "nothing" => Some(BTreeSet::new()),
            list => Some(
                list.split(',')
                    .map(|d| d.trim().trim_matches('`').to_owned())
                    .collect(),
            ),
        };
        if map
            .insert(name.trim_matches('`').to_owned(), deps)
            .is_some()
        {
            return Err(format!("{name} has two rows"));
        }
    }
    Ok(map)
}

/// Where the README table, the workspace members and `allowed_internal()` disagree.
fn readme_map_problems(readme: &str, members: &BTreeSet<String>) -> Vec<String> {
    let map = match readme_map(readme) {
        Ok(map) => map,
        Err(problem) => return vec![problem],
    };
    let mut found = Vec::new();
    for member in members.iter().filter(|m| !map.contains_key(*m)) {
        found.push(format!("{member} has no row in the README crate map"));
    }
    let allowed = allowed_internal();
    for (name, deps) in &map {
        if !members.contains(name) {
            found.push(format!(
                "the README crate map names {name}, which is not a workspace member"
            ));
            continue;
        }
        let permitted: Option<Option<BTreeSet<String>>> = allowed
            .get(name.as_str())
            .map(|p| p.map(|list| list.iter().map(|d| (*d).to_owned()).collect()));
        if permitted.as_ref() != Some(deps) {
            found.push(format!(
                "{name}: the README says it may depend on {deps:?}, allowed_internal() says {permitted:?}"
            ));
        }
    }
    found
}

#[test]
fn the_readme_crate_map_matches_the_workspace_and_the_layering()
-> Result<(), Box<dyn std::error::Error>> {
    let members: BTreeSet<String> = workspace_graph()?.into_keys().collect();
    let found = readme_map_problems(&engine_readme()?, &members);
    assert!(found.is_empty(), "README crate map: {found:#?}");
    Ok(())
}

#[test]
fn a_member_without_a_readme_row_is_reported() -> Result<(), Box<dyn std::error::Error>> {
    let members: BTreeSet<String> = workspace_graph()?.into_keys().collect();
    let readme: String = engine_readme()?
        .lines()
        .filter(|l| !l.starts_with("| `ot-cluster` |"))
        .map(|l| format!("{l}\n"))
        .collect();
    assert_eq!(
        readme_map_problems(&readme, &members),
        ["ot-cluster has no row in the README crate map"]
    );
    Ok(())
}

#[test]
fn a_readme_row_that_differs_from_the_layering_is_reported() {
    let readme = format!(
        "{MAP_BEGIN}\n| Crate | Family | Purpose | May depend on |\n|---|---|---|---|\n\
         | `ot-pii` | model | p | `ot-spacy`, `ot-cpu` |\n| `ot-ghost` | model | p | nothing |\n{MAP_END}\n"
    );
    let members = BTreeSet::from(["ot-pii".to_owned()]);
    let found = readme_map_problems(&readme, &members);
    assert_eq!(found.len(), 2, "{found:#?}");
    assert!(found[0].contains("ot-ghost, which is not a workspace member"));
    assert!(found[1].starts_with("ot-pii: the README says"));
}

#[test]
fn every_member_inherits_the_workspace_lints() -> Result<(), Box<dyn std::error::Error>> {
    let mut without = Vec::new();
    for (name, manifest) in member_manifests()? {
        if !inherits_workspace_lints(&manifest)? {
            without.push(name);
        }
    }
    assert!(
        without.is_empty(),
        "no `[lints] workspace = true` in the manifest of: {without:#?}"
    );
    Ok(())
}

#[test]
fn a_manifest_without_the_workspace_lints_is_reported() -> Result<(), toml::de::Error> {
    let real = include_str!("../Cargo.toml");
    assert!(inherits_workspace_lints(real)?);
    let without_the_line = real.replace("[lints]\nworkspace = true", "[lints]");
    assert_ne!(real, without_the_line);
    assert!(!inherits_workspace_lints(&without_the_line)?);
    let opted_out = real.replace("[lints]\nworkspace = true", "[lints]\nworkspace = false");
    assert!(!inherits_workspace_lints(&opted_out)?);
    Ok(())
}
