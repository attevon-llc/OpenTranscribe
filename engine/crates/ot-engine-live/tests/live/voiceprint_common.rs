//! What the voiceprint tests share: deterministic vectors, rows, bands and a fake API.

use std::sync::Mutex;
use std::time::Duration;

use async_trait::async_trait;
use ot_engine_live::control::RetryPolicy;
use ot_engine_live::voiceprint::VoiceprintSettings;
use ot_engine_live::voiceprint::source::{
    Bands, ChunkStream, DIM, IndexValidity, ModelPin, ProfileChunk, ProfileControl, ProfileError,
    ProfileRow,
};
use uuid::Uuid;

/// A unit vector, the same for the same `seed`.
pub(crate) fn unit(seed: u64) -> Vec<f32> {
    let mut state = seed.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1);
    let mut v: Vec<f32> = (0..DIM)
        .map(|_| {
            state = state
                .wrapping_mul(6_364_136_223_846_793_005)
                .wrapping_add(1_442_695_040_888_963_407);
            ((state >> 33) as f32 / (1_u64 << 30) as f32) - 1.0
        })
        .collect();
    let norm = v.iter().map(|x| x * x).sum::<f32>().sqrt();
    v.iter_mut().for_each(|x| *x /= norm);
    v
}

pub(crate) fn le(v: &[f32]) -> Vec<u8> {
    v.iter().flat_map(|x| x.to_le_bytes()).collect()
}

/// The profile of number `n`.
pub(crate) fn uuid(n: u128) -> Uuid {
    Uuid::from_u128(n + 1)
}

pub(crate) fn row(n: u128, version: u64, vector: &[f32]) -> ProfileRow {
    ProfileRow {
        uuid: uuid(n),
        version,
        vector_f32le: le(vector),
    }
}

/// `count` profiles, each its own `unit(seed)`.
pub(crate) fn rows(count: u128) -> Vec<ProfileRow> {
    (0..count)
        .map(|n| row(n, 1, &unit(u64::try_from(n).unwrap_or(0) + 100)))
        .collect()
}

pub(crate) fn bands() -> Bands {
    Bands {
        high: 0.8,
        medium: 0.6,
        margin: 0.1,
        hysteresis: 0.05,
        hold_ticks: 3,
        min_evidence_s: 1.0,
    }
}

pub(crate) fn pin() -> ModelPin {
    ModelPin {
        embedding_model: "wespeaker".to_owned(),
        model_revision: "rev1".to_owned(),
        math: "fp32".to_owned(),
    }
}

/// Settings with retries that finish in milliseconds.
pub(crate) fn settings() -> VoiceprintSettings {
    let quick = RetryPolicy {
        timeout: Duration::from_secs(2),
        attempts: 2,
        backoff: Duration::from_millis(1),
    };
    VoiceprintSettings {
        call: quick,
        load: quick,
        chunk_timeout: Duration::from_millis(500),
        ..VoiceprintSettings::new(pin())
    }
}

/// What a call to the fake asked.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) enum Call {
    Centroids(Vec<Uuid>),
    Validate(Vec<u8>),
}

#[derive(Debug)]
struct State {
    scope_key: String,
    scope_version: Vec<u8>,
    rows: Vec<ProfileRow>,
    model: ModelPin,
    allowed: bool,
    unavailable_for: u32,
    drop_last: bool,
    chunk_rows: usize,
    calls: Vec<Call>,
}

/// An API with one scope, answering as `internal_rpc` does.
#[derive(Debug)]
pub(crate) struct FakeControl {
    state: Mutex<State>,
}

impl FakeControl {
    pub(crate) fn new(scope_key: &str, rows: Vec<ProfileRow>) -> Self {
        Self {
            state: Mutex::new(State {
                scope_key: scope_key.to_owned(),
                scope_version: vec![1; 16],
                rows,
                model: pin(),
                allowed: true,
                unavailable_for: 0,
                drop_last: false,
                chunk_rows: 1000,
                calls: Vec::new(),
            }),
        }
    }

    fn with<R>(&self, f: impl FnOnce(&mut State) -> R) -> R {
        f(&mut self.state.lock().unwrap())
    }

    pub(crate) fn set_rows(&self, version: u8, rows: Vec<ProfileRow>) {
        self.with(|s| {
            s.scope_version = vec![version; 16];
            s.rows = rows;
        });
    }

    pub(crate) fn set_allowed(&self, allowed: bool) {
        self.with(|s| s.allowed = allowed);
    }

    pub(crate) fn set_model(&self, model: ModelPin) {
        self.with(|s| s.model = model);
    }

    pub(crate) fn fail_next(&self, times: u32) {
        self.with(|s| s.unavailable_for = times);
    }

    pub(crate) fn drop_last_chunk(&self, on: bool) {
        self.with(|s| s.drop_last = on);
    }

    pub(crate) fn chunk_rows(&self, n: usize) {
        self.with(|s| s.chunk_rows = n);
    }

    pub(crate) fn calls(&self) -> Vec<Call> {
        self.with(|s| s.calls.clone())
    }
}

#[async_trait]
impl ProfileControl for FakeControl {
    async fn profile_centroids(
        &self,
        _session_token: &str,
        only: &[Uuid],
    ) -> Result<ChunkStream, ProfileError> {
        let chunks = self.with(|s| {
            s.calls.push(Call::Centroids(only.to_vec()));
            if s.unavailable_for > 0 {
                s.unavailable_for -= 1;
                return Err(ProfileError::Unavailable("down".to_owned()));
            }
            if !s.allowed {
                return Err(ProfileError::NotAllowed);
            }
            let wanted: Vec<ProfileRow> = s
                .rows
                .iter()
                .filter(|r| only.is_empty() || only.contains(&r.uuid))
                .cloned()
                .collect();
            let hidden: Vec<Uuid> = only
                .iter()
                .filter(|u| !wanted.iter().any(|r| &r.uuid == *u))
                .copied()
                .collect();
            let mut chunks: Vec<ProfileChunk> = wanted
                .chunks(s.chunk_rows.max(1))
                .map(<[ProfileRow]>::to_vec)
                .map(|rows| ProfileChunk {
                    scope_key: s.scope_key.clone(),
                    scope_version: s.scope_version.clone(),
                    model: s.model.clone(),
                    bands: None,
                    rows,
                    not_visible: Vec::new(),
                    last: false,
                })
                .collect();
            if chunks.is_empty() {
                chunks.push(ProfileChunk {
                    scope_key: s.scope_key.clone(),
                    scope_version: s.scope_version.clone(),
                    model: s.model.clone(),
                    bands: None,
                    rows: Vec::new(),
                    not_visible: Vec::new(),
                    last: false,
                });
            }
            chunks[0].bands = Some(bands());
            if let Some(last) = chunks.last_mut() {
                last.not_visible = hidden;
                last.last = !s.drop_last;
            }
            Ok(chunks)
        })?;
        Ok(Box::pin(futures_util::stream::iter(
            chunks.into_iter().map(Ok),
        )))
    }

    async fn validate_index(
        &self,
        _session_token: &str,
        scope_version: &[u8],
    ) -> Result<IndexValidity, ProfileError> {
        self.with(|s| {
            s.calls.push(Call::Validate(scope_version.to_vec()));
            Ok(IndexValidity {
                current: s.scope_version == scope_version,
                voiceprints_allowed: s.allowed,
            })
        })
    }
}
