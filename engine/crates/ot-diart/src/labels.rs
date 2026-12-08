//! Generic speaker numbers and turns for the `speaker` and `turn` events.
//!
//! diart's output speakers are centre indices. A number is handed out the first time a centre
//! appears in the **binarised output**, in order of that appearance, from 1, and is never reused.
//! It changes only by [`Labeller::relabel`], which live consolidation calls when it merges two
//! speakers (the protocol's `speaker_relabel`; the event itself is the caller's): every centre of
//! the old number then carries the new one. A speaker's pieces are merged into turns: a turn
//! that reaches the end of the region may continue, so it is sent *provisional* each tick and
//! *confirmed* once it ends.
//!
//! The labeller also counts each speaker's **clean speech**: the seconds of its pieces that no
//! other speaker's piece of the same tick overlaps. With the clustering's centre sums that is
//! what the live voiceprint matcher reads every tick ([`Labeller::centroids`]): a running sum
//! (the matcher normalises it) and the evidence it rests on.

use std::collections::{BTreeMap, BTreeSet};

use crate::binarize::Piece;
use crate::cluster::OnlineClustering;
use crate::online::TickOutput;

/// What the labeller tells the session to emit.
#[derive(Debug, Clone, PartialEq)]
pub enum LabelEvent {
    /// A new generic speaker number.
    Speaker {
        /// The number.
        speaker: u32,
        /// Session seconds of its first piece.
        first_heard: f64,
    },
    /// A turn, or its newest extent.
    Turn {
        /// Start, seconds.
        start: f64,
        /// End, seconds.
        end: f64,
        /// The speaker's number.
        speaker: u32,
        /// The turn may still continue.
        provisional: bool,
    },
}

/// One numbered speaker's running centroid, for the voiceprint matcher.
#[derive(Debug, Clone, PartialEq)]
pub struct Centroid {
    /// The generic speaker number.
    pub speaker: u32,
    /// The centre's running sum of embeddings (not normalised).
    pub sum: Vec<f64>,
    /// Clean speech heard from the speaker so far, seconds.
    pub evidence_s: f64,
}

/// Numbers, open turns and clean speech of one stream.
#[derive(Debug, Clone, Default)]
pub struct Labeller {
    numbers: BTreeMap<usize, u32>,
    open: BTreeMap<u32, (f64, f64)>,
    evidence: BTreeMap<u32, f64>,
}

impl Labeller {
    /// A labeller with no speakers.
    #[must_use]
    pub fn new() -> Self {
        Self::default()
    }

    /// The number of a centre; `None` until it has been heard in the output.
    #[must_use]
    pub fn number(&self, center: usize) -> Option<u32> {
        self.numbers.get(&center).copied()
    }

    fn number_or_new(
        &mut self,
        center: usize,
        first_heard: f64,
        events: &mut Vec<LabelEvent>,
    ) -> u32 {
        if let Some(&n) = self.numbers.get(&center) {
            return n;
        }
        let speaker = u32::try_from(self.numbers.len() + 1).unwrap_or(u32::MAX);
        self.numbers.insert(center, speaker);
        events.push(LabelEvent::Speaker {
            speaker,
            first_heard,
        });
        speaker
    }

    /// The centres that carry number `speaker`, ascending (more than one after a relabel).
    #[must_use]
    pub fn centers_of(&self, speaker: u32) -> Vec<usize> {
        self.numbers
            .iter()
            .filter(|&(_, &n)| n == speaker)
            .map(|(&c, _)| c)
            .collect()
    }

    /// Speaker `from` is speaker `to` from now on: every centre numbered `from` takes `to`, an
    /// open turn of `from` joins `to`'s (the earlier start, the later end) and their clean speech
    /// adds up. `from` is never handed out again. Returns `false`, changing nothing, when either
    /// number has not been handed out or both are the same.
    pub fn relabel(&mut self, from: u32, to: u32) -> bool {
        let known = |n| self.numbers.values().any(|&v| v == n);
        if from == to || !known(from) || !known(to) {
            return false;
        }
        for n in self.numbers.values_mut() {
            if *n == from {
                *n = to;
            }
        }
        if let Some((start, end)) = self.open.remove(&from) {
            let joined = match self.open.get(&to) {
                Some(&(s, e)) => (s.min(start), e.max(end)),
                None => (start, end),
            };
            self.open.insert(to, joined);
        }
        if let Some(seconds) = self.evidence.remove(&from) {
            *self.evidence.entry(to).or_default() += seconds;
        }
        true
    }

    /// Takes one tick's pieces.
    pub fn ingest(&mut self, tick: &TickOutput) -> Vec<LabelEvent> {
        let mut events = Vec::new();
        let mut pieces = tick.pieces.clone();
        pieces.sort_by(|a, b| a.start.total_cmp(&b.start).then(a.speaker.cmp(&b.speaker)));
        let mut touched = BTreeSet::new();
        for piece in &pieces {
            let speaker = self.number_or_new(piece.speaker, piece.start, &mut events);
            *self.evidence.entry(speaker).or_default() += clean_seconds(piece, &pieces);
            // After a relabel two centres can share a number, so a piece may lie inside the open
            // turn: the turn keeps its later end. With one centre per number pieces of a speaker
            // never overlap and this is diart's turn.
            let (start, end) = match self.open.get(&speaker).copied() {
                Some((open_start, open_end)) if piece.start - open_end <= tick.resolution => {
                    (open_start, piece.end.max(open_end))
                }
                Some((open_start, open_end)) => {
                    events.push(turn(open_start, open_end, speaker, false));
                    (piece.start, piece.end)
                }
                None => (piece.start, piece.end),
            };
            let continues = end >= tick.region.end;
            if continues {
                self.open.insert(speaker, (start, end));
            } else {
                self.open.remove(&speaker);
            }
            events.push(turn(start, end, speaker, continues));
            touched.insert(speaker);
        }
        self.open.retain(|&speaker, &mut (start, end)| {
            let keep = touched.contains(&speaker);
            if !keep {
                events.push(turn(start, end, speaker, false));
            }
            keep
        });
        events
    }

    /// Every numbered speaker's centre sum and clean speech, in number order: what the live
    /// diarizer hands the voiceprint matcher each tick. A centre not yet heard in the output has
    /// no number and is left out; a number with several centres (after a relabel) sums the ones
    /// still active, which after a merge is the one that holds them all.
    #[must_use]
    pub fn centroids(&self, clustering: &OnlineClustering) -> Vec<Centroid> {
        let mut sums: BTreeMap<u32, Vec<f64>> = BTreeMap::new();
        for (&center, &speaker) in &self.numbers {
            let Some(row) = clustering.center(center) else {
                continue;
            };
            let sum = sums.entry(speaker).or_insert_with(|| vec![0.0; row.len()]);
            for (slot, v) in sum.iter_mut().zip(row) {
                *slot += v;
            }
        }
        sums.into_iter()
            .map(|(speaker, sum)| Centroid {
                speaker,
                sum,
                evidence_s: self.evidence.get(&speaker).copied().unwrap_or(0.0),
            })
            .collect()
    }

    /// The stream ends: every open turn is confirmed.
    pub fn finish(&mut self) -> Vec<LabelEvent> {
        std::mem::take(&mut self.open)
            .into_iter()
            .map(|(speaker, (start, end))| turn(start, end, speaker, false))
            .collect()
    }
}

/// Seconds of `piece` that no other speaker's piece of the same tick overlaps.
fn clean_seconds(piece: &Piece, all: &[Piece]) -> f64 {
    let mut others: Vec<(f64, f64)> = all
        .iter()
        .filter(|p| p.speaker != piece.speaker)
        .map(|p| (p.start.max(piece.start), p.end.min(piece.end)))
        .filter(|(start, end)| end > start)
        .collect();
    others.sort_by(|a, b| a.0.total_cmp(&b.0));
    let mut covered = 0.0;
    let mut reach = piece.start;
    for (start, end) in others {
        let from = start.max(reach);
        if end > from {
            covered += end - from;
            reach = end;
        }
    }
    (piece.end - piece.start - covered).max(0.0)
}

fn turn(start: f64, end: f64, speaker: u32, provisional: bool) -> LabelEvent {
    LabelEvent::Turn {
        start,
        end,
        speaker,
        provisional,
    }
}
