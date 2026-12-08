//! The device copy of a voiceprint index (prior-art plan §2.6, G-1): the seam the GPU matrix
//! plugs into, and what decides when an index uses it.
//!
//! The host index stays the reference. A device copy is a **candidate generator**: it returns
//! the `k` best rows of each query from a half-precision product, and the host re-scores only
//! those rows in f32 and keeps the two best that are still live. That is faiss' refine pattern
//! (`IndexRefineFlat`: a coarse search for `k_factor · k` candidates, then exact distances on
//! the host: <https://faiss.ai/cpp_api/struct/structfaiss_1_1IndexRefine.html>), so
//!
//! - the scores a session sees are the host's f32 cosines, whatever precision the device used;
//! - a deleted row never matches even before its device row is cleared (the host filters on
//!   the row state), and a cleared device row is NaN, which the top-k never selects;
//! - a device that fails is dropped for the rest of the index's life and the host answers.
//!
//! This crate names no GPU crate (the layering map); the server implements [`DeviceMatrices`]
//! over `ot_engine_gpu`'s device index. Every device call runs on the matcher's own thread, at
//! lookup time: mutations only mark rows dirty, so no tokio worker ever waits on the card.

use std::fmt;
use std::ops::Range;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};

use super::source::DIM;

/// Why a device copy failed; the index falls back to the host.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("{0}")]
pub struct DeviceError(pub String);

/// One device-resident copy of an index's matrix: `capacity` rows of
/// [`DIM`](super::source::DIM) values.
pub trait DeviceMatrix: Send + fmt::Debug {
    /// Rows it holds.
    fn capacity(&self) -> usize;

    /// Writes `rows.len() / DIM` rows starting at row `first`. A row of NaN is a cleared row:
    /// no query ever gets it as a candidate.
    ///
    /// # Errors
    ///
    /// The write does not fit or the device failed.
    fn write(&mut self, first: usize, rows: &[f32]) -> Result<(), DeviceError>;

    /// The `k` best rows of each of the `queries.len() / DIM` unit queries, row-major
    /// `[q, k]`, best first; `u32::MAX` where a query has fewer than `k` rows that are not NaN.
    ///
    /// # Errors
    ///
    /// `k` or the query count is beyond what the copy was sized for, or the device failed.
    fn candidates(&mut self, queries: &[f32], k: usize) -> Result<Vec<u32>, DeviceError>;
}

/// Opens device copies: the server's implementation leases the memory from the VRAM governor.
pub trait DeviceMatrices: Send + Sync + fmt::Debug {
    /// A copy of `capacity` rows, every one cleared.
    ///
    /// # Errors
    ///
    /// The governor refused the memory, or the device failed.
    fn open(&self, capacity: usize) -> Result<Box<dyn DeviceMatrix>, DeviceError>;
}

/// When an index keeps a device copy: once it holds more than `above_profiles` profiles
/// (`[live.voiceprint] device_index_above_profiles`). Below half that again the copy is given
/// back, so an index near the threshold does not reopen on every change.
#[derive(Clone)]
pub struct DevicePlacement {
    /// The profile count above which the device copy is used.
    pub above_profiles: usize,
    /// Where copies come from.
    pub matrices: Arc<dyn DeviceMatrices>,
}

impl DevicePlacement {
    /// Whether an index of `profiles` should open a copy.
    #[must_use]
    pub const fn wants(&self, profiles: usize) -> bool {
        profiles > self.above_profiles
    }

    /// Whether an index of `profiles` that holds a copy should give it back.
    #[must_use]
    pub const fn releases(&self, profiles: usize) -> bool {
        profiles.saturating_mul(2) <= self.above_profiles
    }
}

impl fmt::Debug for DevicePlacement {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("DevicePlacement")
            .field("above_profiles", &self.above_profiles)
            .finish_non_exhaustive()
    }
}

impl PartialEq for DevicePlacement {
    fn eq(&self, other: &Self) -> bool {
        self.above_profiles == other.above_profiles && Arc::ptr_eq(&self.matrices, &other.matrices)
    }
}

impl Eq for DevicePlacement {}

/// Rows a copy is opened with at least, so a growing index does not reopen for every few rows.
const MIN_ROWS: usize = 1024;
/// Candidates the device returns per query for the host to re-score. Half precision moves a
/// unit-vector cosine by about 1e-3 at most (two operands rounded to 11 significant bits), so
/// the exact two best are missed only when six other rows score within that of the second;
/// the GPU parity test of the device index holds it on random data.
pub const CANDIDATES: usize = 8;
/// Dirty rows tracked one by one; past this a flush rewrites the whole copy.
const DIRTY_ROWS: usize = 1024;
/// Rows rendered and written per device write of a flush.
const FLUSH_ROWS: usize = 4096;

/// Rows a copy is not yet true to.
#[derive(Debug)]
enum Dirty {
    /// These rows only.
    Rows(Vec<usize>),
    /// Every row.
    All,
}

impl Dirty {
    fn mark(&mut self, slot: usize) {
        if let Self::Rows(rows) = self {
            if rows.len() >= DIRTY_ROWS {
                *self = Self::All;
            } else {
                rows.push(slot);
            }
        }
    }
}

#[derive(Debug)]
enum State {
    /// No copy: the host answers.
    Host,
    /// A copy, and the rows it has not seen.
    Held {
        matrix: Box<dyn DeviceMatrix>,
        dirty: Dirty,
    },
    /// A copy failed; the host answers for the rest of this index's life.
    Failed,
}

/// The host side of an index: its rows and which of them are live.
pub(super) struct HostRows<'a> {
    /// `rows.len() / DIM` rows, row-major.
    pub(super) rows: &'a [f32],
    /// Profiles held.
    pub(super) live_count: usize,
    /// Whether a row is live.
    pub(super) is_live: &'a dyn Fn(usize) -> bool,
}

/// The device copy an index may hold. All device work happens in [`Self::candidates`], on the
/// matcher's thread; the index's mutations only mark rows dirty.
#[derive(Debug)]
pub(super) struct DeviceCopy {
    placement: Option<DevicePlacement>,
    state: Mutex<State>,
}

impl Default for DeviceCopy {
    fn default() -> Self {
        Self::new(None)
    }
}

fn lock(m: &Mutex<State>) -> MutexGuard<'_, State> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

impl DeviceCopy {
    pub(super) const fn new(placement: Option<DevicePlacement>) -> Self {
        Self {
            placement,
            state: Mutex::new(State::Host),
        }
    }

    /// Whether a copy is held now.
    pub(super) fn held(&self) -> bool {
        matches!(*lock(&self.state), State::Held { .. })
    }

    /// Row `slot` changed on the host.
    pub(super) fn touched(&mut self, slot: usize) {
        if let State::Held { dirty, .. } =
            self.state.get_mut().unwrap_or_else(PoisonError::into_inner)
        {
            dirty.mark(slot);
        }
    }

    /// Every row may have moved (a compaction).
    pub(super) fn touched_all(&mut self) {
        if let State::Held { dirty, .. } =
            self.state.get_mut().unwrap_or_else(PoisonError::into_inner)
        {
            *dirty = Dirty::All;
        }
    }

    /// The device's candidate rows of each query, or `None` when the host is to answer: no
    /// placement, an index below the threshold, or a device that failed now or before.
    pub(super) fn candidates(&self, host: &HostRows<'_>, queries: &[f32]) -> Option<Vec<u32>> {
        let placement = self.placement.as_ref()?;
        let mut state = lock(&self.state);
        match &*state {
            State::Failed => return None,
            State::Host if !placement.wants(host.live_count) => return None,
            State::Held { .. } if placement.releases(host.live_count) => {
                *state = State::Host;
                return None;
            }
            _ => {}
        }
        match Self::run(&mut state, placement, host, queries) {
            Ok(found) => Some(found),
            Err(e) => {
                tracing::warn!(error = %e, "voiceprint device index failed; the host answers");
                *state = State::Failed;
                None
            }
        }
    }

    fn run(
        state: &mut State,
        placement: &DevicePlacement,
        host: &HostRows<'_>,
        queries: &[f32],
    ) -> Result<Vec<u32>, DeviceError> {
        let slots = host.rows.len() / DIM;
        let fits = matches!(state, State::Held { matrix, .. } if matrix.capacity() >= slots);
        if !fits {
            // The old copy goes first, so its lease is back before the new one is asked for.
            *state = State::Host;
            let matrix = placement
                .matrices
                .open(slots.max(MIN_ROWS).next_power_of_two())?;
            *state = State::Held {
                matrix,
                dirty: Dirty::All,
            };
        }
        let State::Held { matrix, dirty } = state else {
            return Err(DeviceError("the device copy was not opened".to_owned()));
        };
        match std::mem::replace(dirty, Dirty::Rows(Vec::new())) {
            Dirty::All => {
                let capacity = matrix.capacity();
                flush(matrix.as_mut(), host, 0..capacity)?;
            }
            Dirty::Rows(mut rows) => {
                rows.sort_unstable();
                rows.dedup();
                for run in runs(&rows) {
                    flush(matrix.as_mut(), host, run)?;
                }
            }
        }
        let q = queries.len() / DIM;
        let k = CANDIDATES;
        let found = matrix.candidates(queries, k)?;
        if found.len() != q * k {
            return Err(DeviceError(format!(
                "the device returned {} candidates for {q} queries of {k}",
                found.len()
            )));
        }
        Ok(found)
    }
}

/// Consecutive slots of a sorted, deduplicated list, as ranges.
fn runs(sorted: &[usize]) -> Vec<Range<usize>> {
    let mut out: Vec<Range<usize>> = Vec::new();
    for &slot in sorted {
        match out.last_mut() {
            Some(run) if run.end == slot => run.end += 1,
            _ => out.push(slot..slot + 1),
        }
    }
    out
}

/// Writes rows `range` of the copy from the host: a live row's vector, NaN for a free row and
/// for the capacity past the last row.
fn flush(
    matrix: &mut dyn DeviceMatrix,
    host: &HostRows<'_>,
    range: Range<usize>,
) -> Result<(), DeviceError> {
    let slots = host.rows.len() / DIM;
    let end = range.end.min(matrix.capacity());
    let mut first = range.start;
    let mut buf = Vec::with_capacity(FLUSH_ROWS.min(end.saturating_sub(first)) * DIM);
    while first < end {
        let last = (first + FLUSH_ROWS).min(end);
        buf.clear();
        for slot in first..last {
            if slot < slots && (host.is_live)(slot) {
                buf.extend_from_slice(&host.rows[slot * DIM..(slot + 1) * DIM]);
            } else {
                buf.extend(std::iter::repeat_n(f32::NAN, DIM));
            }
        }
        matrix.write(first, &buf)?;
        first = last;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use std::sync::{Arc, Mutex};

    use uuid::Uuid;

    use super::super::index::{UnitQuery, VoiceprintIndex};
    use super::super::source::{Bands, ProfileRow};
    use super::*;

    /// What the fake card saw, and how it misbehaves.
    #[derive(Debug, Default)]
    struct Card {
        /// Capacity of every copy opened.
        opened: Vec<usize>,
        /// Rows written.
        rows_written: usize,
        /// Writes are accepted but not applied: a device that applies its writes late.
        late: bool,
        /// Every candidate call fails.
        broken: bool,
    }

    #[derive(Debug, Clone, Default)]
    struct FakeMatrices(Arc<Mutex<Card>>);

    #[derive(Debug)]
    struct FakeMatrix {
        rows: Vec<f32>,
        card: Arc<Mutex<Card>>,
    }

    impl DeviceMatrices for FakeMatrices {
        fn open(&self, capacity: usize) -> Result<Box<dyn DeviceMatrix>, DeviceError> {
            self.0.lock().unwrap().opened.push(capacity);
            Ok(Box::new(FakeMatrix {
                rows: vec![f32::NAN; capacity * DIM],
                card: Arc::clone(&self.0),
            }))
        }
    }

    impl DeviceMatrix for FakeMatrix {
        fn capacity(&self) -> usize {
            self.rows.len() / DIM
        }

        fn write(&mut self, first: usize, rows: &[f32]) -> Result<(), DeviceError> {
            let mut card = self.card.lock().unwrap();
            card.rows_written += rows.len() / DIM;
            if !card.late {
                self.rows[first * DIM..first * DIM + rows.len()].copy_from_slice(rows);
            }
            Ok(())
        }

        /// The exact top-k: best score first, a tie to the lower row, NaN never.
        fn candidates(&mut self, queries: &[f32], k: usize) -> Result<Vec<u32>, DeviceError> {
            if self.card.lock().unwrap().broken {
                return Err(DeviceError("the card fell off the bus".to_owned()));
            }
            let mut out = Vec::new();
            for q in queries.chunks_exact(DIM) {
                let mut scored: Vec<(f32, u32)> = self
                    .rows
                    .chunks_exact(DIM)
                    .zip(0_u32..)
                    .map(|(r, i)| (r.iter().zip(q).map(|(a, b)| a * b).sum(), i))
                    .filter(|(s, _)| !f32::is_nan(*s))
                    .collect();
                scored.sort_by(|a, b| b.0.total_cmp(&a.0).then(a.1.cmp(&b.1)));
                scored.resize(k, (f32::NEG_INFINITY, u32::MAX));
                out.extend(scored.iter().map(|&(_, i)| i));
            }
            Ok(out)
        }
    }

    /// A unit vector per seed (xorshift64), distinct for every seed.
    fn unit(seed: u64) -> Vec<f32> {
        let mut x = seed.wrapping_mul(0x9E37_79B9_7F4A_7C15) ^ 0xD1B5_4A32_D192_ED03;
        let mut v: Vec<f32> = (0..DIM)
            .map(|_| {
                x ^= x << 13;
                x ^= x >> 7;
                x ^= x << 17;
                (x >> 40) as f32 / (1_u64 << 24) as f32 - 0.5
            })
            .collect();
        let norm = v.iter().map(|x| x * x).sum::<f32>().sqrt();
        v.iter_mut().for_each(|x| *x /= norm);
        v
    }

    fn row(n: u128) -> ProfileRow {
        ProfileRow {
            uuid: Uuid::from_u128(n + 1),
            version: 1,
            vector_f32le: unit(n as u64)
                .iter()
                .flat_map(|x| x.to_le_bytes())
                .collect(),
        }
    }

    fn index(count: u128, placement: Option<DevicePlacement>) -> VoiceprintIndex {
        let bands = Bands {
            high: 0.8,
            medium: 0.6,
            margin: 0.1,
            hysteresis: 0.05,
            hold_ticks: 3,
            min_evidence_s: 1.0,
        };
        let mut index =
            VoiceprintIndex::new("o:-".to_owned(), vec![0; 16], bands, 10_000).placed(placement);
        for n in 0..count {
            index.upsert(&row(n)).unwrap();
        }
        index
    }

    fn placement(above: usize, card: &FakeMatrices) -> Option<DevicePlacement> {
        Some(DevicePlacement {
            above_profiles: above,
            matrices: Arc::new(card.clone()),
        })
    }

    fn queries(seeds: impl Iterator<Item = u64>) -> Vec<UnitQuery> {
        seeds
            .map(|s| UnitQuery::from_sum(&unit(s)).unwrap())
            .collect()
    }

    #[test]
    fn the_device_path_gives_the_host_paths_answer() {
        let card = FakeMatrices::default();
        let device = index(200, placement(10, &card));
        let host = index(200, None);
        let asked = queries((0..200).chain(1000..1050));
        let (got, want) = (device.lookup(&asked), host.lookup(&asked));
        assert!(device.on_device());
        assert_eq!(card.0.lock().unwrap().opened, [1024]);
        for (g, w) in got.iter().zip(&want) {
            for (g, w) in [(g.first, w.first), (g.second, w.second)] {
                let (g, w) = (g.unwrap(), w.unwrap());
                assert_eq!(g.profile, w.profile);
                assert!((g.score - w.score).abs() <= 1e-6, "{g:?} {w:?}");
            }
        }
    }

    #[test]
    fn an_index_at_or_below_the_threshold_never_opens_a_copy() {
        let card = FakeMatrices::default();
        let small = index(10, placement(10, &card));
        let _ = small.lookup(&queries(0..3));
        assert!(!small.on_device());
        assert!(card.0.lock().unwrap().opened.is_empty());
    }

    #[test]
    fn a_deleted_row_never_matches_even_when_the_device_applies_its_writes_late() {
        let card = FakeMatrices::default();
        let mut index = index(50, placement(10, &card));
        let own = queries(7..8);
        assert_eq!(
            index.lookup(&own)[0].first.unwrap().profile,
            Uuid::from_u128(8)
        );
        card.0.lock().unwrap().late = true;
        assert!(index.remove(&Uuid::from_u128(8)));
        let found = index.lookup(&own).remove(0);
        assert!(index.on_device());
        for hit in [found.first, found.second].into_iter().flatten() {
            assert_ne!(hit.profile, Uuid::from_u128(8));
        }
        assert!(found.first.is_some() && found.second.is_some());
    }

    #[test]
    fn a_deleted_row_is_cleared_on_the_device_at_the_next_lookup() {
        let card = FakeMatrices::default();
        let mut index = index(50, placement(10, &card));
        let _ = index.lookup(&queries(0..1));
        let before = card.0.lock().unwrap().rows_written;
        index.remove(&Uuid::from_u128(8));
        index.upsert(&row(9)).unwrap();
        let _ = index.lookup(&queries(0..1));
        // Two rows, not the whole copy.
        assert_eq!(card.0.lock().unwrap().rows_written - before, 2);
    }

    #[test]
    fn a_failing_device_is_dropped_and_the_host_answers_from_then_on() {
        let card = FakeMatrices::default();
        let device = index(100, placement(10, &card));
        let host = index(100, None);
        card.0.lock().unwrap().broken = true;
        let asked = queries(0..20);
        assert_eq!(device.lookup(&asked), host.lookup(&asked));
        assert!(!device.on_device());
        card.0.lock().unwrap().broken = false;
        assert_eq!(device.lookup(&asked), host.lookup(&asked));
        assert_eq!(card.0.lock().unwrap().opened.len(), 1, "never reopened");
    }

    #[test]
    fn a_copy_grows_by_reopening_and_compaction_keeps_every_live_row() {
        let card = FakeMatrices::default();
        let mut index = index(1000, placement(10, &card));
        let _ = index.lookup(&queries(0..1));
        for n in 1000..1100 {
            index.upsert(&row(n)).unwrap();
        }
        let _ = index.lookup(&queries(0..1));
        assert_eq!(card.0.lock().unwrap().opened, [1024, 2048]);
        for n in 0..400 {
            index.remove(&Uuid::from_u128(n + 1));
        }
        for n in 400..1100_u64 {
            let top = index.lookup(&queries(n..n + 1)).remove(0);
            assert_eq!(
                top.first.unwrap().profile,
                Uuid::from_u128(u128::from(n) + 1)
            );
        }
    }

    #[test]
    fn a_copy_is_given_back_at_half_the_threshold() {
        let card = FakeMatrices::default();
        let mut index = index(30, placement(20, &card));
        let _ = index.lookup(&queries(0..1));
        assert!(index.on_device());
        for n in 0..19 {
            index.remove(&Uuid::from_u128(n + 1));
        }
        let _ = index.lookup(&queries(25..26));
        assert!(index.on_device(), "11 profiles: above half of 20");
        index.remove(&Uuid::from_u128(20));
        let _ = index.lookup(&queries(25..26));
        assert!(!index.on_device(), "10 profiles: half of 20");
    }

    #[test]
    fn placements_compare_by_threshold_and_source() {
        let card = FakeMatrices::default();
        let a = placement(5, &card).unwrap();
        assert_eq!(a, a.clone());
        assert_ne!(a, placement(5, &card).unwrap(), "another source");
        assert!(a.wants(6) && !a.wants(5));
        assert!(a.releases(2) && !a.releases(3));
    }
}
