//! The search and alignment kernels read the lane state and their launch shapes through
//! constants on both sides of the build: the kernel source (`engine/kernels/ot-whisper-kernels`,
//! nightly, outside this workspace) and this crate. This test reads the kernel source and fails
//! when a flag bit, a record word, a size or a block width differs.

#![expect(
    clippy::unwrap_used,
    clippy::panic,
    reason = "test helpers outside #[test] fns: any failure must fail the test"
)]

use std::collections::BTreeMap;

use ot_whisper::kernels::search::{MAX_CANDIDATES, MAX_POSITIONS, MAX_WIDTH, align, record, step};
use ot_whisper::lane::state::{ctl, flag};

fn kernel_source(file: &str) -> String {
    let path = format!(
        "{}/../../kernels/ot-whisper-kernels/src/{file}",
        env!("CARGO_MANIFEST_DIR")
    );
    std::fs::read_to_string(&path).unwrap_or_else(|e| panic!("{path}: {e}"))
}

/// `pub const NAME: T = VALUE;` lines of `pub mod <module> { … }` (or of the whole file when
/// `module` is empty), with `VALUE` an integer or `1 << n`.
fn constants(source: &str, module: &str) -> BTreeMap<String, u64> {
    let body = if module.is_empty() {
        source
    } else {
        let start = source
            .find(&format!("pub mod {module} {{"))
            .unwrap_or_else(|| panic!("no module {module}"));
        let end = start + source[start..].find("\n}").unwrap();
        &source[start..end]
    };
    body.lines()
        .filter_map(|line| line.trim().strip_prefix("pub const "))
        .filter(|rest| !rest.contains('{'))
        .map(|rest| {
            let (name, value) = rest.split_once(':').unwrap();
            let value = value
                .split_once('=')
                .unwrap()
                .1
                .trim()
                .trim_end_matches(';');
            let value = value.replace('_', "");
            let parsed = match value.split_once("<<") {
                Some((base, shift)) => {
                    base.trim().parse::<u64>().unwrap() << shift.trim().parse::<u64>().unwrap()
                }
                None => value.parse().unwrap_or(u64::MAX),
            };
            (name.trim().to_owned(), parsed)
        })
        .collect()
}

fn expect(map: &BTreeMap<String, u64>, name: &str, host: usize) {
    assert_eq!(
        map.get(name).copied(),
        Some(host as u64),
        "kernel constant {name}"
    );
}

#[test]
fn lane_flags_and_record_words_agree_with_the_kernels() {
    let lane = kernel_source("wsearch/lane.rs");
    let flags = constants(&lane, "flag");
    for (name, bit) in [
        ("ACTIVE", flag::ACTIVE),
        ("DONE", flag::DONE),
        ("CAPTURE", flag::CAPTURE),
        ("TIMESTAMPS", flag::TIMESTAMPS),
        ("FORCED", flag::FORCED),
    ] {
        expect(&flags, name, bit as usize);
    }
    let words = constants(&lane, "ctl");
    for (name, host) in [
        ("WIDTH", record::ctl::WIDTH),
        ("TEMPERATURE", record::ctl::TEMPERATURE),
        ("REPETITION_PENALTY", record::ctl::REPETITION_PENALTY),
        ("SEED_LO", record::ctl::SEED_LO),
        ("SEED_HI", record::ctl::SEED_HI),
        ("MAX_LENGTH", record::ctl::MAX_LENGTH),
        ("LENGTH_PENALTY", record::ctl::LENGTH_PENALTY),
        ("CANDIDATES", record::ctl::CANDIDATES),
        ("NUM_HYPOTHESES", record::ctl::NUM_HYPOTHESES),
        ("SOT_INDEX", record::ctl::SOT_INDEX),
        ("MAX_INITIAL_TIMESTAMP", record::ctl::MAX_INITIAL_TIMESTAMP),
        ("WINDOW", record::ctl::WINDOW),
        ("MODE", record::ctl::MODE),
        ("MODE_BEAM", record::ctl::MODE_BEAM as usize),
        ("MODE_GREEDY", record::ctl::MODE_GREEDY as usize),
        ("MODE_SAMPLE", record::ctl::MODE_SAMPLE as usize),
    ] {
        expect(&words, name, host);
    }
    // LN-C1's words keep their places.
    assert_eq!(record::ctl::WIDTH, ctl::WIDTH);
    assert_eq!(record::ctl::MAX_LENGTH, ctl::MAX_LENGTH);
    let counters = constants(&lane, "gstate");
    for (name, host) in [
        ("FINISHED", record::gstate::FINISHED),
        ("TOP_FINISHED", record::gstate::TOP_FINISHED),
        ("STORED", record::gstate::STORED),
        ("STATUS", record::gstate::STATUS),
        ("PHASE", record::gstate::PHASE),
        ("RUNNING", record::gstate::RUNNING as usize),
        ("DONE", record::gstate::DONE as usize),
    ] {
        expect(&counters, name, host);
    }
    expect(&constants(&lane, ""), "MAX_POSITIONS", MAX_POSITIONS);
}

#[test]
fn sizes_and_block_widths_agree_with_the_kernels() {
    expect(
        &constants(&kernel_source("wsearch/pure/rank.rs"), ""),
        "MAX_K",
        MAX_CANDIDATES,
    );
    expect(
        &constants(&kernel_source("wsearch/pure/beam.rs"), ""),
        "MAX_WIDTH",
        MAX_WIDTH,
    );
    let beam = kernel_source("wsearch/beam.rs");
    expect(
        &constants(&beam, ""),
        "TOPK_THREADS",
        step::THREADS as usize,
    );
    let walign = kernel_source("walign.rs");
    expect(&constants(&walign, "item"), "WORDS", align::ITEM_WORDS);
    expect(&constants(&walign, ""), "MAX_POSITIONS", MAX_POSITIONS);
    assert_eq!(MAX_WIDTH, ot_whisper::search::MAX_BEAM_SIZE as usize);
    assert_eq!(2 * MAX_WIDTH, MAX_CANDIDATES);
}
