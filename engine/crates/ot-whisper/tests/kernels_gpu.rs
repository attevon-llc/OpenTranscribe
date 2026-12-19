//! Kernel parity on the GPU: every case of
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
    reason = "helpers outside #[test] fns: any failure must fail the test"
)]

mod gpu;

use gpu::runtime;
use ot_whisper::kernels::leg::{self, LegOracles};
use ot_whisper::parity::ToleranceFile;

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
    ot_test_support::assert_rows_in_tolerance!(rows);
}
