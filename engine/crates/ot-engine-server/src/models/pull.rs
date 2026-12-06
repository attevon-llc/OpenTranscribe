//! `ot-engine models pull`: downloads one set at its pinned revision.
//!
//! This is the only code of the engine that touches the network, and it runs only from the
//! model-download step in a one-shot container (`./opentr.sh engine models pull`,
//! `scripts/download-models.sh`), never in the serving container. Each file is fetched from the
//! Hub's documented `resolve` URL at the manifest's commit
//! (<https://huggingface.co/docs/hub/en/models-downloading>), written to a `.partial` file while
//! it is hashed, and moved into place only if it is the size and hash the manifest pins. A file
//! that is already there and matches is not fetched again, so a re-run resumes.
//!
//! `huggingface_hub`'s cache layout and `hf-fetch` are not used: the manifest already pins the
//! revision and the hashes, the files must sit flat in `<root>/<dir>/<revision>/` for speakrs'
//! `ModelBundle::from_dir`, and the serving binary must carry no cache or token logic.

use std::io::Write;
use std::path::Path;
use std::time::Duration;

use sha2::{Digest, Sha256};

use super::manifest::{Manifest, ModelSet};
use super::provision::file_matches;
use super::{ModelsError, hex};

/// The Hub, unless `HF_ENDPOINT` says otherwise.
pub const DEFAULT_ENDPOINT: &str = "https://huggingface.co";

const CONNECT_TIMEOUT: Duration = Duration::from_secs(15);
const READ_TIMEOUT: Duration = Duration::from_secs(60);
const FILE_TIMEOUT: Duration = Duration::from_secs(30 * 60);

/// Where and how to download.
#[derive(Debug, Clone)]
pub struct PullOptions {
    /// Base URL of the Hub (no trailing slash).
    pub endpoint: String,
    /// Access token, sent only to a gated repository.
    pub token: Option<String>,
}

/// What a pull did.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Pulled {
    /// Files fetched.
    pub downloaded: Vec<String>,
    /// Files already present with the pinned size and hash.
    pub skipped: Vec<String>,
    /// True when the set has no hashes yet, so nothing could be checked (run `lock`).
    pub unlocked: bool,
}

fn url(endpoint: &str, set: &ModelSet, name: &str) -> String {
    format!(
        "{}/{}/resolve/{}/{name}",
        endpoint.trim_end_matches('/'),
        set.repository,
        set.revision
    )
}

/// Downloads every missing file of `set_name` into `<root>/<dir>/<revision>/`.
///
/// # Errors
///
/// [`ModelsError::Download`] for a failed request or a file that is not what the manifest pins,
/// or an I/O error.
pub async fn pull(
    root: &Path,
    manifest: &Manifest,
    set_name: &str,
    options: &PullOptions,
) -> Result<Pulled, ModelsError> {
    let set = manifest.set(set_name)?;
    let dir = set.path_under(root);
    std::fs::create_dir_all(&dir)
        .map_err(|e| ModelsError::io(format!("creating {}", dir.display()), e))?;
    let client = reqwest::Client::builder()
        .connect_timeout(CONNECT_TIMEOUT)
        .read_timeout(READ_TIMEOUT)
        .timeout(FILE_TIMEOUT)
        .user_agent(concat!("ot-engine-models/", env!("CARGO_PKG_VERSION")))
        .build()
        .map_err(|e| ModelsError::Download {
            url: options.endpoint.clone(),
            message: with_causes(&e),
        })?;
    let mut out = Pulled {
        unlocked: !set.is_locked(),
        ..Pulled::default()
    };
    for file in &set.files {
        let dest = dir.join(&file.name);
        if file_matches(&dest, file.size, &file.sha256) {
            out.skipped.push(file.name.clone());
            continue;
        }
        let address = url(&options.endpoint, set, &file.name);
        let mut request = client.get(&address);
        if let (true, Some(token)) = (set.gated, &options.token) {
            request = request.bearer_auth(token);
        }
        let partial = dir.join(format!("{}.partial", file.name));
        let (size, sha) = fetch(request, &address, &partial).await?;
        if set.is_locked() && (size != file.size || sha != file.sha256) {
            let _ = std::fs::remove_file(&partial);
            return Err(ModelsError::Download {
                url: address,
                message: format!(
                    "{} is {size} bytes with sha256 {sha}; the manifest pins {} bytes and {}",
                    file.name, file.size, file.sha256
                ),
            });
        }
        std::fs::rename(&partial, &dest)
            .map_err(|e| ModelsError::io(format!("moving {} into place", dest.display()), e))?;
        out.downloaded.push(file.name.clone());
    }
    Ok(out)
}

/// The error and every cause under it. reqwest's own message is only the kind ("builder error",
/// "error sending request"); the reason, such as no CA certificates in the image, is a source.
fn with_causes(error: &reqwest::Error) -> String {
    let mut message = error.to_string();
    let mut cause = std::error::Error::source(error);
    while let Some(e) = cause {
        message.push_str(": ");
        message.push_str(&e.to_string());
        cause = e.source();
    }
    message
}

async fn fetch(
    request: reqwest::RequestBuilder,
    address: &str,
    partial: &Path,
) -> Result<(u64, String), ModelsError> {
    let fail = |message: String| ModelsError::Download {
        url: address.to_owned(),
        message,
    };
    let mut response = request.send().await.map_err(|e| fail(with_causes(&e)))?;
    if !response.status().is_success() {
        return Err(fail(format!("the server answered {}", response.status())));
    }
    let mut file = std::fs::File::create(partial)
        .map_err(|e| ModelsError::io(format!("creating {}", partial.display()), e))?;
    let mut hasher = Sha256::new();
    let mut size = 0_u64;
    while let Some(chunk) = response.chunk().await.map_err(|e| fail(with_causes(&e)))? {
        hasher.update(&chunk);
        size += chunk.len() as u64;
        file.write_all(&chunk)
            .map_err(|e| ModelsError::io(format!("writing {}", partial.display()), e))?;
    }
    file.sync_all()
        .map_err(|e| ModelsError::io(format!("flushing {}", partial.display()), e))?;
    Ok((size, hex(&hasher.finalize())))
}
