//! Sources, range cache, decoder supervision, sandbox, PcmSpool and waveform peaks.
//!
//! Owned by L1-D (docs/design/v080_opt_wave1_plan.md section 2.1). Empty until that lane lands.

// Only the `sandbox` module needs `prctl`/seccomp FFI; it opts in with
// `#[expect(unsafe_code, reason = "...")]` and keeps every block behind a safe API.
#![deny(unsafe_code)]
