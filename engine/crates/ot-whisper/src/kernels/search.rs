//! Launchers of the `wsearch` and `walign` areas: logit rules, search, sampling, token
//! probabilities and alignment post-processing (WN plan section 2.4, rows 19-25).
//!
//! Lane LN-B4 adds them; the file exists so the kernel lanes never share a launcher file.

/// The `wsearch` entry points the host looks up.
pub const SEARCH_ENTRIES: &[&str] = &[];

/// The `walign` entry points the host looks up.
pub const ALIGN_ENTRIES: &[&str] = &[];
