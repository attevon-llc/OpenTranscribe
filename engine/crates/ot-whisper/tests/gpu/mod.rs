//! The card guard of the GPU tests: they run only with `OT_WHISPER_REQUIRE_GPU=1`, and then
//! fail rather than skip without a GPU (the convention of `ot-engine-gpu`'s `topk_gpu`). They
//! refuse a card the host forbids (`OT_FORBIDDEN_GPUS`, unset = none:
//! `ot_engine_core::gpu_guard`); ordinal 0 of the visible set is used.

#![expect(
    clippy::unwrap_used,
    clippy::panic,
    reason = "a test helper: a refused or missing GPU must fail the test"
)]

use cudakit::Options;
use ot_whisper::kernels::WhisperRuntime;

/// The runtime on the one allowed card, or `None` when the leg was not asked for.
pub(crate) fn runtime() -> Option<WhisperRuntime> {
    if std::env::var("OT_WHISPER_REQUIRE_GPU").as_deref() != Ok("1") {
        eprintln!("skipped: set OT_WHISPER_REQUIRE_GPU=1 to run the GPU tests");
        return None;
    }
    if let Err(refused) = ot_engine_core::gpu_guard::check_visible_from_env() {
        panic!("{refused}");
    }
    Some(WhisperRuntime::open(0, Options::default()).unwrap())
}
