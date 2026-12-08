//! The layering of the engine workspace (plan section 2.1), read from `cargo metadata`.
//!
//! A new crate, or a dependency that points the wrong way, fails here instead of in review.
//! Only normal and build dependencies count: a dev-dependency does not reach a shipped binary.

use std::collections::{BTreeMap, BTreeSet};

use cargo_metadata::{DependencyKind, MetadataCommand};

/// Crates that never name a tonic, axum or CUDA crate as a dependency.
const CORE_BANNED_PREFIXES: [&str; 4] = ["tonic", "axum", "cudarc", "cudakit"];

/// The CPU-only model crates (v0.8.0 full Rust pipeline plan section 3.3): they never name a
/// CUDA crate.
const CUDA_BANNED_CRATES: [&str; 6] = [
    "ot-pii",
    "ot-spacy",
    "ot-spacy-nn",
    "ot-cluster",
    "ot-cpu",
    "ot-diart",
];
const CUDA_PREFIXES: [&str; 2] = ["cudarc", "cudakit"];

/// L4-A (Wave 4 plan section 3.7): live sessions. The metric families live in the core
/// registry; the server turns `[live]` into its settings and wires the model parts in, so the
/// crate itself names no config or GPU crate. L4-B2: the re-decode adapters submit live windows
/// through the `AsrBackend` trait of ot-engine-asr (no backend feature) and read them through
/// ot-engine-audio's `PcmRead`. L4-V: a session's speech start and end come from the shared
/// endpointer, which lives in ot-engine-vad beside the probability stream it reads
/// (the live transcription prior-art notes, V-1). L4-C1B: online diarization runs diart's
/// clustering from ot-diart, which is pure (no model, no engine crate) and has the live crate as
/// its one consumer; the models stay behind the live crate's `LiveDiarModels` trait, which the
/// server implements over the speakrs runner, so the live crate still names no GPU crate.
/// L4-WS: a live word gets its speaker by the batch assembly's overlap rule (plan section 9.3,
/// "no second assignment rule"), so the live crate uses ot-engine-assemble, which is pure (no
/// engine crate, no I/O). FU-11: live consolidation re-clusters a session's recent speech with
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
        ("ot-engine-core", Some(&["ot-engine-config"][..])),
        ("ot-engine-audio", Some(&["ot-engine-core"][..])),
        (
            "ot-engine-gpu",
            Some(
                &[
                    // L2-C: the registry and batchers read their `[models.<id>]`, `[registry]`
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
            // RF-E5 / int-f1: the gender model (`gender` feature) runs on ot-encoder's wav2vec2.
            Some(
                &[
                    "ot-engine-core",
                    "ot-engine-audio",
                    "ot-engine-gpu",
                    "ot-encoder",
                ][..],
            ),
        ),
        // Wave 2 (plan section 2.2): the VAD scan, the ASR traits and backends, post-processing.
        // The Silero scan encodes its windows on the engine's one CPU pool (ot-cpu, a leaf crate
        // with no engine or GPU dependency), so it runs inside the [cpu] budget.
        (
            "ot-engine-vad",
            Some(&["ot-engine-core", "ot-engine-audio", "ot-cpu"][..]),
        ),
        (
            "ot-engine-asr",
            Some(
                &[
                    "ot-engine-core",
                    "ot-engine-audio",
                    "ot-engine-gpu",
                    "ot-engine-vad",
                    // LN-D: the native Whisper backend drives ot-whisper's decode lane.
                    "ot-whisper",
                ][..],
            ),
        ),
        ("ot-engine-assemble", Some(&[][..])),
        // RF-AL: word timing by CTC forced alignment runs its wav2vec2 model on ot-encoder.
        ("ot-engine-align", Some(&["ot-encoder"][..])),
        ("ot-engine-live", Some(LIVE_DEPS)),
        // L4-J: the live load harness is a leaf tool that speaks the wire protocol and shares
        // no engine code (its fake server is for tests; nothing in the engine depends on it).
        // L5-D: the profile tuner reads and checks profiles with the engine's own (pure) config
        // crate, so a proposed profile is validated by the code that will load it.
        // L5-A: the load generator's batch side is a gRPC client of the published contract, so it
        // uses the generated types of ot-engine-proto (no logic) and nothing of the engine core.
        (
            "ot-engine-bench",
            Some(&["ot-engine-config", "ot-engine-proto"][..]),
        ),
        ("ot-engine-server", None),
        // WN-10: the native Whisper runtime stands alone so it can be measured and handed
        // upstream without the engine.
        // Its internal dependencies are its own generated kernel artifact crates (WN-11) and,
        // for its CPU backend (lane CPU-W), the engine's CPU products and pool.
        (
            "ot-whisper",
            Some(&["ot-whisper-ptx-sm75", "ot-whisper-ptx-sm80", "ot-cpu"][..]),
        ),
        // The bench is a leaf tool: it also uses the shared Whisper word module in ot-engine-asr
        // (WN plan section 2.6, LN-C4) to turn native alignments into word timestamps.
        (
            "ot-whisper-bench",
            Some(&["ot-whisper", "ot-engine-asr", "ot-engine-core"][..]),
        ),
        // RF-E1 (the Rust pipeline design notes): the encoder runtime
        // reuses ot-whisper's safetensors mapping, parity metrics and operation references, and
        // ot-nn's kernels and their references (RF-E2's BERT-family and RF-E5's wav2vec2 device
        // paths); it depends on no engine crate.
        // RF-E6: its CPU backend runs on ot-cpu's products and thread pool.
        ("ot-encoder", Some(&["ot-whisper", "ot-nn", "ot-cpu"][..])),
        ("ot-encoder-bench", Some(&["ot-encoder"][..])),
        ("ot-ptx-sm75", Some(&[][..])),
        ("ot-ptx-sm80", Some(&[][..])),
        ("ot-ptx-sm120", Some(&[][..])),
        ("ot-whisper-ptx-sm75", Some(&[][..])),
        ("ot-whisper-ptx-sm80", Some(&[][..])),
        // The shared encoder kernels (full-pipeline plan section 3.3): the Whisper runtime for
        // the reused areas, the parity metric and the references, and its own artifact crates.
        (
            "ot-nn",
            Some(&["ot-whisper", "ot-nn-ptx-sm75", "ot-nn-ptx-sm80"][..]),
        ),
        ("ot-nn-ptx-sm75", Some(&[][..])),
        ("ot-nn-ptx-sm80", Some(&[][..])),
        // RF-S2: spaCy's thinc layers, tagger and transition systems, CPU only.
        ("ot-spacy-nn", Some(&[][..])),
        // RF-S1 / RF-S3: the CPU spaCy port (package, tokenizer, attribute ruler, lemmatizer,
        // the whole pipeline) on the model components of ot-spacy-nn. Both stay CUDA-banned.
        ("ot-spacy", Some(&["ot-spacy-nn"][..])),
        // RF-T1 (full-pipeline plan section 3.3): the Text service glue. It reaches the model
        // runtimes (ot-encoder, ot-spacy, ot-pii) when RF-T2 wires them, and the governor's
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
                    // RF-T2: Text.Sentences on the transcript assembly's Punkt port.
                    "ot-engine-assemble",
                ][..],
            ),
        ),
        // RF-P1: the Presidio pattern recognizers, CPU only. They read CPython's Unicode
        // predicates and `str.lower` from ot-spacy, which RF-P2 also wires in for the lemmas.
        ("ot-pii", Some(&["ot-spacy"][..])),
        // RC-2: cross-file speaker clustering, CPU only; it depends on no engine crate and only
        // ot-engine-server (the Cluster RPC) depends on it.
        ("ot-cluster", Some(&[][..])),
        // RF-E6: the CPU compute layer (GEMM and the budgeted thread pool) of the CPU backends;
        // it knows no model, no engine crate and no CUDA crate.
        ("ot-cpu", Some(&[][..])),
        // PB-E: on-demand HLS playback (the media playback design notes). It
        // runs its probes and jobs on ot-engine-audio's sandboxed ffmpeg runner.
        ("ot-engine-playback", Some(&["ot-engine-audio"][..])),
        // L4-C1: diart's online diarization, CPU only and pure: no engine crate, no model, no
        // audio. ot-engine-live (L4-C) is its only consumer.
        ("ot-diart", Some(&[][..])),
        ("xtask", Some(&[][..])),
    ])
}

/// The crates that may speak the wire contract: the server, and the load harness, which is a
/// gRPC client of that contract (L5-A). No engine crate may: they stay transport-agnostic.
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
        found.push(format!(
            "{extra} is not in the crate map (plan section 2.1)"
        ));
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
    edges.push(("ot-engine-core", &["ot-engine-config"], &["tonic"]));
    let found = violations(&graph_of(&edges));
    assert_eq!(found, ["ot-engine-core must not depend on tonic"]);
}

#[test]
fn core_depending_on_an_internal_crate_other_than_config_is_reported() {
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
    edges.push(("ot-engine-vad", &["ot-engine-core", "ot-engine-asr"], &[]));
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
    assert_eq!(
        found,
        ["ot-engine-surprise is not in the crate map (plan section 2.1)"]
    );
}
