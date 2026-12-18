//! An object in an S3-compatible store, read with ranged GETs through `object_store`.
//!
//! Retries, timeouts, signing and path-style addressing are the crate's own
//! (`AmazonS3Builder`, `ClientOptions`, `RetryConfig`); this file only builds the store from the
//! engine's settings and turns `get_opts` with a `GetRange` into [`MediaSource::read_at`].

use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;

use bytes::Bytes;
use object_store::aws::{AmazonS3Builder, Checksum};
use object_store::path::Path as ObjectPath;
use object_store::{ClientOptions, GetOptions, GetRange, ObjectStore, RetryConfig};

use super::{ByteCounter, FetchError, MediaSource, clamp_range};

/// Settings for the S3 client. Credentials are read from files, never from the environment.
#[derive(Debug, Clone)]
pub struct S3Config {
    /// Endpoint URL, for example the MinIO service.
    pub endpoint: String,
    /// Bucket name.
    pub bucket: String,
    /// Region; MinIO accepts any value.
    pub region: String,
    /// File holding the access key id.
    pub access_key_file: PathBuf,
    /// File holding the secret access key.
    pub secret_key_file: PathBuf,
    /// Plain `http` endpoints (the in-network MinIO) need this.
    pub allow_http: bool,
    /// Connect timeout.
    pub connect_timeout: Duration,
    /// Timeout of one request, body included.
    pub request_timeout: Duration,
    /// Retries `object_store` makes before it gives up.
    pub max_retries: usize,
}

/// Builds a path-style S3 store from `config`. Every PUT carries an `x-amz-checksum-sha256`
/// additional checksum the store verifies against the body
/// (<https://docs.rs/object_store/0.14.2/object_store/aws/struct.AmazonS3Builder.html#method.with_checksum_algorithm>,
/// <https://docs.aws.amazon.com/AmazonS3/latest/userguide/checking-object-integrity.html>);
/// reads are unaffected.
///
/// # Errors
/// [`FetchError::Transport`] when a credential file cannot be read or the client cannot be built.
pub fn s3_store(config: &S3Config) -> Result<Arc<dyn ObjectStore>, FetchError> {
    let read = |path: &PathBuf| {
        std::fs::read_to_string(path)
            .map(|s| s.trim().to_owned())
            .map_err(|e| FetchError::Transport(format!("credential file: {e}")))
    };
    let options = ClientOptions::new()
        .with_allow_http(config.allow_http)
        .with_connect_timeout(config.connect_timeout)
        .with_timeout(config.request_timeout);
    let retry = RetryConfig {
        max_retries: config.max_retries,
        ..RetryConfig::default()
    };
    let store = AmazonS3Builder::new()
        .with_endpoint(&config.endpoint)
        .with_bucket_name(&config.bucket)
        .with_region(&config.region)
        .with_access_key_id(read(&config.access_key_file)?)
        .with_secret_access_key(read(&config.secret_key_file)?)
        .with_virtual_hosted_style_request(false)
        .with_client_options(options)
        .with_retry(retry)
        .with_checksum_algorithm(Checksum::SHA256)
        .build()
        .map_err(|e| FetchError::Transport(e.to_string()))?;
    Ok(Arc::new(store))
}

/// Ranged reads of one object (optionally one version).
pub(crate) struct ObjectRangeSource {
    store: Arc<dyn ObjectStore>,
    path: ObjectPath,
    version: Option<String>,
    size: u64,
    read: Arc<ByteCounter>,
}

impl std::fmt::Debug for ObjectRangeSource {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ObjectRangeSource")
            .field("size", &self.size)
            .finish_non_exhaustive()
    }
}

impl ObjectRangeSource {
    /// Looks up the object's size and returns a source for it.
    ///
    /// # Errors
    /// [`FetchError::NotFound`] when the key is missing, otherwise [`FetchError::Transport`].
    pub(crate) async fn open(
        store: Arc<dyn ObjectStore>,
        key: &str,
        version: Option<String>,
        read: Arc<ByteCounter>,
    ) -> Result<Self, FetchError> {
        let path = ObjectPath::parse(key).map_err(|e| FetchError::Transport(e.to_string()))?;
        let options = GetOptions {
            head: true,
            version: version.clone(),
            ..GetOptions::default()
        };
        let meta = store
            .get_opts(&path, options)
            .await
            .map_err(map_error)?
            .meta;
        Ok(Self {
            store,
            path,
            version,
            size: meta.size,
            read,
        })
    }
}

#[async_trait::async_trait]
impl MediaSource for ObjectRangeSource {
    fn len(&self) -> Option<u64> {
        Some(self.size)
    }

    async fn read_at(&self, offset: u64, len: u32) -> Result<Bytes, FetchError> {
        let Some(range) = clamp_range(offset, len, self.size) else {
            return Ok(Bytes::new());
        };
        let options = GetOptions {
            range: Some(GetRange::Bounded(range)),
            version: self.version.clone(),
            ..GetOptions::default()
        };
        let result = self
            .store
            .get_opts(&self.path, options)
            .await
            .map_err(map_error)?;
        let bytes = result.bytes().await.map_err(map_error)?;
        self.read.add(bytes.len());
        Ok(bytes)
    }
}

fn map_error(error: object_store::Error) -> FetchError {
    match error {
        object_store::Error::NotFound { .. } => FetchError::NotFound,
        other => FetchError::Transport(other.to_string()),
    }
}

#[cfg(test)]
mod tests {
    use object_store::memory::InMemory;
    use object_store::{ObjectStoreExt as _, PutPayload};

    use super::*;

    async fn store_with(key: &str, data: Vec<u8>) -> Arc<dyn ObjectStore> {
        let store = InMemory::new();
        store
            .put(&ObjectPath::from(key), PutPayload::from(data))
            .await
            .unwrap();
        Arc::new(store)
    }

    #[tokio::test]
    async fn ranged_reads_return_the_requested_bytes_and_count_them() {
        let data: Vec<u8> = (0..=255u8).cycle().take(10_000).collect();
        let store = store_with("a/b.mp4", data.clone()).await;
        let counter = Arc::new(ByteCounter::default());
        let src = ObjectRangeSource::open(store, "a/b.mp4", None, counter.clone())
            .await
            .unwrap();
        assert_eq!(src.len(), Some(10_000));
        assert_eq!(&src.read_at(100, 50).await.unwrap()[..], &data[100..150]);
        // clipped at the end, empty past it
        assert_eq!(&src.read_at(9_990, 100).await.unwrap()[..], &data[9_990..]);
        assert!(src.read_at(10_000, 10).await.unwrap().is_empty());
        assert_eq!(counter.total(), 60);
    }

    #[tokio::test]
    async fn a_missing_key_is_not_found() {
        let store = store_with("x", vec![1]).await;
        let err = ObjectRangeSource::open(store, "y", None, Arc::default())
            .await
            .err();
        assert!(matches!(err, Some(FetchError::NotFound)), "{err:?}");
    }

    #[test]
    fn the_s3_store_builds_from_credential_files_and_rejects_missing_ones() {
        let dir = tempfile::tempdir().unwrap();
        let key = dir.path().join("key");
        let secret = dir.path().join("secret");
        std::fs::write(&key, "AKIA\n").unwrap();
        std::fs::write(&secret, "s3cr3t\n").unwrap();
        let mut config = S3Config {
            endpoint: "http://minio:9000".into(),
            bucket: "media".into(),
            region: "us-east-1".into(),
            access_key_file: key,
            secret_key_file: secret,
            allow_http: true,
            connect_timeout: Duration::from_secs(5),
            request_timeout: Duration::from_secs(30),
            max_retries: 2,
        };
        assert!(s3_store(&config).is_ok());
        config.secret_key_file = dir.path().join("absent");
        assert!(matches!(s3_store(&config), Err(FetchError::Transport(_))));
    }
}
