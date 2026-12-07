//! What the voiceprint index asks of the API: the two voiceprint calls of `LiveControl`
//! (§3.5) as a trait over plain types.
//!
//! Only `ot-engine-server` may name the generated proto types (plan W1 §2.1), so the server
//! implements [`ProfileControl`] over its tonic client and this crate never sees a message. The
//! meaning of every field, and the statuses Python answers with, is the contract in
//! `backend/app/internal_rpc/CLAUDE.md`.

use std::pin::Pin;

use async_trait::async_trait;
use futures_util::Stream;
use uuid::Uuid;

/// Dimension of a speaker embedding (WeSpeaker ResNet34).
pub const DIM: usize = 256;

/// The embedding space an index is in: three strings Python sends with every chunk, compared
/// for equality with the engine's own.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ModelPin {
    /// The embedding model.
    pub embedding_model: String,
    /// Its revision.
    pub model_revision: String,
    /// The vector math of the rows (`fp32`).
    pub math: String,
}

/// The match bands and matcher parameters, raw cosine, set by Python (first chunk only).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Bands {
    /// HIGH band floor.
    pub high: f32,
    /// MEDIUM band floor.
    pub medium: f32,
    /// Required margin over the second best.
    pub margin: f32,
    /// Hysteresis below a band before an identity is withdrawn.
    pub hysteresis: f32,
    /// Ticks a band must hold.
    pub hold_ticks: u32,
    /// Speech evidence needed, seconds.
    pub min_evidence_s: f32,
}

/// One voiceprint as sent.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ProfileRow {
    /// The profile.
    pub uuid: Uuid,
    /// Microseconds of the profile's last voiceprint rebuild.
    pub version: u64,
    /// 256 little-endian f32, L2-normalised.
    pub vector_f32le: Vec<u8>,
}

/// One message of the `GetProfileCentroids` stream.
#[derive(Debug, Clone, PartialEq)]
pub struct ProfileChunk {
    /// `<owner>:<org>` (`-` for a personal scope); equal for sessions of one owner scope.
    pub scope_key: String,
    /// Opaque; compared for equality only.
    pub scope_version: Vec<u8>,
    /// The space the rows are in.
    pub model: ModelPin,
    /// The bands; first chunk only.
    pub bands: Option<Bands>,
    /// The rows.
    pub rows: Vec<ProfileRow>,
    /// Requested profiles the owner may not (or no longer) see: tombstone them.
    pub not_visible: Vec<Uuid>,
    /// The last chunk.
    pub last: bool,
}

/// What `ValidateIndexVersion` answers.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct IndexValidity {
    /// The scope version equals the scope's now (which also covers the model revision).
    pub current: bool,
    /// The session may still use voiceprints; `false` means drop the index.
    pub voiceprints_allowed: bool,
}

/// Why a voiceprint call failed.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum ProfileError {
    /// Voiceprints are not allowed for this session (`FAILED_PRECONDITION`): run without
    /// identity; the session goes on.
    #[error("voiceprints are not allowed for this session")]
    NotAllowed,
    /// The token is not one the API serves (`PERMISSION_DENIED`).
    #[error("refused by the API: {0}")]
    Refused(String),
    /// The speaker index cannot be read now, or the call timed out: retry, and never read it as
    /// "no voiceprints".
    #[error("voiceprints unavailable: {0}")]
    Unavailable(String),
}

/// The stream of chunks of one `GetProfileCentroids` call.
pub type ChunkStream = Pin<Box<dyn Stream<Item = Result<ProfileChunk, ProfileError>> + Send>>;

/// The voiceprint calls to the API. Every call carries the live token of a session; the
/// implementation bounds each with a gRPC deadline, and the caller bounds the whole load.
#[async_trait]
pub trait ProfileControl: Send + Sync {
    /// `GetProfileCentroids`: the rows of `only`, or of the whole scope when it is empty.
    ///
    /// # Errors
    ///
    /// [`ProfileError`] when the call cannot start; later chunks carry their own.
    async fn profile_centroids(
        &self,
        session_token: &str,
        only: &[Uuid],
    ) -> Result<ChunkStream, ProfileError>;

    /// `ValidateIndexVersion`: is the index of `scope_version` current?
    ///
    /// # Errors
    ///
    /// [`ProfileError`].
    async fn validate_index(
        &self,
        session_token: &str,
        scope_version: &[u8],
    ) -> Result<IndexValidity, ProfileError>;
}

impl crate::control::Retryable for ProfileError {
    fn timed_out() -> Self {
        Self::Unavailable("timed out".to_owned())
    }

    fn retryable(&self) -> bool {
        matches!(self, Self::Unavailable(_))
    }
}
