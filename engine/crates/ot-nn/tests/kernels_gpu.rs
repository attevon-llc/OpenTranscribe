//! Kernel parity on the GPU (the E-1 leg): every case of
//! `ot_nn::kernels::leg` inside its tolerance.
//!
//! Runs only with `OT_NN_REQUIRE_GPU=1`, and then fails rather than skips without a GPU. It
//! refuses to run unless `CUDA_VISIBLE_DEVICES` is set and does not name GPU 0; ordinal 0 of the
//! visible set is used. Needs the nn kernels built (`scripts/engine/kernel-builder.sh build --project
//! nn`). On this host's RTX 3080 Ti (rule 4):
//!
//!   CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_NN_REQUIRE_GPU=1 \
//!     cargo test -p ot-nn --features kernels --test kernels_gpu -- --nocapture

#![expect(
    clippy::unwrap_used,
    reason = "helpers outside #[test] fns: any failure must fail the test"
)]

use cudakit::Options;
use ot_nn::kernels::NnRuntime;
use ot_nn::kernels::leg::{self, LegTolerances};
use ot_test_support::shared_gpu_leg::gpu_leg_enabled;

/// The runtime on the one allowed card, or `None` when the leg was not asked for.
fn runtime() -> Option<NnRuntime> {
    if !gpu_leg_enabled("OT_NN_REQUIRE_GPU", "run the GPU kernel parity tests") {
        return None;
    }
    Some(NnRuntime::open(0, Options::default()).unwrap())
}

#[test]
fn every_kernel_is_inside_its_tolerance() {
    let Some(runtime) = runtime() else {
        return;
    };
    let rows = leg::run(&runtime, &LegTolerances::committed().unwrap()).unwrap();
    ot_test_support::assert_rows_in_tolerance!(rows);
}
