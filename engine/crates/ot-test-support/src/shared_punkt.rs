//! Where the NLTK Punkt model lives, for the tests of the crates that tokenise sentences.

use std::path::{Path, PathBuf};

/// The NLTK `punkt_tab` English model directory: `OT_PUNKT_PARAMS_DIR`, else
/// `tokenizers/punkt_tab/english` under an `NLTK_DATA` entry or `~/nltk_data`, the places NLTK
/// looks.
///
/// # Errors
/// None of the places holds the model; the message names them.
pub fn punkt_model_dir() -> Result<PathBuf, String> {
    let model = |root: PathBuf| root.join("tokenizers/punkt_tab/english");
    let mut candidates: Vec<PathBuf> = std::env::var_os("OT_PUNKT_PARAMS_DIR")
        .map(PathBuf::from)
        .into_iter()
        .collect();
    if let Some(paths) = std::env::var_os("NLTK_DATA") {
        candidates.extend(std::env::split_paths(&paths).map(model));
    }
    if let Some(home) = std::env::var_os("HOME") {
        candidates.push(model(Path::new(&home).join("nltk_data")));
    }
    candidates
        .iter()
        .find(|dir| dir.join("ortho_context.tab").is_file())
        .cloned()
        .ok_or_else(|| {
            format!("the NLTK punkt_tab English model is not installed; looked in {candidates:?}")
        })
}
