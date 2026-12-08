//! The host voiceprint index: the profile centroids one owner scope may match against, as a
//! row-major f32 matrix, and the one operation on it, `Q · Pᵀ` then the two best of each row.
//!
//! Everything in it is **raw cosine**: rows arrive L2-normalised from Python and queries are
//! normalised by [`UnitQuery`], so a dot product is the cosine and nothing here converts to or
//! from the OpenSearch `(1 + cos) / 2` score space (root `CLAUDE.md`, "Cosine score
//! conversion").
//!
//! **A deleted row never matches.** [`VoiceprintIndex::remove`] frees the row and zeroes its
//! vector; [`VoiceprintIndex::lookup`] selects only among rows whose state is `Live`, so the
//! answer never depends on the zeroing having happened (a device copy applies its writes late;
//! this is the host reference of that design).
//!
//! Above `[live.voiceprint] device_index_above_profiles` the index also keeps a device copy
//! ([`super::device`]) that proposes candidate rows; the host re-scores those in f32 and the
//! same selection runs over them, so the contract below holds for both paths.
//!
//! The product is `ndarray`'s `dot` (matrixmultiply's sgemm). The selection follows the contract
//! of `ot_engine_gpu::topk` (L1-G): best score first, a tie to the lower row, a NaN never
//! selected. This crate may not depend on `ot-engine-gpu` (the layering map), so a test holds the
//! two equal on random data with that crate's `topk_reference` as the oracle.
//!
//! Docs: <https://docs.rs/ndarray/0.17.2/ndarray/struct.ArrayBase.html#method.dot>.

use std::collections::HashMap;
use std::mem::size_of;

use ndarray::{ArrayView1, ArrayView2};
use uuid::Uuid;

use super::device::{DeviceCopy, DevicePlacement, HostRows};
use super::source::{Bands, DIM, ModelPin, ProfileChunk, ProfileRow};

/// How far a loaded row's norm may be from 1.
const NORM_TOLERANCE: f64 = 1e-3;
/// A query whose norm is below this has no direction.
const MIN_QUERY_NORM: f64 = 1e-6;
/// Compaction runs when more than `1 / COMPACT_DIVISOR` of the slots are free (20 %) ...
const COMPACT_DIVISOR: usize = 5;
/// ... and there are at least this many slots.
const COMPACT_MIN_SLOTS: usize = 64;

/// Why a query vector cannot be matched.
#[derive(Debug, Clone, Copy, PartialEq, Eq, thiserror::Error)]
pub enum QueryError {
    /// Not [`DIM`] values.
    #[error("a query has {0} values, not 256")]
    Length(usize),
    /// A NaN or an infinity.
    #[error("a query has a value that is not finite")]
    NotFinite,
    /// All zeros (or nearly): no direction to match.
    #[error("a query has no direction")]
    NoDirection,
}

/// A query of norm 1. The only way to ask the index something, so an un-normalised vector can
/// never reach a dot product.
#[derive(Debug, Clone, PartialEq)]
pub struct UnitQuery([f32; DIM]);

impl UnitQuery {
    /// Normalises `sum` (a speaker's running sum of embeddings, diart's aggregation).
    ///
    /// # Errors
    ///
    /// [`QueryError`] for a vector of the wrong length, with a non-finite value or no direction.
    pub fn from_sum(sum: &[f32]) -> Result<Self, QueryError> {
        if sum.len() != DIM {
            return Err(QueryError::Length(sum.len()));
        }
        let mut squares = 0.0_f64;
        for &x in sum {
            if !x.is_finite() {
                return Err(QueryError::NotFinite);
            }
            squares += f64::from(x) * f64::from(x);
        }
        let norm = squares.sqrt();
        if norm < MIN_QUERY_NORM {
            return Err(QueryError::NoDirection);
        }
        let mut unit = [0.0_f32; DIM];
        for (u, &x) in unit.iter_mut().zip(sum) {
            *u = (f64::from(x) / norm) as f32;
        }
        Ok(Self(unit))
    }

    /// The unit vector.
    #[must_use]
    pub const fn as_slice(&self) -> &[f32; DIM] {
        &self.0
    }
}

/// One matched profile.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Hit {
    /// The profile.
    pub profile: Uuid,
    /// Raw cosine.
    pub score: f32,
}

/// The two best profiles of a query, best first; fewer when the index holds fewer.
#[derive(Debug, Clone, Copy, PartialEq, Default)]
pub struct Top2 {
    /// Best.
    pub first: Option<Hit>,
    /// Second best.
    pub second: Option<Hit>,
}

/// Why one row was refused; the rest of its chunk is still taken.
#[derive(Debug, Clone, Copy, PartialEq, Eq, thiserror::Error)]
pub enum RowRejected {
    /// Not 256 little-endian f32.
    #[error("a vector is not 256 f32")]
    Length,
    /// A NaN or an infinity.
    #[error("a vector has a value that is not finite")]
    NotFinite,
    /// Not of norm 1 within 1e-3: Python's contract is broken for this row.
    #[error("a vector is not L2-normalised")]
    NotNormalised,
}

/// Why rows cannot enter the index.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum IndexError {
    /// The rows are in another embedding space than this engine's.
    #[error("the index is in another embedding space: {got:?} (engine: {own:?})")]
    ModelMismatch {
        /// What Python sent.
        got: Box<ModelPin>,
        /// What this engine embeds with.
        own: Box<ModelPin>,
    },
    /// The index holds as many rows as it may.
    #[error("the index is full ({0} rows)")]
    Full(usize),
    /// One row broke the contract.
    #[error(transparent)]
    Row(#[from] RowRejected),
}

/// Checks a chunk's embedding space against the engine's own.
///
/// # Errors
///
/// [`IndexError::ModelMismatch`]: nothing of a chunk in another space may be used, because a
/// cosine between two spaces means nothing.
pub fn check_model(own: &ModelPin, chunk: &ProfileChunk) -> Result<(), IndexError> {
    if &chunk.model == own {
        Ok(())
    } else {
        Err(IndexError::ModelMismatch {
            got: Box::new(chunk.model.clone()),
            own: Box::new(own.clone()),
        })
    }
}

fn decode(bytes: &[u8]) -> Result<[f32; DIM], RowRejected> {
    if bytes.len() != DIM * 4 {
        return Err(RowRejected::Length);
    }
    let mut out = [0.0_f32; DIM];
    let mut squares = 0.0_f64;
    for (o, c) in out.iter_mut().zip(bytes.chunks_exact(4)) {
        *o = f32::from_le_bytes([c[0], c[1], c[2], c[3]]);
        if !o.is_finite() {
            return Err(RowRejected::NotFinite);
        }
        squares += f64::from(*o) * f64::from(*o);
    }
    if (squares.sqrt() - 1.0).abs() > NORM_TOLERANCE {
        return Err(RowRejected::NotNormalised);
    }
    Ok(out)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum RowState {
    Live,
    Free,
}

#[derive(Debug, Clone, Copy)]
struct RowMeta {
    uuid: Uuid,
    version: u64,
    state: RowState,
}

/// The voiceprints of one owner scope.
#[derive(Debug)]
pub struct VoiceprintIndex {
    scope_key: String,
    scope_version: Vec<u8>,
    bands: Bands,
    max_rows: usize,
    /// `meta.len()` rows of [`DIM`] f32, row-major.
    rows: Vec<f32>,
    meta: Vec<RowMeta>,
    by_uuid: HashMap<Uuid, u32>,
    free: Vec<u32>,
    /// The device copy, when the placement asks for one.
    device: DeviceCopy,
}

impl VoiceprintIndex {
    /// An empty index of the scope `scope_key` at `scope_version`, holding at most `max_rows`
    /// profiles.
    #[must_use]
    pub fn new(scope_key: String, scope_version: Vec<u8>, bands: Bands, max_rows: usize) -> Self {
        Self {
            scope_key,
            scope_version,
            bands,
            max_rows,
            rows: Vec::new(),
            meta: Vec::new(),
            by_uuid: HashMap::new(),
            free: Vec::new(),
            device: DeviceCopy::default(),
        }
    }

    /// The same index, keeping a device copy as `placement` says (`None`: host only).
    #[must_use]
    pub fn placed(mut self, placement: Option<DevicePlacement>) -> Self {
        self.device = DeviceCopy::new(placement);
        self
    }

    /// Whether lookups go through a device copy now.
    #[must_use]
    pub fn on_device(&self) -> bool {
        self.device.held()
    }

    /// `<owner>:<org>`, as Python names the scope.
    #[must_use]
    pub fn scope_key(&self) -> &str {
        &self.scope_key
    }

    /// The scope version this index was loaded at.
    #[must_use]
    pub fn scope_version(&self) -> &[u8] {
        &self.scope_version
    }

    /// The match bands.
    #[must_use]
    pub const fn bands(&self) -> Bands {
        self.bands
    }

    /// Replaces the bands (a later fetch of the same scope version carries the current ones).
    pub const fn set_bands(&mut self, bands: Bands) {
        self.bands = bands;
    }

    /// Profiles held.
    #[must_use]
    pub fn len(&self) -> usize {
        self.by_uuid.len()
    }

    /// Whether no profile is held.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.by_uuid.is_empty()
    }

    /// Whether `profile` is held (and so may be returned by a lookup).
    #[must_use]
    pub fn is_live(&self, profile: &Uuid) -> bool {
        self.by_uuid.contains_key(profile)
    }

    /// Some held profile, for asking Python about this scope with a one-profile request.
    #[must_use]
    pub fn any_profile(&self) -> Option<Uuid> {
        self.by_uuid.keys().next().copied()
    }

    /// The version of a held profile's row.
    #[must_use]
    pub fn version_of(&self, profile: &Uuid) -> Option<u64> {
        self.by_uuid
            .get(profile)
            .map(|&slot| self.meta[slot as usize].version)
    }

    /// Bytes held (matrix, row table and map; the map is an estimate).
    #[must_use]
    pub fn bytes(&self) -> usize {
        self.rows.capacity() * size_of::<f32>()
            + self.meta.capacity() * size_of::<RowMeta>()
            + self.free.capacity() * size_of::<u32>()
            + self.by_uuid.capacity() * (size_of::<Uuid>() + size_of::<u32>() + 8)
    }

    /// Inserts a profile's row, or replaces it in place.
    ///
    /// # Errors
    ///
    /// [`IndexError::Row`] for a vector that breaks Python's contract and [`IndexError::Full`]
    /// when a new profile finds the index full; the index is unchanged.
    pub fn upsert(&mut self, row: &ProfileRow) -> Result<(), IndexError> {
        let vector = decode(&row.vector_f32le)?;
        let slot = if let Some(&slot) = self.by_uuid.get(&row.uuid) {
            slot
        } else if let Some(slot) = self.free.pop() {
            slot
        } else if self.meta.len() >= self.max_rows {
            return Err(IndexError::Full(self.max_rows));
        } else {
            self.rows.extend_from_slice(&[0.0; DIM]);
            self.meta.push(RowMeta {
                uuid: row.uuid,
                version: row.version,
                state: RowState::Free,
            });
            u32::try_from(self.meta.len() - 1).unwrap_or(u32::MAX)
        };
        let at = slot as usize * DIM;
        self.rows[at..at + DIM].copy_from_slice(&vector);
        self.meta[slot as usize] = RowMeta {
            uuid: row.uuid,
            version: row.version,
            state: RowState::Live,
        };
        self.by_uuid.insert(row.uuid, slot);
        self.device.touched(slot as usize);
        Ok(())
    }

    /// Adds every row of a chunk; a row that breaks the contract is skipped and counted in the
    /// return value.
    ///
    /// # Errors
    ///
    /// [`IndexError::Full`].
    pub fn upsert_all(&mut self, rows: &[ProfileRow]) -> Result<usize, IndexError> {
        let mut rejected = 0;
        for row in rows {
            match self.upsert(row) {
                Ok(()) => {}
                Err(IndexError::Row(why)) => {
                    rejected += 1;
                    tracing::warn!(profile = %row.uuid, %why, "voiceprint row refused");
                }
                Err(e) => return Err(e),
            }
        }
        Ok(rejected)
    }

    /// Removes a profile: from this instant no lookup can return it. Returns whether it was
    /// held.
    pub fn remove(&mut self, profile: &Uuid) -> bool {
        let Some(slot) = self.by_uuid.remove(profile) else {
            return false;
        };
        let at = slot as usize * DIM;
        self.rows[at..at + DIM].fill(0.0);
        self.meta[slot as usize].state = RowState::Free;
        self.free.push(slot);
        self.device.touched(slot as usize);
        if self.meta.len() >= COMPACT_MIN_SLOTS
            && self.free.len() * COMPACT_DIVISOR > self.meta.len()
        {
            self.compact();
        }
        true
    }

    /// Rebuilds the matrix without its free rows.
    fn compact(&mut self) {
        let live = self.by_uuid.len();
        let mut rows = Vec::with_capacity(live * DIM);
        let mut meta = Vec::with_capacity(live);
        let mut by_uuid = HashMap::with_capacity(live);
        for (old, m) in self.meta.iter().enumerate() {
            if m.state == RowState::Live {
                by_uuid.insert(m.uuid, u32::try_from(meta.len()).unwrap_or(u32::MAX));
                meta.push(*m);
                rows.extend_from_slice(&self.rows[old * DIM..(old + 1) * DIM]);
            }
        }
        self.rows = rows;
        self.meta = meta;
        self.by_uuid = by_uuid;
        self.free = Vec::new();
        self.device.touched_all();
    }

    /// The two best profiles of each query, by raw cosine.
    #[must_use]
    pub fn lookup(&self, queries: &[UnitQuery]) -> Vec<Top2> {
        let none = vec![Top2::default(); queries.len()];
        let (nq, n) = (queries.len(), self.meta.len());
        if nq == 0 || self.by_uuid.is_empty() {
            return none;
        }
        let flat: Vec<f32> = queries.iter().flat_map(|q| q.0).collect();
        let is_live = |slot: usize| self.meta[slot].state == RowState::Live;
        let host = HostRows {
            rows: &self.rows,
            live_count: self.by_uuid.len(),
            is_live: &is_live,
        };
        if let Some(found) = self.device.candidates(&host, &flat) {
            let k = found.len() / nq;
            return queries
                .iter()
                .zip(found.chunks_exact(k.max(1)))
                .map(|(q, slots)| self.refine(q, slots))
                .collect();
        }
        let (Ok(q), Ok(p)) = (
            ArrayView2::from_shape((nq, DIM), &flat),
            ArrayView2::from_shape((n, DIM), &self.rows),
        ) else {
            tracing::error!("voiceprint matrix shape is inconsistent; no match returned");
            return none;
        };
        let scores = q.dot(&p.t());
        scores
            .rows()
            .into_iter()
            .map(|row| self.best_two(row.iter().copied().enumerate()))
            .collect()
    }

    /// The two best of a device's candidate rows for `query`, scored on the host in f32. The
    /// candidates are taken in row order, so the selection breaks ties as the host path does.
    fn refine(&self, query: &UnitQuery, candidates: &[u32]) -> Top2 {
        let mut slots: Vec<usize> = candidates
            .iter()
            .map(|&c| c as usize)
            .filter(|&s| s < self.meta.len())
            .collect();
        slots.sort_unstable();
        slots.dedup();
        let q = ArrayView1::from(&query.0[..]);
        self.best_two(slots.into_iter().map(|s| {
            let row = ArrayView1::from(&self.rows[s * DIM..(s + 1) * DIM]);
            (s, q.dot(&row))
        }))
    }

    /// The two best live rows of `(row, score)` pairs in row order: the contract of `topk`,
    /// restricted to rows whose state is `Live`.
    fn best_two(&self, scores: impl Iterator<Item = (usize, f32)>) -> Top2 {
        let (mut first, mut second): (Option<Hit>, Option<Hit>) = (None, None);
        for (slot, score) in scores {
            let Some(meta) = self.meta.get(slot) else {
                continue;
            };
            if meta.state != RowState::Live || !score.is_finite() {
                continue;
            }
            let hit = Hit {
                profile: meta.uuid,
                score,
            };
            // Strictly greater: of two equal scores the earlier row stays ahead.
            if first.is_none_or(|f| score > f.score) {
                second = first;
                first = Some(hit);
            } else if second.is_none_or(|s| score > s.score) {
                second = Some(hit);
            }
        }
        Top2 { first, second }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn unit(seed: u64) -> Vec<f32> {
        let mut v: Vec<f32> = (0..DIM)
            .map(|i| (((seed + 1) * (i as u64 + 3)) % 97) as f32 - 48.0)
            .collect();
        let norm = v.iter().map(|x| x * x).sum::<f32>().sqrt();
        v.iter_mut().for_each(|x| *x /= norm);
        v
    }

    fn row(n: u128, vector: &[f32]) -> ProfileRow {
        ProfileRow {
            uuid: Uuid::from_u128(n + 1),
            version: 1,
            vector_f32le: vector.iter().flat_map(|x| x.to_le_bytes()).collect(),
        }
    }

    fn index_of(count: u128) -> VoiceprintIndex {
        let bands = Bands {
            high: 0.8,
            medium: 0.6,
            margin: 0.1,
            hysteresis: 0.05,
            hold_ticks: 3,
            min_evidence_s: 1.0,
        };
        let mut index = VoiceprintIndex::new("o:-".to_owned(), vec![0; 16], bands, 1000);
        for n in 0..count {
            index.upsert(&row(n, &unit(n as u64))).unwrap();
        }
        index
    }

    #[test]
    fn a_removed_row_stays_out_even_if_its_vector_is_still_in_the_matrix() {
        // A device copy applies its zeroing late: the answer must not depend on it.
        let mut index = index_of(6);
        let own = unit(3);
        let slot = index.by_uuid[&Uuid::from_u128(4)] as usize;
        assert!(index.remove(&Uuid::from_u128(4)));
        index.rows[slot * DIM..(slot + 1) * DIM].copy_from_slice(&own);
        let found = index
            .lookup(&[UnitQuery::from_sum(&own).unwrap()])
            .remove(0);
        for hit in [found.first, found.second].into_iter().flatten() {
            assert_ne!(hit.profile, Uuid::from_u128(4));
        }
    }

    #[test]
    fn a_freed_row_is_reused_before_the_matrix_grows() {
        let mut index = index_of(4);
        let slots = index.meta.len();
        index.remove(&Uuid::from_u128(1));
        index.upsert(&row(9, &unit(50))).unwrap();
        assert_eq!(index.meta.len(), slots);
        assert!(index.free.is_empty());
    }

    #[test]
    fn compaction_runs_past_a_fifth_free_and_keeps_every_live_row() {
        let mut index = index_of(100);
        for n in 0..30 {
            index.remove(&Uuid::from_u128(n + 1));
        }
        assert!(index.meta.len() < 100, "slots after 30 % deleted");
        assert_eq!(index.len(), 70);
        for n in 30..100_u128 {
            let q = UnitQuery::from_sum(&unit(n as u64)).unwrap();
            assert_eq!(
                index.lookup(&[q])[0].first.unwrap().profile,
                Uuid::from_u128(n + 1)
            );
        }
    }
}
