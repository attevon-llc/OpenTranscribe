//! Kernel parity on the GPU (the E-1 leg, full-pipeline plan section 11.2): every case of
//! `ot_nn::kernels::leg` inside its tolerance.
//!
//! Runs only with `OT_NN_REQUIRE_GPU=1`, and then fails rather than skips without a GPU. It
//! refuses to run unless `CUDA_VISIBLE_DEVICES` is set and does not name GPU 0; ordinal 0 of the
//! visible set is used. Needs the nn kernels built (`scripts/kernel-builder.sh build --project
//! nn`). On this host's RTX 3080 Ti (plan section 1, rule 4):
//!
//!   CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_NN_REQUIRE_GPU=1 \
//!     cargo test -p ot-nn --features kernels --test kernels_gpu -- --nocapture

#![expect(
    clippy::unwrap_used,
    clippy::panic,
    reason = "helpers outside #[test] fns: any failure must fail the test"
)]

use cudakit::Options;
use ot_nn::kernels::NnRuntime;
use ot_nn::kernels::leg::{self, LegTolerances};

/// The runtime on the one allowed card, or `None` when the leg was not asked for.
fn runtime() -> Option<NnRuntime> {
    if std::env::var("OT_NN_REQUIRE_GPU").as_deref() != Ok("1") {
        eprintln!("skipped: set OT_NN_REQUIRE_GPU=1 to run the GPU kernel parity tests");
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
    Some(NnRuntime::open(0, Options::default()).unwrap())
}

#[test]
fn every_kernel_is_inside_its_tolerance() {
    let Some(runtime) = runtime() else {
        return;
    };
    let rows = leg::run(&runtime, &LegTolerances::committed().unwrap()).unwrap();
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
