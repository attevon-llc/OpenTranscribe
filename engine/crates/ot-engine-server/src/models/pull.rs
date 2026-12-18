//! `ot-engine models pull`: downloads one set at its pinned revision.
//!
//! A set with `source = "url"` (the spaCy wheel, a GitHub release asset) is fetched from each
//! file's own `https://` URL instead, never with the Hub token, and the same size and hash
//! check applies (such a set is always locked; the manifest refuses it otherwise).
//!
//! This is the only code of the engine that touches the network. It runs from the model-download
//! step in a one-shot container (`./opentr.sh engine models pull`, `scripts/ops/download-models.sh`),
//! and from the serving process only when an administrator installs a set through the admin
//! surface ([`super::install`]), never on its own. Each file is fetched from the
//! Hub's documented `resolve` URL at the manifest's commit
//! (<https://huggingface.co/docs/hub/en/models-downloading>), written to a `.partial` file while
//! it is hashed, and moved into place only if it is the size and hash the manifest pins. A file
//! that is already there and matches is not fetched again, so a re-run resumes.
//!
//! `huggingface_hub`'s cache layout and `hf-fetch` are not used: the manifest already pins the
//! revision and the hashes, the files must sit flat in `<root>/<dir>/<revision>/` for speakrs'
//! `ModelBundle::from_dir`, and the serving binary must carry no cache or token logic.

use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;

use sha2::{Digest, Sha256};
use tokio::io::AsyncWriteExt as _;

use super::manifest::{Manifest, ModelFile, ModelSet, Source};
use super::provision::file_matches;
use super::{ModelsError, hex};

/// The Hub, unless `HF_ENDPOINT` says otherwise.
pub(crate) const DEFAULT_ENDPOINT: &str = "https://huggingface.co";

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

impl PullOptions {
    /// The Hub, or `HF_ENDPOINT` when it is set and not empty; `HF_TOKEN` when it is not empty.
    #[must_use]
    pub fn from_env() -> Self {
        let var = |name: &str| std::env::var(name).ok().filter(|v| !v.is_empty());
        Self {
            endpoint: var("HF_ENDPOINT").unwrap_or_else(|| DEFAULT_ENDPOINT.to_owned()),
            token: var("HF_TOKEN"),
        }
    }
}

/// What an install watching a pull sees and asks: every byte that is on disk with its pinned hash
/// (a file already there counts in full when it is skipped), and a flag that stops the pull at the
/// next chunk.
pub struct Watch<'a> {
    /// Called with the number of bytes just written, or of a matching file skipped.
    pub on_bytes: &'a (dyn Fn(u64) + Send + Sync),
    /// Set to stop: the file in flight is removed and the pull ends with
    /// [`ModelsError::Cancelled`].
    pub cancel: &'a AtomicBool,
}

impl std::fmt::Debug for Watch<'_> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Watch")
            .field("cancelled", &self.cancelled())
            .finish_non_exhaustive()
    }
}

impl Watch<'_> {
    fn cancelled(&self) -> bool {
        self.cancel.load(Ordering::Relaxed)
    }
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
/// [`ModelsError::Download`] for a failed request, [`ModelsError::Mismatch`] for a file that is not
/// what the manifest pins (it is not moved into place), or an I/O error.
#[cfg(test)]
pub(crate) async fn pull(
    root: &Path,
    manifest: &Manifest,
    set_name: &str,
    options: &PullOptions,
) -> Result<Pulled, ModelsError> {
    pull_files(root, manifest, set_name, options, Pick::default()).await
}

/// `pull`, reporting each byte to `watch` and stopping when it asks.
///
/// # Errors
///
/// As `pull`; [`ModelsError::Cancelled`] when `watch.cancel` was set.
pub async fn pull_watched(
    root: &Path,
    manifest: &Manifest,
    set_name: &str,
    options: &PullOptions,
    watch: &Watch<'_>,
) -> Result<Pulled, ModelsError> {
    pull_files(
        root,
        manifest,
        set_name,
        options,
        Pick {
            only: None,
            watch: Some(watch),
        },
    )
    .await
}

/// Downloads only the licence file of a set that needs acceptance, so the operator can read what
/// the manifest's pinned hash names before anything else is fetched.
///
/// # Errors
///
/// As `pull`; also [`ModelsError::Manifest`] for a set without an `acceptance` table.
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
    pull_files(
        root,
        manifest,
        set_name,
        options,
        Pick {
            only: Some(&file),
            watch: None,
        },
    )
    .await
}

/// Which files a pull fetches (every one, or only the named one) and who watches it.
#[derive(Default, Clone, Copy)]
struct Pick<'a> {
    only: Option<&'a str>,
    watch: Option<&'a Watch<'a>>,
}

async fn pull_files(
    root: &Path,
    manifest: &Manifest,
    set_name: &str,
    options: &PullOptions,
    Pick { only, watch }: Pick<'_>,
) -> Result<Pulled, ModelsError> {
    let set = manifest.set(set_name)?;
    let dir = set.path_under(root);
    tokio::fs::create_dir_all(&dir)
        .await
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
        if watch.is_some_and(Watch::cancelled) {
            return Err(ModelsError::Cancelled);
        }
        let dest = dir.join(&file.name);
        if already_there(&dest, file).await? {
            if let Some(w) = watch {
                (w.on_bytes)(file.size);
            }
            out.skipped.push(file.name.clone());
            continue;
        }
        let address = url(&options.endpoint, set, file);
        let mut request = client.get(&address);
        if let (Source::Hub, true, Some(token)) = (set.source, set.gated, &options.token) {
            request = request.bearer_auth(token);
        }
        if let Some(parent) = dest.parent() {
            tokio::fs::create_dir_all(parent)
                .await
                .map_err(|e| ModelsError::io(format!("creating {}", parent.display()), e))?;
        }
        let partial = dir.join(format!("{}.partial", file.name));
        let (size, sha) = match fetch(request, &address, &partial, watch).await {
            Ok(fetched) => fetched,
            Err(e) => {
                if matches!(e, ModelsError::Cancelled) {
                    let _ = tokio::fs::remove_file(&partial).await;
                }
                return Err(e);
            }
        };
        if set.is_locked() && (size != file.size || sha != file.sha256) {
            let _ = tokio::fs::remove_file(&partial).await;
            return Err(ModelsError::Mismatch {
                file: file.name.clone(),
                what: format!(
                    "{address} sent {size} bytes with sha256 {sha}; the manifest pins {} bytes \
                     and {}",
                    file.size, file.sha256
                ),
            });
        }
        tokio::fs::rename(&partial, &dest)
            .await
            .map_err(|e| ModelsError::io(format!("moving {} into place", dest.display()), e))?;
        out.downloaded.push(file.name.clone());
    }
    Ok(out)
}

/// Whether `dest` is already the file the manifest pins. Hashing a multi-GB file is blocking
/// work, so it runs on the blocking pool
/// (<https://docs.rs/tokio/1.54.1/tokio/task/fn.spawn_blocking.html>).
async fn already_there(dest: &Path, file: &ModelFile) -> Result<bool, ModelsError> {
    let (dest, size, sha) = (dest.to_owned(), file.size, file.sha256.clone());
    let shown = dest.display().to_string();
    tokio::task::spawn_blocking(move || file_matches(&dest, size, &sha))
        .await
        .map_err(|e| ModelsError::io(format!("checking {shown}"), std::io::Error::other(e)))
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
    watch: Option<&Watch<'_>>,
) -> Result<(u64, String), ModelsError> {
    let fail = |message: String| ModelsError::Download {
        url: address.to_owned(),
        message,
    };
    let mut response = request.send().await.map_err(|e| fail(with_causes(&e)))?;
    if !response.status().is_success() {
        return Err(fail(format!("the server answered {}", response.status())));
    }
    // tokio::fs runs each operation on the blocking pool, as the mirror's download does
    // (<https://docs.rs/tokio/1.54.1/tokio/fs/struct.File.html>).
    let mut file = tokio::fs::File::create(partial)
        .await
        .map_err(|e| ModelsError::io(format!("creating {}", partial.display()), e))?;
    let mut hasher = Sha256::new();
    let mut size = 0_u64;
    while let Some(chunk) = response.chunk().await.map_err(|e| fail(with_causes(&e)))? {
        if watch.is_some_and(Watch::cancelled) {
            return Err(ModelsError::Cancelled);
        }
        hasher.update(&chunk);
        size += chunk.len() as u64;
        file.write_all(&chunk)
            .await
            .map_err(|e| ModelsError::io(format!("writing {}", partial.display()), e))?;
        if let Some(w) = watch {
            (w.on_bytes)(chunk.len() as u64);
        }
    }
    file.sync_all()
        .await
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

    /// The partial file is opened and written off the runtime's threads: a FIFO stands in for
    /// it, so opening it for writing blocks until a reader comes. On a current-thread runtime a
    /// blocking open would stop every other task; the timer below must still fire.
    #[test]
    fn the_download_is_written_off_the_runtime_threads() {
        use std::io::{Read as _, Write as _};
        use std::sync::mpsc;

        const BODY: &[u8] = b"model bytes";
        let revision = "0123456789abcdef0123456789abcdef01234567";
        let manifest = Manifest::parse(&format!(
            "schema = 1\n[sets.m]\nrepository = \"acme/m\"\nrevision = \"{revision}\"\n\
             dir = \"m\"\nlicense = \"MIT\"\ngated = false\n[[sets.m.files]]\n\
             name = \"w.bin\"\nsize = {}\nsha256 = \"{}\"\n",
            BODY.len(),
            hex(&Sha256::digest(BODY))
        ))
        .unwrap();
        let root = tempfile::tempdir().unwrap();
        let dir = root.path().join("m").join(revision);
        std::fs::create_dir_all(&dir).unwrap();
        let fifo = dir.join("w.bin.partial");
        assert!(
            std::process::Command::new("mkfifo")
                .arg(&fifo)
                .status()
                .unwrap()
                .success()
        );
        // A one-shot HTTP server on its own thread, so it answers whatever the runtime does.
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let endpoint = format!("http://{}", listener.local_addr().unwrap());
        std::thread::spawn(move || {
            let (mut conn, _) = listener.accept().unwrap();
            let mut head = Vec::new();
            let mut byte = [0_u8; 1];
            while !head.ends_with(b"\r\n\r\n") && conn.read(&mut byte).unwrap() == 1 {
                head.push(byte[0]);
            }
            let reply = format!(
                "HTTP/1.1 200 OK\r\ncontent-length: {}\r\nconnection: close\r\n\r\n",
                BODY.len()
            );
            conn.write_all(reply.as_bytes()).unwrap();
            conn.write_all(BODY).unwrap();
        });
        // The FIFO's reader: it opens once the runtime proved alive, or after 3 s regardless, so
        // a blocked runtime ends the test instead of hanging it.
        let (alive_tx, alive_rx) = mpsc::channel::<()>();
        let reader = std::thread::spawn(move || {
            let alive = alive_rx.recv_timeout(Duration::from_secs(3)).is_ok();
            let mut drained = Vec::new();
            std::fs::File::open(&fifo)
                .unwrap()
                .read_to_end(&mut drained)
                .unwrap();
            (alive, drained)
        });
        let runtime = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap();
        runtime.block_on(async {
            let options = PullOptions {
                endpoint,
                token: None,
            };
            let root = root.path().to_owned();
            let pull = tokio::spawn(async move { pull(&root, &manifest, "m", &options).await });
            tokio::time::sleep(Duration::from_millis(300)).await;
            let _ = alive_tx.send(());
            // The FIFO cannot be flushed to disk, so the pull may end in an error: only the
            // runtime's liveness is under test here.
            let _ = tokio::time::timeout(Duration::from_secs(10), pull).await;
        });
        let (alive, drained) = reader.join().unwrap();
        assert!(
            alive,
            "the runtime thread was blocked by the download's file I/O"
        );
        assert_eq!(drained, BODY);
    }
}
