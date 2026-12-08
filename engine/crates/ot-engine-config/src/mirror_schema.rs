//! The `[mirror]` table: an S3-compatible copy of the models root and of the CUDA kernel cache, so
//! an engine on another host (or another card of a fleet) starts from the copy instead of each
//! downloading the weights and compiling the kernels again. Same rules as the rest of the schema:
//! unknown keys are rejected and there are no serde defaults.

use serde::{Deserialize, Serialize};

/// Where the mirror is and what this engine does with it.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct MirrorConfig {
    /// Endpoint URL of the store; empty turns the mirror off (nothing is read or written).
    pub endpoint: String,
    /// Bucket name.
    pub bucket: String,
    /// Region; MinIO accepts any value.
    pub region: String,
    /// File holding the access key id (credentials are read from files, never the environment).
    pub access_key_file: String,
    /// File holding the secret access key.
    pub secret_key_file: String,
    /// Plain `http` endpoints (an in-network MinIO) need this.
    pub allow_http: bool,
    /// Timeout of one request, seconds (a weight file is one request).
    pub request_timeout_s: u64,
    /// Retries `object_store` makes before it gives up.
    pub max_retries: u32,
    /// The models root this engine serves from, which the mirror copies into.
    pub models_root: String,
    /// Key prefix of the models copy: `<prefix>/<set dir>/<revision>/<file>`, the models root's
    /// own layout. Empty: the weights are not synced.
    pub models_prefix: String,
    /// Key prefix of the kernel caches: `<prefix>/<driver version>/<kernel family>/`. Empty: the
    /// kernel cache is not synced.
    pub kernel_cache_prefix: String,
    /// Upload this engine's kernel cache after a start that found none in the mirror for its
    /// driver and family (a cold JIT), so the next engine starts warm.
    pub publish_kernel_cache: bool,
}

impl MirrorConfig {
    /// Whether a mirror is configured.
    #[must_use]
    pub const fn enabled(&self) -> bool {
        !self.endpoint.is_empty()
    }
}
