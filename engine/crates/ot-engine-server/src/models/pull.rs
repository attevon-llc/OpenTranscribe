//! `ot-engine models pull`: downloads one set at its pinned revision.
//!
//! A set with `source = "url"` (the spaCy wheel, a GitHub release asset) is fetched from each
//! file's own `https://` URL instead, never with the Hub token, and the same size and hash
//! check applies (such a set is always locked; the manifest refuses it otherwise).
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

use super::manifest::{Manifest, ModelFile, ModelSet, Source};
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

/// A Hub file's documented `resolve` URL at the pinned commit (of the file's own repository when
/// it names one), or a URL set file's own URL.
fn url(endpoint: &str, set: &ModelSet, file: &ModelFile) -> String {
    match (set.source, &file.url) {
        (Source::Url, Some(url)) => url.clone(),
        _ => {
            let (repository, revision) = match (&file.repository, &file.revision) {
                (Some(repo), Some(rev)) => (repo.as_str(), rev.as_str()),
                _ => (set.repository.as_str(), set.revision.as_str()),
            };
            format!(
                "{}/{repository}/resolve/{revision}/{}",
                endpoint.trim_end_matches('/'),
                file.name
            )
        }
    }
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
    pull_files(root, manifest, set_name, options, None).await
}

/// Downloads only the licence file of a set that needs acceptance, so the operator can read what
/// the manifest's pinned hash names before anything else is fetched.
///
/// # Errors
///
/// As [`pull`]; also [`ModelsError::Manifest`] for a set without an `acceptance` table.
pub async fn pull_licence(
    root: &Path,
    manifest: &Manifest,
    set_name: &str,
    options: &PullOptions,
) -> Result<Pulled, ModelsError> {
    let file = manifest
        .set(set_name)?
        .acceptance
        .as_ref()
        .map(|a| a.file.clone())
        .ok_or_else(|| ModelsError::Manifest(format!("set `{set_name}` has no licence")))?;
    pull_files(root, manifest, set_name, options, Some(&file)).await
}

async fn pull_files(
    root: &Path,
    manifest: &Manifest,
    set_name: &str,
    options: &PullOptions,
    only: Option<&str>,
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
    for file in set
        .files
        .iter()
        .filter(|f| only.is_none_or(|n| f.name == n))
    {
        let dest = dir.join(&file.name);
        if file_matches(&dest, file.size, &file.sha256) {
            out.skipped.push(file.name.clone());
            continue;
        }
        let address = url(&options.endpoint, set, file);
        let mut request = client.get(&address);
        if let (Source::Hub, true, Some(token)) = (set.source, set.gated, &options.token) {
            request = request.bearer_auth(token);
        }
        if let Some(parent) = dest.parent() {
            std::fs::create_dir_all(parent)
                .map_err(|e| ModelsError::io(format!("creating {}", parent.display()), e))?;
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_hub_file_resolves_at_the_commit_and_a_url_file_at_its_url() {
        let m = Manifest::embedded().unwrap();
        let diar = m.set("diar").unwrap();
        assert_eq!(
            url("https://hub.example/", diar, &diar.files[0]),
            format!(
                "https://hub.example/{}/resolve/{}/{}",
                diar.repository, diar.revision, diar.files[0].name
            )
        );
        let spacy = m.set("spacy").unwrap();
        assert_eq!(
            Some(url("https://hub.example", spacy, &spacy.files[0])),
            spacy.files[0].url
        );
    }

    /// toxic-bert publishes no `tokenizer.json`; the one its base model publishes is fetched
    /// from that repository at its own pinned commit, not from the set's.
    #[test]
    fn a_file_of_another_repository_resolves_at_that_repositorys_commit() {
        let m = Manifest::embedded().unwrap();
        let set = m.set("toxicity-en").unwrap();
        let tokenizer = set
            .files
            .iter()
            .find(|f| f.name == "tokenizer.json")
            .expect("toxicity-en pins a tokenizer.json");
        assert_eq!(
            url("https://hub.example/", set, tokenizer),
            "https://hub.example/google-bert/bert-base-uncased/resolve/\
             86b5e0934494bd15c9632b12f734a8a67f723594/tokenizer.json"
        );
        let config = set.files.iter().find(|f| f.name == "config.json").unwrap();
        assert!(url("https://hub.example", set, config).contains("/unitary/toxic-bert/resolve/"));
    }
}
