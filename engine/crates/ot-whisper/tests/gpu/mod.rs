//! The card guard of the GPU tests: they run only with `OT_WHISPER_REQUIRE_GPU=1`, and then
//! fail rather than skip without a GPU (the convention of `ot-engine-gpu`'s `topk_gpu`). They
//! refuse to run unless `CUDA_VISIBLE_DEVICES` is set and does not name GPU 0 (root CLAUDE.md:
//! GPU 0 is never touched); ordinal 0 of the visible set is used.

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
