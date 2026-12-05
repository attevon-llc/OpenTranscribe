//! Kernel parity on the GPU (P1 of the kernel leg, WN plan section 3.4): every case of
//! `ot_whisper::kernels::leg` inside its tolerance from `tests/kernel_tolerances.toml`.
//!
//! Runs only with `OT_WHISPER_REQUIRE_GPU=1`, and then fails rather than skips without a GPU or
//! an oracle (the convention of `ot-engine-gpu`'s `topk_gpu`). It refuses to run unless
//! `CUDA_VISIBLE_DEVICES` is set and does not name GPU 0 (root CLAUDE.md: GPU 0 is never
//! touched); ordinal 0 of the visible set is used. Needs the Whisper kernels built
//! (`cargo xtask kernels build --project whisper` in the builder image):
//!
//!   CUDA_VISIBLE_DEVICES=1 OT_WHISPER_REQUIRE_GPU=1 \
//!     cargo test -p ot-whisper --features kernels --test kernels_gpu -- --nocapture

#![expect(
    clippy::unwrap_used,
    clippy::panic,
    reason = "helpers outside #[test] fns: any failure must fail the test"
)]

use cudakit::Options;
use ot_whisper::kernels::WhisperRuntime;
use ot_whisper::kernels::leg::{self, LegOracles};
use ot_whisper::parity::ToleranceFile;

/// The runtime on the one allowed card, or `None` when the leg was not asked for.
fn runtime() -> Option<WhisperRuntime> {
    if std::env::var("OT_WHISPER_REQUIRE_GPU").as_deref() != Ok("1") {
        eprintln!("skipped: set OT_WHISPER_REQUIRE_GPU=1 to run the GPU kernel parity tests");
        return None;
    }
    let visible = std::env::var("CUDA_VISIBLE_DEVICES").unwrap_or_default();
    let cards: Vec<&str> = visible.split(',').map(str::trim).collect();
    if visible.trim().is_empty()
        || cards
            .iter()
            .any(|card| *card == "0" || card.parse::<u32>().is_err())
    {
        panic!(
            "refused: CUDA_VISIBLE_DEVICES={visible:?} must name allowed cards only, never GPU 0"
        );
    }
    Some(WhisperRuntime::open(0, Options::default()).unwrap())
}

fn tolerances() -> ToleranceFile {
    ToleranceFile::load(
        &std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/kernel_tolerances.toml"),
    )
    .unwrap()
}

#[test]
fn every_kernel_is_inside_its_tolerance() {
    let Some(runtime) = runtime() else {
        return;
    };
    let rows = leg::run(&runtime, &tolerances(), &LegOracles::committed()).unwrap();
    assert!(!rows.is_empty(), "the leg ran no case");
    let mut failed = Vec::new();
    for row in &rows {
        eprintln!(
            "{:<24} max_ulp {:?} gamma {} differing {} of {} rel_l2 {:.3e} max_abs {:.3e} {}  [{}]",
            row.kernel,
            row.agreement.max_ulp,
            row.agreement
                .max_scaled_excess
                .map_or_else(|| "-".to_owned(), |g| format!("{g:.3e}")),
            row.agreement.differing,
            row.agreement.n,
            row.agreement.rel_l2,
            row.agreement.max_abs,
            if row.verdict.is_ok() { "ok" } else { "FAILED" },
            row.case,
        );
        if !row.verdict.is_ok() {
            failed.push(format!(
                "{} ({}): {:?}",
                row.kernel, row.case, row.verdict.failures
            ));
        }
    }
    assert!(
        failed.is_empty(),
        "kernels outside their tolerance:\n{}",
        failed.join("\n")
    );
}
