//! The card guard of the GPU test legs: opt in by environment flag, never GPU 0.

/// `true` when the leg named by `flag` (an `OT_*_REQUIRE_GPU` variable) was asked for.
///
/// Prints `skipped: <skip_note>` and returns `false` otherwise.
///
/// # Panics
/// `CUDA_VISIBLE_DEVICES` is empty, names GPU 0, or holds a non-numeric entry: a leg runs only on
/// allowed cards.
pub fn gpu_leg_enabled(flag: &str, skip_note: &str) -> bool {
    if std::env::var(flag).as_deref() != Ok("1") {
        eprintln!("skipped: set {flag}=1 to {skip_note}");
        return false;
    }
    let visible = std::env::var("CUDA_VISIBLE_DEVICES").unwrap_or_default();
    let cards: Vec<&str> = visible.split(',').map(str::trim).collect();
    assert!(
        !(visible.trim().is_empty()
            || cards
                .iter()
                .any(|card| *card == "0" || card.parse::<u32>().is_err())),
        "refused: CUDA_VISIBLE_DEVICES={visible:?} must name allowed cards only, never GPU 0"
    );
    true
}
