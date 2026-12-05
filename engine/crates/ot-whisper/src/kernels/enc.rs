//! Launchers of the `wenc` and `wgelu` areas: the encoder glue around the GEMMs and the exact
//! GELU (WN plan section 2.4, rows 1-7 and 9).

/// The `wenc` entry points the host looks up.
pub const ENC_ENTRIES: &[&str] = &[];

/// The `wgelu` entry points the host looks up.
pub const GELU_ENTRIES: &[&str] = &[];
