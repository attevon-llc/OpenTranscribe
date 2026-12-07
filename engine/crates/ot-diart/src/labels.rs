//! Generic speaker numbers and turns for the `speaker` and `turn` events.
//!
//! diart's output speakers are centre indices. A number is handed out the first time a centre
//! appears in the **binarised output**, in order of that appearance, from 1, and is never reused
//! or changed (the only change in the protocol is `speaker_relabel`, which this layer does not
//! emit). A speaker's pieces are merged into turns: a turn that reaches the end of the region
//! may continue, so it is sent *provisional* each tick and *confirmed* once it ends.

use std::collections::{BTreeMap, BTreeSet};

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

/// Numbers and open turns of one stream.
#[derive(Debug, Clone, Default)]
pub struct Labeller {
    numbers: BTreeMap<usize, u32>,
    open: BTreeMap<u32, (f64, f64)>,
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

    /// Takes one tick's pieces.
    pub fn ingest(&mut self, tick: &TickOutput) -> Vec<LabelEvent> {
        let mut events = Vec::new();
        let mut pieces = tick.pieces.clone();
        pieces.sort_by(|a, b| a.start.total_cmp(&b.start).then(a.speaker.cmp(&b.speaker)));
        let mut touched = BTreeSet::new();
        for piece in pieces {
            let speaker = self.number_or_new(piece.speaker, piece.start, &mut events);
            let start = match self.open.get(&speaker).copied() {
                Some((open_start, open_end)) if piece.start - open_end <= tick.resolution => {
                    open_start
                }
                Some((open_start, open_end)) => {
                    events.push(turn(open_start, open_end, speaker, false));
                    piece.start
                }
                None => piece.start,
            };
            let continues = piece.end >= tick.region.end;
            if continues {
                self.open.insert(speaker, (start, piece.end));
            } else {
                self.open.remove(&speaker);
            }
            events.push(turn(start, piece.end, speaker, continues));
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

    /// The stream ends: every open turn is confirmed.
    pub fn finish(&mut self) -> Vec<LabelEvent> {
        std::mem::take(&mut self.open)
            .into_iter()
            .map(|(speaker, (start, end))| turn(start, end, speaker, false))
            .collect()
    }
}

fn turn(start: f64, end: f64, speaker: u32, provisional: bool) -> LabelEvent {
    LabelEvent::Turn {
        start,
        end,
        speaker,
        provisional,
    }
}
