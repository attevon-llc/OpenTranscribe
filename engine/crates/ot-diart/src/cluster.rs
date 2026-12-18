//! `diart.blocks.clustering.OnlineSpeakerClustering` (constrained incremental clustering).
//!
//! Every window gives up to a few local speakers (segmentation columns) and one embedding each.
//! They are mapped to global centres, which are running sums of the embeddings of speakers that
//! spoke long enough to count:
//!
//! - **active**: the local speaker's peak activation reaches `tau_active`, and its embedding is
//!   a number. **long**: its mean activation over the whole window reaches `rho_update`.
//! - **First window**: every active speaker becomes a centre.
//! - **Later windows**: cosine distance local x centre, inactive rows and columns masked, one
//!   optimal assignment (two locals never share a centre). A speaker whose assigned pair is at
//!   or past `delta_new` is dropped as a whole (the *row* is masked) and is unmatched.
//! - **Unmatched, active**: long and a centre is free: a new centre. Otherwise it is given the
//!   nearest active centre that no one holds, **without a distance check**, and does not update it.
//! - **Update**: only matched, long speakers add their embedding to their centre (a sum, not a
//!   mean).
//!
//! Centre numbers are the lowest free index, so they follow creation order and are never reused.
//!
//! **Merging (not in diart).** Live consolidation can find that two centres are one speaker:
//! [`OnlineClustering::merge`] adds one centre's sum into the other and retires it. A retired
//! centre is masked like a centre that does not exist (no assignment, no fallback, no update) and
//! its index is never handed out again. Without a merge nothing here differs from diart.
//! Thresholds compare in f32 like numpy does between a float32 array and a Python float.
//!
//! **Unbounded speakers (deviation from diart's default of 20).** diart allocates `max_speakers`
//! centre rows up front. Here `max_speakers` is optional and the table grows on demand: with
//! `None` a long speaker that no centre accepts always becomes a new centre, so the number of
//! speakers is limited only by the audio. The cost matrix then holds the centres plus one spare
//! column per local speaker (the columns diart keeps masked), so every outcome equals diart's
//! with a table large enough never to fill. `Some(n)` is diart's cap, set by the user.

use crate::DiartError;
use crate::frames::{Embeddings, Scores, Segmentation};
use crate::speaker_map::{INVALID, SpeakerMap};

/// The clustering's settings (diart's `tau_active`, `rho_update`, `delta_new`, `max_speakers`).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ClusterConfig {
    /// Peak activation that makes a local speaker active.
    pub tau_active: f64,
    /// Mean activation over the window that lets a speaker update or create a centre.
    pub rho_update: f64,
    /// Cosine distance at or past which a speaker is not matched to its assigned centre.
    pub delta_new: f64,
    /// A cap on the number of centres, or `None` for no cap (the default): the table grows with
    /// every new speaker. diart's own default is `Some(20)`.
    pub max_speakers: Option<usize>,
}

impl Default for ClusterConfig {
    /// diart's pipeline thresholds (`tau_active` 0.6, `rho_update` 0.3, `delta_new` 1.0) and no
    /// cap on speakers.
    fn default() -> Self {
        Self {
            tau_active: 0.6,
            rho_update: 0.3,
            delta_new: 1.0,
            max_speakers: None,
        }
    }
}

impl ClusterConfig {
    pub(crate) fn validate(&self) -> Result<(), DiartError> {
        let fraction = |name, v: f64| {
            if (0.0..=1.0).contains(&v) {
                Ok(())
            } else {
                Err(DiartError::Config {
                    name,
                    reason: "must be between 0 and 1",
                })
            }
        };
        fraction("tau_active", self.tau_active)?;
        fraction("rho_update", self.rho_update)?;
        if !(self.delta_new > 0.0 && self.delta_new <= 2.0) {
            return Err(DiartError::Config {
                name: "delta_new",
                reason: "a cosine distance: above 0 and at most 2",
            });
        }
        if self.max_speakers == Some(0) {
            return Err(DiartError::Config {
                name: "max_speakers",
                reason: "must be at least 1",
            });
        }
        Ok(())
    }
}

/// Which global centre each local speaker was mapped to.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LocalMap {
    targets: Vec<Option<usize>>,
    width: usize,
}

impl LocalMap {
    fn from_map(map: &SpeakerMap, locals: usize, width: usize) -> Result<Self, DiartError> {
        let mut targets = vec![None; locals];
        for (local, global) in map.valid_assignments()? {
            targets[local] = Some(global);
        }
        Ok(Self { targets, width })
    }

    /// The centre of a local speaker; `None` for an inactive or unplaced one.
    #[must_use]
    pub fn target(&self, local: usize) -> Option<usize> {
        self.targets.get(local).copied().flatten()
    }

    /// `SpeakerMap.apply`: the segmentation with its columns moved to their centres; speakers
    /// without a centre are dropped and unfilled columns are 0. The result has one column per
    /// centre known so far (the cap, when there is one), so it widens as speakers appear.
    #[must_use]
    pub(crate) fn apply(&self, seg: &Segmentation) -> Scores {
        let mut out = Scores::zeros(seg.frames(), self.width);
        for (local, target) in self.targets.iter().enumerate() {
            if let Some(global) = *target {
                out.set_column(global, seg.column(local).map(f64::from));
            }
        }
        out
    }
}

/// The global centres: sums of embeddings, f64, one row per speaker heard so far. A row is
/// active when its index is below the count and it was not merged away (diart never retires
/// one; only [`OnlineClustering::merge`] does).
#[derive(Debug, Clone)]
struct Centers {
    dim: usize,
    sums: Vec<f64>,
    count: usize,
    cap: Option<usize>,
    retired: Vec<bool>,
}

impl Centers {
    fn new(cap: Option<usize>, dim: usize) -> Self {
        Self {
            dim,
            sums: Vec::new(),
            count: 0,
            cap,
            retired: Vec::new(),
        }
    }

    /// The centre exists and was not merged away.
    fn is_live(&self, center: usize) -> bool {
        center < self.count && !self.retired.get(center).copied().unwrap_or(false)
    }

    fn row_mut(&mut self, center: usize) -> &mut [f64] {
        self.sums
            .chunks_exact_mut(self.dim.max(1))
            .nth(center)
            .unwrap_or_default()
    }

    fn row(&self, center: usize) -> &[f64] {
        self.sums
            .chunks_exact(self.dim.max(1))
            .nth(center)
            .unwrap_or_default()
    }

    /// Centres still to be had: unlimited without a cap.
    fn free(&self) -> usize {
        self.cap.map_or(usize::MAX, |cap| cap - self.count)
    }

    /// Columns of the cost matrix: the cap, or the centres plus room for a new one per local
    /// speaker.
    fn columns(&self, locals: usize) -> usize {
        self.cap.unwrap_or(self.count + locals)
    }

    /// Columns of the permuted scores: the cap, or the centres so far.
    fn score_width(&self) -> usize {
        self.cap.unwrap_or(self.count)
    }

    /// `add_center`: the next index takes the embedding; `None` at the cap.
    fn add(&mut self, embedding: &[f32]) -> Option<usize> {
        if self.free() == 0 {
            return None;
        }
        self.sums
            .extend((0..self.dim).map(|i| embedding.get(i).copied().map_or(0.0, f64::from)));
        self.count += 1;
        self.retired.push(false);
        Some(self.count - 1)
    }

    /// `update`: a running sum.
    fn accumulate(&mut self, center: usize, embedding: &[f32]) -> Result<(), DiartError> {
        if !self.is_live(center) {
            return Err(DiartError::UnknownCenter(center));
        }
        for (slot, &v) in self.row_mut(center).iter_mut().zip(embedding) {
            *slot += f64::from(v);
        }
        Ok(())
    }

    /// `SpeakerMapBuilder.dist(embeddings, centers, "cosine")` with the columns of centres that
    /// do not exist (or were merged away) masked, which is what diart's
    /// `unmap_speakers(.., inactive_centers)` does.
    fn distances(&self, emb: &Embeddings) -> SpeakerMap {
        let columns = self.columns(emb.speakers());
        let cost = (0..emb.speakers())
            .flat_map(|s| (0..columns).map(move |c| (s, c)))
            .map(|(s, c)| {
                if self.is_live(c) {
                    cosine_distance(emb.row(s), self.row(c))
                } else {
                    INVALID
                }
            })
            .collect();
        SpeakerMap::from_costs(emb.speakers(), columns, cost)
    }
}

/// `scipy.spatial.distance.cosine`: `1 - u.v / (|u| |v|)` in double precision.
fn cosine_distance(u: &[f32], v: &[f64]) -> f64 {
    let (mut dot, mut uu, mut vv) = (0.0_f64, 0.0_f64, 0.0_f64);
    for (&a, &b) in u.iter().zip(v) {
        let a = f64::from(a);
        dot += a * b;
        uu += a * a;
        vv += b * b;
    }
    1.0 - dot / (uu.sqrt() * vv.sqrt())
}

/// Which local speakers count in this window.
struct Signal {
    active: Vec<usize>,
    long: Vec<bool>,
}

impl Signal {
    fn of(seg: &Segmentation, emb: &Embeddings, cfg: &ClusterConfig) -> Self {
        let tau = cfg.tau_active as f32;
        let rho = cfg.rho_update as f32;
        let frames = seg.frames() as f32;
        let mut active = Vec::new();
        let mut long = Vec::with_capacity(seg.speakers());
        for spk in 0..seg.speakers() {
            let peak = seg.column(spk).fold(f32::NEG_INFINITY, f32::max);
            let mean = seg.column(spk).sum::<f32>() / frames;
            long.push(mean >= rho);
            if peak >= tau && emb.row(spk).iter().all(|v| !v.is_nan()) {
                active.push(spk);
            }
        }
        Self { active, long }
    }
}

/// The incremental clustering of one stream.
#[derive(Debug, Clone)]
pub struct OnlineClustering {
    cfg: ClusterConfig,
    centers: Option<Centers>,
}

impl OnlineClustering {
    /// A clustering with no centres yet.
    ///
    /// # Errors
    ///
    /// [`DiartError::Config`] for a setting out of range.
    pub fn new(cfg: ClusterConfig) -> Result<Self, DiartError> {
        cfg.validate()?;
        Ok(Self { cfg, centers: None })
    }

    /// Indices of the centres in use, ascending; a merged-away centre is not one.
    #[must_use]
    pub fn active_centers(&self) -> Vec<usize> {
        self.centers.as_ref().map_or_else(Vec::new, |c| {
            (0..c.count).filter(|&i| c.is_live(i)).collect()
        })
    }

    /// The centre sums, one row per centre, row-major; empty before the first window.
    #[must_use]
    pub fn centers(&self) -> &[f64] {
        self.centers.as_ref().map_or(&[], |c| &c.sums)
    }

    /// The running sum of centre `index` (one row of [`Self::centers`]); `None` for a centre
    /// that does not exist or was merged away.
    #[must_use]
    pub fn center(&self, index: usize) -> Option<&[f64]> {
        self.centers
            .as_ref()
            .filter(|c| c.is_live(index))
            .map(|c| c.row(index))
    }

    /// Adds centre `from`'s running sum into centre `into` and retires `from`: no speaker is
    /// assigned to it again and its index is not reused. Live consolidation calls it when it
    /// finds two centres to be one speaker; diart has no such step.
    ///
    /// # Errors
    ///
    /// [`DiartError::UnknownCenter`] when either centre is not active or both are the same one;
    /// nothing changes then.
    pub fn merge(&mut self, into: usize, from: usize) -> Result<(), DiartError> {
        let centers = self
            .centers
            .as_mut()
            .ok_or(DiartError::UnknownCenter(from))?;
        for c in [into, from] {
            if !centers.is_live(c) {
                return Err(DiartError::UnknownCenter(c));
            }
        }
        if into == from {
            return Err(DiartError::UnknownCenter(from));
        }
        let moved = centers.row(from).to_vec();
        for (slot, v) in centers.row_mut(into).iter_mut().zip(moved) {
            *slot += v;
        }
        if let Some(retired) = centers.retired.get_mut(from) {
            *retired = true;
        }
        Ok(())
    }

    /// `identify`: maps the window's local speakers to centres and updates the centres.
    ///
    /// # Errors
    ///
    /// [`DiartError`] when the inputs disagree in shape, the window has more local speakers than
    /// `max_speakers`, or the assignment solver rejects the matrix.
    pub fn identify(
        &mut self,
        seg: &Segmentation,
        emb: &Embeddings,
    ) -> Result<LocalMap, DiartError> {
        if seg.frames() == 0 {
            return Err(DiartError::EmptyBuffer);
        }
        if seg.speakers() != emb.speakers() {
            return Err(DiartError::Shape {
                what: "embeddings rows",
                got: emb.speakers(),
                want: seg.speakers(),
            });
        }
        if let Some(cap) = self.cfg.max_speakers
            && seg.speakers() > cap
        {
            return Err(DiartError::TooManyLocalSpeakers {
                local: seg.speakers(),
                centers: cap,
            });
        }
        let signal = Signal::of(seg, emb, &self.cfg);
        let (map, width) = match self.centers.take() {
            None => {
                let mut centers = Centers::new(self.cfg.max_speakers, emb.dim());
                let map = first_window(&mut centers, &signal, emb)?;
                let width = centers.score_width();
                self.centers = Some(centers);
                (map, width)
            }
            Some(mut centers) => {
                let outcome = later_window(&self.cfg, &mut centers, &signal, emb);
                let width = centers.score_width();
                self.centers = Some(centers);
                (outcome?, width)
            }
        };
        LocalMap::from_map(&map, seg.speakers(), width)
    }
}

/// The first window: every active speaker becomes a centre.
fn first_window(
    centers: &mut Centers,
    signal: &Signal,
    emb: &Embeddings,
) -> Result<SpeakerMap, DiartError> {
    let mut assignments = Vec::with_capacity(signal.active.len());
    for &spk in &signal.active {
        let center = centers
            .add(emb.row(spk))
            .ok_or(DiartError::TooManyLocalSpeakers {
                local: signal.active.len(),
                centers: centers.count,
            })?;
        assignments.push((spk, center));
    }
    Ok(SpeakerMap::hard(
        emb.speakers(),
        centers.columns(emb.speakers()),
        &assignments,
    ))
}

/// The nearest active centre nobody holds yet, whatever its distance.
fn nearest_free(
    dist_map: &SpeakerMap,
    valid_map: &SpeakerMap,
    centers: &Centers,
    spk: usize,
) -> Result<Option<usize>, DiartError> {
    let row = dist_map.row(spk);
    let mut preferences: Vec<usize> = (0..row.len()).collect();
    preferences.sort_by(|&a, &b| row[a].total_cmp(&row[b]));
    let taken: Vec<usize> = valid_map
        .valid_assignments()?
        .into_iter()
        .map(|(_, g)| g)
        .collect();
    Ok(preferences
        .into_iter()
        .find(|&g| centers.is_live(g) && !taken.contains(&g)))
}

/// Every window after the first.
fn later_window(
    cfg: &ClusterConfig,
    centers: &mut Centers,
    signal: &Signal,
    emb: &Embeddings,
) -> Result<SpeakerMap, DiartError> {
    if emb.dim() != centers.dim {
        return Err(DiartError::EmbeddingSize {
            got: emb.dim(),
            want: centers.dim,
        });
    }
    let inactive_speakers: Vec<usize> = (0..emb.speakers())
        .filter(|s| !signal.active.contains(s))
        .collect();
    let dist_map = centers
        .distances(emb)
        .unmap_speakers(&inactive_speakers, &[]);
    let mut valid_map = dist_map.unmap_threshold(cfg.delta_new)?;

    let missed: Vec<usize> = signal
        .active
        .iter()
        .copied()
        .filter(|&s| !valid_map.is_source_mapped(s))
        .collect();
    let free_centers = centers.free();
    let mut new_speakers = Vec::new();
    for &spk in &missed {
        if new_speakers.len() < free_centers && signal.long[spk] {
            new_speakers.push(spk);
        } else if let Some(global) = nearest_free(&dist_map, &valid_map, centers, spk)? {
            valid_map = valid_map.set_source_speaker(spk, global);
        }
    }

    for (local, global) in valid_map.valid_assignments()? {
        if !missed.contains(&local) && signal.long[local] {
            centers.accumulate(global, emb.row(local))?;
        }
    }
    for spk in new_speakers {
        let center = centers
            .add(emb.row(spk))
            .ok_or(DiartError::TooManyLocalSpeakers {
                local: spk + 1,
                centers: centers.count,
            })?;
        valid_map = valid_map.set_source_speaker(spk, center);
    }
    Ok(valid_map)
}
