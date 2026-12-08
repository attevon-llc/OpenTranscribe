//! Reads the engine configuration (`ot-engine-config`) into the parameters of the core
//! and the servers. The one place where config keys meet code, so a renamed key fails here.

use std::collections::BTreeMap;
use std::net::SocketAddr;
use std::path::PathBuf;
use std::time::Duration;

use ot_engine_config::{EngineConfig, Loaded, LogFormat};
use ot_engine_core::QueueConfig;
use ot_engine_core::admission::AdmissionLimits;
use ot_engine_core::registry::RegistryConfig;

use crate::card_rules::{CardRules, CardRulesError};
use crate::cpu::CpuBudget;

/// How often finished results are swept for expiry.
const SWEEP_INTERVAL: Duration = Duration::from_secs(5);

/// A configuration value the server cannot use.
#[derive(Debug, thiserror::Error)]
pub enum SettingsError {
    /// A listener address does not parse.
    #[error("{key} = {value:?} is not a socket address (host:port)")]
    Bind {
        /// The config key.
        key: &'static str,
        /// Its value.
        value: String,
    },
    /// A `[gpu]` card key names no card.
    #[error(transparent)]
    Card(#[from] CardRulesError),
    /// A size does not fit this platform.
    #[error("{key} = {value} does not fit in memory on this platform")]
    Size {
        /// The config key.
        key: &'static str,
        /// Its value.
        value: u64,
    },
}

/// Everything the server reads from the configuration.
#[derive(Debug, Clone)]
pub struct Settings {
    /// `server.http_bind`.
    pub http_bind: SocketAddr,
    /// `server.grpc_bind`.
    pub grpc_bind: SocketAddr,
    /// `server.max_message_bytes`, set on both directions of every gRPC service.
    pub max_message_bytes: usize,
    /// `server.result_chunk_bytes`: a larger encoded `JobResult` is streamed in chunks.
    pub result_chunk_bytes: usize,
    /// `[admission]` budget.
    pub admission: AdmissionLimits,
    /// Job queue, result TTL and cache size.
    pub registry: RegistryConfig,
    /// `shutdown.drain_s`.
    pub drain: Duration,
    /// `auth.internal_secret_file`.
    pub secret_file: PathBuf,
    /// `auth.compat_routes_require_secret`.
    pub compat_routes_require_secret: bool,
    /// `observability.log_format`.
    pub log_format: LogFormat,
    /// `gpu.declared` and `gpu.forbidden`, parsed.
    pub card_rules: CardRules,
    /// The resolved GPU profile.
    pub profile: String,
    /// sha256 of the effective configuration.
    pub config_sha256: String,
    /// `[cpu]`: the threads and priority the engine may take from this host.
    pub cpu: CpuBudget,
    /// The whole effective configuration, for the lanes that build pipelines in `routes.rs`.
    pub config: EngineConfig,
    /// The `gpu.class_sources` keys the operator file or the environment sets, by layer
    /// ([`Loaded::operator_values`]).
    pub operator_values: BTreeMap<String, String>,
}

fn addr(key: &'static str, value: &str) -> Result<SocketAddr, SettingsError> {
    value.parse().map_err(|_| SettingsError::Bind {
        key,
        value: value.to_owned(),
    })
}

fn size(key: &'static str, value: u64) -> Result<usize, SettingsError> {
    usize::try_from(value).map_err(|_| SettingsError::Size { key, value })
}

impl Settings {
    /// Reads a loaded configuration.
    ///
    /// # Errors
    ///
    /// [`SettingsError`] when a listener address does not parse, a size does not fit or a
    /// `[gpu]` card key names no card.
    pub fn from_loaded(loaded: &Loaded) -> Result<Self, SettingsError> {
        let c = &loaded.config;
        // Config integers are counts and seconds well inside f64's exact range.
        #[expect(
            clippy::cast_precision_loss,
            reason = "audio-second budgets are far below 2^52"
        )]
        let admission = AdmissionLimits {
            max_audio_seconds_in_flight: c.admission.max_audio_seconds_in_flight as f64,
            unknown_duration_s: c.admission.unknown_duration_s as f64,
        };
        Ok(Self {
            http_bind: addr("server.http_bind", &c.server.http_bind)?,
            grpc_bind: addr("server.grpc_bind", &c.server.grpc_bind)?,
            max_message_bytes: size("server.max_message_bytes", c.server.max_message_bytes)?,
            result_chunk_bytes: size("server.result_chunk_bytes", c.server.result_chunk_bytes)?,
            admission,
            registry: RegistryConfig {
                queue: QueueConfig::new(
                    size(
                        "admission.max_queue_size",
                        u64::from(c.admission.max_queue_size),
                    )?,
                    c.admission.backfill_min_share,
                ),
                result_ttl: Duration::from_secs(c.server.result_ttl_s),
                result_cache_max: size(
                    "server.result_cache_max",
                    u64::from(c.server.result_cache_max),
                )?,
                sweep_interval: SWEEP_INTERVAL,
            },
            drain: Duration::from_secs(c.shutdown.drain_s),
            secret_file: PathBuf::from(&c.auth.internal_secret_file),
            compat_routes_require_secret: c.auth.compat_routes_require_secret,
            log_format: c.observability.log_format,
            card_rules: CardRules::from_config(&c.gpu)?,
            profile: loaded.profile.clone(),
            config_sha256: loaded.sha256.clone(),
            cpu: CpuBudget::for_this_host(&c.cpu),
            config: c.clone(),
            operator_values: loaded.operator_values.clone(),
        })
    }
}

/// The value of a configuration key, or why it cannot be used yet.
///
/// # Errors
///
/// The key is still pending its measurement row.
pub fn need<T: Copy>(key: &str, value: &ot_engine_config::Resolvable<T>) -> Result<T, String> {
    match value {
        ot_engine_config::Resolvable::Value(v) => Ok(*v),
        ot_engine_config::Resolvable::Pending(row) => Err(format!(
            "{key} is still pending the measurement row {row}; fill it in the profile"
        )),
    }
}
