//! Where the NLTK `punkt_tab` directory sits on this host, for the golden tests that need it.

use std::path::{Path, PathBuf};

/// `OT_PUNKT_TAB_DIR`, else `$NLTK_DATA/tokenizers/punkt_tab`, else `~/nltk_data/...`; panics when
/// none holds the English tables.
pub(crate) fn punkt_tab() -> PathBuf {
    let tab = |root: PathBuf| root.join("tokenizers/punkt_tab");
    let mut candidates: Vec<PathBuf> = std::env::var_os("OT_PUNKT_TAB_DIR")
        .map(PathBuf::from)
        .into_iter()
        .collect();
    if let Some(paths) = std::env::var_os("NLTK_DATA") {
        candidates.extend(std::env::split_paths(&paths).map(tab));
    }
    if let Some(home) = std::env::var_os("HOME") {
        candidates.push(tab(Path::new(&home).join("nltk_data")));
    }
    candidates
        .iter()
        .find(|dir| dir.join("english/ortho_context.tab").is_file())
        .cloned()
        .unwrap_or_else(|| panic!("NLTK punkt_tab is not installed; looked in {candidates:?}"))
}
